"""Where a node gets its cohort (#684 / AN-12).

**No patient identifier crosses the coordinator/node boundary, in either
direction.** That is the reason this seam exists at all. The coordinator sends
a question; each node decides which of *its* patients the question is about.
If the coordinator sent a list of patient guids it would be holding
identifiers for every source, which is the arrangement the whole design exists
to avoid — and `app/testing/scanner.py` would flag them in its own output.

## What is built here

A seam, and the implementation the in-process harness has always used. The
node resolves its cohort locally, through a `CohortSource`.

## What is NOT built, and must not be mistaken for built

Deriving a cohort from `spec.cohort.include` in the CDR's own query. This
module returns CANDIDATES; the runner applies the spec's criteria to them
afterwards (#696).

## Who the candidates are

* `ConfiguredCohortSource`: the operator pins a list per node.
* `CdrCohortSource` (`ANALYSE_NODE_COHORT_FROM_CDR=true`): everyone the CDR
  holds observations for. For a CDR that fills gradually, cdr2, where a pinned
  list is out of date after the next run of the mirror.
"""
from __future__ import annotations

from typing import Iterable, Protocol, runtime_checkable


class CohortError(RuntimeError):
    """The node could not establish which patients this question is about.

    Raised, never returned empty. An empty cohort and an unresolvable one look
    identical downstream — both produce no partials — but they mean opposite
    things: one is an honest "no patients here", the other is a broken node
    quietly contributing nothing to a pooled figure.
    """


@runtime_checkable
class CohortSource(Protocol):
    def resolve(self, spec) -> list[str]:
        """Patient guids at THIS node that the spec is about."""
        ...


class StaticCohortSource:
    """A fixed cohort. Used by the synthetic harness and by tests."""

    def __init__(self, patient_guids: Iterable[str]):
        self._guids = sorted({g for g in patient_guids if g})

    def resolve(self, spec) -> list[str]:  # noqa: ARG002 - fixed by construction
        return list(self._guids)


class ConfiguredCohortSource:
    """The cohort an operator pinned for this node, from its config.

    Deliberately explicit. A node that cannot say who its cohort is refuses
    rather than answering about nobody.
    """

    def __init__(self, config, key: str = "ANALYSE_NODE_COHORT"):
        self._config = config
        self._key = key

    def resolve(self, spec) -> list[str]:  # noqa: ARG002
        raw = self._config.get(self._key)
        if raw is None:
            raise CohortError(
                f"this node has no cohort configured ({self._key}) and cannot "
                f"derive one from the spec: resolving spec.cohort against a "
                f"CDR is not implemented — see the node cohort-resolution "
                f"ticket")
        if isinstance(raw, str):
            raw = [chunk.strip() for chunk in raw.split(",")]
        guids = sorted({g for g in raw if g})
        if not guids:
            raise CohortError(
                f"{self._key} is set but empty — refusing to report a figure "
                f"over nobody as though it were an answer")
        return guids


class CdrCohortSource:
    """Everyone this node's CDR holds observations for, asked anew per run.

    The purpose travels with the question, so the CDR's consent filter and read
    audit apply to the listing itself. Spärr and the spec's criteria are applied
    afterwards, by the runner.
    """

    def __init__(self, reader):
        self._reader = reader

    def resolve(self, spec) -> list[str]:
        guids = self._reader.list_patients(purpose=spec.purpose.value)
        if not guids:
            raise CohortError(
                "this node's CDR holds no patient that may be read for "
                f"'{spec.purpose.value}'")
        return guids


def cohort_source_from_config(config, reader) -> CohortSource:
    """Exactly one of the two settings. Both set is refused: which list was
    used would otherwise depend on a precedence nobody reads."""
    from_cdr = str(config.get("ANALYSE_NODE_COHORT_FROM_CDR") or "").lower() \
        in ("1", "true", "yes")
    if not from_cdr:
        return ConfiguredCohortSource(config)
    if config.get("ANALYSE_NODE_COHORT"):
        raise CohortError("ANALYSE_NODE_COHORT and ANALYSE_NODE_COHORT_FROM_CDR "
                          "are both set; choose one")
    return CdrCohortSource(reader)
