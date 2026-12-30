"""Running a spec across real nodes (#684 / AN-12).

The join between the wire and the merge. Everything hard is in one of the two
halves it calls: `transport.fan_out` guarantees every source is accounted for,
`combine` guarantees the merged figure is disclosure-controlled under the
strictest contributing policy. This only has to not lose anything between them.

One judgement lives here. **A run where NO node answered is a failure, not an
empty result.** `combine` would happily return a result with zero sources and
a note, and that result would render as a page of suppressed cells — visually
indistinguishable from a real analysis of a small population. An analyst
reading that would conclude the cohort was tiny, when in fact nothing ran.
"""
from __future__ import annotations

from typing import Any

from app.spec import AnalysisSpec
from app.transport.client import (
    DEFAULT_MAX_WORKERS, DEFAULT_TIMEOUT, NodeEndpoint, fan_out,
)
from app.version import VERSION

from .iterate import needs_rounds, run_rounds
from .merge import RunResult, SourceStatus, combine
from .signing import sign


class NoSourcesAnswered(RuntimeError):
    """Every node failed. Carries the per-node reasons."""

    def __init__(self, failures: dict[str, str]):
        self.failures = dict(failures)
        detail = "; ".join(f"{k}: {v}" for k, v in sorted(self.failures.items()))
        super().__init__(
            f"no source answered, so there is no result to show — {detail}")


def run_distributed(spec: AnalysisSpec, endpoints: list[NodeEndpoint],
                    secret: bytes, *, project_id: str,
                    signing_secret: bytes | None = None,
                    k_min: int | None = None,
                    research_projects: tuple[str, ...] = (),
                    timeout: float = DEFAULT_TIMEOUT,
                    max_workers: int = DEFAULT_MAX_WORKERS,
                    coordinator_version: str = VERSION,
                    session: Any = None) -> RunResult:
    if not endpoints:
        raise NoSourcesAnswered({})

    # The spec signature is ALWAYS sent. It is a different claim from the
    # envelope's: the envelope says "the other half of this deployment sent
    # these bytes", the signature says "the coordinator approved this
    # analysis", and it is taken over the spec's CANONICAL form, so it
    # survives the spec being re-serialised anywhere in between.
    #
    # `signing_secret` defaults to the transport secret because in the normal
    # deployment there is one secret store. Setting it separately is what lets
    # approval be a different authority from transport — a node can then be
    # reachable by a coordinator that cannot, by itself, authorise an analysis.
    def one_round(round_spec: AnalysisSpec) -> RunResult:
        signature = sign(round_spec, signing_secret or secret)
        runs, failures, policies = fan_out(
            round_spec, endpoints, secret, project_id=project_id,
            spec_signature=signature, k_min=k_min,
            research_projects=research_projects, timeout=timeout,
            max_workers=max_workers, session=session)

        if not runs:
            raise NoSourcesAnswered(failures)

        return combine(round_spec, runs,
                       coordinator_version=coordinator_version,
                       node_policies=policies, failures=failures,
                       snapshots={r.get("node_id", "?"):
                                  r.get("snapshot_at", "")
                                  for r in runs if r.get("snapshot_at")})

    # Phase 5a: a logistic model (F12 binomial) is fitted over several
    # signed rounds, each carrying the current coefficients. Every other
    # spec is one round, exactly as before.
    if needs_rounds(spec):
        return run_rounds(spec, one_round)
    return one_round(spec)


class ResultLeak(RuntimeError):
    """The merged result held something that looks like an identifier."""


def run_configured(config, spec: AnalysisSpec, *, project_id: str,
                   sources: list[str] | None = None) -> RunResult:
    """Run a spec on the nodes this deployment is configured with. The command
    line and the web page both come through here, so they cannot differ.

    A source in the spec without a node is reported, never silently dropped: a
    spec that asks about five regions and runs against three must not look
    like an answer about five.
    """
    from app.testing import scan_object
    from app.transport.client import endpoints_from_config
    from app.transport.envelope import secret_from_config

    wanted = list(sources or spec.sources)
    endpoints = [e for e in endpoints_from_config(config) if e.node_id in wanted]
    missing = sorted(set(wanted) - {e.node_id for e in endpoints})
    if not endpoints:
        raise NoSourcesAnswered({m: "no configured node" for m in missing})
    result = run_distributed(
        spec, endpoints, secret_from_config(config), project_id=project_id,
        timeout=float(config.get("ANALYSE_NODE_TIMEOUT") or DEFAULT_TIMEOUT))
    for node_id in missing:
        result.sources.append(SourceStatus(
            source=node_id, ok=False,
            reason="no endpoint configured for this source"))
    if missing:
        result.notes.append(
            f"{len(missing)} source(s) in this spec have no configured "
            f"endpoint and contributed nothing: {', '.join(missing)}.")
    leaks = scan_object(result.to_json(), where="result")
    if leaks:
        raise ResultLeak(f"{len(leaks)} identifier-like values in the result")
    return result
