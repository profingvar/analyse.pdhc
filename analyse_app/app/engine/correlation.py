"""Correlation (#647).

Pearson is exactly federatable: it is a function of n, Σx, Σy, Σx², Σy² and
Σxy, all of which add. Pairwise-complete, so a patient missing one variable
still contributes to the pairs they do have.

Spearman is NOT. Ranks depend on the whole distribution, so a node can only
rank within itself. On a single node the result is exact; across nodes it is
an average of per-node coefficients and is flagged approximate, loudly,
because a reader cannot tell by looking.

Phase 3 (F5): the same six sums give the ordinary-least-squares line EXACTLY —
slope, intercept, r, R², the slope's p-value and CI, and the pointwise
confidence band ``ŷ(x) ± t · s_e · √(1/n + (x − x̄)² / S_xx)`` — so a fitted
line with a 90/95/99 % band needs no row to leave a node. The band is drawn
over a COARSENED x range: each node sends its 5th–95th percentile of x rounded
outward to a coarse step (never its true min or max, which are one patient's
value each), and the coordinator takes the widest.
"""
from __future__ import annotations

import math
from typing import Any, Sequence

from app.privacy.disclosure import DisclosurePolicy, safe_correlation

from .base import APPROXIMATE, EXACT, Partial, Result, _merge_by_source
from .ci import DEFAULT_CI_LEVEL, t_crit

#: Points on the confidence-band grid.
GRID_POINTS = 21

KIND = "correlation"


def _pct(ordered: list[float], p: float) -> float:
    if len(ordered) == 1:
        return ordered[0]
    k = (len(ordered) - 1) * (p / 100.0)
    f, c = math.floor(k), math.ceil(k)
    if f == c:
        return ordered[int(k)]
    return ordered[f] * (c - k) + ordered[c] * (k - f)


def coarse_range(values: Sequence[float], k_min: int,
                 pct: tuple[float, float] = (5.0, 95.0)
                 ) -> list[float] | None:
    """P5–P95 rounded OUTWARD to a power-of-ten step of the spread.

    None below k_min values: a range over a handful of patients is close to
    their values. Rounded so the published ends are grid lines, not
    interpolations between two real patients' values.
    """
    vals = sorted(float(v) for v in values)
    if len(vals) < max(k_min, 2):
        return None
    lo, hi = _pct(vals, pct[0]), _pct(vals, pct[1])
    span = hi - lo
    ref = span if span > 0 else (abs(lo) or 1.0)
    step = 10.0 ** math.floor(math.log10(ref))
    lo_c = math.floor(lo / step) * step
    hi_c = math.ceil(hi / step) * step
    if hi_c <= lo_c:
        hi_c = lo_c + step
    return [round(lo_c, 10), round(hi_c, 10)]


def local(columns: dict[str, Sequence[Any]], *, source: str | None = None,
          method: str = "pearson", k_min: int = 5,
          order: Sequence[str] | None = None) -> Partial:
    names = sorted(columns)
    pairs: dict[str, dict[str, float]] = {}
    ranges: dict[str, dict[str, list[float] | None]] = {}
    for a_i, a in enumerate(names):
        for b in names[a_i + 1:]:
            xa, xb = columns[a], columns[b]
            n = 0
            sx = sy = sxx = syy = sxy = 0.0
            seen_a: list[float] = []
            seen_b: list[float] = []
            for va, vb in zip(xa, xb):
                if va is None or vb is None:
                    continue           # pairwise complete
                x, y = float(va), float(vb)
                seen_a.append(x); seen_b.append(y)
                n += 1
                sx += x; sy += y
                sxx += x * x; syy += y * y; sxy += x * y
            pairs[f"{a}|{b}"] = {"n": n, "sx": sx, "sy": sy,
                                 "sxx": sxx, "syy": syy, "sxy": sxy}
            ranges[f"{a}|{b}"] = {a: coarse_range(seen_a, k_min),
                                  b: coarse_range(seen_b, k_min)}
    data: dict[str, Any] = {"method": method, "pairs": pairs,
                            "n_sources": 1, "ranges": ranges,
                            "order": list(order or [])}
    if method == "spearman":
        data["local_rho"] = {k: _spearman_local(columns, k) for k in pairs}
    return Partial(kind=KIND, source=source, data=data)


