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

from app.analyse.clinical_note import may_be_clinical_note
from app.spec.models import ANY_ANSWER

logger = logging.getLogger(__name__)

ALL = "all"
AGGS = {"mean": "Genomsnittet av patientens värden",
        "last": "Patientens senaste värde"}

#: "Has a value", for a measurement that may also be negative.
_ANY_VALUE = -1e12

# ── Phase 4: every Release 1 question, in plain words ─────────────────
#
# The person picks a QUESTION, never a statistical test. Each key maps to one
# engine analysis; the builder below writes the spec. F-numbers are the
# renovation plan's (pdhc-knowledge/architecture/analyse-renovation-plan.md).

#: key -> (label shown in the form, F-number). Ordered as the form shows them.
ANALYSES: dict[str, tuple[str, str]] = {
    "describe": ("Sammanfattning: medelvärde och spridning", "F1"),
    "histogram": ("Fördelning: hur värdena fördelar sig", "F2"),
    "frequency": ("Andelar per svarsalternativ", "F3"),
    "completeness": ("Täckning: hur många som har värden", "F4"),
    "correlation": ("Samband mellan två mätvärden, med regressionslinje", "F5"),
    "crosstab": ("Korstabell: två svar mot varandra", "F6"),
    "compare_groups": ("Jämför grupper", "F7"),
    "over_time": ("Förlopp över tid", "F9"),
    "paired_change": ("Förändring hos samma patienter: före och efter", "F10"),
    # Phase 5b.
    "forest": ("Skogsdiagram: jämför källor eller kliniker", "F8"),
    "kaplan_meier": ("Överlevnadskurva: tid till händelse (Kaplan–Meier)",
                     "F11"),
    "multivariable": ("Flera förklarande variabler samtidigt (regression)",
                      "F12"),
}

#: T-0043 — the form's two roads: the kind of data first, then the questions
#: that fit it. `multivariable` is on both, as linear or logistic regression.
ROADS: dict[str, tuple[str, ...]] = {
    "continuous": ("describe", "histogram", "compare_groups", "over_time",
                   "paired_change", "correlation", "completeness", "forest",
                   "kaplan_meier", "multivariable"),
    "choice": ("frequency", "crosstab", "multivariable"),
}


def road_of(form) -> str:
    """The road a submitted (or empty) form belongs to."""
    analysis = form.get("analysis")
    if analysis == "multivariable":
        return "choice" if form.get("family") == "binomial" else "continuous"
    return "choice" if analysis in ROADS["choice"] else "continuous"


#: T-0044 — F7: what puts a patient in a group.
COMPARE_BY = {"category": "Svar på envals-/flervalsfråga eller kön",
              "age": "Åldersgräns"}


def compare_by(form) -> str:
    """How a submitted (or empty) form groups the patients in F7. A form from
    before the choice existed sends only an age limit, and still means it."""
    sent = form.get("compare_by")
    if sent:
        return sent
    if form.get("compare_category"):
        return "category"
    return "age" if form.get("analysis") == "compare_groups" else "category"


#: F8 — what one row of the forest plot is.
FOREST_GROUPS = {"node": "Per källa (vårdgivare eller region)",
                 "clinic": "Per klinik"}
#: F11 — the narrowest interval width the curve may use, in the time
#: variable's own unit (days, as a rule). The node widens it by doubling
#: until no interval holds a handful of events.
KM_STEPS = (7, 14, 30, 60, 90, 180, 365)
KM_DEFAULT_STEP = 30
#: F12 — the model family, in plain words.
FAMILIES = {"gaussian": "Linjär regression (utfallet är ett mätvärde)",
            "binomial": "Logistisk regression (utfallet är ja/nej)"}
#: F12 — the engine's limit.
MAX_PREDICTORS = 10
BIRTH_YEAR = "birth_year"

#: Anonymity thresholds on offer. A node always applies at least its own
#: floor, so asking for 5 at a node whose floor is 10 still gives 10.
K_LEVELS = (5, 10, 20)
#: Confidence levels on offer (the spec accepts exactly these).
CI_LEVELS = {"0.90": 0.90, "0.95": 0.95, "0.99": 0.99}
SEXES = {"female": "Kvinna", "male": "Man", "other": "Annat",
         "unknown": "Okänt"}
