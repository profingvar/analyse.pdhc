"""Saved recipes and report export (#657).

A RECIPE is a named spec someone else with the right role can rerun on fresh
data. It is shared by ID and only by ID — never by a link carrying the
parameters. A cohort definition IS potentially identifying: "patients at this
clinic, over 85, with this rare diagnosis" can describe one person, and a URL
is pasted into chat, logged by proxies and kept in browser history.

A REPORT carries the figures AND the provenance: spec hash, sources, snapshot
times and the privacy settings in force. A report that cannot be traced back
to a spec hash is a screenshot with a letterhead.
"""
from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.spec import AnalysisSpec, canonical_json, spec_hash


@dataclass
class Recipe:
    recipe_id: str
    name: str
    spec_json: dict[str, Any]
    owner_user_guid: str | None = None
    owner_org_guids: list[str] = field(default_factory=list)
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat())

    @property
    def spec(self) -> AnalysisSpec:
        return AnalysisSpec.model_validate(self.spec_json)

    @property
    def spec_hash(self) -> str:
        return spec_hash(self.spec)

    def share_url(self, base: str) -> str:
        """Only the id. Never the parameters — see the module docstring."""
        return f"{base.rstrip('/')}/recipe/{self.recipe_id}"

    def to_json(self) -> dict[str, Any]:
        return {"recipe_id": self.recipe_id, "name": self.name,
                "spec": self.spec_json, "spec_hash": self.spec_hash,
                "owner_user_guid": self.owner_user_guid,
                "created_at": self.created_at}


def make_recipe(name: str, spec: AnalysisSpec, *, recipe_id: str,
                owner_user_guid: str | None = None,
                owner_org_guids: list[str] | None = None) -> Recipe:
    return Recipe(recipe_id=recipe_id, name=name,
                  spec_json=json.loads(canonical_json(spec)),
                  owner_user_guid=owner_user_guid,
                  owner_org_guids=list(owner_org_guids or []))


# ── export ────────────────────────────────────────────────────────────

def aggregates_csv(result: dict[str, Any]) -> str:
    """The aggregates as CSV — the machine-readable half of a report.

    Suppressed cells export as ``<k``, exactly as they display. Exporting the
    real number "because it is only a CSV" is how a suppressed figure gets
    into a spreadsheet and then into a slide.
    """
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["analysis", "source", "key", "value"])
    for res in result.get("results", []):
        kind = res.get("kind")
        for key, val in _flatten(res.get("pooled", {})):
            w.writerow([kind, "(pooled)", key, val])
        for src, data in (res.get("by_source") or {}).items():
            for key, val in _flatten(data):
                w.writerow([kind, src, key, val])
    return buf.getvalue()


# ── Phase 4 (F13): exports of a run the person has seen ──────────────

#: Keys a pooled result may carry that are bookkeeping, not figures.
_NOT_FIGURES = ("digest",)


def _anonymity(result_json: dict[str, Any]) -> tuple[int, float, str]:
    """(effective k, CI level, caption) — from the run itself, so an export
    can never claim a different threshold from the page."""
    from app.privacy.disclosure import anonymity_caption
    prov = result_json.get("provenance") or {}
    k = prov.get("effective_k") or prov.get("k_min_applied") or 5
    level = prov.get("ci_level") or 0.95
    caption = next((r.get("metadata", {}).get("anonymity")
                    for r in result_json.get("results") or []
                    if r.get("metadata", {}).get("anonymity")),
                   anonymity_caption(k))
    return int(k), float(level), caption


def _stamp_time(created_at) -> str:
    if created_at is None:
        return datetime.now(timezone.utc).isoformat()
    if getattr(created_at, "tzinfo", None) is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    return created_at.isoformat()


def run_csv(result_json: dict[str, Any], *, spec_hash: str, mode: str,
            run_id: str, created_at=None) -> str:
    """The POOLED aggregate tables of one run, as shown on the page.

    Header lines start with ``#`` and carry the anonymity caption, the
    effective k, the CI level, the spec hash and the time, so the file says
    under which rules its figures were released wherever it ends up.
    Per-source figures are not exported: the page shows the pooled answer,
    and an export is of what the page showed. Suppressed cells are ``<k``.
    """
    k, level, caption = _anonymity(result_json)
    buf = io.StringIO()
    buf.write(f"# {caption}\n")
    buf.write(f"# effective_k: {k}\n")
    buf.write(f"# ci_level: {level:.2f}\n")
    buf.write(f"# spec_hash: {spec_hash}\n")
    buf.write(f"# run_id: {run_id}\n")
    buf.write(f"# data: {_DATA_MODE.get(mode, 'not recorded')}\n")
    buf.write(f"# exported_from_run_at: {_stamp_time(created_at)}\n")
    buf.write("# Aggregate, k-anonymised statistics only. No patient-level "
              "data.\n")
    w = csv.writer(buf)
    w.writerow(["analysis_index", "analysis", "key", "value"])
    for i, res in enumerate(result_json.get("results") or []):
        kind = res.get("kind")
        idx = res.get("analysis_index", i)
        pooled = {k_: v for k_, v in (res.get("pooled") or {}).items()
                  if k_ not in _NOT_FIGURES}
        for key, val in _flatten(pooled):
            w.writerow([idx, kind, key, val])
    dedup = result_json.get("deduplication")
    if dedup:
        for key, val in _flatten({k_: v for k_, v in dedup.items()
                                  if k_ in _DEDUP_KEYS}):
            w.writerow(["", "deduplication", key, val])
    return buf.getvalue()