def _spearman_local(columns, key) -> dict[str, Any]:
    a, b = key.split("|")
    paired = [(x, y) for x, y in zip(columns[a], columns[b])
              if x is not None and y is not None]
    if len(paired) < 3:
        return {"n": len(paired), "rho": None}
    from scipy import stats as _st
    rho = _st.spearmanr([p[0] for p in paired], [p[1] for p in paired]).statistic
    return {"n": len(paired), "rho": float(rho)}


def merge(partials: Sequence[Partial]) -> Partial:
    parts = list(partials)
    method = parts[0].data["method"]
    pairs: dict[str, dict[str, float]] = {}
    for p in parts:
        for key, s in p.data["pairs"].items():
            acc = pairs.setdefault(key, {k: 0.0 for k in
                                         ("n", "sx", "sy", "sxx", "syy", "sxy")})
            for k, v in s.items():
                acc[k] += v
    ranges: dict[str, dict[str, list[float] | None]] = {}
    for p in parts:
        for key, per_var in (p.data.get("ranges") or {}).items():
            acc_r = ranges.setdefault(key, {})
            for var, rng in per_var.items():
                cur = acc_r.get(var)
                if rng is None:
                    acc_r.setdefault(var, None)
                elif cur is None:
                    acc_r[var] = list(rng)
                else:
                    acc_r[var] = [min(cur[0], rng[0]), max(cur[1], rng[1])]
    order = next((p.data.get("order") for p in parts if p.data.get("order")),
                 [])
    data: dict[str, Any] = {"method": method, "pairs": pairs,
                            "n_sources": len(parts), "ranges": ranges,
                            "order": order}
    if method == "spearman":
        # Weighted mean of per-node coefficients. Not the pooled Spearman,
        # and finalize says so.
        rho: dict[str, Any] = {}
        for key in pairs:
            num = den = 0.0
            for p in parts:
                loc = p.data.get("local_rho", {}).get(key) or {}
                if loc.get("rho") is not None:
                    num += loc["rho"] * loc["n"]
                    den += loc["n"]
            rho[key] = {"rho": (num / den if den else None), "n": int(den)}
        data["local_rho"] = rho
    return Partial(kind=KIND, by_source=_merge_by_source(parts), data=data)


def _pearson(s: dict[str, float]) -> float | None:
    n = s["n"]
    if n < 3:
        return None
    num = n * s["sxy"] - s["sx"] * s["sy"]
    den = math.sqrt(max(n * s["sxx"] - s["sx"] ** 2, 0.0)) * \
        math.sqrt(max(n * s["syy"] - s["sy"] ** 2, 0.0))
    return num / den if den else None