CONSENTS = {"quality_followup": "Kvalitetsuppföljning",
            "research": "Forskning"}
#: Age split for "compare age groups", in whole years.
AGE_SPLITS = (40, 50, 65, 75, 80)
#: Time-trend steps: key -> (label, bin_days, range_days).
TREND_STEPS = {
    "week": ("Per vecka, 12 veckor", 7, (0, 84)),
    "month": ("Per månad, 12 månader", 30, (0, 360)),
    "quarter": ("Per kvartal, 2 år", 91, (0, 728)),
}
IMPROVED = {"": "Ange inte", "lower": "Lägre värde är bättre",
            "higher": "Högre värde är bättre"}

#: Categorical variable that every source can answer.
SEX_CATEGORY = "sex"


class BadChoice(ValueError):
    """A choice that was not on offer. The text is shown to the person."""


@dataclass
class Readings:
    """How many readings the sources hold of one concept, safe to show (T-0040).

    `n` adds up only the sources where at least K_LEVELS[0] patients have the
    concept. `partial` says something is missing from it: a source with too few
    patients, one whose numbers could not be read, or one that did not answer.
    """
    n: int = 0
    partial: bool = False

    def add(self, entry: dict[str, Any], source_k: Any) -> None:
        """Count one source's catalogue entry, or withhold it. FAILS CLOSED:
        a source reports "<5" for a small group, and anything else that is not
        a plain number at or above the floor is treated the same way."""
        n, patients = entry.get("observations"), entry.get("patients")
        floor = max(K_LEVELS[0], source_k if type(source_k) is int else 0)
        if type(n) is int and type(patients) is int and patients >= floor:
            self.n += n
        else:
            self.partial = True

    def text(self) -> str:
        if not self.n:
            return "antal visas inte"
        number = f"{self.n:,}".replace(",", "\u00a0")
        return f"{'minst ' if self.partial else ''}{number} mätningar"


