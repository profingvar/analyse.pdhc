"""Multi-round runs for logistic regression (Phase 5a, F12 binomial).

A logistic model has no closed form, so the coordinator fits it by federated
Newton-Raphson: every round it sends the spec with the CURRENT coefficients
in the analysis's ``beta``, every node returns XᵀWX, the score and the
log-likelihood at those coefficients (sums, never rows), and
``engine/multivariable.py`` takes the next step. A round is an ordinary
signed spec, so each one is verified, policy-checked and audited by every
node exactly like a first run.

At most ``MAX_ITER`` rounds. A model still moving after that is reported as
``non_convergent`` with no coefficients, rather than as an answer that was
merely the last place the iteration happened to be.
"""
from __future__ import annotations

from typing import Callable

from app.engine.multivariable import MAX_ITER
from app.spec import AnalysisSpec

from .merge import RunResult


def _iterating(result: RunResult) -> dict[int, list[float]]:
    out = {}
    for r in result.results:
        pooled = r.get("pooled") or {}
        if (r.get("kind") == "multivariable"
                and pooled.get("status") == "iterating"
                and isinstance(r.get("analysis_index"), int)):
            out[r["analysis_index"]] = pooled["next_beta"]
    return out


def needs_rounds(spec: AnalysisSpec) -> bool:
    return any(a.type == "multivariable" and a.family == "binomial"
               for a in spec.analyses)


def with_betas(spec: AnalysisSpec, betas: dict[int, list[float]]
               ) -> AnalysisSpec:
    blob = spec.model_dump(mode="json", by_alias=True, exclude_none=True)
    for i, beta in betas.items():
        blob["analyses"][i]["beta"] = list(beta)
    return AnalysisSpec.model_validate(blob)


def run_rounds(spec: AnalysisSpec,
               run_round: Callable[[AnalysisSpec], RunResult], *,
               max_iter: int = MAX_ITER) -> RunResult:
    """Run ``spec``, then further rounds while a logistic model is still
    iterating. Results of the other analyses come from the final round,
    which computed them over the same data."""
    current = spec
    result = run_round(current)
    rounds = {i: 1 for i, a in enumerate(spec.analyses)
              if a.type == "multivariable" and a.family == "binomial"}
    final: dict[int, dict] = {}
    while True:
        pending = _iterating(result)
        for r in result.results:
            i = r.get("analysis_index")
            if i in rounds and i not in pending and i not in final:
                final[i] = r
        if not pending:
            break
        if max(rounds[i] for i in pending) >= max_iter:
            for r in result.results:
                i = r.get("analysis_index")
                if i in pending:
                    pooled = {k: v for k, v in r["pooled"].items()
                              if k not in ("next_beta", "coefficients")}
                    pooled.update(status="non_convergent", converged=False)
                    r["pooled"] = pooled
                    r.setdefault("notes", []).append(
                        f"The fit did not converge within {max_iter} rounds, "
                        f"so no coefficients are shown.")
                    final[i] = r
            break
        current = with_betas(current, pending)
        result = run_round(current)
        for i in pending:
            rounds[i] += 1

    for r in result.results:
        i = r.get("analysis_index")
        if i in final:
            if final[i] is not r:
                kept = dict(final[i])
                r.clear()
                r.update(kept)
            r["pooled"]["iterations"] = rounds[i]
    if rounds:
        result.provenance["rounds"] = max(rounds.values())
    return result
