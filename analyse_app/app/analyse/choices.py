"""What the question form offers, and the spec its choices become.

The form sends keys, never a spec: a key that was not on offer to this person
is refused, so nobody can ask about a clinic by editing the page.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import requests

logger = logging.getLogger(__name__)

ALL = "all"
AGGS = {"mean": "Genomsnittet av patientens värden",
        "last": "Patientens senaste värde"}

#: "Has a value", for a measurement that may also be negative.
_ANY_VALUE = -1e12


class BadChoice(ValueError):
    """A choice that was not on offer. The text is shown to the person."""


@dataclass
class Choices:
    measures: dict[str, dict[str, Any]] = field(default_factory=dict)
    clinics: dict[str, str] = field(default_factory=dict)
    periods: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: May the person ask about every clinic, or only those listed?
    unrestricted: bool = False
    #: Sources that could not say what they hold.
    silent: list[str] = field(default_factory=list)


def periods(first_year: int, now: datetime) -> dict[str, dict[str, Any]]:
    """Fixed periods only. Free dates would let two questions differ by the few
    patients measured in between."""
    last = now.year * 12 + now.month - 2           # last whole month, 0-based
    months = lambda i: f"{i // 12:04d}-{i % 12 + 1:02d}"   # noqa: E731
    out: dict[str, dict[str, Any]] = {
        ALL: {"label": "Hela tiden", "group": "", "range": None},
        "last12": {"label": "Senaste 12 hela månaderna", "group": "",
                   "range": (months(last - 11), months(last))}}
    for y in range(now.year, max(first_year, now.year - 9) - 1, -1):
        out[str(y)] = {"label": str(y), "group": "År",
                       "range": (f"{y}-01", f"{y}-12")}
    q = now.year * 4 + (now.month - 1) // 3
    for i in range(q, q - 8, -1):
        y, n = i // 4, i % 4
        if y >= first_year:
            out[f"{y}Q{n + 1}"] = {
                "label": f"{y}, kvartal {n + 1}", "group": "Kvartal",
                "range": (f"{y}-{n * 3 + 1:02d}", f"{y}-{n * 3 + 3:02d}")}
    return out


def clinic_names(sso_base_url: str) -> dict[str, str]:
    """SSO's list of organisations. Names only, so an outage costs the names."""
    if not sso_base_url:
        return {}
    try:
        r = requests.get(f"{sso_base_url.rstrip('/')}/api/public/organisations",
                         timeout=5)
        r.raise_for_status()
        return {o["organisation_guid"]: o["name"] for o in r.json()
                if o.get("organisation_guid") and o.get("name")}
    except (requests.RequestException, ValueError, TypeError) as e:
        logger.warning("clinic names unavailable: %s", type(e).__name__)
        return {}


def load(config, sources: list[str], own: dict[str, str] | None) -> Choices:
    """`own` is the caller's units, or None for someone who may ask about all."""
    from app.analyse.concept_display import fill_displays
    from app.analyse.federation import CdrRegistry, fanout
    found = fanout(CdrRegistry.from_config(config), cdr_ids=sources,
                   path="/api/v1/concept-inventory").results
    answered = {r.cdr_id: r.body for r in found
                if r.ok and isinstance(r.body, dict)}

    concepts: dict[str, dict[str, Any]] = {}
    held: set[str] = set()
    years: list[int] = []
    for body in answered.values():
        held |= {c for c in body.get("clinics") or [] if c}
        for c in body.get("concepts") or []:
            guid = c.get("concept_guid")
            # An average needs a number, and a number here has a unit. Coded
            # answers (yes/no, scales without a unit) are not offered yet.
            if c.get("binding") != "plan_concept" or not guid or not c.get("units"):
                continue
            e = concepts.setdefault(guid, {
                "binding": "plan_concept", "concept_guid": guid,
                "display": None, "units": {}})
            e["display"] = e["display"] or c.get("display")
            for unit, n in c["units"].items():
                e["units"][unit] = e["units"].get(unit, 0) + int(n)
            seen = str(c.get("first_seen") or "")[:4]
            if seen.isdigit():
                years.append(int(seen))
    fill_displays(list(concepts.values()), config.get("PLAN_BASE_URL") or "")

    now = datetime.now(ZoneInfo("Europe/Stockholm"))
    out = Choices(unrestricted=own is None,
                  silent=[s for s in sources if s not in answered],
                  periods=periods(min(years, default=now.year), now))
    named = [(e["display"] or f"Okänt mätvärde {guid[:8]}", guid, e)
             for guid, e in concepts.items()]
    for name, guid, e in sorted(named, key=lambda x: (x[0].lower(), x[1])):
        out.measures[guid] = {
            "name": name,
            "unit": max(sorted(e["units"]), key=e["units"].get),
            "units": sorted(e["units"])}
    wanted = dict(own) if own is not None else {c: "" for c in held}
    if any(not n for n in wanted.values()):
        names = clinic_names(config.get("SSO_BASE_URL") or "")
        wanted = {c: n or names.get(c) or f"Okänd klinik {c[:8]}"
                  for c, n in wanted.items()}
    out.clinics = dict(sorted(wanted.items(), key=lambda x: x[1].lower()))
    return out


def build(form, choices: Choices, sources: list[str]) -> tuple[dict, dict]:
    """(spec, the question in words). Raises BadChoice."""
    measure = choices.measures.get(form.get("measure") or "")
    if measure is None:
        raise BadChoice("Välj ett mätvärde i listan.")
    clinic = form.get("clinic") or ALL
    if clinic != ALL and clinic not in choices.clinics:
        raise BadChoice("Välj en klinik i listan.")
    period = choices.periods.get(form.get("period") or ALL)
    if period is None:
        raise BadChoice("Välj en period i listan.")
    agg = form.get("agg") or "mean"
    if agg not in AGGS:
        raise BadChoice("Välj hur flera värden ska räknas.")

    if clinic != ALL:
        clinics, where = [clinic], choices.clinics[clinic]
    elif choices.unrestricted:
        clinics, where = None, "Alla kliniker"
    else:
        clinics = sorted(choices.clinics)
        where = ("Alla mina kliniker" if len(clinics) > 1
                 else choices.clinics[clinics[0]])
    guid, name = form["measure"], measure["name"]
    spec: dict[str, Any] = {
        "title": f"{name}: {where}, {period['label'].lower()}",
        "purpose": "statistics", "sources": list(sources),
        "cohort": {"include": [
            {"observation": guid, "op": ">=", "value": _ANY_VALUE}]},
        "variables": [{"name": name, "from": guid, "agg": agg}],
        "analyses": [{"type": "describe", "vars": [name]}]}
    if clinics is not None:
        spec["clinics"] = clinics
    if period["range"]:
        spec["period"] = dict(zip(("from", "to"), period["range"]))
    return spec, {"measure": name, "unit": measure["unit"],
                  "units": measure["units"], "clinic": where,
                  "period": period["label"], "agg": AGGS[agg]}


def bins_for(mean, sd) -> dict[str, Any] | None:
    """Even, readable intervals around a published mean. None when every
    patient has the same value, or none could be published."""
    if not isinstance(mean, (int, float)) or not isinstance(sd, (int, float)) \
            or sd <= 0:
        return None
    raw = 6 * sd / 10
    ten = 10 ** math.floor(math.log10(raw))
    width = next(m * ten for m in (1, 2, 5, 10) if m * ten >= raw)
    return {"width": width,
            "range": [math.floor((mean - 3 * sd) / width) * width,
                      math.ceil((mean + 3 * sd) / width) * width]}
