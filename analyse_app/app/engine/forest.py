"""Forest plot — one estimate per site, pooled by meta-analysis (Phase 5a, F8).

A SITE is a source (``group_by="node"``) or a patient's care unit
(``group_by="clinic"``). Each node computes, per site it holds, either

* one arm  — the mean of ``variable`` and its standard error ``sd/√n``, or
* two arms — with ``compare_var`` (coded 0/1): the mean difference
  ``mean(other) − mean(reference_group)`` and its Welch standard error
  ``√(sd₁²/n₁ + sd₀²/n₀)``.

What leaves the node per site is n, mean and SD per arm — sufficient for the
estimate and its SE, and enough to merge the SAME site seen by two nodes
exactly. A site (or an arm) with fewer than ``max(k, 2)`` patients is
suppressed at the node. Grouped by clinic, the node also applies the
difference-attack guard used for clinic and period selection: when the
patients it leaves out (small clinics, and patients with no stated clinic)
number 1..k-1, every clinic of that node is withheld, because "all clinics"
minus "the clinics shown" would otherwise describe them.

Clinic GUIDs never leave the node. A clinic named in ``spec.clinics`` is
labelled by its position there (``clinics[0]``); any other by a short hash
(``clinic-1a2b3c4d5e``), stable across nodes so the same unit merges.

The coordinator then computes, at ``ci_level`` (normal quantiles, the
Cochrane / RevMan convention for inverse-variance meta-analysis):

* per site:      CI, fixed- and random-effects weights (%)
* fixed effect:  ŷ = Σwᵢyᵢ / Σwᵢ,  wᵢ = 1/SEᵢ²,  SE = 1/√Σwᵢ
* heterogeneity: Q = Σwᵢ(yᵢ − ŷ)², df = sites − 1, p = P(χ²_df ≥ Q),
                 I² = max(0, (Q − df)/Q)·100,
                 τ² = max(0, (Q − df) / (Σwᵢ − Σwᵢ²/Σwᵢ))   (DerSimonian-Laird)
* random effects: wᵢ* = 1/(SEᵢ² + τ²), pooled as above.

With fewer than two non-suppressed sites there is nothing to pool; pooled
and heterogeneity figures are the string ``"insufficient_sites"``.
"""
from __future__ import annotations

import hashlib
import math
from typing import Any, Sequence

from app.privacy.disclosure import DisclosurePolicy

from .base import EXACT, Partial, Result, _merge_by_source
from .ci import DEFAULT_CI_LEVEL

KIND = "forest"
INSUFFICIENT = "insufficient_sites"