#: What of the travelling-patient summary is exported: counts and the
#: estimate's error. The sketch itself never reaches the coordinator's
#: result, and nothing here could rebuild one.
_DEDUP_KEYS = ("method", "relative_error", "sources",
               "sources_without_sketch", "n_sum", "n_unique_estimated",
               "overlap_estimated", "pairwise_overlap", "effective_k")


def receipt(spec_json: dict[str, Any], result_json: dict[str, Any], *,
            spec_hash: str, mode: str, run_id: str,
            created_at=None) -> dict[str, Any]:
    """The analysis receipt: enough to rerun the question and check the
    answer — the spec, its hash, the threshold and level, which sources
    took part, when, and the pooled aggregates. Zero patient-level data."""
    k, level, caption = _anonymity(result_json)
    prov = result_json.get("provenance") or {}
    results = []
    for i, res in enumerate(result_json.get("results") or []):
        results.append({
            "analysis_index": res.get("analysis_index", i),
            "kind": res.get("kind"),
            "vars": res.get("vars"),
            "exactness": res.get("exactness"),
            "pooled": {k_: v for k_, v in (res.get("pooled") or {}).items()
                       if k_ not in _NOT_FIGURES},
            "notes": res.get("notes") or [],
            "metadata": res.get("metadata") or {}})
    dedup = result_json.get("deduplication")
    return {
        "receipt_version": 1,
        "run_id": run_id,
        "timestamp": _stamp_time(created_at),
        "data_mode": _DATA_MODE.get(mode, "not recorded"),
        "anonymity": caption,
        "effective_k": k,
        "ci_level": level,
        "spec_hash": spec_hash,
        "spec": spec_json,
        "participating_nodes": [
            {"source": s.get("source"), "answered": bool(s.get("ok")),
             "pooled": s.get("pooled", True),
             "n_patients": s.get("n_patients"),
             "reason": s.get("reason")}
            for s in result_json.get("sources") or []],
        "provenance": {k_: v for k_, v in prov.items()},
        "results": results,
        "deduplication": ({k_: v for k_, v in dedup.items()
                           if k_ in _DEDUP_KEYS} if dedup else None),
        "notes": list(result_json.get("notes") or []),
        "statement": ("Aggregate, k-anonymised statistics only. No "
                      "patient-level data, identifiers or pseudonyms."),
    }


def _flatten(obj: Any, prefix: str = "") -> list[tuple[str, Any]]:
    out: list[tuple[str, Any]] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.extend(_flatten(v, f"{prefix}.{k}" if prefix else str(k)))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            out.extend(_flatten(v, f"{prefix}[{i}]"))
    else:
        out.append((prefix, obj))
    return out


#: Spelled out rather than passed through, so a reader who does not know the
#: codeword still learns what they are looking at.
_DATA_MODE = {
    "live": "real sources",
    "synthetic": "SYNTHETIC — generated data, no real patients",
}


def provenance_rows(result: dict[str, Any]) -> list[tuple[str, str]]:
    """What a report must carry to be traceable, in display order."""
    p = result.get("provenance", {})
    rows = [
        # #722: FIRST, and not optional. A run against generated data and one
        # against patients must never be told apart only by a banner on the
        # page — provenance travels with the numbers into a CSV, a report or
        # a screenshot, and the banner does not.
        ("Data", _DATA_MODE.get(p.get("data_mode"), "not recorded")),
        ("Spec hash", p.get("spec_hash", "–")),
        ("Purpose", p.get("purpose", "–")),
        ("Linkage", p.get("linkage", "–")),
        ("Minimum group size applied", str(p.get("k_min_applied", "–"))),
        ("Coordinator version", p.get("coordinator_version", "–")),
    ]
    for src, when in sorted((p.get("snapshots") or {}).items()):
        rows.append((f"Data from {src}", when))
    for s in result.get("sources", []):
        rows.append((f"Source {s.get('source')}",
                     "answered" if s.get("ok") else
                     f"did not answer: {s.get('reason', 'unknown')}"))
    return rows
