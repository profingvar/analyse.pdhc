"""Researcher workspace API — platform-plan execution §4.3 + §4.6.

Cohorts are defined via a JSON predicate (filter object) and resolved
against the federation. Resolution stages:

  1. ``POST /api/cohort`` — accept the predicate, compute member set,
     persist a CohortDefinition row, return the cohort_id + n.
  2. ``GET  /api/cohort`` — list past cohorts owned by the caller.
  3. ``GET  /api/cohort/<id>/variable/<canonical>/histogram``
                                  — federated $stats merge.
  4. ``GET  /api/cohort/<id>/variable/<canonical>/boxplot?group_by=...``
                                  — DISABLED (410), DEBT-35.
  5. ``GET  /api/cohort/<id>/scatter?x=&y=&max=`` — DISABLED (410), DEBT-35.
  6. ``GET  /api/cohort/<id>/trend?canonical=&window=`` — time-trend
                                  with IQR bands.
  7. ``GET  /api/cohort/<id>/export?format=csv&variables=`` — DISABLED
                                  (410), DEBT-35.

DEBT-35 (Martin, 2026-12-29): boxplot, scatter and export return row-level
values (per-patient points, raw CSV rows, min/max of groups of any size) and
so bypass the k=5 small-cell suppression the federated engine applies. They
are disabled, not repaired; what is needed will be rebuilt on the federated
k=5 engine (``/analysis``). Their bodies are left in place, unreachable, as
reference for that rebuild.

Cohorts are owner-scoped: a caller sees and reads only cohorts whose
``owner_label`` is their own; an SU admin sees all.
"""
from __future__ import annotations

import csv
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from functools import wraps

from flask import (
    Blueprint, Response, abort, current_app, g, jsonify, request, stream_with_context,
)

from app.auth import research_project_guids, scope_org_guids
from app.models import db, Cohort, AnalyseAudit
from app.services.audit import audit_read
from app.services.ips_client import IpsUnreachable, _default_client as _ips_client
from app.analyse.cohort import CohortFilter, intersect_patient_sets, to_predicate_searches
from app.analyse.federation import (
    CdrRegistry,
    concat_series,
    fanout,
    merge_histograms,
)
from app.analyse.aggregations import aggregate_per_cdr_results
from app.analyse import measure_counts
from app.analyse.concept_display import fill_displays as _fill_concept_displays
from app.services.role_guards import researcher_required
from app import disclosure as _disclosure


bp = Blueprint("researcher_api", __name__, url_prefix="/api")


def legacy_row_level_disabled(view):
    """DEBT-35: refuse a legacy row-level endpoint with 410 Gone.

    Outermost decorator on purpose: nothing behind it runs — no cohort load,
    no consent call, no CDR fan-out, no audit row for a read that did not
    happen."""
    @wraps(view)
    def _gone(*args, **kwargs):
        return jsonify({
            "error": "gone",
            "message": (
                "This legacy row-level endpoint is disabled because it "
                "bypassed k=5 small-cell suppression (DEBT-35). Use the "
                "federated analysis at /analysis."),
        }), 410
    return _gone


# ---------------------------------------------------------------------------
# Per-app singletons
# ---------------------------------------------------------------------------

def _registry() -> CdrRegistry:
    if not hasattr(current_app, "_cdr_registry"):
        current_app._cdr_registry = CdrRegistry.for_group_analysis(current_app.config)
    return current_app._cdr_registry


def _auth_headers() -> dict:
    blob = getattr(g, "access_blob", None) or {}
    if isinstance(blob, dict):
        is_admin = bool(blob.get("is_su_admin"))
        # M0 #415: Zone-1 scope from affiliations[] (dual-read fallback to
        # organization_ids) — same derivation as nurse.py / app.auth.
        org_ids = scope_org_guids(blob)
    else:
        is_admin = bool(getattr(blob, "is_su_admin", False))
        org_ids = getattr(blob, "organization_ids", None) or []
    return {
        "is_admin": is_admin,
        "org_guids": ",".join(str(g) for g in (org_ids or [])),
    }


# ---------------------------------------------------------------------------
# Cohort store — Phase-4.5 (2026-04-28).
#
# Backed by Postgres ``cohort`` table (migration c0h0r70428aa).
# Replaced an in-process dict that was per-gunicorn-worker; the new
# DB-backed store is visible across workers and survives restarts.
# Read paths return a normalised dict mirroring the old shape so the
# rest of the routes don't need to change.
# ---------------------------------------------------------------------------


def _row_to_dict(row: Cohort) -> dict:
    """Normalise a Cohort row to the shape the rest of researcher.py
    expects (`id`, `filter`, `members`, `n`, `created_at`, `owner_blob`)."""
    return {
        "id": row.guid,
        "filter": row.filter or {},
        "members": list(row.members or []),
        "n": int(row.n or 0),
        "created_at": (row.created_at.isoformat() if row.created_at else None),
        "owner_blob": row.owner_label,
    }


