"""Synthetic multi-source environment (#653).

What this gives you: N sources, each with its own policy and its own slice of
a synthetic population, driven through the REAL node code path — policy check,
spärr, read, pseudonymise, project, coarsen, compute, suppress — and merged by
the REAL coordinator. Only the transport is substituted.

What it does NOT give you: containerised CDRs. See the note at the bottom of
this module and the ticket; that is deployment work, not a fixture.

Synthetic identity rules (the brief, §0): no names, no addresses, no
valid-looking personnummer. Patients are ``TEST-P00001``-style ids, which the
AN-7 scanner deliberately flags, so this data can never be mistaken for real
in an output.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from app.node import NodePolicy
from app.privacy import ProjectKey

#: Deliberately unmistakable. The scanner flags TEST- ids on sight, so
#: synthetic data reaching a real output is caught rather than blending in.
PATIENT_PREFIX = "TEST-P"

#: A fixed, obviously-synthetic epoch. Fixed so a harness run is reproducible
#: from its seed, including the day offsets.
_START = datetime(2026, 1, 1)


@dataclass
class SynthSource:
    node_id: str
    rows: list[dict[str, Any]]
    policy: NodePolicy
    blocked: set[str] = field(default_factory=set)

    def reader(self):
        return _SynthReader(self.rows, self.blocked)


class _SynthReader:
    """Stands in for NodeReader. Same surface, no network."""

    def __init__(self, rows, blocked):
        self.rows = rows
        self.blocked = set(blocked)
        self.asked_for: list[str] | None = None

    def excluded_by_spärr(self, guids, ips_base_url, **kw):
        # **kw absorbs source_clinic_id / ips_api_key (#717). A synthetic
        # reader has no ips to ask; it blocks nobody by construction.
        return {g for g in guids if g in self.blocked}

    def read_observations(self, *, purpose, patient_guids,
                          with_clinic=False, **kw):
        self.asked_for = sorted(patient_guids)
        wanted = set(patient_guids)
        # Like a real CDR, the clinic comes only when it is asked for.
        return [r if with_clinic else
                {k: v for k, v in r.items() if k != "clinic"}
                for r in self.rows if r["patient_guid"] in wanted]

    def read_demographics(self, *, purpose, patient_guids, **kw):
        """The synthetic rows carry `demographics` inline; a real CDR serves
        them as a Patient resource (NodeReader.read_demographics)."""
        wanted = set(patient_guids)
        out = {}
        for r in self.rows:
            g = r["patient_guid"]
            if g in wanted and g not in out and r.get("demographics"):
                out[g] = dict(r["demographics"])
        return out


#: A synthetic patient's own consent block: everything allowed, nothing
#: blocked. Present so cohort filters and `federation_sketch` exercise the
#: node's fail-closed consent gate the same way a v1.0 CDR record does.
_CONSENT_ALL = {"sparr_active": False, "opt_out_secondary_use": False,
                "quality_followup": True, "research": True}


def _token(source_index: int, patient_index: int) -> str:
    """Obviously synthetic, and not shaped like a GUID or a personnummer."""
    return f"synthtok-{source_index:02d}-{patient_index:05d}"


def _policy(node_id: str, **over) -> NodePolicy:
    text = (f"node_id: {node_id}\n"
            f"cdr_base_url: http://127.0.0.1:9046\n"
            f"permitted_purposes: [statistics, quality_registry, research]\n"
            f"k_min: {over.get('k_min', 5)}\n"
            f"may_pool: {'true' if over.get('may_pool', True) else 'false'}\n")
    return NodePolicy.load(text, is_text=True)


def build(*, nodes: int = 3, patients: int = 2000, seed: int = 0,
          blocked_fraction: float = 0.02,
          obs_per_patient: tuple[int, int] = (1, 12),
          concept: str = "x",
          **policy_over) -> list[SynthSource]:
    """N sources holding disjoint slices of one synthetic population."""
    rnd = random.Random(seed)
    # A SEPARATE stream for the dates. Drawing them from `rnd` would shift
    # every subsequent value, and several suites pin populations tuned to
    # this seed (the 4/4/2 k_min split in test_analysis_surface, for one) —
    # so adding a date would silently re-roll every cohort.
    dates = random.Random(seed ^ 0x5A17)
    # Phase 4: birth year/month for the age filter, from a stream of its own
    # for the same reason as `dates` above.
    births = random.Random(seed ^ 0xB127)
    sources: list[SynthSource] = []
    per = max(1, patients // nodes)

    for i in range(nodes):
        rows: list[dict[str, Any]] = []
        ids = [f"{PATIENT_PREFIX}{i:02d}{j:05d}" for j in range(per)]
        for j, pid in enumerate(ids):
            # A per-patient level plus noise, so a mean is meaningful and an
            # SD is not degenerate.
            level = rnd.gauss(10, 3)
            # #824: every row used to carry `effective_at: None`, so the
            # harness drove the whole node path with an undated population
            # and nothing it produced could exercise a window, a trend or
            # the coarsen step that was missing. A per-patient enrolment
            # date, deliberately spread across a year, is what makes the
            # offsets differ per patient — which is the property that a
            # cohort-wide zero point would have hidden.
            enrolled = _START + timedelta(days=dates.randrange(365))
            demo = {"sex": None,
                    "birth_year": births.randrange(1935, 2006),
                    "birth_month": births.randrange(1, 13),
                    # Study-scoped federation token (Phase 3 HLL dedup).
                    # Every eighth patient is a TRAVELLER: the same person
                    # in every source, so the sketches overlap by design.
                    "federation_token": _token(0 if j % 8 == 0 else i, j),
                    "consent_flags": dict(_CONSENT_ALL)}
            for n in range(rnd.randint(*obs_per_patient)):
                rows.append({
                    "patient_guid": pid,
                    # #696: real rows carry the concept, and cohort criteria
                    # select on it. The harness lacked the field entirely,
                    # which is why nothing noticed that spec.cohort was never
                    # applied — there was nothing for it to match against.
                    "concept": concept,
                    "value": round(level + rnd.gauss(0, 1.5), 4),
                    "unit": "L",
                    # An ISO string with a trailing Z, because that is what
                    # cdr emits — a date object here would have let a
                    # string-parsing bug through.
                    "effective_at": (enrolled + timedelta(days=n * 7)
                                     ).isoformat() + "Z",
                    "clinic": f"enhet-{i + 1}",
                    "meta": {"author_org": f"org-{i}"},
                    "demographics": {**demo,
                                     "sex": rnd.choice(["female", "male"])},
                })
        blocked = {p for p in ids if rnd.random() < blocked_fraction}
        sources.append(SynthSource(node_id=f"cdr{i + 1}", rows=rows,
                                   policy=_policy(f"cdr{i + 1}",
                                                  **policy_over),
                                   blocked=blocked))
    return sources


def run(spec, sources: list[SynthSource], *,
        project_key: ProjectKey | None = None,
        coordinator_version: str = "0.1.0-synth"):
    """Drive the real node path on every source, then the real coordinator."""
    from app.coordinator import combine
    from app.node import run_spec

    key = project_key or ProjectKey("synth", b"s" * 32)
    runs, failures, policies = [], {}, {}
    for src in sources:
        policies[src.node_id] = src.policy.disclosure()
        try:
            cohort = sorted({r["patient_guid"] for r in src.rows})
            nr = run_spec(spec, src.policy, src.reader(), project_key=key,
                          ips_base_url="http://ips", cohort=cohort)
            runs.append(nr.to_json())
        except Exception as e:                    # a source that refuses
            failures[src.node_id] = str(e)
    return combine(spec, runs, coordinator_version=coordinator_version,
                   node_policies=policies, failures=failures)


# ── what a REAL multi-CDR environment additionally needs ──────────────
#
# Not built here, and scoped rather than hand-waved:
#
#   * one cdr.pdhc container + its own Postgres per source (ports are free
#     in the 9110-9119 block for the NODES; the CDRs need their own)
#   * plan.pdhc reachable, because concepts and units are resolved from it
#   * ips.pdhc reachable, because spärr and the consent verdict live there
#     and both fail CLOSED — with ips absent, a real node reads nothing at
#     all, which is correct and makes the stack all-or-nothing
#   * a service key per CDR, registered so the node is a known caller
#   * seeding, for which sim.pdhc already generates synthetic longitudinal
#     data from real PlanDefinitions
#
# That is most of the platform, which is why it is deployment work rather
# than a test fixture. The harness above exercises the code path; the stack
# exercises the wiring, and they are different risks.
