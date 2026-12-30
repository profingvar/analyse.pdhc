"""Multivariable regression (Phase 5a, F12).

Two families, both fitted from sums that add across nodes, so the federated
fit equals the pooled fit.

**gaussian (OLS) — one round, exact.** Each node builds X (intercept first)
over its complete cases and returns n, XᵀX, Xᵀy, yᵀy and Σy. The coordinator
sums them and solves (XᵀX)β = Xᵀy. From the same sums:
RSS = yᵀy − βᵀXᵀy, σ² = RSS/(n − p), Cov(β) = σ²(XᵀX)⁻¹,
TSS = yᵀy − (Σy)²/n, R² = 1 − RSS/TSS, adjusted R², and the overall
F = ((TSS − RSS)/(p − 1)) / σ². Intervals use Student t with n − p df.

**binomial (logistic) — federated Newton-Raphson / IRLS.** Given the current
coefficients β, each node returns n, number of events, XᵀWX (W = μ(1 − μ)),
the score Xᵀ(y − μ) and the log-likelihood. The coordinator sums them and
takes one Newton step β ← β + (XᵀWX)⁻¹·score. Converged when the largest
step is below 1e-6; at most 12 rounds (``coordinator/iterate.py`` drives the
rounds over the wire; ``irls`` below drives them in-process). A singular
XᵀWX gets a 1e-6 ridge, said in the notes; a fit that does not converge is
reported as ``non_convergent`` with no coefficients. Wald intervals with
normal quantiles; odds ratios are exp(β).

Disclosure, at the node, fail-closed (the whole partial is suppressed):

* n below max(k, p + 2), p = predictors + 1;
* a predictor coded 0/1 with 1..k-1 patients in either category;
* binomial: fewer than k events or fewer than k non-events.

What crosses the wire is sums over ≥ k patients and nothing per patient.
XᵀX determines X only up to rotation, and n ≥ p + 2 leaves it under-
determined even before that.
"""
from __future__ import annotations

import math
from typing import Any, Callable, Sequence

from app.privacy.disclosure import DisclosurePolicy

from .base import EXACT, Partial, Result, _merge_by_source
from .ci import DEFAULT_CI_LEVEL, t_crit
from .linalg import add_ridge, inverse, matvec

KIND = "multivariable"
MAX_ITER = 12
TOL = 1e-6
RIDGE = 1e-6
INTERCEPT = "(intercept)"


class ModelInputError(ValueError):
    """The outcome is not what the chosen family needs."""


def _num(v: Any) -> float | None:
    if v is None:
        return None
    if isinstance(v, bool):
        return float(v)
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def design(outcome: Sequence[Any], columns: Sequence[Sequence[Any]]
           ) -> tuple[list[list[float]], list[float]]:
    """Complete cases: (X with intercept, y)."""
    xs, ys = [], []
    for i, yv in enumerate(outcome):
        y = _num(yv)
        row = [_num(c[i]) for c in columns]
        if y is None or any(v is None for v in row):
            continue
        xs.append([1.0] + row)
        ys.append(y)
    return xs, ys


def _small_binary(xs: list[list[float]], k: int) -> bool:
    if not xs:
        return False
    for j in range(1, len(xs[0])):
        col = [r[j] for r in xs]
        if all(v in (0.0, 1.0) for v in col):
            ones = sum(1 for v in col if v == 1.0)
            if 0 < ones < k or 0 < len(col) - ones < k:
                return True
    return False


def _sigmoid(eta: float) -> float:
    if eta >= 0:
        return 1.0 / (1.0 + math.exp(-eta))
    e = math.exp(eta)
    return e / (1.0 + e)


def _log1pexp(eta: float) -> float:
    return eta + math.log1p(math.exp(-eta)) if eta > 0 else \
        math.log1p(math.exp(eta))