def _resolve_members(filt: CohortFilter) -> tuple[set[str], dict]:
    """Run the predicate searches across the federation, intersect the
    returned patient-id sets, and return (members, fanout_summary)."""
    auth = _auth_headers()
    per_predicate_sets: list[set[str]] = []
    summary = {"predicates": []}
    for resource_type, params in to_predicate_searches(filt):
        # #825: the demographic predicate is answered by ips, which owns the
        # patient registry. The clinical predicates (Condition,
        # MedicationStatement) still fan out to the CDRs, which do hold those.
        if resource_type == "Patient":
            # ips unreachable -> 503, fail closed. Same direction as the
            # consent filter below and as the node's spärr check: a cohort
            # must never silently become "everyone" because a sibling is
            # down. 503 and not an unhandled 500, because a caller cannot
            # tell a 500 from the service being down — the exact confusion
            # that made #730 look like a sibling outage.
            try:
                ids = _ips_client().search_patients(
                    age_min=filt.age_min, age_max=filt.age_max, sex=filt.sex,
                    # Rule 24 travels with the question. An admin sends None
                    # ("no scoping"); everyone else sends their own
                    # organisations, and an empty list matches NOBODY rather
                    # than everybody.
                    organisation_guids=(
                        None if auth.get("is_admin")
                        else [g for g in (auth.get("org_guids") or "").split(",") if g]),
                )
            except IpsUnreachable as e:
                current_app.logger.error("patient registry unavailable: %s", e)
                abort(503, description=(
                    "the patient registry (eps.pdhc) is unavailable, so this "
                    "cohort cannot be resolved — it fails closed rather than "
                    "matching everyone"))
            per_predicate_sets.append(ids)
            summary["predicates"].append({
                # #1022: the registry is eps.pdhc now. Nothing reads this
                # label back (it is returned, never stored or matched), so
                # there is no reader that must also accept "ips.pdhc".
                "resource_type": "Patient", "source": "eps.pdhc",
                "params": {k: v for k, v in params.items()
                           if k not in ("_count",)},
                "matched": len(ids),
            })
            continue

        resp = fanout(
            _registry(),
            method="GET",
            path=f"api/v1/fhir/{resource_type}",
            cdr_ids=filt.cdr_ids or None,
            params=params,
            org_guids_header=auth["org_guids"],
            is_admin_header=auth["is_admin"],
        )
        ids: set[str] = set()
        for r in resp.results:
            if not r.ok or not isinstance(r.body, dict):
                continue
            for entry in r.body.get("entry") or []:
                res = entry.get("resource") or {}
                if resource_type == "Patient":
                    if res.get("id"):
                        ids.add(res["id"])
                else:
                    ref = (res.get("subject") or {}).get("reference", "")
                    if "/" in ref:
                        ids.add(ref.rsplit("/", 1)[-1])
        per_predicate_sets.append(ids)
        summary["predicates"].append({
            "resource_type": resource_type,
            "params": params,
            "n_matched": len(ids),
            "fanout_mode": resp.mode,
        })
    members = intersect_patient_sets(per_predicate_sets) if per_predicate_sets else set()
    members, consent_summary = _apply_research_consent(members)
    summary["consent"] = consent_summary
    members, sparr_summary = _apply_sparr(members)
    summary["sparr"] = sparr_summary
    return members, summary


def _apply_sparr(members: set[str]) -> tuple[set[str], dict]:
    """Drop patients with an active spärr, BEFORE anything is aggregated.

    This path had no spärr check at all. It lived only in `app/node/runner.py`,
    and no node is deployed (`ANALYSE_ROLE=coordinator`), so the researcher
    workspace — the only path actually in use — read across sources without
    ever asking whether a patient had blocked them. Harmless only for as long
    as no spärr exists anywhere, which is a property of today's DATA, not of
    the code.

    The operator's stated policy is "if there is no spärr, an admin with
    analysis privilege may run the analysis". That is right, and it requires
    the absence to be CHECKED rather than assumed — otherwise the first
    registered block is read straight through.

    `blocks/metadata` is the correct predicate here: it is relationship-free
    (any authenticated caller), returns only a count, and leaks nothing about
    WHICH sources are blocked. A cohort statistic reads across sources, so any
    active block excludes the patient — the conservative reading, and the one
    that matches "no spärr" meaning "none at all".

    Fails CLOSED per patient: `patient_has_block` returns None when ips could
    not answer, and None excludes. An aggregate computed over a blocked
    patient has used their data even if the number is later discarded.
    """
    if not members:
        return members, {"checked": 0, "excluded": 0, "unanswered": 0}

    client = _ips_client()
    guids = sorted(members)

    def _one(guid: str):
        return guid, client.patient_has_block(guid)

    blocked, unanswered = set(), 0
    # Bounded, like the node's spärr fan-out. An unbounded pool against a
    # sibling is a denial of service with extra steps.
    with ThreadPoolExecutor(max_workers=min(8, len(guids))) as pool:
        for guid, verdict in pool.map(_one, guids):
            if verdict is None:
                unanswered += 1
                blocked.add(guid)
            elif verdict:
                blocked.add(guid)

    return members - blocked, {
        "checked": len(guids),
        "excluded": len(blocked),
        "unanswered": unanswered,
    }


#: The purpose this workspace declares to ips.
#:
#: `statistics`, not `research`, and the distinction is not cosmetic.
#: `evaluate_patient` treats BOTH as EHDS secondary purposes, so an
#: `ehds_opt_out` patient is excluded either way. The ONLY thing `research`
#: adds is a per-project consent intersection: the patient's
#: `consented_research_projects` must overlap the READER's affiliation
#: projects.
#:
#: Declaring `research` here was therefore claiming something this workspace
#: does not do. It is not project-bound research against a named protocol; it
#: is an admin with analysis-segment privilege running a cohort statistic. And
#: because the platform has ZERO rows in sso's `research_projects`, the
#: intersection could never be non-empty — every cohort came back empty with
#: `no_research_consent`, for every user, with no way to configure around it.
#:
#: A genuine project-bound read should declare `research` and take the
#: consent join. That belongs to the path that knows it is doing research,
#: not to this one, which does not.
COHORT_PURPOSE = "statistics"


