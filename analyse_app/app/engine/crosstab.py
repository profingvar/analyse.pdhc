"""Cross-tabulation of two categorical variables (Phase 3, F6).

Cell counts add, so the merged R×C table — and therefore Pearson's χ², its
p-value and Cramér's V — is exact across sources.

Disclosure, in this order:

1. PRIMARY: a cell with 1..k-1 patients is hidden.
2. SECONDARY: margins are published, so a row or column with exactly one
   hidden cell would give it away by subtraction. ``suppress_table`` hides a
   complement in every such line (see app/privacy/disclosure.py).
3. MARGINS below k are hidden too: a row total of 3 is a group of 3.
4. The χ² statistic is withheld whenever a cell is hidden. With the margins
   and the visible cells published, χ² is one more equation in the hidden
   cells, and in a small table that is enough to solve for them. A table with
   cells below k also breaks χ²'s own validity rule (expected counts ≥ 5), so
   little is lost.

Patients missing either variable are not in the table; their number is
reported only when it is 0 or at least k.
"""
from __future__ import annotations

import math
from typing import Any, Sequence

from app.privacy.disclosure import (
    SUPPRESSED, DisclosurePolicy, suppress_table,
)

from .base import EXACT, Partial, Result, _merge_by_source

KIND = "crosstab"


def _label(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def local(row_values: Sequence[Any], col_values: Sequence[Any], *,
          source: str | None = None) -> Partial:
    cells: dict[str, dict[str, int]] = {}
    missing = 0
    n = 0
    for a, b in zip(row_values, col_values):
        ra, cb = _label(a), _label(b)
        if ra is None or cb is None:
            missing += 1
            continue
        cells.setdefault(ra, {})
        cells[ra][cb] = cells[ra].get(cb, 0) + 1
        n += 1
    return Partial(kind=KIND, source=source,
                   data={"cells": cells, "n": n, "missing": missing})


def merge(partials: Sequence[Partial]) -> Partial:
    parts = list(partials)
    cells: dict[str, dict[str, int]] = {}
    n = missing = 0
    for p in parts:
        for r, row in p.data["cells"].items():
            cells.setdefault(r, {})
            for c, v in row.items():
                cells[r][c] = cells[r].get(c, 0) + v
        n += p.data.get("n", 0)
        missing += p.data.get("missing", 0)
    return Partial(kind=KIND, by_source=_merge_by_source(parts),
                   data={"cells": cells, "n": n, "missing": missing})


def chi_square(grid: Sequence[Sequence[int]]) -> dict[str, Any] | None:
    """Pearson χ², p-value and Cramér's V over a full table. None when the
    table has fewer than two non-empty rows or columns."""
    rows = [list(r) for r in grid if sum(r) > 0]
    if len(rows) < 2:
        return None
    cols_keep = [j for j in range(len(rows[0]))
                 if sum(r[j] for r in rows) > 0]
    if len(cols_keep) < 2:
        return None
    rows = [[r[j] for j in cols_keep] for r in rows]
    n = sum(sum(r) for r in rows)
    row_t = [sum(r) for r in rows]
    col_t = [sum(r[j] for r in rows) for j in range(len(rows[0]))]
    stat = 0.0
    min_expected = math.inf
    for i, r in enumerate(rows):
        for j, obs in enumerate(r):
            exp = row_t[i] * col_t[j] / n
            min_expected = min(min_expected, exp)
            stat += (obs - exp) ** 2 / exp
    dof = (len(rows) - 1) * (len(rows[0]) - 1)
    from scipy import stats as _st
    q = min(len(rows), len(rows[0])) - 1
    return {"statistic": stat, "dof": dof,
            "p_value": float(_st.chi2.sf(stat, dof)),
            "cramers_v": math.sqrt(stat / (n * q)) if q > 0 else None,
            "min_expected": min_expected}


def _pct(num, den):
    if num == SUPPRESSED or den in (0, SUPPRESSED):
        return SUPPRESSED if num == SUPPRESSED or den == SUPPRESSED else None
    return 100.0 * num / den


def finalize(partial: Partial, policy: DisclosurePolicy) -> Result:
    d = partial.data
    k = policy.k_min
    rows = sorted(d["cells"])
    cols = sorted({c for row in d["cells"].values() for c in row})
    grid = [[d["cells"][r].get(c, 0) for c in cols] for r in rows]
    n = sum(sum(r) for r in grid)
    notes = ["A cross-table describes how two answers occur together. It "
             "does not show that one causes the other."]

    if 0 < n < k:
        notes.append("The table is not shown: too few patients answered "
                     "both questions.")
        return Result(kind=KIND, exactness=EXACT, by_source=partial.by_source,
                      notes=notes, pooled={"suppressed": True, "n": SUPPRESSED})

    table = suppress_table(grid, policy, rows=rows, cols=cols)

    def _margin(v):
        return SUPPRESSED if 0 < v < k else v

    row_t = [sum(r) for r in grid]
    col_t = [sum(grid[i][j] for i in range(len(rows)))
             for j in range(len(cols))]
    row_totals = [_margin(v) for v in row_t]
    col_totals = [_margin(v) for v in col_t]

    row_pct = [[_pct(table.cells[i][j], row_totals[i])
                for j in range(len(cols))] for i in range(len(rows))]
    col_pct = [[_pct(table.cells[i][j], col_totals[j])
                for j in range(len(cols))] for i in range(len(rows))]

    chi = None
    if table.primary:
        notes.append("The chi-square test is not shown: with some cells "
                     "hidden, it could be used to work them out.")
    else:
        chi = chi_square(grid)
        if chi is not None:
            notes.append("Chi-square and Cramér's V are exact across sources; "
                         "they describe how far the table is from "
                         "independence, not an effect.")
            if chi["min_expected"] < 5:
                notes.append("Some expected counts are below 5, so the "
                             "chi-square p-value is only a rough guide.")
            chi.pop("min_expected", None)
    if table.suppressed:
        notes.append(
            f"{len(table.suppressed)} cells are hidden to protect small "
            f"groups; {len(table.secondary)} of them only so the others "
            f"cannot be worked out from the totals.")

    missing = d.get("missing", 0)
    return Result(kind=KIND, exactness=EXACT, by_source=partial.by_source,
                  notes=notes, pooled={
                      "rows": table.rows, "cols": table.cols,
                      "cells": table.cells,
                      "row_totals": row_totals, "col_totals": col_totals,
                      "row_pct": row_pct, "col_pct": col_pct,
                      "n": n,
                      "missing": SUPPRESSED if 0 < missing < k else missing,
                      "primary_suppressed": len(table.primary),
                      "secondary_suppressed": len(table.secondary),
                      "chi_square": chi,
                      "suppressed": False})