def newton_terms(xs: Sequence[Sequence[float]], ys: Sequence[float],
                 beta: Sequence[float]) -> dict[str, Any]:
    """XᵀWX, score and log-likelihood at ``beta`` — one node, one round."""
    p = len(beta)
    xtwx = [[0.0] * p for _ in range(p)]
    score = [0.0] * p
    ll = 0.0
    for x, y in zip(xs, ys):
        eta = sum(b * v for b, v in zip(beta, x))
        mu = _sigmoid(eta)
        w = mu * (1.0 - mu)
        ll += y * eta - _log1pexp(eta)
        r = y - mu
        for i in range(p):
            score[i] += x[i] * r
            wi = w * x[i]
            for j in range(i, p):
                xtwx[i][j] += wi * x[j]
    for i in range(p):
        for j in range(i):
            xtwx[i][j] = xtwx[j][i]
    return {"xtwx": xtwx, "score": score, "log_lik": ll}


def local(outcome: Sequence[Any], columns: Sequence[Sequence[Any]], *,
          names: Sequence[str], family: str = "gaussian",
          beta: Sequence[float] | None = None, k_min: int = 5,
          source: str | None = None) -> Partial:
    k = int(k_min)
    col_names = [INTERCEPT] + list(names)
    p = len(col_names)
    xs, ys = design(outcome, columns)
    n = len(ys)
    base = {"family": family, "col_names": col_names}

    def suppressed(reason: str) -> Partial:
        return Partial(kind=KIND, source=source,
                       data={**base, "suppressed": True, "reason": reason})

    if family == "binomial" and any(y not in (0.0, 1.0) for y in ys):
        raise ModelInputError("a logistic model needs an outcome coded 0/1 "
                              "or false/true")
    if n < max(k, p + 2):
        return suppressed("too few complete cases for this many predictors")
    if _small_binary(xs, k):
        return suppressed("a 0/1 predictor has too few patients in one of "
                          "its categories")
    if family == "gaussian":
        xtx = [[0.0] * p for _ in range(p)]
        xty = [0.0] * p
        for x, y in zip(xs, ys):
            for i in range(p):
                xty[i] += x[i] * y
                for j in range(p):
                    xtx[i][j] += x[i] * x[j]
        return Partial(kind=KIND, source=source, data={
            **base, "suppressed": False, "n": n, "xtx": xtx, "xty": xty,
            "yty": sum(y * y for y in ys), "sum_y": sum(ys)})

    events = int(sum(ys))
    if events < k or n - events < k:
        return suppressed("too few patients with, or without, the outcome")
    b = list(beta) if beta is not None else [0.0] * p
    terms = newton_terms(xs, ys, b)
    return Partial(kind=KIND, source=source, data={
        **base, "suppressed": False, "n": n, "n_events": events,
        "beta": b, **terms})


def merge(partials: Sequence[Partial]) -> Partial:
    parts = list(partials)
    first = parts[0].data
    family, names = first["family"], first["col_names"]
    for q in parts:
        if q.data["col_names"] != names or q.data["family"] != family:
            raise ValueError("multivariable: sources answered different "
                             "models")
    live = [q.data for q in parts if not q.data.get("suppressed")]
    data: dict[str, Any] = {"family": family, "col_names": names,
                            "sources_suppressed":
                                len(parts) - len(live)}
    p = len(names)
    if not live:
        data.update(suppressed=True, n=0)
        return Partial(kind=KIND, by_source=_merge_by_source(parts),
                       data=data)

    def msum(key):
        return [[sum(d[key][i][j] for d in live) for j in range(p)]
                for i in range(p)]

    def vsum(key):
        return [sum(d[key][i] for d in live) for i in range(p)]

    data.update(suppressed=False, n=sum(d["n"] for d in live))
    if family == "gaussian":
        data.update(xtx=msum("xtx"), xty=vsum("xty"),
                    yty=sum(d["yty"] for d in live),
                    sum_y=sum(d["sum_y"] for d in live))
    else:
        betas = {tuple(d["beta"]) for d in live}
        if len(betas) != 1:
            raise ValueError("multivariable: sources answered at different "
                             "coefficients")
        data.update(beta=list(live[0]["beta"]), xtwx=msum("xtwx"),
                    score=vsum("score"),
                    log_lik=sum(d["log_lik"] for d in live),
                    n_events=sum(d["n_events"] for d in live))
    return Partial(kind=KIND, by_source=_merge_by_source(parts), data=data)


# ── finalize ──────────────────────────────────────────────────────────

_NOTE = ("A regression describes how the measurements move together. It "
         "does not show that one causes the other.")


