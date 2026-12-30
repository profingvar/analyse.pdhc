"""Kaplan-Meier survival / time to event (Phase 5a, F11).

Exact times never leave a node. The time axis is cut into intervals
``[j·w, (j+1)·w)`` and only per-interval counts travel: patients at risk at
the start of the interval, events in it, and censorings in it. Counts add, so
the pooled curve is exact on the common grid.

The privacy-preserving coarsening rule (applied at the node, and again at the
coordinator over the pooled counts):

1. **Base width.** ``w₀ = time_step`` (default 30, in the units of ``time``).
   Candidate widths are ``w₀·2ᵐ`` for ``m = 0 … 10``. Doubling keeps every
   coarser grid an exact union of the finer one, which is what lets nodes
   that chose different widths still be pooled exactly.
2. **Tail truncation.** On a grid, the curve stops before the first interval
   whose ``n_at_risk < k``: nothing is reported once fewer than k patients
   remain under follow-up.
3. **Small-event coarsening.** A grid is acceptable only if every reported
   interval has ``n_events = 0`` or ``n_events ≥ k`` (and at most 512
   intervals). The node takes the SMALLEST ``m`` at which every stratum it
   can show is acceptable — one ``m`` for all strata, so strata are always on
   the same grid. A stratum that is acceptable at no ``m`` (for example 1..k-1
   events in total) is not shown at all.
4. **Strata.** A stratum with fewer than k patients is dropped; when the
   patients in dropped small strata number 1..k-1, the whole node withholds
   its figure (they would otherwise be the ungrouped curve minus the shown
   strata).
5. **Last interval.** Its ``n_censored`` counts everyone censored in OR after
   it, so the number still under follow-up beyond the curve (1..k-1 by rule 2)
   cannot be worked out by subtraction.

So an event is only ever reported as "one of ≥ k events somewhere in an
interval at least ``w₀`` wide, while ≥ k patients were at risk".

The coordinator re-bins each node to the coarsest width any node used,
keeping only intervals every contributing node fully covers, sums the counts,
and re-applies rules 2–3 to the pooled counts. It then computes, per stratum:

* ``S(t)`` — the product-limit estimate at the END of each interval,
  ``Π (1 − dᵢ/nᵢ)``, censorings in an interval counted at risk for it,
* the Greenwood SE ``S·√Σ dᵢ/(nᵢ(nᵢ − dᵢ))`` and the log-log CI
  ``S^exp(±z·√Σ dᵢ/(nᵢ(nᵢ−dᵢ)) / |ln S|)`` at ``ci_level`` (in [0, 1]),
* the median: the end of the first interval where ``S ≤ 0.5``, else None,

and, with 2+ strata, the log-rank test over the intervals all strata cover,
from the pooled ``(n_at_risk, n_events)`` alone (hypergeometric variance,
ties within an interval).
"""
from __future__ import annotations

import math
from typing import Any, Sequence

from app.privacy.disclosure import DisclosurePolicy

from .base import EXACT, Partial, Result, _merge_by_source
from .ci import DEFAULT_CI_LEVEL
from .linalg import inverse, quad

KIND = "kaplan_meier"
DEFAULT_TIME_STEP = 30.0
MAX_DOUBLINGS = 10
MAX_BINS = 512
MAX_STRATA = 12


class KMInputError(ValueError):
    """The time or event variable is not what a survival curve needs."""


