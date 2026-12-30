"""Confidence levels shared by every engine (Phase 3: F5, F7, F9, F10).

One place decides what a "90 / 95 / 99 %" interval means, so a chart's band
and a table's interval can never disagree about the level they show.
"""
from __future__ import annotations

import math
from typing import Any

DEFAULT_CI_LEVEL = 0.95


def t_crit(ci_level: float, dof: float) -> float:
    """Two-sided critical value of Student's t."""
    from scipy import stats as _st
    return float(_st.t.ppf(0.5 + ci_level / 2.0, dof))


def t_interval(centre: float, se: float, dof: float,
               ci_level: float) -> list[float] | None:
    if not (se > 0) or dof <= 0 or math.isnan(se):
        return None
    half = t_crit(ci_level, dof) * se
    return [centre - half, centre + half]


def stamp(target: dict[str, Any], interval: list[float] | None,
          ci_level: float) -> dict[str, Any]:
    """Chart-friendly keys for one interval: ``ci``, ``ci_low``,
    ``ci_high`` and ``ci_level``, all present whether or not there is one."""
    target["ci"] = interval
    target["ci_low"] = interval[0] if interval else None
    target["ci_high"] = interval[1] if interval else None
    target["ci_level"] = ci_level
    return target
