"""No figure in a result may describe fewer patients than the minimum, and none
may be worked out from the ones that are shown.

2026-12-24: the pooled figure was hidden, and the same patient's value was
printed beside it under ``by_source``.
"""
from __future__ import annotations

import json

import pytest

from app.coordinator.merge import combine
from app.engine import REGISTRY
from app.spec import AnalysisSpec

SECRET = 61.6666          # one patient's value; must never be readable


def _spec(analysis, **over):
    return AnalysisSpec.model_validate({
        "title": "t", "purpose": "statistics", "sources": ["a", "b", "c"],
        "cohort": {"include": [{"observation": "x", "op": ">=", "value": 0}]},
        "variables": [{"name": "v", "from": "x", "agg": "mean"},
                      {"name": "w", "from": "y", "agg": "mean"}],
        "analyses": [analysis], **over})


def _run(node, n, partial):
    partial.analysis_index = 0
    return {"node_id": node, "n_patients": n, "version": "1", "may_pool": True,
            "notes": [], "partials": [partial.to_json()]}


def _describe(node, values):
    p = REGISTRY["describe"].local(values, source=node)
    return _run(node, len(values), p)


DESCRIBE = {"type": "describe", "vars": ["v"]}


def _combine(spec, *runs):
    out = combine(spec, list(runs), coordinator_version="1").to_json()
    assert str(SECRET) not in json.dumps(out)
    return out


def test_one_patient_beside_a_large_source_is_left_out_entirely():
    big = [float(i) for i in range(50)]
    out = _combine(_spec(DESCRIBE), _describe("a", big), _describe("b", [SECRET]))
    r = out["results"][0]
    assert r["pooled"]["n"] == 50                   # not 51: 51 minus 50 is one
    assert set(r["by_source"]) == {"a"}
    assert {s["source"]: s["n_patients"] for s in out["sources"]} == {
        "a": 50, "b": "<5"}
    assert any("'b'" in n and "left out" in n for n in out["notes"])


def test_one_patient_alone_gives_no_result():
    out = _combine(_spec(DESCRIBE), _describe("b", [SECRET]))
    assert out["results"] == []


def test_small_sources_may_reach_the_minimum_together():
    out = _combine(_spec(DESCRIBE), _describe("a", [1.0, 2.0, 3.0]),
                   _describe("b", [4.0, 5.0, SECRET]))
    r = out["results"][0]
    assert r["pooled"]["n"] == 6
    assert r["by_source"] == {"a": {"suppressed": True}, "b": {"suppressed": True}}


def test_a_large_source_with_few_values_of_the_variable():
    values = [SECRET, 1.0] + [None] * 20
    out = _combine(_spec(DESCRIBE), _describe("a", [float(i) for i in range(30)]),
                   _describe("b", values))
    assert out["results"][0]["pooled"]["n"] == 30
    assert set(out["results"][0]["by_source"]) == {"a"}


def test_a_small_category_hides_every_sources_figures():
    """Shown, the small cell would be the pooled count minus the other source."""
    f = REGISTRY["frequency"]
    a = f.local(["x"] * 20 + ["rare"] * 6, source="a")
    b = f.local(["x"] * 20 + ["rare"] * 2, source="b")
    out = _combine(_spec({"type": "frequency", "vars": ["v"]}),
                   _run("a", 26, a), _run("b", 22, b))
    r = out["results"][0]
    assert r["pooled"]["counts"]["rare"] == 8
    assert r["by_source"] == {"a": {"suppressed": True}, "b": {"suppressed": True}}


@pytest.mark.parametrize("kind,analysis,make", [
    ("describe", DESCRIBE, lambda m, s: m.local([SECRET], source=s)),
    ("frequency", {"type": "frequency", "vars": ["v"]},
     lambda m, s: m.local([SECRET], source=s)),
    ("correlation", {"type": "correlation", "vars": ["v", "w"]},
     lambda m, s: m.local({"v": [SECRET], "w": [1.0]}, source=s)),
    ("completeness", {"type": "completeness"},
     lambda m, s: m.local([{"pid": "p", "v": SECRET}], ["v"], source=s)),
    ("over_time", {"type": "over_time", "var": "v", "bin_days": 30,
                   "range_days": [0, 90]},
     lambda m, s: m.local([("p", d, SECRET) for d in range(20)], bin_days=30,
                          range_days=(0, 90), source=s)),
])
def test_one_patient_gives_nothing_in_any_analysis(kind, analysis, make):
    over = {"index_event": {"observation": "x"}} if kind == "over_time" else {}
    out = _combine(_spec(analysis, **over), _run("b", 1, make(REGISTRY[kind], "b")))
    assert out["results"] == []


def _trend(node, n, points):
    return _run(node, n, REGISTRY["over_time"].local(
        points, bin_days=30, range_days=(0, 90), source=node))


TREND = {"type": "over_time", "var": "v", "bin_days": 30, "range_days": [0, 90]}


def test_a_period_with_one_patient_from_a_large_source():
    """'b' has 20 patients but one of them in the second period. 'a' alone,
    subtracted from both together, would give that one's value."""
    spec = _spec(TREND, index_event={"observation": "x"})
    a = [(f"a{i}", d, float(i)) for i in range(20) for d in (1, 31)]
    b = [(f"b{i}", 1, float(i)) for i in range(20)] + [("b0", 31, SECRET)]
    r = _combine(spec, _trend("a", 20, a), _trend("b", 20, b))["results"][0]
    first, second, third = r["pooled"]["bins"]
    assert first["n"] == 40
    assert second["n"] == 20 and second["mean"] == pytest.approx(9.5)
    assert third["n"] == 0
    assert r["by_source"] == {"a": {"suppressed": True}, "b": {"suppressed": True}}


def test_a_period_may_reach_the_minimum_together():
    spec = _spec(TREND, index_event={"observation": "x"})
    a = [(f"a{i}", 1, 1.0) for i in range(3)]
    b = [(f"b{i}", 1, 3.0) for i in range(3)]
    r = _combine(spec, _trend("a", 20, a), _trend("b", 20, b))["results"][0]
    assert r["pooled"]["bins"][0]["n"] == 6
    assert r["pooled"]["bins"][0]["mean"] == pytest.approx(2.0)


def test_a_period_left_out_everywhere_is_hidden_not_called_empty():
    spec = _spec(TREND, index_event={"observation": "x"})
    pts = [(f"b{i}", 1, 1.0) for i in range(20)] + [("b0", 31, SECRET)]
    r = _combine(spec, _trend("b", 20, pts))["results"][0]
    assert r["pooled"]["bins"][1]["n"] == "<k"