def _num(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _event(v: Any) -> int | None:
    if v is None:
        return None
    if isinstance(v, bool):
        return int(v)
    x = _num(v)
    if x in (0.0, 1.0):
        return int(x)
    raise KMInputError("the event variable must be coded 0/1 or "
                       "false/true")


def _label(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


# ── grids ─────────────────────────────────────────────────────────────

def base_bins(pairs: Sequence[tuple[float, int]], step: float
              ) -> list[list[int]]:
    """[n_at_risk, n_events, n_censored] per interval of width ``step``."""
    if not pairs:
        return []
    idx = [(int(math.floor(t / step)), e) for t, e in pairs]
    last = max(j for j, _ in idx)
    ev = [0] * (last + 1)
    ce = [0] * (last + 1)
    for j, e in idx:
        if e:
            ev[j] += 1
        else:
            ce[j] += 1
    out = []
    at_risk = len(idx)
    for j in range(last + 1):
        out.append([at_risk, ev[j], ce[j]])
        at_risk -= ev[j] + ce[j]
    return out


def rebin(bins: Sequence[Sequence[int]], factor: int, *,
          complete: bool) -> list[list[int]]:
    """Merge ``factor`` consecutive intervals. ``complete`` says the input
    runs to the end of follow-up; otherwise a trailing block the input does
    not fully cover is dropped (its later events are unknown)."""
    out = []
    n = len(bins)
    for start in range(0, n, factor):
        block = bins[start:start + factor]
        if len(block) < factor and not complete:
            break
        out.append([block[0][0], sum(b[1] for b in block),
                    sum(b[2] for b in block)])
    return out


def safe_prefix(bins: Sequence[Sequence[int]], k: int
                ) -> list[list[int]] | None:
    """Rules 2 and 3 on one grid: the truncated curve, or None when an
    interval that would be shown has 1..k-1 events."""
    kept: list[list[int]] = []
    for b in bins:
        if b[0] < k:
            break
        kept.append(list(b))
    if not kept or len(kept) > MAX_BINS:
        return None
    if any(0 < b[1] < k for b in kept):
        return None
    # Rule 5: the last interval's censorings include everyone after it.
    kept[-1][2] = kept[-1][0] - kept[-1][1]
    return kept


def choose_level(strata: dict[str, list[list[int]]], k: int, *,
                 complete: bool) -> tuple[int, dict[str, list[list[int]]],
                                          list[str]]:
    """The smallest doubling at which every stratum that can be shown at
    all is safe. Returns (m, safe curves, strata left out)."""
    per_m: list[dict[str, list[list[int]]]] = []
    for m in range(MAX_DOUBLINGS + 1):
        got = {}
        for label, bins in strata.items():
            curve = safe_prefix(rebin(bins, 2 ** m, complete=complete), k)
            if curve is not None:
                got[label] = curve
        per_m.append(got)
    target = set().union(*(set(g) for g in per_m)) if per_m else set()
    best = None
    for m, got in enumerate(per_m):
        if set(got) == target:
            best = m
            break
    if best is None:
        best = max(range(len(per_m)), key=lambda m: (len(per_m[m]), -m))
    chosen = per_m[best]
    return best, chosen, sorted(set(strata) - set(chosen))


# ── node ──────────────────────────────────────────────────────────────

def local(times: Sequence[Any], events: Sequence[Any], *,
          strata: Sequence[Any] | None = None,
          time_step: float | None = None, k_min: int = 5,
          source: str | None = None) -> Partial:
    k = int(k_min)
    step = float(time_step or DEFAULT_TIME_STEP)
    by_stratum: dict[str, list[tuple[float, int]]] = {}
    for i, (t, e) in enumerate(zip(times, events)):
        tv, ev = _num(t), _event(e)
        if tv is None or ev is None or tv < 0:
            continue
        label = "all" if strata is None else _label(strata[i])
        if label is None:
            continue
        by_stratum.setdefault(label, []).append((tv, ev))
    if len(by_stratum) > MAX_STRATA:
        raise KMInputError(f"the grouping variable has more than "
                           f"{MAX_STRATA} values; a survival curve per value "
                           f"would not be readable")

    small = {s: len(p) for s, p in by_stratum.items() if len(p) < k}
    left_out = sum(small.values())
    data: dict[str, Any] = {"base_step": step, "m": 0, "step": step,
                            "strata": {}, "n": 0, "strata_dropped": 0,
                            "withheld": False}
    if strata is not None and 0 < left_out < k:
        data["withheld"] = True
        data["strata_dropped"] = len(by_stratum)
        return Partial(kind=KIND, source=source, data=data)

    bins = {s: base_bins(p, step) for s, p in by_stratum.items()
            if s not in small}
    m, curves, dropped = choose_level(bins, k, complete=True)
    data.update(m=m, step=step * 2 ** m, strata=curves,
                n=sum(c[0][0] for c in curves.values()),
                strata_dropped=len(small) + len(dropped))
    return Partial(kind=KIND, source=source, data=data)


# ── coordinator ───────────────────────────────────────────────────────

def merge(partials: Sequence[Partial]) -> Partial:
    parts = list(partials)
    bases = {p.data["base_step"] for p in parts}
    if len(bases) != 1:
        raise ValueError("kaplan_meier: sources used different base steps")
    base = bases.pop()
    shown = [p for p in parts if p.data["strata"]]
    big_m = max((p.data["m"] for p in shown), default=0)
    labels = sorted({s for p in shown for s in p.data["strata"]})
    pooled: dict[str, list[list[int]]] = {}
    missing_from: dict[str, int] = {}
    for label in labels:
        rebinned = [rebin(p.data["strata"][label], 2 ** (big_m - p.data["m"]),
                          complete=False)
                    for p in shown if label in p.data["strata"]]
        missing_from[label] = len(shown) - len(rebinned)
        length = min(len(r) for r in rebinned)
        acc = [[0, 0, 0] for _ in range(length)]
        for r in rebinned:
            for j in range(length):
                acc[j][0] += r[j][0]
                acc[j][1] += r[j][1]
        # Censorings from the at-risk sequence; rule 5 for the last one.
        for j in range(length):
            after = acc[j + 1][0] if j + 1 < length else 0
            acc[j][2] = acc[j][0] - acc[j][1] - after
        pooled[label] = acc
    return Partial(kind=KIND, by_source=_merge_by_source(parts), data={
        "base_step": base, "m": big_m, "step": base * 2 ** big_m,
        "strata": pooled, "n": sum(c[0][0] for c in pooled.values() if c),
        "strata_dropped": sum(p.data.get("strata_dropped", 0) for p in parts),
        "withheld": any(p.data.get("withheld") for p in parts),
        "missing_from": missing_from})


def _z(ci_level: float) -> float:
    from scipy import stats as _st
    return float(_st.norm.ppf(0.5 + ci_level / 2.0))


def curve(bins: Sequence[Sequence[int]], step: float, ci_level: float
          ) -> tuple[list[dict[str, Any]], float | None]:
    """Product-limit S(t), Greenwood SE and log-log CI per interval."""
    z = _z(ci_level)
    s = 1.0
    gw = 0.0
    out = []
    median = None
    for j, (n, d, c) in enumerate(bins):
        s *= 1.0 - d / n
        if n > d:
            gw += d / (n * (n - d))
        else:
            gw = math.inf
        if s <= 0.0:
            se, lo, hi = 0.0, None, None
        elif s >= 1.0:
            se, lo, hi = 0.0, None, None
        else:
            se = s * math.sqrt(gw)
            half = z * math.sqrt(gw) / abs(math.log(s))
            lo = min(max(s ** math.exp(half), 0.0), 1.0)
            hi = min(max(s ** math.exp(-half), 0.0), 1.0)
        end = (j + 1) * step
        if median is None and s <= 0.5:
            median = end
        out.append({"start": j * step, "end": end, "n_at_risk": n,
                    "n_events": d, "n_censored": c, "survival": s,
                    "se": se, "ci_low": lo, "ci_high": hi,
                    "ci": [lo, hi] if lo is not None else None,
                    "ci_level": ci_level})
    return out, median


def logrank(strata: Sequence[Sequence[Sequence[int]]]) -> dict[str, Any]:
    """Log-rank χ² over intervals 0..L-1, L the shortest stratum."""
    from scipy import stats as _st
    g = len(strata)
    length = min(len(s) for s in strata)
    o_e = [0.0] * g
    obs = [0.0] * g
    exp_ = [0.0] * g
    v = [[0.0] * g for _ in range(g)]
    for j in range(length):
        ns = [s[j][0] for s in strata]
        ds = [s[j][1] for s in strata]
        n, d = sum(ns), sum(ds)
        if n <= 0 or d == 0:
            continue
        for a in range(g):
            e = d * ns[a] / n
            obs[a] += ds[a]
            exp_[a] += e
            o_e[a] += ds[a] - e
        if n > 1:
            f = d * (n - d) / (n - 1)
            for a in range(g):
                for b in range(g):
                    v[a][b] += f * (ns[a] / n) * (
                        (1.0 if a == b else 0.0) - ns[b] / n)
    sub = [row[:g - 1] for row in v[:g - 1]]
    inv = inverse(sub)
    df = g - 1
    if inv is None:
        return {"chi2": None, "df": df, "p": None, "observed": obs,
                "expected": exp_, "intervals_compared": length}
    chi2 = quad(o_e[:g - 1], inv, o_e[:g - 1])
    return {"chi2": chi2, "df": df, "p": float(_st.chi2.sf(chi2, df)),
            "observed": obs, "expected": exp_, "intervals_compared": length}


def finalize(partial: Partial, policy: DisclosurePolicy, *,
             ci_level: float = DEFAULT_CI_LEVEL) -> Result:
    d = partial.data
    k = policy.k_min
    notes = ["The curve shows the share still free of the event over time. "
             "It describes what happened, not why. Times are shown only as "
             "intervals; no patient's own event time is reported."]
    m, safe, dropped = choose_level(d["strata"], k, complete=False)
    step = d["step"] * 2 ** m
    strata_out = []
    for label in sorted(safe):
        rows, median = curve(safe[label], step, ci_level)
        strata_out.append({"stratum": label, "n": rows[0]["n_at_risk"],
                           "intervals": rows, "median": median,
                           "followed_until": rows[-1]["end"]})
    if dropped or d.get("strata_dropped"):
        notes.append("Some groups are not shown: too few patients or too "
                     "few events to describe safely.")
    if d.get("withheld"):
        notes.append("A source withheld its curve: the patients it would "
                     "have left out could otherwise be worked out.")
    if any(v for v in (d.get("missing_from") or {}).values()):
        notes.append("Some groups are missing from some sources, where they "
                     "were too small to show; their pooled curve covers only "
                     "the sources that could show it.")
    notes.append("Each curve stops once fewer than the anonymity threshold "
                 "remain under follow-up, and intervals are widened until "
                 "none holds a handful of events.")
    out: dict[str, Any] = {"step": step, "strata": strata_out,
                           "n": sum(s["n"] for s in strata_out),
                           "ci_level": ci_level,
                           "suppressed": not strata_out, "logrank": None}
    if len(strata_out) >= 2:
        lr = logrank([safe[s["stratum"]] for s in strata_out])
        lr["compared_until"] = lr["intervals_compared"] * step
        out["logrank"] = lr
        notes.append("The log-rank test compares the groups over the "
                     "intervals all of them cover.")
    if not strata_out:
        notes.append("No survival curve can be shown safely.")
    return Result(kind=KIND, exactness=EXACT, by_source=partial.by_source,
                  notes=notes, pooled=out)