def _apply_research_consent(members: set[str]) -> tuple[set[str], dict]:
    """EHDS opt-out (and, for a research purpose, the per-project consent
    join) — #415/#422.

    Every cohort member set passes through ips's analysis-filter before it is
    persisted or aggregated — ips owns the consent flags (D1 #404), so the
    verdict is never computed locally. ips unreachable → 503, fail closed: no
    verdict, no read.

    See COHORT_PURPOSE for why this declares `statistics`.
    """
    if not members:
        return members, {"checked": 0, "excluded": 0, "reasons": {}}
    blob = getattr(g, "access_blob", None) or {}
    projects = research_project_guids(blob) if isinstance(blob, dict) else []
    try:
        verdict = _ips_client().analysis_filter(
            sorted(members), COHORT_PURPOSE, projects)
    except IpsUnreachable as e:
        current_app.logger.error("analysis-filter unavailable: %s", e)
        abort(503, description=(
            "consent filter (eps.pdhc) unavailable — secondary-use reads "
            "fail closed"))
    allowed = set(verdict["allowed"])
    reasons: dict[str, int] = {}
    for ex in verdict["excluded"]:
        reason = (ex or {}).get("reason", "unknown")
        reasons[reason] = reasons.get(reason, 0) + 1
    return members & allowed, {
        "checked": len(members),
        "excluded": len(members) - len(members & allowed),
        "reasons": reasons,
    }


# ---------------------------------------------------------------------------
# GET /api/inventory — what data is actually available, PER CDR
# ---------------------------------------------------------------------------

@bp.get("/inventory")
@researcher_required
@audit_read
def inventory():
    """Per-CDR row counts, so the landing page can say what is there.

    The federated ``/api/v1/stats`` endpoint pools every CDR into one total,
    which is the right answer for a monitor and the wrong one for a researcher:
    a cohort is resolved ACROSS sources, so "which source holds what" is the
    first thing you need before writing a predicate. Same fan-out, unpooled.

    A CDR that does not answer is reported as unreachable rather than omitted
    or counted as zero. An inventory that silently drops a source would make a
    cohort look smaller than it is for a reason nobody could see.
    """
    from app.analyse.concept_display import fill_displays
    from app.analyse.federation import NON_FEDERATED_CDRS
    configured = {ep.cdr_id for ep in _registry().all}
    # Sources the platform HAS but this coordinator does not federate, reported
    # by name with the reason. Omitting them is what made the first version of
    # this page misleading: a reader could not tell a CDR that does not exist
    # from one that is deliberately out of scope, and the excluded one holds the
    # real multi-organisation data.
    excluded = [{"cdr_id": k, "reason": v}
                for k, v in sorted(NON_FEDERATED_CDRS.items())
                if k not in configured]

    registry = _registry()
    if not registry.all:
        return jsonify({"cdrs": [], "excluded": excluded,
                        "totals": {}, "mode": "empty"}), 200

    response = fanout(registry, method="GET", path="/api/v1/stats", params=None)
    by_id = {r.cdr_id: r for r in response.results}

    # #756: `observations` is the live per-type count and the key cdr_6 has
    # always returned; `health_observations` counts a legacy table that is empty
    # on every CDR. Reading only the latter showed 0 observations for every
    # source beside a concept list totalling millions. Prefer the real one, fall
    # back for a CDR not yet redeployed.
    keys = ("patients", "observations", "fhir_resources",
            "openehr_compositions")
    FALLBACK = {"observations": "health_observations"}
    cdrs, totals = [], {k: 0 for k in keys}
    for ep in registry.all:
        r = by_id.get(ep.cdr_id)
        ok = bool(r and r.ok and r.body)
        row = {"cdr_id": ep.cdr_id, "reachable": ok}
        for k in keys:
            v = (r.body.get(k) if ok else None)
            if v is None and ok and k in FALLBACK:
                v = r.body.get(FALLBACK[k])
            v = int(v) if isinstance(v, (int, float)) else None
            row[k] = v
            if v:
                totals[k] += v
        cdrs.append(row)

    responded = sum(1 for c in cdrs if c["reachable"])

    # WHAT a researcher can ask about, not just how much there is (#733). The
    # landing page could show counts per source and not one concept name, which
    # left a predicate to be written blind.
    #
    # Merged as a UNION keyed on code_canonical, never summed into one blob: a
    # concept held by three CDRs should read as present in three. Same reasoning
    # as the unpooled counts above.
    concepts: dict[str, dict] = {}
    try:
        cr = fanout(registry, method="GET", path="/api/v1/concept-inventory",
                    params=None)
        for r in cr.results:
            if not r.ok or not r.body:
                continue
            for c in (r.body.get("concepts") or []):
                key = c.get("code_canonical")
                if not key:
                    continue
                e = concepts.setdefault(key, {
                    "code_canonical": key, "display": c.get("display"),
                    "binding": c.get("binding"),
                    "concept_guid": c.get("concept_guid"),
                    "code_system_name": c.get("code_system_name"),
                    "code": c.get("code"),
                    "held_by": [], "observations": 0, "units": {}})
                e["held_by"].append(r.cdr_id)
                e["observations"] += int(c.get("observations") or 0)
                e["display"] = e["display"] or c.get("display")
                # How a code is BOUND decides whether it can be asked about at
                # all, so it has to survive the merge. cdr1 holds Path-B
                # concept GUIDs and cdr2/cdr3 hold termbank LOINC URIs; a
                # merged list that dropped the distinction would show two kinds
                # of code as one and leave the researcher unable to tell which
                # vocabulary a predicate is written against.
                e["binding"] = e["binding"] or c.get("binding")
                for f in ("concept_guid", "code_system_name", "code"):
                    e[f] = e[f] or c.get(f)
                for u, n in (c.get("units") or {}).items():
                    e["units"][u] = e["units"].get(u, 0) + int(n)
                # Patient counts are NOT summed. They arrive already k-floored
                # per CDR, and adding floored values across sources produces a
                # number that is neither the truth nor a floor.
    except Exception:                      # noqa: BLE001 — a CDR without the
        concepts = {}                      # endpoint must not break the page

    concept_list = sorted(concepts.values(), key=lambda c: -c["observations"])

    # #758: give the plan-bound concepts their names. cdr1 resolves its own but
    # is not federated here (#712), and cdr_6 holds no plan client — so without
    # this its 21 concepts render as bare GUIDs. Cosmetic and fail-open: if
    # plan.pdhc is unreachable the list keeps its GUIDs rather than the page
    # failing.
    fill_displays(concept_list, current_app.config.get("PLAN_BASE_URL") or "")
    for c in concept_list:
        c["held_by"] = sorted(set(c["held_by"]))
        if len(c["units"]) > 1:
            # Two spellings for one concept's unit is a data-integrity defect
            # the platform could not previously see at all.
            c["unit_disagreement"] = True

    return jsonify({
        "cdrs": cdrs,
        "concepts": concept_list,
        "excluded": excluded,
        "totals": totals,
        "cdrs_total": len(cdrs),
        "cdrs_responded": responded,
        "mode": ("complete" if responded == len(cdrs)
                 else "degraded" if responded else "error"),
    }), 200