@dataclass
class Choices:
    measures: dict[str, dict[str, Any]] = field(default_factory=dict)
    clinics: dict[str, str] = field(default_factory=dict)
    periods: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: May the person ask about every clinic, or only those listed?
    unrestricted: bool = False
    #: Sources that could not say what they hold.
    silent: list[str] = field(default_factory=list)
    #: Phase 4 — coded (unit-less) answers, {concept guid: {"name": ...}}.
    coded: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: T-0040 — {concept guid: Readings}. Empty when counts are not for this
    #: person or not available; the form then shows the GUID alone.
    readings: dict[str, Readings] = field(default_factory=dict)

    def short_guid(self, guid: str) -> str:
        """The first 8 characters, or all of it when another concept on offer
        starts the same way (seeded GUIDs do)."""
        alike = sum(g[:8] == guid[:8] for g in {*self.measures, *self.coded})
        return guid if len(guid) <= 8 or alike > 1 else f"{guid[:8]}…"

    def label(self, guid: str) -> str:
        """What a list shows for a concept. Display only: `name` is what goes
        into the question, its title and its hash, and must not change when
        the number of readings does."""
        m = self.measures.get(guid)
        name = (f"{m['name']} ({m['unit']})" if m is not None
                else self.coded[guid]["name"])
        held = self.readings.get(guid)
        return " · ".join([name, *([held.text()] if held else []),
                           self.short_guid(guid)])

    def _count_label(self, guid: str, m: dict[str, Any]) -> str:
        return f"Antal mätningar av {m['name']} · {self.short_guid(guid)}"

    def categories(self) -> dict[str, dict[str, Any]]:
        """What a frequency or a cross-table can be about.

        Sex, every coded answer, and for each measurement the NUMBER of
        times it was recorded per patient — a whole number with few
        values, which is what makes it a category ("how many follow-up
        measurements did each patient get?").
        """
        out: dict[str, dict[str, Any]] = {
            SEX_CATEGORY: {"name": "Kön", "from": "demographics.sex",
                           "agg": None, "label": "Kön"}}
        for guid, m in self.coded.items():
            out[f"coded:{guid}"] = {"name": m["name"], "from": guid,
                                    "agg": "last", "label": self.label(guid)}
        for guid, m in self.measures.items():
            out[f"count:{guid}"] = {"name": f"Antal mätningar av {m['name']}",
                                    "from": guid, "agg": "count",
                                    "label": self._count_label(guid, m)}
        return out

    def binaries(self) -> dict[str, dict[str, Any]]:
        """Phase 5b — what can be a yes/no (0/1) variable: the coded answers.

        A forest plot's comparison, a survival curve's event and a logistic
        model's outcome must be coded 0/1 (or false/true). A coded answer
        that turns out not to be is refused by the node's engine, which the
        answer page then reports; nothing is recoded here.
        """
        return {f"coded:{guid}": {"name": m["name"], "from": guid,
                                  "agg": "last", "label": self.label(guid)}
                for guid, m in self.coded.items()}

    def predictors(self) -> dict[str, dict[str, Any]]:
        """Phase 5b — what can explain an outcome in a multivariable model:
        every measurement (aggregated as the form says), every coded 0/1
        answer, the number of measurements, and the birth year."""
        out: dict[str, dict[str, Any]] = {}
        for guid, m in self.measures.items():
            out[f"measure:{guid}"] = {"name": m["name"], "from": guid,
                                      "agg": None, "label": self.label(guid)}
        out.update(self.binaries())
        for guid, m in self.measures.items():
            out[f"count:{guid}"] = {"name": f"Antal mätningar av {m['name']}",
                                    "from": guid, "agg": "count",
                                    "label": self._count_label(guid, m)}
        out[BIRTH_YEAR] = {"name": "Födelseår",
                           "from": "demographics.birth_year", "agg": None,
                           "label": "Födelseår"}
        return out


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
    coded: dict[str, str | None] = {}
    readings: dict[str, Readings] = {}
    notes: set[str] = set()
    held: set[str] = set()
    years: list[int] = []
    for body in answered.values():
        held |= {c for c in body.get("clinics") or [] if c}
        for c in body.get("concepts") or []:
            guid = c.get("concept_guid")
            if c.get("binding") != "plan_concept" or not guid:
                continue
            # T-0022/T-0040: free text about a patient is never on offer, and
            # one source's marker is enough to drop the concept everywhere.
            if may_be_clinical_note(c):
                notes.add(guid)
                continue
            # Before the unit check: cdr_6 stores no units, but its readings
            # of a concept are readings all the same.
            readings.setdefault(guid, Readings()).add(c, body.get("k_min"))
            # An average needs a number, and a number here has a unit. Coded
            # answers (yes/no, scales without a unit) are offered as
            # categories instead (Phase 4: frequency and cross-table).
            if not c.get("units"):
                coded.setdefault(guid, c.get("display"))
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
    for guid in notes:
        concepts.pop(guid, None)
        coded.pop(guid, None)
    fill_displays(list(concepts.values()), config.get("PLAN_BASE_URL") or "")

    now = datetime.now(ZoneInfo("Europe/Stockholm"))
    out = Choices(unrestricted=own is None,
                  silent=[s for s in sources if s not in answered],
                  periods=periods(min(years, default=now.year), now))
    named = [(e["display"] or f"Okänt mätvärde {guid[:8]}", guid, e)
             for guid, e in concepts.items() if not may_be_clinical_note(e)]
    for name, guid, e in sorted(named, key=lambda x: (x[0].lower(), x[1])):
        out.measures[guid] = {
            "name": name,
            "unit": max(sorted(e["units"]), key=e["units"].get),
            "units": sorted(e["units"])}
    for guid, name in coded.items():
        if guid not in concepts:
            out.coded[guid] = {"name": name or f"Okänt svar {guid[:8]}"}
    # The sources count every clinic together. Someone limited to their own
    # clinic could subtract it and be left with a small neighbour's readings,
    # so they get no count (same reasoning as node/selection.py).
    if own is None:
        for guid in (*out.measures, *out.coded):
            out.readings[guid] = Readings(
                readings[guid].n, readings[guid].partial or bool(out.silent))
    wanted = dict(own) if own is not None else {c: "" for c in held}
    if any(not n for n in wanted.values()):
        names = clinic_names(config.get("SSO_BASE_URL") or "")
        wanted = {c: n or names.get(c) or f"Okänd klinik {c[:8]}"
                  for c, n in wanted.items()}
    out.clinics = dict(sorted(wanted.items(), key=lambda x: x[1].lower()))
    return out


