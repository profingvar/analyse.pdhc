"""The web page against real nodes on real ports. It was broken from 2026-09-30
to 2026-12-26 (`project=` for `project_id=`) and no test ran it live."""
from __future__ import annotations

import pytest

from app.models.audit import AnalyseAudit
from app.testing import synth
from tests.nodeserver import PROJECT, PROJECT_KEY, SECRET, Node

SPEC = {
    "title": "Mätvärde", "purpose": "statistics", "sources": ["cdr1", "cdr2"],
    "cohort": {"include": [{"observation": "x", "op": ">=", "value": 0}]},
    "variables": [{"name": "matvarde", "from": "x", "agg": "mean"}],
    "analyses": [{"type": "describe", "vars": ["matvarde"]}]}


def _live(app, monkeypatch, sources):
    monkeypatch.setenv(f"ANALYSE_PROJECT_KEY_{PROJECT.upper()}", PROJECT_KEY)
    nodes = [Node(s) for s in sources]
    app.config.update(ANALYSE_NODES={n.node_id: n.base_url for n in nodes},
                      ANALYSE_TRANSPORT_SECRET=SECRET, ANALYSE_PROJECT_ID=PROJECT)
    return nodes


@pytest.fixture
def live(app, monkeypatch):
    nodes = _live(app, monkeypatch, synth.build(nodes=2, patients=200, seed=11))
    yield app
    for n in nodes:
        n.close()


def _logged(app):
    with app.app_context():
        (row,) = AnalyseAudit.query.filter_by(event_type="analysis_run").all()
        return row.user_guid, row.payload_snapshot


def _run(client, spec=SPEC, fmt="?format=json"):
    return client.post(f"/analysis/run{fmt}", json=spec)


def test_the_page_runs_live_and_says_so(live, client):
    r = _run(client)
    assert r.status_code == 200, r.get_data(as_text=True)
    body = r.get_json()
    assert body["mode"] == "live"
    assert {s["source"] for s in body["sources"] if s["ok"]} == {"cdr1", "cdr2"}
    assert "matvarde" in body["blocks"][0]["sentence"]


def test_a_live_run_is_logged_with_who_and_what(live, client):
    _run(client)
    who, what = _logged(live)
    assert who and what["purpose"] == "statistics"
    assert what["sources"] == ["cdr1", "cdr2"]


def test_a_run_that_cannot_be_logged_is_not_shown(live, client, monkeypatch):
    def broken(**_):
        raise RuntimeError("log is down")
    monkeypatch.setattr("app.services.run_audit.record_run", broken)
    r = _run(client)
    assert r.status_code == 502 and "blocks" not in r.get_json()


def test_a_source_without_a_node_is_named(live, client):
    body = _run(client, {**SPEC, "sources": ["cdr1", "cdr2", "cdr9"]}).get_json()
    assert [s["source"] for s in body["sources"] if not s["ok"]] == ["cdr9"]
    page = _run(client, {**SPEC, "sources": ["cdr1", "cdr9"]}, "")
    assert "no endpoint configured" in page.get_data(as_text=True)


def test_without_a_project_nothing_runs(live, client):
    live.config["ANALYSE_PROJECT_ID"] = ""
    r = _run(client)
    assert r.status_code == 502 and "ANALYSE_PROJECT_ID" in r.get_json()["message"]


def test_an_identifier_in_the_result_is_never_shown(live, client, monkeypatch):
    monkeypatch.setattr("app.testing.scan_object", lambda *a, **k: ["x"])
    assert _run(client).status_code == 502


def test_a_small_source_is_withheld_in_page_and_log(app, client, monkeypatch):
    sources = synth.build(nodes=2, patients=200, seed=11)
    few = sorted({r["patient_guid"] for r in sources[0].rows})[:3]
    sources[0].rows[:] = [r for r in sources[0].rows if r["patient_guid"] in few]
    nodes = _live(app, monkeypatch, sources)
    try:
        body = _run(client).get_json()
    finally:
        for n in nodes:
            n.close()
    small = sources[0].node_id
    assert [s["n_patients"] for s in body["sources"] if s["source"] == small] == ["<5"]
    assert _logged(app)[1]["patients_per_source"][small] == "<k"


def test_the_live_example_names_the_configured_sources(live, client):
    page = client.get("/analysis/expert").get_data(as_text=True)
    assert "Systoliskt" in page and "cdr1, cdr2" in page and "cdr3" not in page
