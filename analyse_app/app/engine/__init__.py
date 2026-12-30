"""Analysis engine: one module per type, each local / merge / finalize."""
from . import (compare_groups, completeness, correlation, crosstab, describe,
               forest, frequency, histogram, kaplan_meier, multivariable,
               over_time, paired_change, regression)
from .base import APPROXIMATE, EXACT, Partial, Result
from .sketch import TDigest

#: kind -> module, so a coordinator can dispatch without a match statement.
REGISTRY = {
    describe.KIND: describe,
    histogram.KIND: histogram,
    frequency.KIND: frequency,
    correlation.KIND: correlation,
    compare_groups.KIND: compare_groups,
    over_time.KIND: over_time,
    completeness.KIND: completeness,
    # Phase 3 (2026-12-30): F6 and F10, both in the spec's Analysis union.
    crosstab.KIND: crosstab,
    paired_change.KIND: paired_change,
    # Phase 5a (2026-12-30): F8, F11 and F12, all in the spec's union.
    forest.KIND: forest,
    kaplan_meier.KIND: kaplan_meier,
    multivariable.KIND: multivariable,
    # #659: `linear_regression` is implemented and tested in regression.py
    # but is NOT in the spec's `Analysis` union, so no spec can request it.
    # Phase 5a superseded it with `multivariable` (gaussian / binomial) and
    # superseded regression.py's Kaplan-Meier with kaplan_meier.py, which
    # now owns the "kaplan_meier" kind. Kept registered so the module's
    # tests keep guarding it until someone decides to delete it.
    regression.LINEAR: regression,
}

__all__ = ["Partial", "Result", "EXACT", "APPROXIMATE", "TDigest",
           "REGISTRY", "describe", "histogram", "frequency", "correlation",
           "compare_groups", "over_time", "completeness", "regression",
           "crosstab", "paired_change", "forest", "kaplan_meier",
           "multivariable"]