def _withheld(partial: Partial, family: str, why: str) -> Result:
    return Result(kind=KIND, exactness=EXACT, by_source=partial.by_source,
                  notes=[_NOTE, why],
                  pooled={"suppressed": True, "family": family,
                          "status": "suppressed"})


def _gaussian(partial: Partial, k: int, ci_level: float) -> Result:
    from scipy import stats as _st
    d = partial.data
    names = d["col_names"]
    p, n = len(names), d["n"]
    if n < max(k, p + 2):
        return _withheld(partial, "gaussian",
                         "Too few patients to fit this model safely.")
    inv = inverse(d["xtx"])
    if inv is None:
        return Result(kind=KIND, exactness=EXACT,
                      by_source=partial.by_source,
                      notes=[_NOTE, "The predictors are too closely related "
                             "(collinear) to separate their contributions."],
                      pooled={"suppressed": False, "family": "gaussian",
                              "status": "singular", "n": n})
    beta = matvec(inv, d["xty"])
    rss = max(d["yty"] - sum(b * v for b, v in zip(beta, d["xty"])), 0.0)
    dof = n - p
    sigma2 = rss / dof
    tss = d["yty"] - d["sum_y"] ** 2 / n
    tc = t_crit(ci_level, dof)
    coefs = []
    for i, name in enumerate(names):
        se = math.sqrt(max(sigma2 * inv[i][i], 0.0))
        t = beta[i] / se if se > 0 else None
        coefs.append({
            "name": name, "beta": beta[i], "se": se, "t": t,
            "p": float(2 * _st.t.sf(abs(t), dof)) if t is not None else None,
            "ci_low": beta[i] - tc * se, "ci_high": beta[i] + tc * se,
            "ci_level": ci_level})
    r2 = 1.0 - rss / tss if tss > 0 else None
    out: dict[str, Any] = {
        "suppressed": False, "family": "gaussian", "status": "ok", "n": n,
        "df_resid": dof, "coefficients": coefs,
        "residual_se": math.sqrt(sigma2), "r2": r2,
        "adj_r2": (1.0 - (1.0 - r2) * (n - 1) / dof
                   if r2 is not None else None),
        "ci_level": ci_level}
    if p > 1 and sigma2 > 0 and tss > 0:
        f = ((tss - rss) / (p - 1)) / sigma2
        out.update(f_stat=f, f_df=[p - 1, dof],
                   f_p=float(_st.f.sf(f, p - 1, dof)))
    else:
        out.update(f_stat=None, f_df=[p - 1, dof], f_p=None)
    return Result(kind=KIND, exactness=EXACT, by_source=partial.by_source,
                  pooled=out, notes=[_NOTE, "Fitted exactly across sources "
                                     "from summed cross-products."])


def newton_step(d: dict[str, Any]) -> tuple[list[float], list[list[float]],
                                              bool] | None:
    """(new β, (XᵀWX)⁻¹, ridge used) from summed node terms."""
    inv = inverse(d["xtwx"])
    ridge = False
    if inv is None:
        inv = inverse(add_ridge(d["xtwx"], RIDGE))
        ridge = True
        if inv is None:
            return None
    step = matvec(inv, d["score"])
    return [b + s for b, s in zip(d["beta"], step)], inv, ridge


