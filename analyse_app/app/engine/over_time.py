"""Change over time since the index event (#652).

Bins are days since the index event, never calendar dates — AN-2 coarsens
away the calendar before this sees anything, and a curve indexed on wall-clock
time would leak the one thing the offset was designed to remove.

Each patient counts ONCE per bin, with the mean of their own measurements in
it. So n is a number of patients, which is what the minimum of five is about: a
bin with twenty measurements of one patient describes one person. It also keeps
a patient who is measured often from dominating the curve, and makes the CI one
over independent values.

Each bin carries n, Σx and Σx² over those patient means, so the mean and its CI
per bin are exact across sources.
"""
from __future__ import annotations

import math
from typing import Any, Sequence

from app.privacy.disclosure import DisclosurePolicy, safe_summary

from .base import EXACT, Partial, Result, _merge_by_source
from .ci import DEFAULT_CI_LEVEL, stamp, t_crit

#: What `n` counts. A node older than 2026-12-24 counted measurements and does
#: not say so; its figures must not be merged with these.
UNIT = "patients"

KIND = "over_time"


def local(points: Sequence[tuple[str, int, float]], *, bin_days: int,
          range_days: tuple[int, int], source: str | None = None) -> Partial:
    """``points`` are (pid, day, value). The pid is used here and goes no
    further than this function."""
    lo, hi = range_days
    n_bins = max(1, math.ceil((hi - lo) / bin_days))
    per_patient: list[dict[str, list[float]]] = [{} for _ in range(n_bins)]
    outside = False
    for pid, day, value in points:
        if pid is None or value is None or day is None:
            continue
        if not (lo <= day < hi):
            outside = True
            continue
        idx = min(int((day - lo) // bin_days), n_bins - 1)
        per_patient[idx].setdefault(pid, []).append(float(value))
    bins = []
    for patients in per_patient:
        means = [sum(v) / len(v) for v in patients.values()]
        bins.append({"n": len(means), "sum": sum(means),
                     "sumsq": sum(m * m for m in means)})
    return Partial(kind=KIND, source=source, data={
        "unit": UNIT,
        "bin_days": bin_days, "range_days": [lo, hi],
        "bins": bins, "outside": outside})


def drop_exposed(partials: Sequence[Partial], k: int) -> list[Partial]:
    """The rule in ``coordinator.merge._drop_exposed``, for each time period.

    A source with plenty of patients may have one of them in a given period.
    If the small contributions to a period do not reach ``k`` together, running
    the question again without those sources and subtracting would give that
    patient's value, so they are left out of that period.
    """
    parts = [Partial(kind=p.kind, source=p.source, by_source=p.by_source,
                     analysis_index=p.analysis_index,
                     data={**p.data, "bins": [dict(b) for b in p.data["bins"]]})
             for p in partials]
    for column in zip(*(p.data["bins"] for p in parts)):
        small = [b for b in column if 0 < b["n"] < k]
        if sum(b["n"] for b in small) < k:
            for b in small:
                b.update(n=0, sum=0.0, sumsq=0.0, left_out=True)
    return parts


def merge(partials: Sequence[Partial]) -> Partial:
    parts = list(partials)
    base = parts[0].data
    for p in parts:
        if p.data.get("unit") != UNIT:
            raise ValueError(
                f"over_time merge: '{p.source}' counts measurements, not "
                f"patients, so it runs an older version")
        if p.data["bin_days"] != base["bin_days"] or \
                p.data["range_days"] != base["range_days"]:
            raise ValueError(
                "over_time merge: nodes used different bins — the coordinator "
                "fixes them from the spec, so this means a stale node")
    bins = [{"n": 0, "sum": 0.0, "sumsq": 0.0}
            for _ in range(len(base["bins"]))]
    for p in parts:
        for i, b in enumerate(p.data["bins"]):
            bins[i]["n"] += b["n"]
            bins[i]["sum"] += b["sum"]
            bins[i]["sumsq"] += b["sumsq"]
            if b.get("left_out"):
                bins[i]["left_out"] = True
    return Partial(kind=KIND, by_source=_merge_by_source(parts), data={
        "unit": UNIT,
        "bin_days": base["bin_days"], "range_days": base["range_days"],
        "bins": bins, "outside": any(p.data["outside"] for p in parts)})


def finalize(partial: Partial, policy: DisclosurePolicy, *,
             ci_level: float = DEFAULT_CI_LEVEL) -> Result:
    d = partial.data
    lo, step = d["range_days"][0], d["bin_days"]
    out = []
    hidden = 0
    for i, b in enumerate(d["bins"]):
        n = b["n"]
        label = f"day {lo + i * step}–{lo + (i + 1) * step - 1}"
        if n == 0 and b.get("left_out"):
            hidden += 1
            out.append(stamp({"label": label, "n": "<k", "mean": "<k",
                              "ci95": None}, None, ci_level))
            continue
        if n == 0:
            out.append(stamp({"label": label, "n": 0, "mean": None,
                              "ci95": None}, None, ci_level))
            continue
        mean = b["sum"] / n
        safe = safe_summary(n, mean, None, policy)
        if safe["suppressed"]:
            hidden += 1
            out.append(stamp({"label": label, "n": "<k", "mean": "<k",
                              "ci95": None}, None, ci_level))
            continue
        var = max((b["sumsq"] - n * mean * mean) / (n - 1), 0.0) if n > 1 else 0.0
        sd = math.sqrt(var)
        ci = None
        band = None
        if n > 1 and sd > 0:
            from scipy import stats as _st
            half = _st.t.ppf(0.975, n - 1) * sd / math.sqrt(n)
            ci = [mean - half, mean + half]
            half_l = t_crit(ci_level, n - 1) * sd / math.sqrt(n)
            band = [mean - half_l, mean + half_l]
        out.append(stamp({"label": label, "n": n, "mean": mean, "ci95": ci},
                         band, ci_level))

    notes = ["Time is counted in days from each patient's own index event, "
             "not by calendar date.",
             "Each patient counts once per time period, with the average of "
             "their own measurements in it."]
    if hidden:
        notes.append(f"{hidden} time periods are hidden because too few "
                     f"patients had a measurement in them.")
    if d["outside"]:
        notes.append("Some measurements fell outside the chosen time range "
                     "and are not shown.")
    return Result(kind=KIND, exactness=EXACT, by_source=partial.by_source,
                  notes=notes, pooled={"bins": out, "ci_level": ci_level})
