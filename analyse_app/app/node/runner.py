"""Executing a spec on a node (#648).

The order of operations here is the whole security argument, so it is written
out rather than implied:

    1. policy      — refuse a purpose or analysis this organisation forbids
    2. data_mode   — refuse live data unless deliberately enabled
    3. spärr       — drop blocked patients BEFORE any read
    4. read        — through the platform read service, purpose declared, so
                     the consent join runs and fails closed
    5a. coarsen    — quasi-identifiers narrowed. BEFORE projection, not
                     after, and #824 is the reason: the allowlist does not
                     name `effective_at`, so a projected record no longer
                     holds the field the coarsening reads. "Project then
                     coarsen" is only satisfiable if the step that PRODUCES
                     an allowlisted field (`day_offset`) runs first.
    5b. project    — allowlist, constructive. Still the last gate: it admits
                     only what it names, so a date that survived coarsening
                     cannot get past it.
    6b. cohort     — apply the spec's inclusion criteria (#696); the list the
                     node started from is a CANDIDATE list, not the cohort
    7. compute     — sufficient statistics only
    8. suppress    — node-side disclosure control before anything leaves
    9. audit       — locally, so the owning organisation can see its own data
                     being used

Every step before 7 can only REDUCE what is computed over. That ordering is
deliberate: an aggregate computed over a blocked patient has already used
their data, even if the number is discarded afterwards.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.engine import REGISTRY
from app.node.frame import build as build_frame, series
from app.privacy import (
    ProjectKey, build_allowlist, coarsen_rows, project, pseudonymise)
from app.privacy.disclosure import DisclosurePolicy
from app.privacy.hll import sketch_of
from app.spec import AnalysisSpec, Linkage

from . import cohort_criteria
from .selection import (
    WITHHELD, completeness_filter, consent_gate, demographic_filters, select)
from .policy import NodePolicy, PolicyError
from .reader import ConsentUnavailable, NodeReader


class NodeRefusal(PolicyError):
    """The node declines to run this spec. Carries a reason for the operator."""


@dataclass
class NodeRun:
    """What a node returns: partials, and an account of what it excluded."""
    node_id: str
    partials: list[dict[str, Any]] = field(default_factory=list)
    n_patients: int | str = 0        # WITHHELD when the count would tell
    excluded: dict[str, int] = field(default_factory=dict)
    may_pool: bool = True
    notes: list[str] = field(default_factory=list)
    #: Phase 3 — the threshold this node actually applied:
    #: max(spec / coordinator request, this node's floor).
    effective_k: int | None = None
    ci_level: float | None = None
    #: Phase 3 — HyperLogLog registers over the matched patients'
    #: federation tokens (never the tokens). Present only under
    #: `federation_sketch` linkage and only for >= effective_k patients.
    federation_sketch: dict[str, Any] | None = None

    def to_json(self) -> dict[str, Any]:
        out = {"node_id": self.node_id, "partials": self.partials,
               "n_patients": self.n_patients, "excluded": self.excluded,
               "may_pool": self.may_pool, "notes": list(self.notes)}
        if self.effective_k is not None:
            out["effective_k"] = self.effective_k
        if self.ci_level is not None:
            out["ci_level"] = self.ci_level
        if self.federation_sketch is not None:
            out["federation_sketch"] = self.federation_sketch
        return out


def check_data_mode(policy: NodePolicy, *, allow_live: bool = False) -> None:
    """Live data needs a deliberate act, and the act is logged upstream.

    Default-synthetic is the brief's requirement and the reason is blunt: it
    must not be possible to point this tool at real patients by forgetting
    a flag.
    """
    if policy.data_mode == "live" and not allow_live:
        raise NodeRefusal(
            f"node '{policy.node_id}' is configured for LIVE data; running "
            f"against it requires an explicit allow_live and is logged")


def run_spec(spec: AnalysisSpec, policy: NodePolicy, reader: NodeReader, *,
             project_key: ProjectKey, ips_base_url: str,
             ips_api_key: str | None = None,
             cohort: list[str], allow_live: bool = False,
             requested_disclosure: DisclosurePolicy | None = None,
             research_projects: tuple[str, ...] = ()) -> NodeRun:
    # 1 + 2 — refuse before touching anything
    policy.check(spec)
    check_data_mode(policy, allow_live=allow_live)

    run = NodeRun(node_id=policy.node_id, may_pool=policy.may_pool)
    # Phase 3: effective_k = max(spec's k, coordinator's request, this
    # node's floor). Every combination goes through `stricter_of`, so no
    # request — from the spec or from the wire — can lower the floor.
    disclosure = policy.disclosure(requested_disclosure).stricter_of(
        DisclosurePolicy.requested(spec.k_min))
    run.effective_k = disclosure.k_min
    run.ci_level = spec.ci_level
    k = disclosure.k_min

    # 3 — spärr, before the read
    blocked = reader.excluded_by_spärr(
        cohort, ips_base_url,
        source_clinic_id=policy.source_clinic_id,
        ips_api_key=ips_api_key)
    eligible = [g for g in cohort if g not in blocked]
    if blocked:
        run.excluded["blocked"] = len(blocked)

    if not eligible:
        run.notes.append(
            "No patient in this cohort could be read at this source: every "
            "one of them has blocked it. Loosening the cohort criteria will "
            "not change that.")
        return run

    # 3b — Phase 3: each patient's OWN consent block, before the observation
    # read, so an opted-out patient's measurements are never read at all.
    # Read only when something needs it: cohort filters, a federation sketch,
    # or a node policy that enforces local consent flags on every run.
    extended = (spec.filters is not None
                or spec.linkage == Linkage.federation_sketch
                or policy.local_consent_flags)
    demographics: dict[str, dict] = {}
    if extended:
        demographics = reader.read_demographics(
            purpose=spec.purpose.value, patient_guids=eligible,
            research_projects=research_projects, extended=True)
        allowed, refused = consent_gate(
            eligible, demographics, spec.purpose.value,
            spec.filters.consent if spec.filters else None)
        if refused:
            run.excluded["consent_flags"] = refused
            eligible = [g for g in eligible if g in allowed]
        if not eligible:
            run.notes.append(
                "No patient in this cohort could be used at this source: "
                "their own consent settings do not allow this purpose.")
            return run

    # 4 — read, purpose declared so the consent join runs; 503 propagates
    rows = reader.read_observations(
        purpose=spec.purpose.value, patient_guids=eligible,
        research_projects=research_projects,
        with_clinic=spec.clinics is not None or _needs_clinic(spec))

    # The CDR returned fewer patients than were asked for. WHY it did is not
    # knowable from here, and the key says so rather than guessing.
    #
    # It used to be recorded as `excluded["consent"]`. The CDR does apply the
    # consent join to what it returns (#422), so consent is one cause — but a
    # patient with no observation of the requested concept is withheld by
    # exactly the same silence. Observed on a real cdr2 run 2026-10-14: a
    # source holding nothing for a cohort reported eight consent exclusions
    # that had not happened. A consent exclusion count is precisely the kind
    # of number that gets quoted, so it must not include absences.
    # 4b — DEMOGRAPHICS, from the same CDR and under the same purpose
    # (2026-11-20). Until this step existed nothing filled `demographics.*`
    # on a real node, so every spec reading sex reported it "(missing)" for
    # every patient. Read only when the spec asks for it: a field nobody
    # analyses is not read.
    if not extended and any(v.from_.startswith("demographics.")
                            for v in spec.variables):
        demographics = reader.read_demographics(
            purpose=spec.purpose.value, patient_guids=eligible,
            research_projects=research_projects)

    seen = {r.get("patient_guid") for r in rows if r.get("patient_guid")}
    not_returned = len(set(eligible) - seen)
    if not_returned:
        run.excluded["not_returned"] = not_returned

    # 4b' — Phase 3: age and sex filters, over the patients this source
    # actually holds rows for. Same guard as clinics and period below.
    if spec.filters is not None and spec.filters.needs_demographics:
        keep, _, safe = demographic_filters(seen, demographics, spec, k)
        if not safe:
            run.n_patients = WITHHELD
            run.notes.append(
                "The chosen age or sex filter leaves out so few patients that "
                "their values could be worked out by comparing with a wider "
                "question, so this source gives no figure.")
            return run
        rows = [r for r in rows if r.get("patient_guid") in keep]
        if seen and not keep:
            run.notes.append("No patient at this source matches the chosen "
                             "age or sex.")
            return run

    # 4c — the chosen clinics and period. Here, while a row still has its date.
    had_rows = bool(rows)
    rows, safe = select(rows, spec, disclosure)
    if not safe:
        run.n_patients = WITHHELD
        run.notes.append(
            "The chosen clinics or period leave out so few patients that "
            "their values could be worked out by comparing with a wider "
            "question, so this source gives no figure.")
        return run
    if had_rows and not rows:
        run.notes.append("This source has no such measurement for the chosen "
                         "clinics and period.")
        return run

    # 5a — COARSEN. #824: this step was in the docstring above and in no
    # code. Rows arrive from the CDR carrying `effectiveDateTime`, a raw
    # calendar date, and every longitudinal analysis reads `day_offset`
    # instead — so without this, `_in_window` excluded every row and a trend
    # over 90 days of real data computed over nothing, silently.
    #
    # The zero point is the spec's own `index_event` — the patient's first
    # observation of that concept. #824 recorded that field as not existing;
    # it does, and `AnalysisSpec` already REFUSES a spec that uses
    # `window_days` or `over_time` without one. `privacy/coarsen.py` records
    # why it is per patient (the analyst holds the concept, not the date, so
    # there is no inverse) and what happens to a patient who has no
    # observation of it: no zero point, so their rows stay undated rather
    # than being aligned to something else and pooled as though they were
    # not.
    rows, undated = coarsen_rows(
        rows,
        index_concept=(spec.index_event.observation
                       if spec.index_event else None))
    if undated:
        # Not an exclusion — an undated row still counts toward a mean or a
        # frequency, it just cannot be placed on a time axis. Reported so a
        # flat trend is distinguishable from an undated one.
        #
        # Deliberately WITHOUT the count. `coordinator/merge.py` shows node
        # notes verbatim, which bypasses the disclosure pass that guards the
        # figures, and its own audit note says every emittable note is
        # structural with the single exception of a GROUP count the analyst
        # declared. An observation count is derived from the data: at a
        # source holding one patient it is that patient's observation count,
        # published around k_min rather than through it.
        run.notes.append(
            "Some observations at this source carry no usable date, so they "
            "are absent from any time-based result while still counting in "
            "the rest.")

    # 5a' — attach demographics AFTER coarsening, so a patient-level fact is
    # never counted as an undated observation. Only patients with observation
    # rows get them: every cohort criterion names an observation, so a patient
    # with demographics alone could never be a member, and inventing a row
    # for them would move them from `not_returned` into a cohort exclusion
    # that did not happen.
    if demographics:
        # The consent block and the federation token gate and deduplicate
        # here; they are not analysis fields and are not attached.
        shown = {g: {k_: v for k_, v in d.items()
                     if k_ not in ("consent_flags", "federation_token")}
                 for g, d in demographics.items()}
        rows = [dict(r, demographics=shown[r["patient_guid"]])
                if r.get("patient_guid") in shown else r
                for r in rows]

    # 5b — pseudonymise, then project. Pseudonym first, so the raw guid is
    # gone before a record is built rather than being carried and dropped.
    allowlist = build_allowlist(spec)
    projected = []
    token_of: dict[str, str] = {}
    # Phase 5a (F8 by clinic): each patient's care unit, kept HERE at the
    # node. It is not projected; the forest engine receives a label per
    # patient (never the GUID) and publishes only per-clinic aggregates.
    clinic_votes: dict[str, dict[str, int]] = {}
    for r in rows:
        guid = r.get("patient_guid")
        if not guid:
            continue
        enriched = dict(r)
        enriched["pid"] = pseudonymise(guid, project_key)
        if r.get("clinic"):
            votes = clinic_votes.setdefault(enriched["pid"], {})
            votes[r["clinic"]] = votes.get(r["clinic"], 0) + 1
        tok = (demographics.get(guid) or {}).get("federation_token")
        if tok:
            token_of[enriched["pid"]] = tok
        enriched["source"] = policy.node_id
        projected.append(project(enriched, allowlist))

    # 6b — COHORT. Until #696 the spec's inclusion criteria were read by
    # nothing on this path, so a figure came back labelled with a criterion
    # that had never been applied — a wider population than was asked about,
    # reported under the analyst's question. The candidate list the node
    # started from is exactly that: candidates.
    projected, excluded_by_cohort = cohort_criteria.apply(projected, spec)
    if excluded_by_cohort:
        run.excluded["cohort"] = excluded_by_cohort

    run.n_patients = len({p["pid"] for p in projected if p.get("pid")})

    if not projected:
        # Name the gate that actually emptied it. This used to say "meets the
        # cohort criteria" unconditionally, which is the WRONG sentence
        # whenever the cohort was emptied by consent or by spärr instead —
        # and it is the one sentence a researcher acts on, by going and
        # loosening criteria that were never the problem. Observed on a real
        # run against cdr2 2026-10-14: 8 of 8 patients excluded by consent,
        # reported as nobody meeting the criteria.
        if excluded_by_cohort:
            run.notes.append(
                "No patient at this source meets the cohort criteria.")
        elif run.excluded.get("not_returned"):
            run.notes.append(
                "This source returned nothing for any patient in the cohort "
                "— either it holds no such observations, or the consent gate "
                "withheld them. Loosening the cohort criteria will not "
                "change that.")
        else:
            run.notes.append(
                "No patient at this source meets the cohort criteria.")
        return run

    # 7 + 8 — compute, then suppress before anything leaves
    # #715: the engines take WIDE per-patient records; the CDR returns LONG
    # observation rows. Nothing bridged the two, so every analysis computed
    # over every observation regardless of which variable it named.
    frame = build_frame(projected, spec)

    # Phase 3 — minimum completeness, over the wide frame (it is a property
    # of a patient's whole record, not of any one row).
    frame, dropped, safe = completeness_filter(frame, spec, k)
    if not safe:
        run.n_patients = WITHHELD
        run.notes.append(
            "The chosen minimum completeness leaves out so few patients that "
            "their values could be worked out by comparing with a wider "
            "question, so this source gives no figure.")
        return run
    if dropped:
        kept_pids = {rec["pid"] for rec in frame}
        projected = [p for p in projected if p.get("pid") in kept_pids]
        run.n_patients = len(kept_pids)
        if not frame:
            run.notes.append("No patient at this source meets the chosen "
                             "minimum completeness.")
            return run

    # Phase 3 — the federation sketch (travelling patients, plan §2).
    if spec.linkage == Linkage.federation_sketch:
        _attach_sketch(run, frame, token_of, k)

    clinic_of = _clinic_of(clinic_votes)
    for index, analysis in enumerate(spec.analyses):
        module = REGISTRY.get(analysis.type)
        if module is None:
            run.notes.append(
                f"'{analysis.type}' is not implemented at this node, so it is "
                f"not in these results.")
            continue
        try:
            partial = _dispatch(module, analysis, frame, projected, spec,
                                policy, disclosure,
                                clinic_of=clinic_of)
        except DispatchError as e:
            run.notes.append(str(e))
            continue
        if partial is None:
            # A missing number with no explanation is worse than an error:
            # the researcher cannot tell a suppressed result from one that was
            # never computed. Before #715 this branch was a bare skip.
            run.notes.append(
                f"'{analysis.type}' produced no result at this source.")
            continue
        # Which analysis this answers, so the coordinator never pools two
        # analyses of the same type (two `describe`s over different
        # variables were merged into one figure until 2026-11-20).
        partial.analysis_index = index
        run.partials.append(partial.to_json())

    if not policy.may_pool:
        run.notes.append(
            f"'{policy.node_id}' does not permit its rows to be pooled; its "
            f"figures may only be shown for this source.")
    return run


def _attach_sketch(run: NodeRun, frame: list[dict],
                   token_of: dict[str, str], k: int) -> None:
    """Attach a HyperLogLog sketch of the cohort's federation tokens.

    Only when it describes at least k patients, and only when every patient
    in the cohort has a token or at least k do not: the coordinator adds the
    untokened patients to the estimate as distinct, and a count of 1..k-1
    patients without a token would be a small count published around k.
    """
    pids = {rec["pid"] for rec in frame if rec.get("pid")}
    tokens = {token_of[p] for p in pids if p in token_of}
    untokened = len(pids) - len({p for p in pids if p in token_of})
    if len(tokens) < k or 0 < untokened < k:
        run.notes.append(
            "Too few patients at this source carry a federation token to "
            "estimate overlap with other sources safely, so no sketch was "
            "sent.")
        return
    sketch = sketch_of(tokens).to_json()
    sketch["untokened"] = untokened
    run.federation_sketch = sketch


class DispatchError(RuntimeError):
    """This analysis cannot be computed here, and the reason is reportable."""


def _values(frame, name):
    return [r.get(name) for r in frame]


def _needs_clinic(spec) -> bool:
    """Phase 5a: a forest plot by clinic needs each row's care unit."""
    return any(a.type == "forest" and a.group_by == "clinic"
               for a in spec.analyses)


