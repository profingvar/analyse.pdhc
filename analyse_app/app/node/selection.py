"""Narrowing a run to chosen clinics and a chosen period, at the node.

A clinic is the PATIENT's care unit, the unit SSO affiliations name, never
whoever performed the measurement. A period is whole calendar months, Swedish
time. Both are applied here because calendar dates never leave a node.

Narrowing has a disclosure problem of its own: "every clinic" minus "clinic A"
is everybody else. If everybody else is two patients, two harmless figures give
their values away. So when the measurements a choice leaves out belong to
fewer than k_min patients (but not none), this source gives no figure.
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from app.privacy.disclosure import DisclosurePolicy
from app.spec import AnalysisSpec

from .reader import ReadError

_LOCAL = ZoneInfo("Europe/Stockholm")

#: Shown in place of a patient count when the count itself would give it away.
WITHHELD = "withheld"


def month_of(when) -> str | None:
    """"2026-03" in Swedish time. None when there is no usable date."""
    if not isinstance(when, str) or not when.strip():
        return None
    text = when.strip()
    if text[-1] in "Zz":
        text = text[:-1] + "+00:00"
    try:
        at = datetime.fromisoformat(text)
    except ValueError:
        return None
    if at.tzinfo is not None:
        at = at.astimezone(_LOCAL)
    return f"{at.year:04d}-{at.month:02d}"


def _concepts(spec: AnalysisSpec) -> set[str]:
    """Every measurement the spec reads."""
    out = {v.from_ for v in spec.variables
           if not v.from_.startswith(("demographics.", "meta."))}
    out |= {c.observation for c in spec.cohort.include
            if hasattr(c, "observation")}
    if spec.index_event:
        out.add(spec.index_event.observation)
    return out


def select(rows: list[dict], spec: AnalysisSpec,
           policy: DisclosurePolicy) -> tuple[list[dict], bool]:
    """(the chosen rows, may a figure be given)."""
    if spec.clinics is None and spec.period is None:
        return rows, True
    used = _concepts(spec)
    rows = [r for r in rows if r.get("concept") in used]
    if (spec.clinics is not None and rows
            and not any(r.get("clinic") for r in rows)):
        raise ReadError("this source does not say which clinic its "
                        "measurements belong to, so it cannot answer for one")

    def clinic_ok(r):
        return spec.clinics is None or r.get("clinic") in spec.clinics

    def period_ok(r):
        if spec.period is None:
            return True
        month = month_of(r.get("effective_at"))
        return month is not None and spec.period.from_ <= month <= spec.period.to

    kept, other_clinics, other_months = [], set(), set()
    for r in rows:
        c, p = clinic_ok(r), period_ok(r)
        if c and p:
            kept.append(r)
        elif p:
            other_clinics.add(r.get("patient_guid"))
        elif c:
            other_months.add(r.get("patient_guid"))
    safe = not any(0 < len(left_out) < policy.k_min
                   for left_out in (other_clinics, other_months))
    return kept, safe