def _one_of(value, allowed, message):
    if value not in allowed:
        raise BadChoice(message)
    return value


def _optional_int(form, key, lo, hi, message) -> int | None:
    raw = (form.get(key) or "").strip()
    if not raw:
        return None
    try:
        v = int(raw)
    except ValueError:
        raise BadChoice(message) from None
    if not lo <= v <= hi:
        raise BadChoice(message)
    return v


def _getlist(form, key) -> list[str]:
    if hasattr(form, "getlist"):
        return [v for v in form.getlist(key) if v]
    v = form.get(key)
    if v is None:
        return []
    return [x for x in (v if isinstance(v, (list, tuple)) else [v]) if x]


def _filters(form) -> tuple[dict[str, Any] | None, list[str]]:
    """The constrained cohort filters, and the same in words."""
    out: dict[str, Any] = {}
    said: list[str] = []
    age_min = _optional_int(form, "age_min", 0, 120,
                            "Ange en lägsta ålder mellan 0 och 120.")
    age_max = _optional_int(form, "age_max", 0, 120,
                            "Ange en högsta ålder mellan 0 och 120.")
    if age_min is not None and age_max is not None and age_min > age_max:
        raise BadChoice("Lägsta ålder får inte vara högre än högsta ålder.")
    if age_min is not None:
        out["age_min"] = age_min
    if age_max is not None:
        out["age_max"] = age_max
    if age_min is not None or age_max is not None:
        said.append(f"ålder {'' if age_min is None else age_min}–"
                    f"{'' if age_max is None else age_max} år")
    sexes = _getlist(form, "sex")
    for v in sexes:
        _one_of(v, SEXES, "Välj kön bland alternativen.")
    if sexes and set(sexes) != set(SEXES):
        out["sex"] = sorted(set(sexes))
        said.append("kön: " + ", ".join(SEXES[v].lower() for v in out["sex"]))
    consent = form.get("consent") or ""
    if consent:
        out["consent"] = _one_of(consent, CONSENTS,
                                 "Välj ett samtyckesändamål i listan.")
        said.append(f"samtycke till {CONSENTS[consent].lower()}")
    completeness = _optional_int(
        form, "min_completeness", 0, 100,
        "Ange lägsta täckning som en procentsats mellan 0 och 100.")
    if completeness:
        out["min_completeness"] = completeness / 100.0
        said.append(f"minst {completeness} % av mätvärdena registrerade")
    return (out or None), said


def _var(variables: list[dict[str, Any]], name: str, src: str,
         agg: str | None) -> str:
    """Declare a variable, or reuse one that is already the same thing.
    Returns its name, made unique when two different things share one."""
    for v in variables:
        if v["from"] == src and v.get("agg") == agg:
            return v["name"]
    taken = {v["name"] for v in variables}
    unique, i = name, 2
    while unique in taken:
        unique = f"{name} ({i})"
        i += 1
    var: dict[str, Any] = {"name": unique, "from": src}
    if agg:
        var["agg"] = agg
    variables.append(var)
    return unique