def ols(s: dict[str, float], *, ci_level: float = DEFAULT_CI_LEVEL,
        x_range: Sequence[float] | None = None,
        grid_points: int = GRID_POINTS) -> dict[str, Any] | None:
    """Exact OLS of y on x from (n, Σx, Σy, Σx², Σy², Σxy).

    Returns None when the line is undefined (n < 3 or no spread in x).
    """
    n = float(s["n"])
    if n < 3:
        return None
    sx, sy = s["sx"], s["sy"]
    s_xx = s["sxx"] - sx * sx / n
    s_yy = s["syy"] - sy * sy / n
    s_xy = s["sxy"] - sx * sy / n
    if s_xx <= 0:
        return None
    slope = s_xy / s_xx
    x_bar, y_bar = sx / n, sy / n
    intercept = y_bar - slope * x_bar
    dof = n - 2
    sse = max(s_yy - slope * s_xy, 0.0)
    s_e = math.sqrt(sse / dof)
    se_slope = s_e / math.sqrt(s_xx)
    se_intercept = s_e * math.sqrt(1.0 / n + x_bar * x_bar / s_xx)
    r = (s_xy / math.sqrt(s_xx * s_yy)) if s_yy > 0 else None
    from scipy import stats as _st
    if se_slope > 0:
        t = slope / se_slope
        p_value = float(2 * _st.t.sf(abs(t), dof))
    else:
        t, p_value = math.inf, 0.0
    crit = t_crit(ci_level, dof)
    out: dict[str, Any] = {
        "n": int(n), "slope": slope, "intercept": intercept,
        "r": r, "r_squared": (r * r if r is not None else None),
        "t": t, "dof": int(dof), "p_value": p_value,
        "se_slope": se_slope, "se_intercept": se_intercept,
        "residual_se": s_e,
        "slope_ci": [slope - crit * se_slope, slope + crit * se_slope],
        "intercept_ci": [intercept - crit * se_intercept,
                         intercept + crit * se_intercept],
        "ci_level": ci_level,
        "band": [],
    }
    if x_range is not None and grid_points >= 2:
        lo, hi = float(x_range[0]), float(x_range[1])
        for i in range(grid_points):
            x = lo + (hi - lo) * i / (grid_points - 1)
            y_hat = intercept + slope * x
            half = crit * s_e * math.sqrt(1.0 / n + (x - x_bar) ** 2 / s_xx)
            out["band"].append({"x": x, "y_hat": y_hat,
                                "ci_low": y_hat - half,
                                "ci_high": y_hat + half})
        out["x_range"] = [lo, hi]
    return out


def _oriented(key: str, s: dict[str, float], order: Sequence[str]):
    """(x name, y name, sums with x first). x is whichever of the pair the
    spec named first; the sums are symmetric, so swapping is exact."""
    a, b = key.split("|")
    if order and a in order and b in order and order.index(b) < order.index(a):
        return b, a, {"n": s["n"], "sx": s["sy"], "sy": s["sx"],
                      "sxx": s["syy"], "syy": s["sxx"], "sxy": s["sxy"]}
    return a, b, s


def finalize(partial: Partial, policy: DisclosurePolicy, *,
             ci_level: float = DEFAULT_CI_LEVEL) -> Result:
    d = partial.data
    method = d["method"]
    multi = d.get("n_sources", 1) > 1
    out: dict[str, Any] = {}
    for key, s in d["pairs"].items():
        n = int(s["n"])
        if method == "spearman":
            loc = d.get("local_rho", {}).get(key) or {}
            r = loc.get("rho")
        else:
            r = _pearson(s)
        out[key] = safe_correlation(n, r, policy)
        if method == "pearson" and not out[key]["suppressed"]:
            x, y, oriented = _oriented(key, s, d.get("order") or [])
            rng = (d.get("ranges") or {}).get(key, {}).get(x)
            fit = ols(oriented, ci_level=ci_level, x_range=rng)
            if fit is not None:
                fit["x"], fit["y"] = x, y
                out[key]["regression"] = fit

    notes = ["A correlation describes how two measurements move together. "
             "It does not show that one causes the other."]
    exactness = EXACT
    if method == "spearman" and multi:
        exactness = APPROXIMATE
        notes.append(
            "Spearman needs the ranking of all the data at once. Across "
            "several sources this is a weighted average of each source's own "
            "coefficient, not the true pooled value.")
    elif method == "pearson":
        notes.append("Pearson is computed exactly across sources.")
        notes.append(
            "The fitted line and its confidence band are exact across "
            "sources. The band is drawn over a rounded 5th–95th percentile "
            "range of the first measurement, never its true extremes.")
    return Result(kind=KIND, pooled=out, by_source=partial.by_source,
                  exactness=exactness, notes=notes)