# ---------------------------------------------------------------------------
# POST /api/cohort  — define a cohort, return id + count
# ---------------------------------------------------------------------------

def _min_measures(body: dict) -> int:
    try:
        return max(0, int(body.get("min_measures") or 0))
    except (TypeError, ValueError):
        abort(400, description="min_measures must be a whole number")


def _measure_counts(cdr_ids) -> tuple[dict, list[dict]]:
    """Per-patient, per-concept measurement counts from the chosen CDRs (all
    when none are chosen). See app.analyse.measure_counts."""
    auth = _auth_headers()
    resp = fanout(
        _registry(),
        method="GET",
        path="api/v1/fhir/Observation",
        cdr_ids=cdr_ids or None,
        params={"_pdhc_counts": "patient,code",
                "_count": str(measure_counts.ROW_PAGE)},
        org_guids_header=auth["org_guids"],
        is_admin_header=auth["is_admin"],
        timeout=60,
    )
    return measure_counts.collect(resp.results)


# ---------------------------------------------------------------------------
# POST /api/cohort/preview — who would be in it, and what is measured
# ---------------------------------------------------------------------------

@bp.post("/cohort/preview")
@researcher_required
@audit_read
def preview_cohort():
    """Resolve the cohort WITHOUT saving it and show, per candidate patient,
    how many measurements of each concept the chosen CDRs hold.

    `min_measures` (default 0 = include all) marks who a define would keep.
    Nothing here is k-floored: it lists pseudonymous patient GUIDs, the same
    level as the cohort's CSV export, to the same researcher_required caller."""
    body = request.get_json(silent=True) or {}
    filt = CohortFilter.from_dict(body)
    min_measures = _min_measures(body)
    members, summary = _resolve_members(filt)
    counts, sources = _measure_counts(filt.cdr_ids)
    out = measure_counts.summarise(members, counts, min_measures)
    _fill_concept_displays(out["concepts"], current_app.config.get("PLAN_BASE_URL") or "")
    out["sources"] = sources
    out["consent"] = summary.get("consent")
    out["sparr"] = summary.get("sparr")
    return jsonify(out), 200


@bp.post("/cohort")
@researcher_required
@audit_read
def define_cohort():
    body = request.get_json(silent=True) or {}
    filt = CohortFilter.from_dict(body)
    members, summary = _resolve_members(filt)
    # Minimum measures per patient, counted in the chosen CDRs (2026-11-18).
    # 0, the default, keeps everyone and asks no CDR anything.
    min_measures = _min_measures(body)
    if min_measures > 0:
        counts, sources = _measure_counts(filt.cdr_ids)
        before = len(members)
        members = measure_counts.keep(members, counts, min_measures)
        summary["min_measures"] = {"min": min_measures, "before": before,
                                   "after": len(members), "sources": sources}
    members_list = list(members)
    row = Cohort(
        guid=str(uuid.uuid4()),
        filter=body,
        members=members_list,
        n=len(members_list),
        owner_label=_owner_label(),
    )
    db.session.add(row)
    db.session.commit()
    return jsonify({
        "cohort_id": row.guid,
        "n": row.n,
        "summary": summary,
    }), 201


@bp.get("/cohort")
@researcher_required
@audit_read
def list_cohorts():
    query = db.session.query(Cohort)
    if not _caller_is_admin():
        owner = _owner_label()
        if owner == "anonymous":
            return jsonify({"cohorts": [], "n": 0})
        query = query.filter(Cohort.owner_label == owner)
    rows = (
        query
        .order_by(Cohort.created_at.desc())
        .limit(200)
        .all()
    )
    out = [{
        "cohort_id": r.guid,
        "n": r.n,
        "filter": r.filter,
        "created_at": (r.created_at.isoformat() if r.created_at else None),
    } for r in rows]
    return jsonify({"cohorts": out, "n": len(out)})


