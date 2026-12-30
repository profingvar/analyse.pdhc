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


# ── Phase 3: constrained cohort filters ───────────────────────────────
#
# Applied at the node, after the read and before anything is computed, like
# clinics and period. Every filter can only NARROW. Each is subject to the same
# difference-attack guard: when a filter leaves out between 1 and k-1
# patients, this source withholds its figure. The guard is applied to every
# filter's own exclusions AND to the patients only that filter excludes — the
# second catches "filters A" vs "filters A and B" differing by one patient.

from datetime import date as _date


def reference_date(spec: AnalysisSpec, *, today: _date | None = None) -> _date:
    """The date ages are computed at: stated, else the end of the period,
    else today. The period's end because "patients aged 18-65 measured in
    2026" means their age during 2026, not on the day someone ran it."""
    f = spec.filters
    if f is not None and f.reference_date:
        return _date.fromisoformat(f.reference_date)
    if spec.period is not None:
        y, m = (int(x) for x in spec.period.to.split("-"))
        nxt = _date(y + (m == 12), m % 12 + 1, 1)
        return _date.fromordinal(nxt.toordinal() - 1)
    return today or _date.today()


def age_at(birth_year: int | None, birth_month: int | None,
           ref: _date) -> int | None:
    """Whole years at ``ref`` from year and (optionally) month of birth.

    The day of birth is never known here. With a month, the birthday is taken
    as the FIRST of that month, so a patient turns a year older in their
    birth month — off by at most part of one month, and never in a direction
    that depends on the day someone runs the query. Without a month, the
    birthday is taken as 1 July, the middle of the year, which halves the
    worst-case error of assuming either end.
    """
    if not isinstance(birth_year, int) or isinstance(birth_year, bool):
        return None
    if birth_month is not None and 1 <= int(birth_month) <= 12:
        had_birthday = ref.month >= int(birth_month)
    else:
        had_birthday = ref.month >= 7
    age = ref.year - birth_year - (0 if had_birthday else 1)
    return age if age >= 0 else None


#: Which flag in a patient's consent block a spec's purpose needs.
#: `statistics` needs `quality_followup` only — CONFIRMED by Martin
#: 2026-12-30: quality follow-up includes statistics (Statistical Process
#: Control theory; quality follow-up under the Swedish Patient Data Act, PDL).
#: Until then it needed both flags, fail-closed, as an open point.
PURPOSE_CONSENT_FLAGS: dict[str, tuple[str, ...]] = {
    "research": ("research",),
    "quality_registry": ("quality_followup",),
    "statistics": ("quality_followup",),
}


def consent_allows(demo: dict | None, purpose: str,
                   extra: str | None = None) -> bool:
    """One patient's own consent block, read fail-closed.

    No block at all → True: the CDR read already ran ips's consent join for
    this purpose (the eps fallback), and that stays the gate. A block that
    is present → it must positively allow the purpose: ``sparr_active`` or
    ``opt_out_secondary_use`` true, a needed flag false or missing, or a block
    that could not be read, all exclude the patient. ``extra`` (the spec's
    explicit consent filter) needs a block: without one it cannot be shown
    to be allowed, so the patient is excluded.
    """
    present = isinstance(demo, dict) and "consent_flags" in demo
    if not present:
        return extra is None
    flags = demo.get("consent_flags")
    if not isinstance(flags, dict):
        return False
    # Anything but an explicit False on either block is a refusal: a value
    # that is not a boolean was not written by the consent model.
    for blocker in ("sparr_active", "opt_out_secondary_use"):
        if blocker in flags and flags[blocker] is not False:
            return False
    needed = PURPOSE_CONSENT_FLAGS.get(purpose)
    if needed is None:
        return False
    needed = needed + ((extra,) if extra else ())
    return all(flags.get(f) is True for f in needed)


def consent_gate(guids, demographics: dict[str, dict], purpose: str,
                 extra: str | None = None) -> tuple[set[str], int]:
    """(guids allowed by their own consent block, number excluded)."""
    guids = list(guids)
    allowed = {g for g in guids
               if consent_allows(demographics.get(g), purpose, extra)}
    return allowed, len(set(guids) - allowed)


def difference_safe(failing: dict[str, set], k: int) -> bool:
    """False when any filter's exclusions — on their own, or the patients
    ONLY that filter excludes — number between 1 and k-1."""
    if not failing:
        return True
    everyone = set().union(*failing.values())
    if 0 < len(everyone) < k:
        return False
    for name, left_out in failing.items():
        if 0 < len(left_out) < k:
            return False
        others = set().union(*(v for n, v in failing.items() if n != name))
        only = left_out - others
        if 0 < len(only) < k:
            return False
    return True


def demographic_filters(guids, demographics: dict[str, dict],
                        spec: AnalysisSpec, k: int, *,
                        today: _date | None = None
                        ) -> tuple[set[str], dict[str, int], bool]:
    """Age and sex filters. (kept guids, excluded per filter, may answer).

    A patient whose age or sex cannot be established fails that filter: the
    filter asked who IS in range, and "unknown" is not an answer to that.
    """
    guids = set(guids)
    f = spec.filters
    if f is None:
        return guids, {}, True
    ref = reference_date(spec, today=today)
    failing: dict[str, set] = {}
    if f.age_min is not None or f.age_max is not None:
        bad = set()
        for g in guids:
            d = demographics.get(g) or {}
            age = age_at(d.get("birth_year"), d.get("birth_month"), ref)
            if age is None or (f.age_min is not None and age < f.age_min) \
                    or (f.age_max is not None and age > f.age_max):
                bad.add(g)
        failing["age"] = bad
    if f.sex is not None:
        allowed = set(f.sex)
        failing["sex"] = {g for g in guids
                          if ((demographics.get(g) or {}).get("sex")
                              or "unknown") not in allowed}
    out = set().union(*failing.values()) if failing else set()
    return (guids - out, {n: len(v) for n, v in failing.items() if v},
            difference_safe(failing, k))


def completeness_of(record: dict, names: list[str]) -> float | None:
    """Share of ``names`` with a value on one wide record."""
    if not names:
        return None
    have = sum(1 for n in names if record.get(n) is not None)
    return have / len(names)


def completeness_filter(frame: list[dict], spec: AnalysisSpec, k: int
                        ) -> tuple[list[dict], int, bool]:
    """(records meeting ``min_completeness``, number excluded, may answer).

    Completeness is over the spec's declared OBSERVATION variables — the
    measurements the analysis is about. Demographics are not "captured" in
    the sense a care plan prescribes, so they do not count either way.
    """
    f = spec.filters
    if f is None or f.min_completeness is None:
        return frame, 0, True
    names = [v.name for v in spec.variables
             if not v.from_.startswith(("demographics.", "meta."))]
    if not names:
        return frame, 0, True
    kept, dropped = [], set()
    for rec in frame:
        c = completeness_of(rec, names)
        if c is not None and c + 1e-12 >= f.min_completeness:
            kept.append(rec)
        else:
            dropped.add(rec.get("pid"))
    return kept, len(dropped), difference_safe({"completeness": dropped}, k)
