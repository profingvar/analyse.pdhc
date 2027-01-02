"""The analysis spec — the only thing a node will execute (#644).

Everything is driven by this declarative, versioned document. The UI and the
CLI both PRODUCE specs; neither sends a free-form query to a node. A node
receives a spec, signed by the coordinator, and nothing else.

Two choices here differ from the reconstruction brief, both deliberate:

1. ``purpose`` uses the PLATFORM's closed enum, not the brief's vocabulary.
   The brief's example says ``quality_followup``, which is not a real value
   anywhere in PDHC. ips.pdhc owns the enum (consent_policy.py) and cdr
   enforces it (#664); inventing a parallel vocabulary would mean translating
   at the boundary and getting it wrong once. See DISCOVERY.md gap G6.

2. Only the SECONDARY-use purposes are accepted. An analysis reads for
   secondary use by definition. The primary-use values (care,
   care_coordination, patient_access, administration) belong to a
   care-delivery basis this tool has no claim to, and ``administration`` is
   never blocked by ips — accepting it would make the purpose field a way
   around consent rather than a way of declaring it.
"""
from __future__ import annotations

import math
from enum import Enum
from typing import Annotated, Literal, Union

from pydantic import (
    BaseModel, ConfigDict, Field, field_validator, model_serializer,
    model_validator,
)

SPEC_VERSION = 1


class Purpose(str, Enum):
    """Secondary-use purposes, as ips.pdhc defines them.

    Sent to cdr as ``X-Access-Purpose`` (#664) and written to the audit log.
    """
    research = "research"
    statistics = "statistics"
    quality_registry = "quality_registry"


class Linkage(str, Enum):
    """How the same patient appearing in several CDRs is treated."""

    #: the platform issues one GUID across CDRs, so patients deduplicate
    #: directly. The normal case on PDHC, which is GUID-keyed throughout.
    shared_guid = "shared_guid"

    #: patients in different CDRs are treated as distinct. The UI must warn
    #: that one patient may be counted more than once.
    none = "none"

    #: Phase 3 (2026-12-30, plan decision 1): each node attaches a
    #: HyperLogLog sketch of its matched patients' study-scoped
    #: `federation_token`s, and the coordinator merges the sketches into an
    #: ESTIMATED deduplicated count. No individual token leaves a node, and
    #: the figures themselves are still summed per source — the sketch only
    #: reports how much the sources overlap. See app/privacy/hll.py.
    federation_sketch = "federation_sketch"

    #: RETIRED 2026-09-24 (#687, operator decision). `keyed_hash` was shipped
    #: as a tested mechanism that could not be used: the CDR holds no
    #: personnummer, the ips token path was never specified, and the legal
    #: basis was never established. A flag that looks like a feature is an
    #: invitation, so the mode is gone rather than dormant. ADR-0010 keeps the
    #: design and the reasoning — in particular why the key must never reach
    #: the coordinator — if it is ever wanted again.


class Agg(str, Enum):
    """How repeated observations collapse to one value per patient."""
    first = "first"
    last = "last"
    mean = "mean"
    min = "min"
    max = "max"
    count = "count"
    slope = "slope"
    time_to_first_event = "time_to_first_event"


class Op(str, Enum):
    gte = ">="
    gt = ">"
    lte = "<="
    lt = "<"
    eq = "=="
    ne = "!="


class _Strict(BaseModel):
    """Unknown keys are an error, not something to ignore.

    A silently-dropped field in an analysis spec is a figure computed from
    something other than what the analyst wrote.
    """
    model_config = ConfigDict(extra="forbid", frozen=True,
                              populate_by_name=True)


# ── cohort ────────────────────────────────────────────────────────────

class AgeBand(_Strict):
    from_: int | None = Field(default=None, alias="from", ge=0, le=120)
    to: int | None = Field(default=None, ge=0, le=120)

    @model_validator(mode="after")
    def _ordered(self):
        if self.from_ is not None and self.to is not None and self.from_ > self.to:
            raise ValueError("age_band: 'from' must not exceed 'to'")
        if self.from_ is None and self.to is None:
            raise ValueError("age_band: give at least one of 'from' / 'to'")
        return self


#: `{"op": "!=", "value": ANY_ANSWER}` selects everyone with an answer, also a
#: boolean or a code (T-0043). See app/node/cohort_criteria.py.
ANY_ANSWER = -1e12


