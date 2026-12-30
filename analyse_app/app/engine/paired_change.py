"""Before vs after — paired change per patient (Phase 3, F10).

The change ``Δ = after − before`` is computed for each patient AT THE NODE,
from two declared variables (typically the same measurement in a baseline
and a follow-up window relative to the CarePlan start). Only n, ΣΔ and ΣΔ²
leave the node, plus how many changes went up, down or nowhere — all counts
that add — so the mean change, its 90/95/99 % CI and the paired t-test are
exact across sources.

A patient with only one of the two values is not in the comparison: a
paired test over unpaired values is a different test.

The direction counts are a disclosure risk of their own: "1 patient got
worse" names a small group. If any of them is 1..k-1, all percentages are
withheld — the complement would give the hidden one away.
"""
from __future__ import annotations

import math
from typing import Any, Sequence

from app.privacy.disclosure import SUPPRESSED, DisclosurePolicy

from .base import EXACT, Partial, Result, _merge_by_source
from .ci import DEFAULT_CI_LEVEL, stamp, t_crit

KIND = "paired_change"


def _num(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(x) else x


def local(before: Sequence[Any], after: Sequence[Any], *,
          source: str | None = None,
          improved_when: str | None = None) -> Partial:
    n = up = down = same = unpaired = 0
    s = ss = 0.0
    for b, a in zip(before, after):
        xb, xa = _num(b), _num(a)
        if xb is None or xa is None:
            unpaired += 1
            continue
        d = xa - xb
        n += 1
        s += d
        ss += d * d
        if d > 0:
            up += 1
        elif d < 0:
            down += 1
        else:
            same += 1
    return Partial(kind=KIND, source=source, data={
        "n": n, "sum": s, "sumsq": ss,
        "n_increased": up, "n_decreased": down, "n_unchanged": same,
        "unpaired": unpaired, "improved_when": improved_when})


def merge(partials: Sequence[Partial]) -> Partial:
    parts = list(partials)
    acc: dict[str, Any] = {"n": 0, "sum": 0.0, "sumsq": 0.0,
                           "n_increased": 0, "n_decreased": 0,
                           "n_unchanged": 0, "unpaired": 0}
    for p in parts:
        for key in acc:
            acc[key] += p.data.get(key, 0)
    acc["improved_when"] = parts[0].data.get("improved_when")
    return Partial(kind=KIND, by_source=_merge_by_source(parts), data=acc)


def finalize(partial: Partial, policy: DisclosurePolicy, *,
             ci_level: float = DEFAULT_CI_LEVEL) -> Result:
    d = partial.data
    k = policy.k_min
    n = int(d["n"])
    notes = ["Each patient is compared with themselves, before and after. "
             "A change over time does not by itself show that the care plan "
             "caused it."]
    if n < max(k, 2):
        notes.append("The comparison is not shown: too few patients have "
                     "both a before and an after value.")
        return Result(kind=KIND, exactness=EXACT, by_source=partial.by_source,
                      notes=notes,
                      pooled=stamp({"suppressed": True, "n": SUPPRESSED},
                                   None, ci_level))
    mean = d["sum"] / n
    var = max((d["sumsq"] - n * mean * mean) / (n - 1), 0.0)
    sd = math.sqrt(var)
    se = sd / math.sqrt(n)
    out: dict[str, Any] = {"suppressed": False, "n": n, "mean_change": mean,
                           "sd_change": sd, "se": se, "dof": n - 1}
    interval = None
    if se > 0:
        from scipy import stats as _st
        t = mean / se
        out["t"] = t
        out["p_value"] = float(2 * _st.t.sf(abs(t), n - 1))
        half = t_crit(ci_level, n - 1) * se
        interval = [mean - half, mean + half]
        # Standardised change (Cohen's d_z), so two measures are comparable.
        out["effect_size_dz"] = mean / sd
    else:
        out["t"] = None
        out["p_value"] = None
        out["effect_size_dz"] = None
    stamp(out, interval, ci_level)

    counts = {"n_increased": d["n_increased"],
              "n_decreased": d["n_decreased"],
              "n_unchanged": d["n_unchanged"]}
    if any(0 < c < k for c in counts.values()):
        for key in counts:
            out[key] = SUPPRESSED
        out["pct_increased"] = out["pct_decreased"] = SUPPRESSED
        out["pct_improved"] = SUPPRESSED
        notes.append("How many went up or down is not shown: one of the "
                     "groups is too small to describe safely.")
    else:
        out.update(counts)
        out["pct_increased"] = 100.0 * counts["n_increased"] / n
        out["pct_decreased"] = 100.0 * counts["n_decreased"] / n
        direction = d.get("improved_when")
        out["pct_improved"] = (
            out["pct_decreased"] if direction == "lower"
            else out["pct_increased"] if direction == "higher" else None)
    out["improved_when"] = d.get("improved_when")
    unpaired = int(d.get("unpaired", 0))
    out["unpaired"] = SUPPRESSED if 0 < unpaired < k else unpaired
    notes.append("The mean change, its confidence interval and the paired "
                 "t-test are exact across sources.")
    return Result(kind=KIND, exactness=EXACT, by_source=partial.by_source,
                  notes=notes, pooled=out)
