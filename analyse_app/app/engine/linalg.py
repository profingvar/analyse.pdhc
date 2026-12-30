"""Small dense linear algebra for the coordinator (Phase 5a, F11 / F12).

Pure Python on purpose: the matrices are at most 11 × 11 (intercept plus ten
predictors) or (strata − 1) square, and ADR-0008 keeps array libraries out of
the computation path. SciPy is used for reference distributions only.

Singularity is decided on the SCALED matrix (unit diagonal), so a predictor
measured in grams is not mistaken for a collinear one because its entries are
large. A singular matrix returns ``None``, never a plausible-looking answer.
"""
from __future__ import annotations

import math
from typing import Sequence

#: Pivot threshold on the unit-diagonal matrix. Below it two columns carry,
#: to working precision, the same information.
SINGULAR_TOL = 1e-10


def _gauss_jordan(a: list[list[float]]) -> list[list[float]] | None:
    n = len(a)
    m = [row[:] + [1.0 if i == j else 0.0 for j in range(n)]
         for i, row in enumerate(a)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[piv][col]) < SINGULAR_TOL:
            return None
        m[col], m[piv] = m[piv], m[col]
        pv = m[col][col]
        m[col] = [v / pv for v in m[col]]
        for r in range(n):
            if r != col and m[r][col] != 0.0:
                f = m[r][col]
                m[r] = [vr - f * vc for vr, vc in zip(m[r], m[col])]
    return [row[n:] for row in m]


def inverse(a: Sequence[Sequence[float]]) -> list[list[float]] | None:
    """Inverse of a symmetric positive (semi)definite matrix, or None."""
    n = len(a)
    if n == 0:
        return []
    diag = [float(a[i][i]) for i in range(n)]
    if any(not (d > 0) or not math.isfinite(d) for d in diag):
        return None
    s = [1.0 / math.sqrt(d) for d in diag]
    scaled = [[float(a[i][j]) * s[i] * s[j] for j in range(n)]
              for i in range(n)]
    inv = _gauss_jordan(scaled)
    if inv is None:
        return None
    return [[inv[i][j] * s[i] * s[j] for j in range(n)] for i in range(n)]


def matvec(a: Sequence[Sequence[float]], x: Sequence[float]) -> list[float]:
    return [sum(float(r[j]) * float(x[j]) for j in range(len(x))) for r in a]


def quad(x: Sequence[float], a: Sequence[Sequence[float]],
         y: Sequence[float]) -> float:
    return sum(float(x[i]) * v for i, v in enumerate(matvec(a, y)))


def add_ridge(a: Sequence[Sequence[float]], lam: float) -> list[list[float]]:
    return [[float(v) + (lam if i == j else 0.0) for j, v in enumerate(row)]
            for i, row in enumerate(a)]