def _get_cohort_or_404(cohort_id: str) -> dict:
    """Load a cohort and re-apply the research-consent verdict (#415).

    Members were consent-filtered at define time, but a consent revoked
    AFTER definition must bite on every later aggregate read too — so the
    stored member list passes through ips's analysis-filter again here.
    The stored row is not rewritten (the definition is an audit artefact);
    only the in-request view shrinks."""
    row = db.session.query(Cohort).filter_by(guid=cohort_id).one_or_none()
    # Another researcher's cohort is reported as absent, not as forbidden, so
    # a guessed id does not confirm that the cohort exists (DEBT-35).
    if row is None or not _may_read_cohort(row):
        abort(404, description="cohort not found")
    cohort = _row_to_dict(row)
    consented, consent_summary = _apply_research_consent(set(cohort["members"]))
    cohort["members"] = list(consented)
    cohort["n"] = len(consented)
    cohort["consent"] = consent_summary
    return cohort


def _caller_is_admin() -> bool:
    blob = getattr(g, "access_blob", None) or {}
    if isinstance(blob, dict):
        return bool(blob.get("is_su_admin"))
    return bool(getattr(blob, "is_su_admin", False))


def _may_read_cohort(row: Cohort) -> bool:
    """Owner or SU admin. A row with no owner is readable by admins only."""
    if _caller_is_admin():
        return True
    owner = _owner_label()
    return bool(row.owner_label) and owner != "anonymous" \
        and row.owner_label == owner


def _owner_label() -> str:
    blob = getattr(g, "access_blob", None) or {}
    if isinstance(blob, dict):
        return blob.get("user_guid") or blob.get("email") or "anonymous"
    return getattr(blob, "user_guid", "") or getattr(blob, "email", "") or "anonymous"


def _subject_guid(obs: dict) -> str:
    ref = (obs.get("subject") or {}).get("reference", "")
    return ref.rsplit("/", 1)[-1] if "/" in ref else ref


def _only_members(results, members: set[str]):
    """Per-CDR fanout results with each Bundle cut down to the cohort's
    members (2026-11-18). A result that is not ok, or not a Bundle, passes
    through unchanged so the merger still reports it."""
    import dataclasses
    out = []
    for r in results or []:
        body = getattr(r, "body", None)
        if getattr(r, "ok", False) and isinstance(body, dict) \
                and body.get("resourceType") == "Bundle":
            kept = [e for e in body.get("entry") or []
                    if _subject_guid(e.get("resource") or {}) in members]
            r = dataclasses.replace(r, body={**body, "entry": kept, "total": len(kept)})
        out.append(r)
    return out


# ---------------------------------------------------------------------------
# Variable / histogram / boxplot / scatter / trend
# ---------------------------------------------------------------------------

@bp.get("/cohort/<cohort_id>/variable/<path:canonical>/histogram")
@researcher_required
@audit_read
def cohort_histogram(cohort_id: str, canonical: str):
    cohort = _get_cohort_or_404(cohort_id)
    auth = _auth_headers()
    code_arg = _normalise_canonical(canonical)
    buckets = max(1, min(int(request.args.get("buckets", "20")), 100))
    cdr_filter = (cohort["filter"].get("cdr_ids") or [])

    # Phase 3 of the CDR1/Analyse split (ticket #289). Previously this
    # called cdr1's Observation/$stats which used Postgres
    # percentile_cont; that route is now gone. We fetch raw matching
    # Observations from each CDR and run compute_stats locally before
    # merging across CDRs.
    raw = fanout(
        _registry(),
        method="GET",
        path="api/v1/fhir/Observation",
        cdr_ids=cdr_filter or None,
        params={"code": code_arg, "_count": "10000"},
        org_guids_header=auth["org_guids"],
        is_admin_header=auth["is_admin"],
    )
    # Only the cohort's members count (2026-11-18; before, every patient
    # the caller could read was in the histogram).
    per_cdr_params = aggregate_per_cdr_results(
        _only_members(raw.results, set(cohort["members"])),
        kind="stats", buckets=buckets)
    merged = merge_histograms(per_cdr_params, buckets=buckets)
    return jsonify({
        "cohort_id": cohort_id,
        "canonical": canonical,
        "fanout_mode": raw.mode,
        "succeeded_cdrs": raw.succeeded,
        "failed_cdrs": raw.failed,
        **merged,
    })


@bp.get("/cohort/<cohort_id>/variable/<path:canonical>/boxplot")
@legacy_row_level_disabled
@researcher_required
@audit_read
def cohort_boxplot(cohort_id: str, canonical: str):
    """Stratified boxplot: returns per-group summary (n, p25/p50/p75,
    min, max) for the chosen ``group_by``."""
    cohort = _get_cohort_or_404(cohort_id)
    group_by = request.args.get("group_by", "region")
    auth = _auth_headers()
    code_arg = _normalise_canonical(canonical)
    cdr_filter = (cohort["filter"].get("cdr_ids") or [])

    # Pull the raw observations across the federation; group on the dashboard side.
    resp = fanout(
        _registry(),
        method="GET",
        path="api/v1/fhir/Observation",
        cdr_ids=cdr_filter or None,
        params={"code": code_arg, "_count": "5000"},
        org_guids_header=auth["org_guids"],
        is_admin_header=auth["is_admin"],
    )
    rows = concat_series(resp.results)
    members = set(cohort["members"])
    by_group: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        ref = (r.get("subject") or {}).get("reference", "")
        pat_guid = ref.rsplit("/", 1)[-1] if "/" in ref else ref
        if pat_guid not in members:
            continue
        val = (r.get("valueQuantity") or {}).get("value")
        if val is None:
            continue
        if group_by == "region":
            label = r.get("_region_label") or r.get("_cdr_id") or "unknown"
        elif group_by == "cdr":
            label = r.get("_cdr_id") or "unknown"
        else:
            label = "all"
        by_group[label].append(float(val))

    summary = []
    for label, vals in by_group.items():
        vals_sorted = sorted(vals)
        if not vals_sorted:
            continue
        from app.analyse.federation import _percentile  # reuse
        summary.append({
            "group": label,
            "n": len(vals_sorted),
            "min": vals_sorted[0],
            "max": vals_sorted[-1],
            "p25": _percentile(vals_sorted, 25),
            "p50": _percentile(vals_sorted, 50),
            "p75": _percentile(vals_sorted, 75),
        })
    return jsonify({
        "cohort_id": cohort_id,
        "canonical": canonical,
        "group_by": group_by,
        "groups": summary,
    })


