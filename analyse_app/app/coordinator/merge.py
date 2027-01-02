"""Merge orchestration (#651).

Takes what the nodes returned and produces the answer, pooled AND per source,
with disclosure control applied AGAIN over the merged figures.

Three things this has to get right:

1. A node that is offline DEGRADES that source. It does not fail the run.
   Losing Uppsala should not mean losing the Östergötland figures too; the
   result says which sources answered, so a reader is never shown a pooled
   number without knowing what is in it.
2. A node whose policy forbids pooling is EXCLUDED from the pooled figure and
   reported on its own. Its organisation permitted a figure attributable to
   them, not a contribution to someone else's total.
3. Disclosure runs again after merging, under the STRICTEST contributing
   policy. A merge of individually-safe partials can be unsafe, and no single
   node could have seen that.
"""
from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from typing import Any

from app.engine import REGISTRY
from app.engine.base import Partial
from app.privacy.disclosure import (
    SUPPRESSED, DisclosurePolicy, anonymity_caption)
from app.privacy.hll import HLLError, HyperLogLog
from app.spec import AnalysisSpec, provenance


@dataclass
class SourceStatus:
    source: str
    ok: bool
    reason: str | None = None
    n_patients: int | str = 0            # "<5" when there are too few to state
    pooled: bool = True


@dataclass
class RunResult:
    results: list[dict[str, Any]] = field(default_factory=list)
    sources: list[SourceStatus] = field(default_factory=list)
    provenance: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    #: Phase 3 — travelling-patient deduplication, present only under
    #: `federation_sketch` linkage.
    deduplication: dict[str, Any] | None = None

    def to_json(self) -> dict[str, Any]:
        out = {
            "results": self.results,
            "sources": [s.__dict__ for s in self.sources],
            "provenance": self.provenance,
            "notes": list(self.notes),
        }
        if self.deduplication is not None:
            out["deduplication"] = self.deduplication
        return out


def _finalize(module, partial: Partial, policy: DisclosurePolicy,
              ci_level: float):
    """Call `finalize`, passing the confidence level to the engines that
    report intervals. Engines without intervals keep their two-argument
    signature, so adding a level never touches them."""
    if "ci_level" in inspect.signature(module.finalize).parameters:
        return module.finalize(partial, policy, ci_level=ci_level)
    return module.finalize(partial, policy)


def _size(p: Partial, patients: dict[str, Any]) -> int:
    """How many patients this partial describes, as well as it can say."""
    n = p.data.get("n")
    return n if isinstance(n, int) else int(patients.get(p.source, 0) or 0)


def _drop_exposed(parts: list[Partial], patients: dict[str, Any],
                  k: int) -> tuple[list[Partial], list[str]]:
    """Small sources may be pooled when they reach the minimum TOGETHER.

    That is what joint analysis is for. But when all the small ones together
    are fewer than ``k``, running the same question without them and
    subtracting gives their patients' values back, so they are left out.
    """
    small = [p for p in parts if 0 < _size(p, patients) < k]
    if not small or sum(_size(p, patients) for p in small) >= k:
        return parts, []
    dropped = {id(p) for p in small}
    return ([p for p in parts if id(p) not in dropped],
            [p.source for p in small if p.source])


def holds_suppressed(value: Any) -> bool:
    """Was anything withheld here: a figure, a count or a whole group?"""
    if isinstance(value, dict):
        return (value.get("suppressed") is True
                or value.get("groups_withheld") is True
                or any(holds_suppressed(v) for v in value.values()))
    if isinstance(value, (list, tuple)):
        return any(holds_suppressed(v) for v in value)
    return value == SUPPRESSED


def _safe_by_source(module, parts: list[Partial],
                    policy: DisclosurePolicy,
                    ci_level: float = 0.95) -> dict[str, dict[str, Any]]:
    """Each source's figure under the SAME rules as the pooled one.

    Until 2026-12-24 the raw sums and counts were passed through here, and one
    patient's value from cdr2 was readable in a result whose pooled figure was
    correctly hidden. If any source has something to hide, none is shown: the
    hidden one would be the pooled figure minus the others.
    """
    if hasattr(module, "source_summary"):
        figures = {p.source: module.source_summary(module.merge([p]), policy,
                                                   ci_level)
                   for p in parts if p.source is not None}
    else:
        figures = {p.source: _finalize(module, module.merge([p]), policy,
                                       ci_level).pooled
                   for p in parts if p.source is not None}
    if any(holds_suppressed(f) for f in figures.values()):
        return {src: {"suppressed": True} for src in figures}
    return figures


def _vars_of(a) -> list[str]:
    """The declared variables one analysis reads, in a stable order."""
    named = list(getattr(a, "vars", None) or [])
    if named:
        if a.type == "compare_groups" and a.group_by:
            named.append(a.group_by)
        return named
    out = []
    for attr in ("var", "variable", "compare_var", "time", "event",
                 "outcome"):
        v = getattr(a, attr, None)
        if v:
            out.append(v)
    if a.type == "kaplan_meier" and a.group_by:
        out.append(a.group_by)
    out += list(getattr(a, "predictors", None) or [])
    return out