def _num(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _binary(v: Any) -> int | None:
    if isinstance(v, bool):
        return int(v)
    x = _num(v)
    if x is None:
        return None
    return int(x) if x in (0.0, 1.0) else None


def clinic_label(clinic: str, listed: Sequence[str] | None) -> str:
    """The label a clinic travels under. Never the GUID itself."""
    if listed and clinic in listed:
        return f"clinics[{list(listed).index(clinic)}]"
    return "clinic-" + hashlib.sha256(clinic.encode("utf-8")).hexdigest()[:10]


def _arm(values: list[float]) -> dict[str, float]:
    n = len(values)
    mean = sum(values) / n
    ss = sum((v - mean) ** 2 for v in values)
    return {"n": n, "mean": mean, "sd": math.sqrt(ss / (n - 1))}


def local(values: Sequence[Any], *, source: str | None = None,
          k_min: int = 5, compare: Sequence[Any] | None = None,
          reference_group: int = 0, sites: Sequence[str | None] | None = None,
          group_by: str = "node") -> Partial:
    """``values`` (and ``compare`` / ``sites``) are one entry per patient.

    ``sites`` is None when grouping by node: the source is the one site.
    """
    two_arm = compare is not None
    need = max(int(k_min), 2)
    per_site: dict[str, dict[int, list[float]]] = {}
    no_site = 0
    for i, v in enumerate(values):
        y = _num(v)
        if y is None:
            continue
        arm = 0
        if two_arm:
            g = _binary(compare[i])
            if g is None:
                continue
            arm = 0 if g == reference_group else 1
        label = (source or "source") if sites is None else sites[i]
        if label is None:
            no_site += 1
            continue
        per_site.setdefault(label, {0: [], 1: []})[arm].append(y)

    out: dict[str, dict[str, Any]] = {}
    left_out = no_site
    n_shown = 0
    for label in sorted(per_site):
        arms = per_site[label]
        sizes = [len(arms[0]), len(arms[1])] if two_arm else [len(arms[0])]
        if any(s < need for s in sizes):
            out[label] = {"suppressed": True}
            left_out += sum(sizes)
            continue
        if two_arm:
            out[label] = {"reference": _arm(arms[0]),
                          "comparison": _arm(arms[1])}
        else:
            out[label] = {"all": _arm(arms[0])}
        n_shown += sum(sizes)

    withheld = False
    if group_by == "clinic" and 0 < left_out < int(k_min):
        withheld = True
        out = {label: {"suppressed": True} for label in out}
        n_shown = 0
    return Partial(kind=KIND, source=source, data={
        "group_by": group_by, "two_arm": two_arm,
        "reference_group": reference_group, "sites": out, "n": n_shown,
        "withheld": withheld})


def _pool_arm(parts: list[dict[str, float]]) -> dict[str, float]:
    """Exact pooled n / mean / SD of one arm seen by several nodes."""
    n = sum(p["n"] for p in parts)
    mean = sum(p["n"] * p["mean"] for p in parts) / n
    ss = sum((p["n"] - 1) * p["sd"] ** 2 + p["n"] * (p["mean"] - mean) ** 2
             for p in parts)
    return {"n": n, "mean": mean, "sd": math.sqrt(ss / (n - 1))}


def merge(partials: Sequence[Partial]) -> Partial:
    parts = list(partials)
    first = parts[0].data
    gathered: dict[str, list[dict[str, Any]]] = {}
    for p in parts:
        for label, site in p.data["sites"].items():
            gathered.setdefault(label, []).append(site)
    sites: dict[str, dict[str, Any]] = {}
    for label, entries in gathered.items():
        # Conservative: a site any node had to suppress is suppressed, so a
        # figure labelled with a clinic always describes all of it.
        if any(e.get("suppressed") for e in entries):
            sites[label] = {"suppressed": True}
            continue
        arms = ("reference", "comparison") if first["two_arm"] else ("all",)
        sites[label] = {a: _pool_arm([e[a] for e in entries]) for a in arms}
    n = sum(sum(s[a]["n"] for a in s) for s in sites.values()
            if not s.get("suppressed"))
    return Partial(kind=KIND, by_source=_merge_by_source(parts), data={
        "group_by": first["group_by"], "two_arm": first["two_arm"],
        "reference_group": first["reference_group"], "sites": sites,
        "n": n, "withheld": any(p.data.get("withheld") for p in parts)})


def _z(ci_level: float) -> float:
    from scipy import stats as _st
    return float(_st.norm.ppf(0.5 + ci_level / 2.0))


def _summary(est: float, se: float, z: float) -> dict[str, Any]:
    from scipy import stats as _st
    zstat = est / se if se > 0 else None
    return {"estimate": est, "se": se, "ci_low": est - z * se,
            "ci_high": est + z * se, "ci": [est - z * se, est + z * se],
            "z": zstat,
            "p": (float(2 * _st.norm.sf(abs(zstat)))
                  if zstat is not None else None)}


def pool(estimates: Sequence[float], ses: Sequence[float],
         ci_level: float = DEFAULT_CI_LEVEL) -> dict[str, Any]:
    """Fixed-effect and DerSimonian-Laird random-effects pooling.

    Public so the reference tests can call it on known inputs.
    """
    from scipy import stats as _st
    z = _z(ci_level)
    y = [float(e) for e in estimates]
    w = [1.0 / (s * s) for s in ses]
    sw = sum(w)
    fe = sum(wi * yi for wi, yi in zip(w, y)) / sw
    q = sum(wi * (yi - fe) ** 2 for wi, yi in zip(w, y))
    df = len(y) - 1
    c = sw - sum(wi * wi for wi in w) / sw
    tau2 = max(0.0, (q - df) / c) if c > 0 else 0.0
    i2 = max(0.0, (q - df) / q) * 100.0 if q > 0 else 0.0
    wr = [1.0 / (s * s + tau2) for s in ses]
    swr = sum(wr)
    re = sum(wi * yi for wi, yi in zip(wr, y)) / swr
    return {
        "fixed": _summary(fe, 1.0 / math.sqrt(sw), z),
        "random": _summary(re, 1.0 / math.sqrt(swr), z),
        "heterogeneity": {"q": q, "df": df,
                          "p_heterogeneity": float(_st.chi2.sf(q, df)),
                          "i2": i2, "tau2": tau2},
        "weight_fixed_pct": [100.0 * wi / sw for wi in w],
        "weight_random_pct": [100.0 * wi / swr for wi in wr],
    }


def finalize(partial: Partial, policy: DisclosurePolicy, *,
             ci_level: float = DEFAULT_CI_LEVEL) -> Result:
    d = partial.data
    k = policy.k_min
    need = max(k, 2)
    two_arm = bool(d["two_arm"])
    z = _z(ci_level)
    notes = ["Each row is one site. The pooled figures weigh every site by "
             "how precise its estimate is; they describe these sites and do "
             "not show that anything caused a difference."]
    rows: list[dict[str, Any]] = []
    usable: list[int] = []
    for label in sorted(d["sites"]):
        site = d["sites"][label]
        arms = ("reference", "comparison") if two_arm else ("all",)
        if site.get("suppressed") or any(site[a]["n"] < need for a in arms):
            rows.append({"site": label, "suppressed": True})
            continue
        if two_arm:
            r, c = site["reference"], site["comparison"]
            est = c["mean"] - r["mean"]
            se = math.sqrt(c["sd"] ** 2 / c["n"] + r["sd"] ** 2 / r["n"])
            row = {"site": label, "suppressed": False, "n": r["n"] + c["n"],
                   "n_reference": r["n"], "n_comparison": c["n"],
                   "mean_reference": r["mean"],
                   "mean_comparison": c["mean"]}
        else:
            a = site["all"]
            est = a["mean"]
            se = a["sd"] / math.sqrt(a["n"])
            row = {"site": label, "suppressed": False, "n": a["n"],
                   "sd": a["sd"]}
        row.update(estimate=est, se=se, ci_low=est - z * se,
                   ci_high=est + z * se, ci=[est - z * se, est + z * se],
                   ci_level=ci_level, weight_fixed_pct=None,
                   weight_random_pct=None)
        rows.append(row)
        if se > 0:
            usable.append(len(rows) - 1)
        else:
            notes.append(f"Site {label} has no spread in its values, so it "
                         f"cannot be weighted and is not in the pooled "
                         f"figures.")
    hidden = sum(1 for r in rows if r.get("suppressed"))
    if hidden:
        notes.append(f"{hidden} site(s) are hidden: too few patients to "
                     f"describe safely.")
    if d.get("withheld"):
        notes.append("Some clinics at a source were withheld together: the "
                     "patients left out would otherwise be identifiable by "
                     "comparing with a question over all clinics.")

    out: dict[str, Any] = {
        "measure": "mean_difference" if two_arm else "mean",
        "group_by": d["group_by"], "reference_group":
            d["reference_group"] if two_arm else None,
        "sites": rows, "n_sites": len(usable),
        "n": sum(rows[i]["n"] for i in usable), "ci_level": ci_level,
        "suppressed": False,
    }
    if len(usable) < 2:
        out.update(status=INSUFFICIENT, fixed=INSUFFICIENT,
                   random=INSUFFICIENT, heterogeneity=INSUFFICIENT)
        notes.append("Fewer than two sites can be shown, so there is "
                     "nothing to pool.")
        return Result(kind=KIND, exactness=EXACT, pooled=out,
                      by_source=partial.by_source, notes=notes)
    met = pool([rows[i]["estimate"] for i in usable],
               [rows[i]["se"] for i in usable], ci_level)
    for pos, i in enumerate(usable):
        rows[i]["weight_fixed_pct"] = met["weight_fixed_pct"][pos]
        rows[i]["weight_random_pct"] = met["weight_random_pct"][pos]
    for key in ("fixed", "random"):
        met[key]["ci_level"] = ci_level
    out.update(status="ok", fixed=met["fixed"], random=met["random"],
               heterogeneity=met["heterogeneity"])
    notes.append("Fixed-effect and DerSimonian-Laird random-effects pooling "
                 "are exact given the per-site estimates.")
    return Result(kind=KIND, exactness=EXACT, pooled=out,
                  by_source=partial.by_source, notes=notes)