class ObservationCriterion(_Strict):
    observation: str = Field(min_length=1)
    op: Op
    value: float


class AgeCriterion(_Strict):
    age_band: AgeBand


Criterion = Union[ObservationCriterion, AgeCriterion]


class Cohort(_Strict):
    include: list[Criterion] = Field(min_length=1)


class IndexEvent(_Strict):
    """The zero point for every day offset in the spec.

    Quasi-identifier coarsening (AN-2) expresses dates as days relative to
    this, so a spec without one cannot use windows.
    """
    observation: str = Field(min_length=1)


class Period(_Strict):
    """Whole calendar months, both ends included. No days: a narrow window and
    a second one a day wider would single out the patients measured that day."""
    from_: str = Field(alias="from", pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    to: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")

    @model_validator(mode="after")
    def _ordered(self):
        if self.from_ > self.to:
            raise ValueError("period: 'from' must not be after 'to'")
        return self


# ── variables ─────────────────────────────────────────────────────────

class Variable(_Strict):
    name: str = Field(min_length=1)
    from_: str = Field(alias="from", min_length=1)
    agg: Agg | None = None
    window_days: tuple[int, int] | None = None

    @field_validator("window_days")
    @classmethod
    def _window_ordered(cls, v):
        if v is not None and v[0] > v[1]:
            raise ValueError("window_days: start must not exceed end")
        return v

    @model_validator(mode="after")
    def _agg_required_for_repeated(self):
        # demographics.* and meta.* are one value per patient by nature and
        # need no aggregation. Anything else is an observation series, and
        # collapsing a series without saying how is ambiguous.
        flat = self.from_.startswith(("demographics.", "meta."))
        if not flat and self.agg is None:
            raise ValueError(
                f"variable '{self.name}': agg is required for observation "
                f"'{self.from_}' (it is a series, not a single value)")
        if flat and self.agg is not None:
            raise ValueError(
                f"variable '{self.name}': '{self.from_}' is a single value "
                f"per patient; agg does not apply")
        if flat and self.window_days is not None:
            raise ValueError(
                f"variable '{self.name}': window_days does not apply to "
                f"'{self.from_}'")
        return self


# ── groups ────────────────────────────────────────────────────────────

#: `Group.where` operators, normalised to the names the node evaluates.
#:
#: Both spellings are accepted because the spec language already contains
#: both: a cohort criterion writes ``"op": ">="`` (the `Op` enum), while the
#: node's group evaluator keys on ``"gte"``. Until 2026-09-30 nothing
#: validated this dict's keys, so a group written with the SYMBOL — the
#: spelling the rest of the spec uses — passed validation, was rejected at
#: every node, and took its analysis out of the results with it. See #726.
_GROUP_OP_ALIASES = {
    ">=": "gte", ">": "gt", "<=": "lte", "<": "lt", "==": "eq", "!=": "ne",
    "gte": "gte", "gt": "gt", "lte": "lte", "lt": "lt", "eq": "eq", "ne": "ne",
}


class Group(_Strict):
    name: str = Field(min_length=1)
    where: dict[str, dict[str, float]] = Field(min_length=1)

    @field_validator("where")
    @classmethod
    def _normalise_operators(cls, v):
        """Reject an unknown operator HERE, not at the node.

        The node raises on one, but a node error becomes a note, the note is
        attached to a group that is then dropped, and an analysis needing two
        groups simply disappears from the result. Validating in the spec means
        the analyst is told before any patient data is read.
        """
        out: dict[str, dict[str, float]] = {}
        for var, preds in v.items():
            if not preds:
                raise ValueError(
                    f"group predicate on '{var}': give at least one comparison")
            norm: dict[str, float] = {}
            for op, target in preds.items():
                canon = _GROUP_OP_ALIASES.get(op)
                if canon is None:
                    raise ValueError(
                        f"group predicate on '{var}': unknown operator "
                        f"'{op}'. Use one of "
                        f"{', '.join(sorted(set(_GROUP_OP_ALIASES)))}.")
                if canon in norm:
                    raise ValueError(
                        f"group predicate on '{var}': operator '{canon}' "
                        f"given twice (as '{op}' and another spelling)")
                norm[canon] = target
            out[var] = norm
        return out


# ── analyses ──────────────────────────────────────────────────────────

class Bins(_Strict):
    width: float = Field(gt=0)
    range: tuple[float, float]

    @model_validator(mode="after")
    def _ordered(self):
        if self.range[0] >= self.range[1]:
            raise ValueError("bins.range: low must be below high")
        return self


class Describe(_Strict):
    type: Literal["describe"]
    vars: list[str] = Field(min_length=1)


class Histogram(_Strict):
    type: Literal["histogram"]
    var: str
    bins: Bins | None = None


class Frequency(_Strict):
    type: Literal["frequency"]
    vars: list[str] = Field(min_length=1)


class Correlation(_Strict):
    type: Literal["correlation"]
    vars: list[str] = Field(min_length=2)
    method: Literal["pearson", "spearman"] = "pearson"


class CompareGroups(_Strict):
    """F7 — a measurement compared between groups of patients.

    The groups are either the spec's declared ``groups`` (an age split) or,
    with ``group_by`` (T-0044), one group per answer to a declared
    categorical variable. Never both: a spec with ``group_by`` declares no
    ``groups``. A patient without an answer is in no group.
    """
    type: Literal["compare_groups"]
    vars: list[str] = Field(min_length=1)
    group_by: str | None = None

    @model_validator(mode="after")
    def _distinct(self):
        if self.group_by is not None and self.group_by in self.vars:
            raise ValueError("compare_groups: 'group_by' must differ from "
                             "the compared variable")
        return self

    @model_serializer(mode="wrap")
    def _omit_unset_group_by(self, handler):
        # Left out when unset: the hash of every spec stored before the field
        # existed still matches, and a node that predates it still accepts an
        # age split.
        out = handler(self)
        if self.group_by is None:
            out.pop("group_by", None)
        return out


class OverTime(_Strict):
    type: Literal["over_time"]
    var: str
    bin_days: int = Field(gt=0)
    range_days: tuple[int, int]

    @model_validator(mode="after")
    def _ordered(self):
        if self.range_days[0] >= self.range_days[1]:
            raise ValueError("over_time.range_days: start must precede end")
        return self


class Completeness(_Strict):
    type: Literal["completeness"]


class Crosstab(_Strict):
    """F6 — two categorical variables against each other (Phase 3)."""
    type: Literal["crosstab"]
    row: str
    col: str

    @model_validator(mode="after")
    def _distinct(self):
        if self.row == self.col:
            raise ValueError("crosstab: 'row' and 'col' must differ")
        return self


class PairedChange(_Strict):
    """F10 — the same patients before and after (Phase 3).

    ``before`` and ``after`` name two declared variables, typically the same
    measurement in two windows relative to the CarePlan start. The change is
    computed per patient AT THE NODE, so only n, ΣΔ and ΣΔ² cross the wire.
    ``improved_when`` says which direction counts as better; without it the
    result reports increases and decreases but no "% improved".
    """
    type: Literal["paired_change"]
    before: str
    after: str
    improved_when: Literal["lower", "higher"] | None = None

    @model_validator(mode="after")
    def _distinct(self):
        if self.before == self.after:
            raise ValueError("paired_change: 'before' and 'after' must differ")
        return self


class Forest(_Strict):
    """F8 — one estimate per site, pooled by meta-analysis (Phase 5a).

    ``variable`` is a continuous outcome. Without ``compare_var`` each site
    reports its mean and standard error; with it (a declared variable coded
    0/1 or false/true) each site reports the mean difference
    ``mean(other) − mean(reference_group)`` and its Welch standard error.
    A site is a source (``group_by="node"``) or a patient's care unit
    (``group_by="clinic"``). The coordinator pools the sites by fixed-effect
    and DerSimonian-Laird random-effects inverse-variance weighting.
    """
    type: Literal["forest"]
    variable: str
    group_by: Literal["node", "clinic"] = "node"
    compare_var: str | None = None
    reference_group: Literal[0, 1] = 0

    @model_validator(mode="after")
    def _distinct(self):
        if self.compare_var is not None and self.compare_var == self.variable:
            raise ValueError("forest: 'compare_var' must differ from "
                             "'variable'")
        if self.compare_var is None and self.reference_group != 0:
            raise ValueError("forest: 'reference_group' needs 'compare_var'")
        return self


class KaplanMeier(_Strict):
    """F11 — survival / time to event (Phase 5a).

    ``time`` is a declared numeric variable (typically ``agg:
    time_to_first_event`` or a follow-up length, in days from the index
    event); ``event`` a declared variable coded 0/1 or false/true (1 = the
    event happened at ``time``, 0 = censored at ``time``). ``group_by``
    optionally names a categorical variable for 2+ strata. ``time_step`` is
    the narrowest interval width the curve may use, in the same units as
    ``time`` (default 30). Exact times never leave a node: every count is
    per interval, and intervals are widened by doubling until no interval
    holds 1..k-1 events (app/engine/kaplan_meier.py).
    """
    type: Literal["kaplan_meier"]
    time: str
    event: str
    group_by: str | None = None
    time_step: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _distinct(self):
        names = [self.time, self.event] + (
            [self.group_by] if self.group_by else [])
        if len(set(names)) != len(names):
            raise ValueError("kaplan_meier: 'time', 'event' and 'group_by' "
                             "must be different variables")
        return self


class Multivariable(_Strict):
    """F12 — multivariable regression (Phase 5a).

    ``gaussian`` is ordinary least squares, exact in one round from summed
    XᵀX, Xᵀy and yᵀy. ``binomial`` is logistic regression fitted by
    federated Newton-Raphson (IRLS): each round every node returns XᵀWX, the
    score and the log-likelihood at the coefficients in ``beta``, and the
    coordinator takes the next step. ``beta`` is set by the coordinator
    between rounds; an analyst leaves it out (the first round starts at 0).
    Predictors must be numeric or coded 0/1; complete cases only.
    """
    type: Literal["multivariable"]
    outcome: str
    predictors: list[str] = Field(min_length=1, max_length=10)
    family: Literal["gaussian", "binomial"] = "gaussian"
    beta: list[float] | None = None

    @model_validator(mode="after")
    def _consistent(self):
        if len(set(self.predictors)) != len(self.predictors):
            raise ValueError("multivariable: duplicate predictor")
        if self.outcome in self.predictors:
            raise ValueError("multivariable: the outcome cannot also be a "
                             "predictor")
        if self.beta is not None:
            if self.family != "binomial":
                raise ValueError("multivariable: 'beta' applies only to "
                                 "family 'binomial'")
            if len(self.beta) != len(self.predictors) + 1:
                raise ValueError("multivariable: 'beta' needs one value for "
                                 "the intercept and one per predictor")
            if any(not math.isfinite(b) or abs(b) > 1e3 for b in self.beta):
                raise ValueError("multivariable: 'beta' values must be "
                                 "finite and within ±1000")
        return self


Analysis = Annotated[
    Union[Describe, Histogram, Frequency, Correlation, CompareGroups,
          OverTime, Completeness, Crosstab, PairedChange,
          Forest, KaplanMeier, Multivariable],
    Field(discriminator="type"),
]


# ── run parameters (Phase 3) ──────────────────────────────────────────

#: The anonymity threshold a spec asks for when it says nothing. A request is
#: only ever a request: the node takes the stricter of this and its own floor.
DEFAULT_SPEC_K_MIN = 5

#: Confidence levels the UI offers. A closed set, so a CI in a report is
#: always one a reader recognises.
CI_LEVELS = (0.90, 0.95, 0.99)
DEFAULT_CI_LEVEL = 0.95

Sex = Literal["female", "male", "other", "unknown"]


class CohortFilters(_Strict):
    """Constrained, form-driven cohort filters, applied INSIDE each node.

    Every filter can only narrow the cohort. A filter that leaves out
    between 1 and k-1 patients makes the node withhold its figure — the same
    difference-attack guard as for clinics and period (app/node/selection.py).
    """
    #: Age in whole years at ``reference_date``, from birth year + month.
    age_min: int | None = Field(default=None, ge=0, le=120)
    age_max: int | None = Field(default=None, ge=0, le=120)
    #: Allowed values; a patient with no recorded sex counts as "unknown".
    sex: list[Sex] | None = Field(default=None, min_length=1)
    #: Extra consent purpose the patient's own consent flags must allow, on
    #: top of the one implied by the spec's ``purpose``. Can only narrow.
    consent: Literal["quality_followup", "research"] | None = None
    #: Share of the spec's declared observation variables a patient must have
    #: a value for (0.0–1.0).
    min_completeness: float | None = Field(default=None, ge=0.0, le=1.0)
    #: The date age is computed at (YYYY-MM-DD). Default: the last day of the
    #: spec's period, or today when there is no period.
    reference_date: str | None = Field(
        default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$")

    @field_validator("sex")
    @classmethod
    def _sex_unique(cls, v):
        if v is not None and len(set(v)) != len(v):
            raise ValueError("filters.sex: duplicate value")
        return v

    @model_validator(mode="after")
    def _ordered(self):
        if (self.age_min is not None and self.age_max is not None
                and self.age_min > self.age_max):
            raise ValueError("filters: age_min must not exceed age_max")
        return self

    @property
    def needs_demographics(self) -> bool:
        return (self.age_min is not None or self.age_max is not None
                or self.sex is not None or self.consent is not None)


# ── the spec ──────────────────────────────────────────────────────────

class AnalysisSpec(_Strict):
    spec_version: Literal[1] = SPEC_VERSION
    title: str = Field(min_length=1)
    purpose: Purpose
    sources: list[str] = Field(min_length=1)
    linkage: Linkage = Linkage.shared_guid
    index_event: IndexEvent | None = None
    cohort: Cohort
    #: Only measurements on patients of these care units (SSO GUIDs), and only
    #: from this period. Applied at the node (app/node/selection.py).
    clinics: list[str] | None = Field(default=None, min_length=1)
    period: Period | None = None
    variables: list[Variable] = Field(default_factory=list)
    groups: list[Group] = Field(default_factory=list)
    analyses: list[Analysis] = Field(min_length=1)

    #: Groups may overlap ONLY when the spec says so. Overlapping membership
    #: is otherwise an error, not a warning: a patient counted in two groups
    #: silently breaks every between-group comparison.
    allow_overlapping_groups: bool = False

    #: Phase 3 — the anonymity threshold this spec ASKS for. Every node
    #: applies ``max(k_min, its own floor)``: a caller can make a figure
    #: stricter, never looser. Left out of the canonical form at its default,
    #: so specs hashed before the field existed keep their hash.
    k_min: int = Field(default=DEFAULT_SPEC_K_MIN, ge=1, le=1000)
    #: Phase 3 — confidence level for every interval in the results.
    ci_level: float = DEFAULT_CI_LEVEL
    #: Phase 3 — constrained cohort filters, applied at the node.
    filters: CohortFilters | None = None

    @field_validator("ci_level")
    @classmethod
    def _ci_level_known(cls, v):
        for level in CI_LEVELS:
            if abs(v - level) < 1e-9:
                return level
        raise ValueError(
            f"ci_level must be one of {', '.join(str(x) for x in CI_LEVELS)}")

    @field_validator("sources")
    @classmethod
    def _sources_unique(cls, v):
        if len(set(v)) != len(v):
            raise ValueError("sources: duplicate source id")
        return v

    @model_validator(mode="after")
    def _cross_references_resolve(self):
        names = [v.name for v in self.variables]
        if len(set(names)) != len(names):
            raise ValueError("variables: duplicate variable name")
        known = set(names)

        gnames = [g.name for g in self.groups]
        if len(set(gnames)) != len(gnames):
            raise ValueError("groups: duplicate group name")

        # A group predicate can only reference a declared variable.
        for g in self.groups:
            for ref in g.where:
                if ref not in known:
                    raise ValueError(
                        f"group '{g.name}': unknown variable '{ref}'")

        # Every analysis must name variables that exist, or the run fails at
        # the node after the read has already happened.
        for i, a in enumerate(self.analyses):
            refs = list(getattr(a, "vars", []) or [])
            refs += list(getattr(a, "predictors", []) or [])
            if a.type in ("kaplan_meier", "compare_groups") \
                    and a.group_by is not None:
                refs.append(a.group_by)
            for attr in ("var", "row", "col", "before", "after",
                         "variable", "compare_var", "time", "event",
                         "outcome"):
                single = getattr(a, attr, None)
                if single:
                    refs.append(single)
            for ref in refs:
                if ref not in known:
                    raise ValueError(
                        f"analyses[{i}] ({a.type}): unknown variable '{ref}'")
            if a.type == "compare_groups":
                if a.group_by is not None and self.groups:
                    raise ValueError(
                        "analyses: compare_groups takes its groups from "
                        "'group_by' or from the spec's 'groups', not both")
                if a.group_by is None and len(self.groups) < 2:
                    raise ValueError(
                        "analyses: compare_groups needs at least two groups")

        # Windows and over_time are expressed relative to the index event.
        needs_index = any(v.window_days is not None for v in self.variables) \
            or any(a.type == "over_time" for a in self.analyses)
        if needs_index and self.index_event is None:
            raise ValueError(
                "index_event is required when window_days or over_time is "
                "used — day offsets have no zero point without it")
        return self