def combine(spec: AnalysisSpec, node_runs: list[dict[str, Any]], *,
            coordinator_version: str,
            node_policies: dict[str, DisclosurePolicy] | None = None,
            snapshots: dict[str, str] | None = None,
            failures: dict[str, str] | None = None) -> RunResult:
    out = RunResult()
    policies = node_policies or {}
    failures = failures or {}

    for source, reason in failures.items():
        out.sources.append(SourceStatus(source=source, ok=False, reason=reason))

    poolable: list[dict[str, Any]] = []

    # #725: a node explains, in words, why it returned less than was asked of
    # it — an operator it could not evaluate, a variable with no dated
    # observations, an analysis it does not implement. Those sentences were
    # computed, serialised and then dropped here, because this loop read
    # everything from a run EXCEPT its notes. The result was a run that came
    # back empty with nothing anywhere to say why.
    #
    # A note is not a failure. The source answered; it is still ok=True and
    # still pooled. Only the explanation travels.
    #
    # Node notes must stay free of patient counts, since they are shown
    # verbatim and bypass the disclosure pass that guards the figures. Every
    # note the node can currently emit is structural, and the one number
    # among them counts GROUPS, which the analyst declared. Audited
    # 2026-09-30; keep it that way when adding one.
    note_sources: dict[str, list[str]] = {}

    for run in node_runs:
        src = run["node_id"]
        out.sources.append(SourceStatus(
            source=src, ok=True, n_patients=run.get("n_patients", 0),
            pooled=run.get("may_pool", True)))
        for note in run.get("notes") or []:
            note_sources.setdefault(note, []).append(src)
        if run.get("may_pool", True):
            poolable.append(run)
        else:
            out.notes.append(
                f"'{src}' does not permit pooling; its figures are shown "
                f"only for that source and are not in the combined total.")

    # One line per distinct note. Three sources hitting the same problem is
    # one problem, not three, and repeating it verbatim buries the one note
    # that came from a single source.
    n_runs = len(node_runs)
    for note, srcs in note_sources.items():
        where = ("Every source" if len(srcs) == n_runs and n_runs > 1
                 else f"'{srcs[0]}'" if len(srcs) == 1
                 else ", ".join(f"'{s}'" for s in srcs))
        out.notes.append(f"{where}: {note}")

    if failures:
        out.notes.append(
            f"{len(failures)} of {len(failures) + len(node_runs)} sources did "
            f"not answer. The figures below cover only the sources listed as "
            f"available.")

    # Strictest contributing policy governs the merged result.
    merged_policy = DisclosurePolicy()
    for src in [r["node_id"] for r in poolable]:
        if src in policies:
            merged_policy = merged_policy.stricter_of(policies[src])
    # Phase 3: the spec's own k is a request — it can raise the merged
    # threshold above every node's floor, and can never lower it.
    merged_policy = merged_policy.stricter_of(
        DisclosurePolicy.requested(spec.k_min))
    ci_level = spec.ci_level

    k = merged_policy.k_min
    patients = {r["node_id"]: r.get("n_patients", 0) for r in node_runs}
    for s in out.sources:
        if isinstance(s.n_patients, int) and 0 < s.n_patients < k:
            s.n_patients = f"<{k}"

    # Group partials by ANALYSIS across sources — the analysis's position in
    # the spec. Until 2026-11-20 this grouped by `kind`, so a spec with two
    # `describe`s (sleep and birth year) came back as ONE describe with n=102:
    # both variables pooled into a single mean, with nothing to say so.
    kinds_in_spec: dict[str, int] = {}
    for a in spec.analyses:
        kinds_in_spec[a.type] = kinds_in_spec.get(a.type, 0) + 1

    groups: dict[Any, list[Partial]] = {}
    unplaceable: set[str] = set()
    for run in poolable:
        for blob in run.get("partials", []):
            p = Partial.from_json(blob)
            if p.analysis_index is not None:
                key: Any = p.analysis_index
            elif kinds_in_spec.get(p.kind, 0) <= 1:
                # A node predating analysis_index. Unambiguous while the spec
                # has at most one analysis of this kind, so place it there.
                key = next((i for i, a in enumerate(spec.analyses)
                            if a.type == p.kind), p.kind)
            else:
                # Ambiguous: refusing beats guessing which analysis this is.
                unplaceable.add(run["node_id"])
                continue
            groups.setdefault(key, []).append(p)

    if unplaceable:
        out.notes.append(
            f"{', '.join(sorted(repr(s) for s in unplaceable))}: this spec has "
            f"several analyses of the same type and the source did not say "
            f"which one each of its results answers, so those results are "
            f"left out rather than merged into the wrong analysis.")

    def _order(item):
        k = item[0]
        return (0, k, "") if isinstance(k, int) else (1, 0, str(k))

    for key, parts in sorted(groups.items(), key=_order):
        kind = parts[0].kind
        module = REGISTRY.get(kind)
        if module is None:
            continue
        parts, left_out = _drop_exposed(parts, patients, k)
        if left_out:
            out.notes.append(
                f"{', '.join(sorted(repr(s) for s in left_out))}: too few "
                f"patients, so left out of '{kind}'. Included, they could be "
                f"worked out by comparing with the other sources.")
        if not parts:
            continue
        if hasattr(module, "drop_exposed"):
            parts = module.drop_exposed(parts, k)
        merged = module.merge(parts)
        result = _finalize(module, merged, merged_policy, ci_level).to_json()
        result["by_source"] = _safe_by_source(module, parts, merged_policy,
                                              ci_level)
        result.setdefault("metadata", {}).update(
            effective_k=k, ci_level=ci_level,
            anonymity=anonymity_caption(k))
        if isinstance(key, int) and key < len(spec.analyses):
            result["analysis_index"] = key
            a = spec.analyses[key]
            result["vars"] = _vars_of(a)
        out.results.append(result)

    out.provenance = provenance(
        spec, coordinator_version=coordinator_version,
        node_versions={r["node_id"]: r.get("version", "unknown")
                       for r in node_runs},
        snapshots=snapshots or {})
    out.provenance["k_min_applied"] = merged_policy.k_min
    out.provenance["effective_k"] = merged_policy.k_min
    out.provenance["ci_level"] = ci_level

    if spec.linkage.value == "federation_sketch":
        out.deduplication = deduplicate(
            [r for r in poolable], k, out.notes)
    return out