def _answered(picked: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Cohort criteria: everyone with a value for each thing picked. Sex is
    not an observation, so it cannot select anyone."""
    out: list[dict[str, Any]] = []
    for c in picked:
        if c["from"].startswith("demographics."):
            continue
        crit = ({"observation": c["from"], "op": ">=", "value": _ANY_VALUE}
                if c["agg"] == "count" else
                {"observation": c["from"], "op": "!=", "value": ANY_ANSWER})
        if crit not in out:
            out.append(crit)
    return out


def build(form, choices: Choices, sources: list[str]) -> tuple[dict, dict]:
    """(spec, the question in words). Raises BadChoice.

    Phase 4: every Release 1 question (F1–F7, F9, F10), the anonymity level,
    the confidence level, the constrained cohort filters and travelling-
    patient deduplication. A form without the Phase 4 fields builds exactly
    the spec it built before.

    Phase 5b: F8 forest plot, F11 Kaplan-Meier and F12 multivariable
    regression, from the same kind of keys. Their yes/no variables are coded
    answers only (`Choices.binaries`), and every predictor is a key from
    `Choices.predictors` — never a name or a concept typed by the person.

    T-0043: a question about answers (F3, F6, logistic F12) needs no measure.
    It is then about the patients who have the answers it names. A measure
    that IS sent still decides who is included, as before.
    """
    analysis = _one_of(form.get("analysis") or "describe", ANALYSES,
                       "Välj en fråga i listan.")
    measure = choices.measures.get(form.get("measure") or "")
    if measure is None and (form.get("measure")
                            or road_of(form) != "choice"):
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
    try:
        k_min = int(form.get("k_min") or K_LEVELS[0])
    except ValueError:
        k_min = -1
    _one_of(k_min, K_LEVELS, "Välj en anonymitetsnivå i listan.")
    ci_key = form.get("ci_level") or "0.95"
    ci_level = CI_LEVELS.get(_one_of(ci_key, CI_LEVELS,
                                     "Välj en konfidensnivå i listan."))
    filters, filter_words = _filters(form)
    dedup = (form.get("dedup") or "") in ("1", "on", "true")

    if clinic != ALL:
        clinics, where = [clinic], choices.clinics[clinic]
    elif choices.unrestricted:
        clinics, where = None, "Alla kliniker"
    else:
        clinics = sorted(choices.clinics)
        where = ("Alla mina kliniker" if len(clinics) > 1
                 else choices.clinics[clinics[0]])
    guid = name = None
    variables: list[dict[str, Any]] = []
    include: list[dict[str, Any]] = []
    if measure is not None:
        guid, name = form["measure"], measure["name"]
        variables = [{"name": name, "from": guid, "agg": agg}]
        include = [{"observation": guid, "op": ">=", "value": _ANY_VALUE}]
    analyses: list[dict[str, Any]]
    extra: dict[str, Any] = {}
    about = name

    if analysis in ("describe", "histogram"):
        # The histogram's intervals come from the published mean and spread,
        # so the route asks a second question once it has them (see
        # routes/analysis.py::ask). Both questions are logged.
        analyses = [{"type": "describe", "vars": [name]}]
    elif analysis == "completeness":
        analyses = [{"type": "completeness"}]
        other = choices.measures.get(form.get("measure2") or "")
        if other is not None and form["measure2"] != guid:
            n2 = other["name"] if other["name"] != name \
                else f"{other['name']} ({form['measure2'][:8]})"
            variables.append({"name": n2, "from": form["measure2"],
                              "agg": agg})
            about = f"{name} och {n2}"
    elif analysis == "correlation":
        other_key = form.get("measure2") or ""
        other = choices.measures.get(other_key)
        if other is None:
            raise BadChoice("Välj ett andra mätvärde att jämföra med.")
        if other_key == guid:
            # The same measurement twice: each patient's first value against
            # their latest. Two names, or the spec would refuse the pair.
            variables = [
                {"name": f"{name}, första värdet", "from": guid,
                 "agg": "first"},
                {"name": f"{name}, senaste värdet", "from": guid,
                 "agg": "last"}]
        else:
            n2 = other["name"] if other["name"] != name \
                else f"{other['name']} ({other_key[:8]})"
            variables.append({"name": n2, "from": other_key, "agg": agg})
        analyses = [{"type": "correlation", "method": "pearson",
                     "vars": [variables[0]["name"], variables[1]["name"]]}]
        about = f"{variables[0]['name']} och {variables[1]['name']}"
    elif analysis in ("frequency", "crosstab"):
        cats = choices.categories()
        first = cats.get(form.get("category") or "")
        if first is None:
            raise BadChoice("Välj vad som ska räknas i listan.")
        picked = [first]
        if analysis == "crosstab":
            second = cats.get(form.get("category2") or "")
            if second is None:
                raise BadChoice("Välj ett andra svar till korstabellen.")
            if form.get("category2") == form.get("category"):
                raise BadChoice("Välj två olika svar till korstabellen.")
            picked.append(second)
        if measure is None:
            include = _answered(picked)
            if not include:
                raise BadChoice("Välj ett mätvärde: kön räknas bland "
                                "patienter som har ett visst mätvärde.")
        names = [_var(variables, c["name"], c["from"], c["agg"])
                 for c in picked]
        if analysis == "frequency":
            analyses = [{"type": "frequency", "vars": names}]
            about = names[0]
        else:
            analyses = [{"type": "crosstab", "row": names[0],
                         "col": names[1]}]
            about = f"{names[0]} mot {names[1]}"
    elif (analysis == "compare_groups"
          and _one_of(compare_by(form), COMPARE_BY,
                      "Välj hur patienterna ska delas in.") == "category"):
        c = choices.categories().get(form.get("compare_category") or "")
        if c is None:
            raise BadChoice("Välj vilket svar som delar in patienterna i "
                            "listan.")
        split_on = _var(variables, c["name"], c["from"], c["agg"])
        analyses = [{"type": "compare_groups", "vars": [name],
                     "group_by": split_on}]
        about = f"{name}, uppdelat på {split_on}"
    elif analysis == "compare_groups":
        try:
            split = int(form.get("split_age") or 65)
        except ValueError:
            split = -1
        _one_of(split, AGE_SPLITS, "Välj en åldersgräns i listan.")
        ref_year = (int(period["range"][1][:4]) if period["range"]
                    else datetime.now().year)
        born = "födelseår"
        variables.append({"name": born, "from": "demographics.birth_year"})
        # Age in whole years from the birth year alone: someone born in
        # ref_year - split turns `split` during that year. The node's age
        # FILTER uses the birth month as well; this split is coarser on
        # purpose, since it only labels two groups.
        extra["groups"] = [
            {"name": f"Under {split} år",
             "where": {born: {"gt": ref_year - split}}},
            {"name": f"{split} år och äldre",
             "where": {born: {"lte": ref_year - split}}}]
        analyses = [{"type": "compare_groups", "vars": [name]}]
        about = f"{name}, under och över {split} år"
    elif analysis == "over_time":
        step = _one_of(form.get("trend_step") or "month", TREND_STEPS,
                       "Välj ett tidssteg i listan.")
        _, bin_days, rng = TREND_STEPS[step]
        # Day 0 is each patient's own first measurement of this value.
        extra["index_event"] = {"observation": guid}
        analyses = [{"type": "over_time", "var": name, "bin_days": bin_days,
                     "range_days": list(rng)}]
        about = f"{name}, {TREND_STEPS[step][0].lower()}"
    elif analysis == "forest":
        group = _one_of(form.get("forest_group") or "node", FOREST_GROUPS,
                        "Välj vad varje rad i skogsdiagrammet ska vara.")
        a = {"type": "forest", "variable": name, "group_by": group}
        about = f"{name}, {FOREST_GROUPS[group].lower()}"
        compare_key = form.get("compare_var") or ""
        if compare_key:
            b = choices.binaries().get(compare_key)
            if b is None:
                raise BadChoice("Välj en ja/nej-fråga att jämföra i listan.")
            a["compare_var"] = _var(variables, b["name"], b["from"],
                                    b["agg"])
            about += f": ja mot nej för {b['name']}"
        analyses = [a]
    elif analysis == "kaplan_meier":
        # The time is the chosen measurement — the patient's latest recorded
        # follow-up time, in its own unit — and the event a coded 0/1 answer
        # (1 = it happened at that time, 0 = still free of it then).
        agg = "last"
        variables = [{"name": name, "from": guid, "agg": agg}]
        b = choices.binaries().get(form.get("km_event") or "")
        if b is None:
            raise BadChoice("Välj vilken händelse kurvan gäller (en ja/nej-"
                            "fråga) i listan.")
        event = _var(variables, b["name"], b["from"], b["agg"])
        a = {"type": "kaplan_meier", "time": name, "event": event}
        about = f"{b['name']} över tid ({name})"
        group_key = form.get("km_group") or ""
        if group_key:
            c = choices.categories().get(group_key)
            if c is None:
                raise BadChoice("Välj en gruppering i listan.")
            if (c["from"], c["agg"]) in ((guid, agg), (b["from"], b["agg"])):
                raise BadChoice("Grupperingen måste vara en annan fråga än "
                                "tiden och händelsen.")
            a["group_by"] = _var(variables, c["name"], c["from"], c["agg"])
            about += f", per {c['name'].lower()}"
        try:
            step = int(form.get("km_step") or KM_DEFAULT_STEP)
        except ValueError:
            step = -1
        _one_of(step, KM_STEPS, "Välj ett tidssteg i listan.")
        if step != KM_DEFAULT_STEP:
            a["time_step"] = step
        analyses = [a]
    elif analysis == "multivariable":
        family = _one_of(form.get("family") or "gaussian", FAMILIES,
                         "Välj linjär eller logistisk regression.")
        if family == "binomial":
            b = choices.binaries().get(form.get("outcome_binary") or "")
            if b is None:
                raise BadChoice("Välj ett ja/nej-utfall i listan.")
            outcome_from, outcome_agg = b["from"], b["agg"]
            variables = []
            outcome = _var(variables, b["name"], b["from"], b["agg"])
            if measure is None:
                include = _answered([b])
        else:
            outcome_from, outcome_agg, outcome = guid, agg, name
        keys = _getlist(form, "predictors")
        if not keys:
            raise BadChoice("Välj minst en förklarande variabel.")
        if len(keys) > MAX_PREDICTORS:
            raise BadChoice(f"Välj högst {MAX_PREDICTORS} förklarande "
                            f"variabler.")
        if len(set(keys)) != len(keys):
            raise BadChoice("Varje förklarande variabel kan bara väljas en "
                            "gång.")
        offered = choices.predictors()
        names: list[str] = []
        for key in keys:
            p = offered.get(key)
            if p is None:
                raise BadChoice("Välj förklarande variabler i listan.")
            p_agg = agg if key.startswith("measure:") else p["agg"]
            if p["from"] == outcome_from and p_agg == outcome_agg:
                raise BadChoice("Utfallet kan inte också vara en "
                                "förklarande variabel.")
            names.append(_var(variables, p["name"], p["from"], p_agg))
        analyses = [{"type": "multivariable", "outcome": outcome,
                     "predictors": names, "family": family}]
        about = f"{outcome} förklarat av {', '.join(names)}"
    else:                                          # paired_change
        improved = _one_of(form.get("improved_when") or "", IMPROVED,
                           "Välj vilken riktning som är bättre.")
        before, after = f"{name}, första värdet", f"{name}, senaste värdet"
        variables = [{"name": before, "from": guid, "agg": "first"},
                     {"name": after, "from": guid, "agg": "last"}]
        a: dict[str, Any] = {"type": "paired_change", "before": before,
                             "after": after}
        if improved:
            a["improved_when"] = improved
        analyses = [a]
        about = f"{name}: första mot senaste värdet"

    label = ANALYSES[analysis][0]
    spec: dict[str, Any] = {
        "title": f"{label}. {about}: {where}, {period['label'].lower()}",
        "purpose": "statistics", "sources": list(sources),
        "cohort": {"include": include},
        "variables": variables,
        "analyses": analyses, **extra}
    if analysis == "describe" and form.get("analysis") is None:
        # The original one-measure form: keep its title, and so its hash.
        spec["title"] = f"{name}: {where}, {period['label'].lower()}"
    if clinics is not None:
        spec["clinics"] = clinics
    if period["range"]:
        spec["period"] = dict(zip(("from", "to"), period["range"]))
    if k_min != K_LEVELS[0]:
        spec["k_min"] = k_min
    if ci_level != 0.95:
        spec["ci_level"] = ci_level
    if filters:
        spec["filters"] = filters
    if dedup:
        spec["linkage"] = "federation_sketch"
    return spec, {"measure": name,
                  "unit": measure["unit"] if measure else None,
                  "units": measure["units"] if measure else [],
                  "clinic": where, "period": period["label"],
                  # Without a measure, only a regression's explanatory
                  # measurements are aggregated.
                  "agg": (AGGS[agg] if measure or analysis == "multivariable"
                          else None),
                  "analysis": analysis, "analysis_label": label,
                  "f_number": ANALYSES[analysis][1], "about": about,
                  "k_min": k_min, "ci_level": ci_level,
                  "ci_percent": f"{round(ci_level * 100)} %",
                  "filters": filter_words, "dedup": dedup}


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