def _binomial(partial: Partial, k: int, ci_level: float) -> Result:
    from scipy import stats as _st
    d = partial.data
    names = d["col_names"]
    p, n, events = len(names), d["n"], d["n_events"]
    if n < max(k, p + 2) or events < k or n - events < k:
        return _withheld(partial, "binomial",
                         "Too few patients with, or without, the outcome to "
                         "fit this model safely.")
    stepped = newton_step(d)
    base = {"suppressed": False, "family": "binomial", "n": n,
            "n_events": events, "ci_level": ci_level}
    if stepped is None:
        return Result(kind=KIND, exactness=EXACT,
                      by_source=partial.by_source,
                      notes=[_NOTE, "The predictors are too closely related "
                             "to fit this model."],
                      pooled={**base, "status": "non_convergent",
                              "converged": False})
    new, inv, ridge = stepped
    delta = max(abs(a - b) for a, b in zip(new, d["beta"]))
    notes = [_NOTE]
    if ridge:
        notes.append("The model was nearly singular; a very small ridge "
                     "(1e-6) was added to fit it.")
    if not all(math.isfinite(b) and abs(b) <= 1e3 for b in new):
        return Result(kind=KIND, exactness=EXACT,
                      by_source=partial.by_source,
                      notes=notes + ["The fit did not settle: some "
                                     "combination of predictors separates "
                                     "the outcome completely."],
                      pooled={**base, "status": "non_convergent",
                              "converged": False})
    if delta >= TOL:
        return Result(kind=KIND, exactness=EXACT,
                      by_source=partial.by_source, notes=notes,
                      pooled={**base, "status": "iterating",
                              "converged": False, "next_beta": new,
                              "log_lik": d["log_lik"]})
    z = float(_st.norm.ppf(0.5 + ci_level / 2.0))
    coefs = []
    for i, name in enumerate(names):
        b = new[i]
        se = math.sqrt(max(inv[i][i], 0.0))
        zs = b / se if se > 0 else None
        lo, hi = b - z * se, b + z * se
        coefs.append({
            "name": name, "beta": b, "se": se, "z": zs,
            "p": float(2 * _st.norm.sf(abs(zs))) if zs is not None else None,
            "ci_low": lo, "ci_high": hi,
            "odds_ratio": math.exp(b), "or_ci_low": math.exp(lo),
            "or_ci_high": math.exp(hi), "ci_level": ci_level})
    pr = events / n
    ll0 = events * math.log(pr) + (n - events) * math.log(1.0 - pr)
    notes.append("Fitted across sources by federated Newton-Raphson; the "
                 "coefficients equal a fit on the pooled data.")
    return Result(kind=KIND, exactness=EXACT, by_source=partial.by_source,
                  notes=notes, pooled={
                      **base, "status": "ok", "converged": True,
                      "coefficients": coefs, "log_lik": d["log_lik"],
                      "log_lik_null": ll0,
                      "pseudo_r2": 1.0 - d["log_lik"] / ll0 if ll0 else None,
                      "ridge": ridge})


def finalize(partial: Partial, policy: DisclosurePolicy, *,
             ci_level: float = DEFAULT_CI_LEVEL) -> Result:
    d = partial.data
    if d.get("suppressed"):
        return _withheld(partial, d["family"],
                         "No source had enough patients to contribute to "
                         "this model safely.")
    if d["family"] == "gaussian":
        return _gaussian(partial, policy.k_min, ci_level)
    return _binomial(partial, policy.k_min, ci_level)


def source_summary(partial: Partial, policy: DisclosurePolicy,
                   ci_level: float = DEFAULT_CI_LEVEL) -> dict[str, Any]:
    """What a single source's column shows. A logistic round is one Newton
    step at the POOLED coefficients, which means nothing for one source, so
    only its size is given; a linear model is fitted per source."""
    d = partial.data
    if d.get("suppressed"):
        return {"suppressed": True}
    if d["family"] == "binomial":
        return {"suppressed": False, "n": d["n"], "n_events": d["n_events"]}
    return finalize(partial, policy, ci_level=ci_level).pooled


def irls(round_fn: Callable[[list[float]], Sequence[Partial]], p: int,
         policy: DisclosurePolicy, *, ci_level: float = DEFAULT_CI_LEVEL,
         max_iter: int = MAX_ITER) -> Result:
    """In-process multi-round driver: ``round_fn(beta)`` returns the nodes'
    partials at ``beta``. Used by tests and by any caller that holds node
    connections itself; the wire path is ``coordinator/iterate.py``."""
    beta = [0.0] * p
    result = None
    for it in range(1, max_iter + 1):
        result = finalize(merge(round_fn(beta)), policy, ci_level=ci_level)
        result.pooled["iterations"] = it
        if result.pooled.get("status") != "iterating":
            return result
        beta = result.pooled["next_beta"]
    return mark_non_convergent(result)


def mark_non_convergent(result: Result) -> Result:
    pooled = {k: v for k, v in result.pooled.items()
              if k not in ("next_beta", "coefficients")}
    pooled.update(status="non_convergent", converged=False)
    result.pooled = pooled
    result.notes.append(f"The fit did not converge within {MAX_ITER} "
                        f"rounds, so no coefficients are shown.")
    return result