def deduplicate(runs: list[dict[str, Any]], k: int,
                notes: list[str]) -> dict[str, Any]:
    """Travelling patients (plan §2): merge the nodes' HyperLogLog sketches.

    ``n_sum`` is the patients summed over sources, counting a patient in two
    regions twice; ``n_unique_estimated`` is the merged sketch's estimate of
    distinct patients. Their difference is the overlap. Every overlap figure —
    the total and each pair of sources — is hidden when it is 1..k-1: a
    handful of travellers between two regions is a small, findable group.
    When the total overlap is hidden, ``n_unique_estimated`` is too, since
    it would give the overlap back by subtraction.
    """
    sketches: dict[str, HyperLogLog] = {}
    untokened: dict[str, int] = {}
    sizes: dict[str, int] = {}
    for run in runs:
        src = run.get("node_id")
        blob = run.get("federation_sketch")
        n = run.get("n_patients")
        if not blob or not isinstance(n, int):
            continue
        try:
            sketches[src] = HyperLogLog.from_json(blob)
        except HLLError as e:
            notes.append(f"'{src}': its patient sketch could not be read "
                         f"({e}), so it is not in the overlap estimate.")
            continue
        untokened[src] = int(blob.get("untokened", 0) or 0)
        sizes[src] = n
    missing = sorted(str(r.get("node_id")) for r in runs
                     if r.get("node_id") not in sketches)
    if len(sketches) < 1:
        notes.append("No source sent a patient sketch, so patients who are "
                     "in more than one source cannot be estimated.")
        return {"method": "hyperloglog", "sources": [],
                "sources_without_sketch": missing,
                "n_sum": None, "n_unique_estimated": None,
                "overlap_estimated": None, "pairwise_overlap": {}}

    ps = {s.p for s in sketches.values()}
    if len(ps) > 1:
        notes.append("The sources sent sketches of different precision, so "
                     "they cannot be combined.")
        return {"method": "hyperloglog", "sources": sorted(sketches),
                "sources_without_sketch": missing, "n_sum": None,
                "n_unique_estimated": None, "overlap_estimated": None,
                "pairwise_overlap": {}}

    def union(names) -> int:
        acc = HyperLogLog(p=next(iter(ps)))
        for nme in names:
            acc.merge(sketches[nme])
        return acc.count() + sum(untokened[nme] for nme in names)

    names = sorted(sketches)
    n_sum = sum(sizes[nme] for nme in names)
    # Never above the sum: an estimate cannot have more patients than the
    # sources hold between them.
    n_unique = min(union(names), n_sum)
    overlap = n_sum - n_unique

    def hide(v: int):
        return SUPPRESSED if 0 < v < k else v

    pairwise: dict[str, Any] = {}
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            ov = max(sizes[a] + sizes[b] - min(union([a, b]),
                                               sizes[a] + sizes[b]), 0)
            pairwise[f"{a}|{b}"] = hide(ov)
    hidden_total = 0 < overlap < k
    if hidden_total or any(v == SUPPRESSED for v in pairwise.values()):
        notes.append(
            f"Some overlap between sources is hidden: fewer than {k} "
            f"patients appear in more than one, and a group that small "
            f"could be identified.")
    rel = 1.04 / (2 ** (next(iter(ps)) / 2))
    notes.append(
        f"Distinct patients across sources are ESTIMATED from sketches "
        f"(typical error about {rel * 100:.1f} %); no patient token left any "
        f"source.")
    return {
        "method": "hyperloglog", "p": next(iter(ps)),
        "relative_error": rel,
        "sources": names, "sources_without_sketch": missing,
        "n_sum": n_sum,
        "n_unique_estimated": SUPPRESSED if hidden_total else n_unique,
        "overlap_estimated": hide(overlap),
        "pairwise_overlap": pairwise,
        "effective_k": k,
    }