@bp.get("/cohort/<cohort_id>/scatter")
@legacy_row_level_disabled
@researcher_required
@audit_read
def cohort_scatter(cohort_id: str):
    cohort = _get_cohort_or_404(cohort_id)
    x = request.args.get("x")
    y = request.args.get("y")
    cap = min(int(request.args.get("max", "5000")), 10000)
    if not x or not y:
        abort(400, description="x and y are required")
    members = set(cohort["members"])
    points = _paired_observations(cohort, x, y, members)
    truncated = len(points) > cap
    if truncated:
        # Stride sample to keep distribution coverage.
        stride = max(1, len(points) // cap)
        points = points[::stride][:cap]
    return jsonify({
        "cohort_id": cohort_id,
        "x": x, "y": y,
        "n": len(points),
        "truncated": truncated,
        "points": points,
    })


@bp.get("/cohort/<cohort_id>/trend")
@researcher_required
@audit_read
def cohort_trend(cohort_id: str):
    """Returns per-month mean/p25/p50/p75 for a single canonical."""
    cohort = _get_cohort_or_404(cohort_id)
    canonical = request.args.get("canonical")
    if not canonical:
        abort(400, description="canonical is required")
    window_days = int(request.args.get("window", "365"))
    since = (datetime.now(timezone.utc) - timedelta(days=window_days)).isoformat()
    auth = _auth_headers()
    cdr_filter = (cohort["filter"].get("cdr_ids") or [])
    resp = fanout(
        _registry(),
        method="GET",
        path="api/v1/fhir/Observation",
        cdr_ids=cdr_filter or None,
        params={
            "code": _normalise_canonical(canonical),
            "date": f"ge{since}",
            "_count": "10000",
        },
        org_guids_header=auth["org_guids"],
        is_admin_header=auth["is_admin"],
    )
    rows = concat_series(resp.results)
    members = set(cohort["members"])

    by_month: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        ref = (r.get("subject") or {}).get("reference", "")
        pat_guid = ref.rsplit("/", 1)[-1] if "/" in ref else ref
        if pat_guid not in members:
            continue
        eff = r.get("effectiveDateTime") or ""
        val = (r.get("valueQuantity") or {}).get("value")
        if not eff or val is None:
            continue
        month = eff[:7]  # YYYY-MM
        by_month[month].append(float(val))

    from app.analyse.federation import _percentile
    series = []
    for month in sorted(by_month.keys()):
        vals = sorted(by_month[month])
        series.append({
            "month": month,
            "n": len(vals),
            "p25": _percentile(vals, 25),
            "p50": _percentile(vals, 50),
            "p75": _percentile(vals, 75),
        })
    return jsonify({
        "cohort_id": cohort_id,
        "canonical": canonical,
        "window_days": window_days,
        "series": series,
    })


# ---------------------------------------------------------------------------
# CSV export (§4.6)
# ---------------------------------------------------------------------------

@bp.get("/cohort/<cohort_id>/export")
@legacy_row_level_disabled
@researcher_required
@audit_read
def cohort_export(cohort_id: str):
    cohort = _get_cohort_or_404(cohort_id)
    fmt = request.args.get("format", "csv")
    if fmt != "csv":
        abort(400, description="only csv export supported in this build")
    variables = (request.args.get("variables") or "").split(",")
    variables = [v.strip() for v in variables if v.strip()]
    if not variables:
        abort(400, description="variables list is required")

    auth = _auth_headers()
    members = set(cohort["members"])
    cdr_filter = (cohort["filter"].get("cdr_ids") or [])
    export_id = str(uuid.uuid4())

    app_obj = current_app._get_current_object()

    @stream_with_context
    def _stream():
        # #1058: what each patient was given, so every patient in the file
        # gets one disclosure. `sent` hashes what actually left, so the
        # AuditEvent carries the file's sha256.
        per_patient: dict[str, dict] = {}
        digest = hashlib.sha256()
        state = {"row_count": 0, "complete": False}

        def _out(chunk: str) -> str:
            digest.update(chunk.encode("utf-8"))
            return chunk

        try:
            yield from _rows(per_patient, state, _out)
            state["complete"] = True
        finally:
            # Also on a client disconnect or a mid-stream failure: rows that
            # already left are still disclosed (#1058 "every export").
            _record_export_audit(
                export_id=export_id,
                cohort_id=cohort_id,
                variables=variables,
                row_count=state["row_count"],
                per_patient=per_patient,
                sha256=digest.hexdigest(),
                complete=state["complete"],
            )
            _disclosure.send_after_commit(app_obj, export_id)

    def _rows(per_patient, state, _out):
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([
            "patient_guid", "org_guid", "canonical",
            "source_code", "effective_at", "value", "unit", "sim_run_id",
        ])
        yield _out(buf.getvalue())
        buf.seek(0); buf.truncate()

        row_count = 0
        for canonical in variables:
            resp = fanout(
                _registry(),
                method="GET",
                path="api/v1/fhir/Observation",
                cdr_ids=cdr_filter or None,
                params={"code": _normalise_canonical(canonical), "_count": "10000"},
                org_guids_header=auth["org_guids"],
                is_admin_header=auth["is_admin"],
            )
            rows = concat_series(resp.results)
            for r in rows:
                pat_guid = _subject_guid(r)
                # Members only (2026-11-18; see _paired_observations).
                if not pat_guid or pat_guid not in members:
                    continue
                org = _extract_org(r)
                source_code = _extract_source_code(r)
                eff = r.get("effectiveDateTime")
                vq = r.get("valueQuantity") or {}
                sim_run_id = _extract_sim_run_id(r)
                writer.writerow([
                    pat_guid, org, canonical, source_code, eff,
                    vq.get("value"), vq.get("unit"), sim_run_id,
                ])
                row_count += 1
                state["row_count"] = row_count
                pp = per_patient.setdefault(pat_guid, {"count": 0, "refs": []})
                pp["count"] += 1
                ref = _version_ref(r)
                if ref:
                    pp["refs"].append(ref)
                if row_count % 100 == 0:
                    yield _out(buf.getvalue())
                    buf.seek(0); buf.truncate()
        # Flush trailing rows.
        if buf.getvalue():
            yield _out(buf.getvalue())

        # The receipt (and its disclosures) is written by _stream's finally,
        # after the last chunk, so row_count is final.

    headers = {
        "Content-Disposition": f'attachment; filename="cohort-{cohort_id[:8]}-{export_id[:8]}.csv"',
        "Content-Type": "text/csv; charset=utf-8",
        "X-Export-Id": export_id,
    }
    # @audit_read row records the cohort denominator at request entry;
    # _record_export_audit() inside the stream writes a second row
    # (route='research_export') with the actual streamed row count.
    g._audit_n_rows = len(members)
    return Response(_stream(), headers=headers)


def _version_ref(r: dict) -> str | None:
    """``Observation/<id>/_history/<v>`` when the CDR gave a version, else
    ``Observation/<id>``; None when the row has no id."""
    rid = r.get("id")
    if not rid:
        return None
    vid = (r.get("meta") or {}).get("versionId")
    rtype = r.get("resourceType") or "Observation"
    return f"{rtype}/{rid}/_history/{vid}" if vid else f"{rtype}/{rid}"


def _record_export_audit(*, export_id: str, cohort_id: str,
                         variables: list[str], row_count: int,
                         per_patient: dict | None = None,
                         sha256: str | None = None,
                         complete: bool = True) -> None:
    """Write one ``AnalyseAudit`` row capturing the completed export.

    Ticket #214. Migrated from a process-local file log
    (``results/export_audit.log``) to the dashboard_audit table so
    operator review tooling has a single source of truth. The row is
    distinct from the request-entry audit row written by the
    ``@audit_read`` decorator on /api/cohort/<id>/export — that one
    captures the route call with ``n_rows_returned = len(members)``
    (cohort denominator); this one captures the export receipt with
    the *actual* streamed row count and the export metadata.

    #1058: in the SAME commit, one ``disclosure_outbox`` row per patient in
    the file — so a receipt never exists without its disclosures, and a
    disclosure never exists for an export that was rolled back.
    """
    blob = getattr(g, "access_blob", None) or {}
    if isinstance(blob, dict):
        user = blob.get("user_guid") or blob.get("email") or "anonymous"
        org_ids = list(blob.get("organization_ids") or [])
        session_id = blob.get("session_id")
    else:
        user = (getattr(blob, "user_guid", None)
                or getattr(blob, "email", None) or "anonymous")
        org_ids = list(getattr(blob, "organization_ids", None) or [])
        session_id = getattr(blob, "session_id", None)
    at = datetime.now(timezone.utc)
    try:
        row = AnalyseAudit(
            user_guid=user,
            user_org_guids=org_ids,
            route="research_export",
            patient_guid=None,
            n_rows_returned=int(row_count),
            response_status=200,
            session_id=session_id,
            payload_snapshot={
                "export_id": export_id,
                "cohort_id": cohort_id,
                "variables": list(variables),
                "at": at.isoformat(),
                "n_patients": len(per_patient or {}),
                "sha256": sha256,
                "complete": bool(complete),
            },
        )
        db.session.add(row)
        recipient = user if user != "anonymous" else None
        for pat_guid, pp in sorted((per_patient or {}).items()):
            event = _disclosure.build_audit_event(
                export_id=export_id, patient_guid=pat_guid, recorded=at,
                recipient_user=recipient,
                description=(f"analyse.pdhc research CSV export {export_id} of "
                             f"cohort {cohort_id}: {pp['count']} observation "
                             f"row(s) for this patient, variables "
                             f"{', '.join(variables)}"),
                count=pp["count"], sha256=sha256,
                references=pp.get("refs") or (),
                extra_details={"complete": bool(complete)},
            )
            _disclosure.enqueue(db.session, export_id=export_id,
                                patient_guid=pat_guid, event=event)
        db.session.commit()
    except Exception as exc:  # noqa: BLE001
        try:
            db.session.rollback()
        except Exception:
            pass
        try:
            current_app.logger.warning(
                "research_export audit write failed: %s", exc,
            )
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _normalise_canonical(canonical: str) -> str:
    """Accept either ``url/.../<code>`` or ``<system>|<code>`` form."""
    if "|" in canonical:
        return canonical
    parts = canonical.rsplit("/", 1)
    if len(parts) == 2:
        return f"{parts[0]}|{parts[1]}"
    return canonical


def _paired_observations(cohort: dict, x_canonical: str, y_canonical: str,
                          members: set[str]) -> list[dict]:
    """Pull every (x, y) pair where the same Patient has both
    Observations. Uses each patient's latest x and latest y.

    Only the cohort's ``members`` count. (Until 2026-11-18 this was
    lenient because Patient ids and subject references once lived in
    different uuid namespaces; they now agree — the live cohort preview
    matches members against subject references.)
    """
    auth = _auth_headers()
    cdr_filter = (cohort["filter"].get("cdr_ids") or [])
    out: list[dict] = []
    x_resp = fanout(_registry(), method="GET",
                    path="api/v1/fhir/Observation",
                    cdr_ids=cdr_filter or None,
                    params={"code": _normalise_canonical(x_canonical), "_count": "10000"},
                    org_guids_header=auth["org_guids"],
                    is_admin_header=auth["is_admin"])
    y_resp = fanout(_registry(), method="GET",
                    path="api/v1/fhir/Observation",
                    cdr_ids=cdr_filter or None,
                    params={"code": _normalise_canonical(y_canonical), "_count": "10000"},
                    org_guids_header=auth["org_guids"],
                    is_admin_header=auth["is_admin"])
    x_rows = concat_series(x_resp.results)
    y_rows = concat_series(y_resp.results)

    # Group by patient → latest value, members only.
    def _latest(rows):
        latest_by_pat: dict[str, dict] = {}
        for r in rows:
            pat_guid = _subject_guid(r)
            if not pat_guid or pat_guid not in members:
                continue
            eff = r.get("effectiveDateTime") or ""
            cur = latest_by_pat.get(pat_guid)
            if cur is None or eff > (cur.get("effectiveDateTime") or ""):
                latest_by_pat[pat_guid] = r
        return latest_by_pat

    x_latest = _latest(x_rows)
    y_latest = _latest(y_rows)
    common = set(x_latest) & set(y_latest)
    for pat_guid in common:
        xv = (x_latest[pat_guid].get("valueQuantity") or {}).get("value")
        yv = (y_latest[pat_guid].get("valueQuantity") or {}).get("value")
        if xv is None or yv is None:
            continue
        out.append({
            "patient_guid": pat_guid,
            "x": xv, "y": yv,
            "cdr_id": x_latest[pat_guid].get("_cdr_id"),
            "region": x_latest[pat_guid].get("_region_label"),
        })
    return out


def _extract_org(r: dict) -> str | None:
    sec = ((r.get("meta") or {}).get("security") or [])
    for s in sec:
        if s.get("code") == "org_guid":
            return s.get("display")
    return None


def _extract_sim_run_id(r: dict) -> str | None:
    tags = ((r.get("meta") or {}).get("tag") or [])
    for t in tags:
        sys_uri = t.get("system") or ""
        if sys_uri.endswith("/run"):
            return t.get("code")
    return None


def _extract_source_code(r: dict) -> str | None:
    """Return the second coding (the original foreign code, preserved
    by the CDR's canonicalisation chain)."""
    codings = ((r.get("code") or {}).get("coding") or [])
    if len(codings) >= 2:
        c = codings[1]
        return f"{c.get('system','')}|{c.get('code','')}"
    return None


# ---------------------------------------------------------------------------
# One-off migration: results/export_audit.log -> dashboard_audit (#214)
# ---------------------------------------------------------------------------

def register_export_audit_cli(app) -> None:
    """Adds ``flask migrate-export-audit-log`` to the app.

    Reads the file at ``EXPORT_AUDIT_LOG`` (one JSON object per line,
    written by the pre-#214 file-based audit) and inserts one
    AnalyseAudit row per entry with route='research_export'.
    Idempotent: skips entries whose ``export_id`` already exists in
    dashboard_audit.payload_snapshot.
    """
    import click as _click

    @app.cli.command("migrate-export-audit-log")
    @_click.option(
        "--log-path", default=None,
        help="Defaults to app.config['EXPORT_AUDIT_LOG'].",
    )
    @_click.option("--dry-run", is_flag=True)
    def migrate_export_audit_log(log_path, dry_run):
        from flask import current_app as _ca
        from sqlalchemy import cast, String
        path = log_path or _ca.config.get(
            "EXPORT_AUDIT_LOG", "results/export_audit.log",
        )
        try:
            fh = open(path, "r")
        except OSError as exc:
            _click.echo(f"no log to migrate at {path}: {exc}")
            return

        # Pre-fetch existing export_ids so we are idempotent.
        existing = set()
        rows = (
            db.session.query(AnalyseAudit.payload_snapshot)
            .filter(AnalyseAudit.route == "research_export")
            .all()
        )
        for (snap,) in rows:
            if isinstance(snap, dict) and snap.get("export_id"):
                existing.add(snap["export_id"])

        added = skipped = malformed = 0
        with fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except (TypeError, ValueError):
                    malformed += 1
                    continue
                export_id = entry.get("export_id")
                if not export_id:
                    malformed += 1
                    continue
                if export_id in existing:
                    skipped += 1
                    continue
                row = AnalyseAudit(
                    user_guid=entry.get("user"),
                    user_org_guids=[],
                    route="research_export",
                    patient_guid=None,
                    n_rows_returned=entry.get("row_count"),
                    response_status=200,
                    session_id=None,
                    payload_snapshot={
                        "export_id": export_id,
                        "cohort_id": entry.get("cohort_id"),
                        "variables": entry.get("variables") or [],
                        "at": entry.get("at"),
                        "migrated_from_file": True,
                    },
                )
                if not dry_run:
                    db.session.add(row)
                existing.add(export_id)
                added += 1
        if not dry_run:
            db.session.commit()
        _click.echo(
            f"migrate-export-audit-log: added={added} "
            f"skipped={skipped} malformed={malformed} "
            f"{'(dry-run, no commit)' if dry_run else ''}"
        )