def _clinic_of(votes: dict[str, dict[str, int]]) -> dict[str, str]:
    """One care unit per patient: the one most of their rows name (ties to
    the first in sort order, so every node decides the same way)."""
    return {pid: sorted(v.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
            for pid, v in votes.items() if v}


def _dispatch(module, analysis, frame, rows, spec, policy: NodePolicy,
              disclosure: DisclosurePolicy, *,
              clinic_of: dict[str, str] | None = None):
    """Call one analysis type's `local`.

    `frame` is one wide record per patient; `rows` are the long observation
    rows, needed only by over_time. Every branch selects BY VARIABLE — the
    absence of that was #715.
    """
    kind = analysis.type

    if kind == "describe":
        # One Partial per analysis, so a multi-variable describe reports the
        # first named variable; the spec's own shape is one value list.
        return module.local(_values(frame, analysis.vars[0]),
                            source=policy.node_id, k_min=disclosure.k_min)

    if kind == "frequency":
        return module.local(_values(frame, analysis.vars[0]),
                            source=policy.node_id)

    if kind == "correlation":
        cols = {name: _values(frame, name) for name in analysis.vars}
        return module.local(cols, source=policy.node_id,
                            method=analysis.method, k_min=disclosure.k_min,
                            order=list(analysis.vars))

    if kind == "crosstab":
        return module.local(_values(frame, analysis.row),
                            _values(frame, analysis.col),
                            source=policy.node_id)

    if kind == "paired_change":
        return module.local(_values(frame, analysis.before),
                            _values(frame, analysis.after),
                            source=policy.node_id,
                            improved_when=analysis.improved_when)

    if kind == "forest":
        sites = None
        if analysis.group_by == "clinic":
            if not clinic_of:
                raise DispatchError(
                    "'forest' by clinic needs each measurement's care unit, "
                    "and this source does not state one.")
            from app.engine.forest import clinic_label
            sites = [clinic_label(clinic_of[r["pid"]], spec.clinics)
                     if r.get("pid") in clinic_of else None for r in frame]
        return module.local(
            _values(frame, analysis.variable), source=policy.node_id,
            k_min=disclosure.k_min,
            compare=(_values(frame, analysis.compare_var)
                     if analysis.compare_var else None),
            reference_group=analysis.reference_group, sites=sites,
            group_by=analysis.group_by)

    if kind == "kaplan_meier":
        try:
            return module.local(
                _values(frame, analysis.time), _values(frame, analysis.event),
                strata=(_values(frame, analysis.group_by)
                        if analysis.group_by else None),
                time_step=analysis.time_step, k_min=disclosure.k_min,
                source=policy.node_id)
        except ValueError as e:
            raise DispatchError(f"'kaplan_meier' cannot be computed at this "
                                f"source: {e}.") from e

    if kind == "multivariable":
        try:
            return module.local(
                _values(frame, analysis.outcome),
                [_values(frame, p) for p in analysis.predictors],
                names=analysis.predictors, family=analysis.family,
                beta=analysis.beta, k_min=disclosure.k_min,
                source=policy.node_id)
        except ValueError as e:
            raise DispatchError(f"'multivariable' cannot be computed at "
                                f"this source: {e}.") from e

    if kind == "histogram":
        bins = analysis.bins
        if bins is None:
            return None                    # needs the coordinator's first pass
        from app.engine.histogram import edges_from
        edges = edges_from(bins.range[0], bins.range[1], bins.width)
        return module.local(_values(frame, analysis.var), edges,
                            source=policy.node_id)

    if kind == "completeness":
        names = [v.name for v in spec.variables]
        return module.local(frame, names, source=policy.node_id)

    if kind == "compare_groups" and analysis.group_by is not None:
        groups = _answer_groups(frame, analysis.group_by, analysis.vars[0])
        if not groups:
            # Without any count: a single-answer source still returns its
            # partial so federated pooling across sources stays unbiased;
            # compare_groups.finalize suppresses the comparison if fewer than
            # two groups exist after pooling (or per-source in _safe_by_source).
            raise DispatchError(
                "'compare_groups' has no answers to the grouping question at "
                "this source, so it is not in the comparison.")
        return module.local(groups, source=policy.node_id,
                            k_min=disclosure.k_min, by_answer=True)

    if kind == "compare_groups":
        groups = _group_values(frame, spec, analysis.vars[0])
        if len(groups) < 2:
            raise DispatchError(
                f"'compare_groups' needs at least two groups with members at "
                f"this source; {len(groups)} had any.")
        return module.local(groups, source=policy.node_id,
                            k_min=disclosure.k_min)

    if kind == "over_time":
        var = _variable(spec, analysis.var)
        points = series(rows, var)
        if not points:
            # `series` drops a row for three different reasons: wrong
            # concept, outside the variable's window, or undated. Naming only
            # the last one was accurate while #824 left every row undated and
            # is misleading now that it does not.
            raise DispatchError(
                f"'over_time' has no observations of '{analysis.var}' that "
                f"can be placed on a time axis at this source, so there is "
                f"nothing to plot.")
        return module.local(points, bin_days=analysis.bin_days,
                            range_days=analysis.range_days,
                            source=policy.node_id)

    return None


def _variable(spec, name):
    for v in spec.variables:
        if v.name == name:
            return v
    raise DispatchError(f"variable '{name}' is not declared in this spec.")


_GROUP_OPS = {
    "gte": lambda a, b: a >= b, "gt": lambda a, b: a > b,
    "lte": lambda a, b: a <= b, "lt": lambda a, b: a < b,
    "eq": lambda a, b: a == b, "ne": lambda a, b: a != b,
}


def _answer_groups(frame, group_by: str, var_name: str) -> dict[str, list]:
    """One group per answer to ``group_by`` (T-0044).

    The frame holds one answer per patient, so the groups are disjoint. Labels
    are the cross-table's, so 1 and 1.0 from two sources are one group. A
    patient without an answer is in no group.
    """
    from app.engine.crosstab import _label
    out: dict[str, list] = {}
    for rec in frame:
        label = _label(rec.get(group_by))
        if label is None or not label.strip():
            continue
        out.setdefault(label, []).append(rec.get(var_name))
    return out


def _group_values(frame, spec, var_name):
    """`Group.where` is {variable: {op: value}} over the wide frame.

    A record missing any variable the predicate names is NOT a member. Absence
    is not a failed comparison — treating None as "did not match" would
    silently move every incompletely-recorded patient into the other group.
    """
    out: dict[str, list] = {}
    for group in spec.groups:
        members = []
        for rec in frame:
            ok = True
            for field, pred in group.where.items():
                val = rec.get(field)
                if val is None:
                    ok = False
                    break
                for op, target in pred.items():
                    fn = _GROUP_OPS.get(op)
                    if fn is None:
                        raise DispatchError(
                            f"group '{group.name}' uses an unknown operator "
                            f"'{op}'.")
                    try:
                        if not fn(float(val), float(target)):
                            ok = False
                            break
                    except (TypeError, ValueError):
                        ok = False
                        break
                if not ok:
                    break
            if ok:
                members.append(rec.get(var_name))
        if members:
            out[group.name] = members
    return out
