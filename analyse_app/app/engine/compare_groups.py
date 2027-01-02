"""Group comparison (#652).

The node returns the describe partial PER GROUP; everything federated is then
a function of those sums, so Welch's t, the mean difference with its CI, and
the standardised mean difference are all exact.

Two things this module refuses to do, both deliberate:

- It never says "effect" or "causes". Two groups differing is a description
  of those groups, and the brief is explicit that comparisons are
  descriptive.
- It puts the EFFECT SIZE FIRST and the p-value after. A p-value answers
  "would this difference be surprising if there were none", which is not the
  question a clinician asked. The standardised mean difference is also what
  the Table 1 view in AN-13 shows non-experts, in preference to p-values.
"""
from __future__ import annotations

import math
from typing import Any, Sequence

from app.privacy.disclosure import DisclosurePolicy, safe_group_comparison

from .base import EXACT, Partial, Result, _merge_by_source
from . import describe
from .ci import DEFAULT_CI_LEVEL, stamp, t_crit

KIND = "compare_groups"


def answer_order(name: Any) -> tuple[int, float, str]:
    """Sort key for answers: numbers by size ("2" before "10"), then text."""
    try:
        x = float(name)
    except (TypeError, ValueError):
        x = math.nan
    return (0, x, "") if math.isfinite(x) else (1, 0.0, str(name).lower())


def local(groups: dict[str, Sequence[Any]], *, source: str | None = None,
          categorical: bool = False, k_min: int = 5,
          by_answer: bool = False) -> Partial:
    """``by_answer``: one group per answer, so no patient is in two groups.
    It decides which disclosure rule applies and the order of the groups."""
    return Partial(kind=KIND, source=source, data={
        "categorical": categorical, "by_answer": by_answer,
        "groups": {name: describe.local(vals, categorical=categorical,
                                        k_min=k_min).data
                   for name, vals in groups.items()},
    })


def merge(partials: Sequence[Partial]) -> Partial:
    parts = list(partials)
    names: list[str] = []
    for p in parts:
        for n in p.data["groups"]:
            if n not in names:
                names.append(n)
    by_answer = all(p.data.get("by_answer") for p in parts)
    if by_answer:
        names.sort(key=answer_order)
    merged: dict[str, Any] = {}
    for n in names:
        subs = [Partial(kind=describe.KIND, data=p.data["groups"][n])
                for p in parts if n in p.data["groups"]]
        merged[n] = describe.merge(subs).data
    return Partial(kind=KIND, by_source=_merge_by_source(parts), data={
        "categorical": parts[0].data["categorical"],
        "by_answer": by_answer,
        "groups": merged, "n_sources": len(parts)})


def _welch(a: dict, b: dict,
           ci_level: float = DEFAULT_CI_LEVEL) -> dict[str, Any] | None:
    na, nb = a["n"], b["n"]
    if na < 2 or nb < 2:
        return None
    ma, mb = a["sum"] / na, b["sum"] / nb
    va = max((a["sumsq"] - na * ma * ma) / (na - 1), 0.0)
    vb = max((b["sumsq"] - nb * mb * mb) / (nb - 1), 0.0)
    se = math.sqrt(va / na + vb / nb)
    diff = mb - ma
    out: dict[str, Any] = {"difference": diff}

    # Standardised mean difference first: it is the size of the difference in
    # units of spread, which is what makes two comparisons comparable.
    pooled_sd = math.sqrt(((na - 1) * va + (nb - 1) * vb) / (na + nb - 2)) \
        if na + nb > 2 else 0.0
    out["smd"] = (diff / pooled_sd) if pooled_sd > 0 else None

    if se > 0:
        dof = (va / na + vb / nb) ** 2 / (
            (va / na) ** 2 / (na - 1) + (vb / nb) ** 2 / (nb - 1))
        from scipy import stats as _st
        crit = _st.t.ppf(0.975, dof)
        out["ci95"] = [diff - crit * se, diff + crit * se]
        level = t_crit(ci_level, dof)
        stamp(out, [diff - level * se, diff + level * se], ci_level)
        t = diff / se
        out["t"] = t
        out["dof"] = dof
        out["p_value"] = float(2 * _st.t.sf(abs(t), dof))
    return out


def _group_ci(g: dict, ci_level: float) -> list[float] | None:
    """CI of one group's mean, for a mean + CI plot."""
    n = g.get("n")
    if g.get("categorical") or not isinstance(n, int) or n < 2:
        return None
    mean = g["sum"] / n
    var = max((g["sumsq"] - n * mean * mean) / (n - 1), 0.0)
    se = math.sqrt(var / n)
    if se <= 0:
        return None
    half = t_crit(ci_level, n - 1) * se
    return [mean - half, mean + half]


def finalize(partial: Partial, policy: DisclosurePolicy, *,
             ci_level: float = DEFAULT_CI_LEVEL) -> Result:
    d = partial.data
    ns = {name: g["n"] for name, g in d["groups"].items()}
    notes = ["Groups are described and compared. A difference between them "
             "does not show that one thing caused the other."]

    if len(ns) < 2:
        notes.append("This comparison is not shown: fewer than two answer "
                     "groups have patients across the participating sources.")
        return Result(kind=KIND, pooled={"suppressed": True}, notes=notes,
                      by_source=partial.by_source, exactness=EXACT)

    gate = safe_group_comparison(ns, policy,
                                 disjoint=bool(d.get("by_answer")))

    if gate["suppressed"]:
        notes.append("This comparison is not shown: at least one group has "
                     "too few patients to describe safely. Try widening the "
                     "criteria.")
        return Result(kind=KIND, pooled={"suppressed": True}, notes=notes,
                      by_source=partial.by_source, exactness=EXACT)

    withheld = gate.get("withheld") or set()
    shown = {name: g for name, g in d["groups"].items()
             if name not in withheld}
    if withheld:
        # Neither how many, nor which, nor why each one went: that would say
        # which answers are rare.
        notes.append("Some answer groups are not shown, to protect small "
                     "groups. Sometimes a larger group is withheld as well, "
                     "so that the small ones cannot be worked out.")

    summary = {name: describe.finalize(
        Partial(kind=describe.KIND, data=g), policy).pooled
        for name, g in shown.items()}
    if not d["categorical"]:
        for name, g in shown.items():
            if isinstance(summary.get(name), dict) \
                    and not summary[name].get("suppressed"):
                stamp(summary[name], _group_ci(g, ci_level), ci_level)
    pairs: dict[str, Any] = {}
    names = list(shown)
    if not d["categorical"]:
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                res = _welch(shown[a], shown[b], ci_level)
                if res:
                    pairs[f"{a} vs {b}"] = res
        notes.append("Differences, their confidence intervals and the "
                     "standardised difference are exact across sources.")
    pooled = {"groups": summary, "comparisons": pairs,
              "ci_level": ci_level, "suppressed": False}
    if withheld:
        # Read by the coordinator, which then shows no source's own figures:
        # a withheld group would be the pooled one minus the others.
        pooled["groups_withheld"] = True
    return Result(kind=KIND, exactness=EXACT, by_source=partial.by_source,
                  notes=notes, pooled=pooled)
