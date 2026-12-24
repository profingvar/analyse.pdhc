"""Which CDR may answer which question, and who a node's patients are."""
from __future__ import annotations

import pytest

from app import create_app
from app.analyse.federation import CdrRegistry
from app.node.cohort_source import (
    CdrCohortSource, CohortError, ConfiguredCohortSource,
    cohort_source_from_config)
from app.node.reader import ConsentUnavailable, NodeReader, ReadError
from app.spec import AnalysisSpec

ALL = [{"cdr_id": c, "base_url": f"http://{c}"}
       for c in ("cdr1", "cdr2", "cdr3", "cdrnorrland")]


def _ids(registry):
    return [e.cdr_id for e in registry.all]


def test_cdr1_is_never_in_a_group_figure():
    assert _ids(CdrRegistry.for_group_analysis({"CDR_ENDPOINTS": ALL})) == [
        "cdr2", "cdr3", "cdrnorrland"]


def test_a_named_patient_is_never_looked_for_among_pseudonyms():
    assert _ids(CdrRegistry.for_named_patients({"CDR_ENDPOINTS": ALL})) == [
        "cdr1", "cdr3", "cdrnorrland"]


@pytest.fixture
def client(monkeypatch):
    """A real app with every CDR configured; records who was asked, and how."""
    asked = []

    class R:
        status_code = 200
        text = "{}"

        def json(self):
            return {"resourceType": "Bundle", "entry": []}

    def request(method, url, headers=None, **kw):
        asked.append((url.split("/")[2], url, headers or {}))
        return R()
    import app.analyse.federation as fed
    monkeypatch.setattr(fed.requests, "request", request)
    app = create_app({"TESTING": True, "AUTH_MODE": "off",
                      "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
                      "GATEWAY_PDHC_SERVICE_KEY": "g-key",
                      "CDR_ENDPOINTS": ALL})
    return app.test_client(), asked


GATEWAY = {"X-Source-Service": "gateway.pdhc", "X-Service-Key": "g-key"}


def test_the_provider_pull_still_reaches_cdr1(client):
    c, asked = client
    r = c.get("/api/v1/observations?service_request=x", headers=GATEWAY)
    assert r.status_code == 200
    assert {a[0] for a in asked} == {"cdr1", "cdr3", "cdrnorrland"}


def test_the_workspace_inventory_leaves_cdr1_out_and_says_so(client):
    c, asked = client
    body = c.get("/api/inventory").get_json()
    assert {a[0] for a in asked} == {"cdr2", "cdr3", "cdrnorrland"}
    assert [e["cdr_id"] for e in body["excluded"]] == ["cdr1"]


def test_only_the_pseudonymised_cdr_is_told_the_purpose(client):
    """cdrnorrland has no eps: a stated purpose would make it refuse."""
    from app.routes import researcher
    c, asked = client
    with c.application.test_request_context():
        researcher._measure_counts(None)
    assert {host: h.get("X-Access-Purpose") for host, _, h in asked} == {
        "cdr2": "statistics", "cdr3": None, "cdrnorrland": None}


def _spec(purpose="statistics"):
    return AnalysisSpec.model_validate({
        "title": "t", "purpose": purpose, "sources": ["cdr2"],
        "cohort": {"include": [{"observation": "x", "op": ">=", "value": 0}]},
        "variables": [{"name": "v", "from": "value", "agg": "mean"}],
        "analyses": [{"type": "describe", "vars": ["v"]}]})


def _reader(monkeypatch, status=200, body=None):
    seen = {}

    class R:
        status_code = status
        text = ""

        def json(self):
            return body

    def get(url, params=None, headers=None, timeout=None):
        seen.update(url=url, params=params, headers=headers)
        return R()
    import app.node.reader as rd
    monkeypatch.setattr(rd.requests, "get", get)
    return NodeReader(base_url="http://cdr2", service_key="k"), seen


COUNTS = {"resourceType": "PdhcCounts", "counts": [
    {"patient": "b", "code": "x", "n": 2}, {"patient": "a", "code": "x", "n": 1},
    {"patient": "a", "code": "y", "n": 4}]}


def test_the_cdr_is_asked_for_everyone_under_the_specs_purpose(monkeypatch):
    reader, seen = _reader(monkeypatch, body=COUNTS)
    assert CdrCohortSource(reader).resolve(_spec("quality_registry")) == ["a", "b"]
    assert seen["headers"]["X-Access-Purpose"] == "quality_registry"
    assert seen["params"] == {"_pdhc_counts": "patient,code"}


def test_an_empty_cdr_is_named_not_reported_as_a_result(monkeypatch):
    reader, _ = _reader(monkeypatch, body={**COUNTS, "counts": []})
    with pytest.raises(CohortError, match="no patient"):
        CdrCohortSource(reader).resolve(_spec())


def test_a_page_of_rows_is_not_mistaken_for_everyone(monkeypatch):
    reader, _ = _reader(monkeypatch, body={
        "resourceType": "Bundle",
        "entry": [{"resource": {"subject": {"reference": "Patient/a"}}}]})
    with pytest.raises(ReadError):
        reader.list_patients(purpose="statistics")


def test_no_consent_verdict_means_no_list(monkeypatch):
    reader, _ = _reader(monkeypatch, status=503, body={})
    with pytest.raises(ConsentUnavailable):
        reader.list_patients(purpose="statistics")


def test_one_cohort_setting_at_a_time():
    r = object()
    assert isinstance(cohort_source_from_config(
        {"ANALYSE_NODE_COHORT": "a"}, r), ConfiguredCohortSource)
    assert isinstance(cohort_source_from_config(
        {"ANALYSE_NODE_COHORT_FROM_CDR": "true"}, r), CdrCohortSource)
    with pytest.raises(CohortError):
        cohort_source_from_config({"ANALYSE_NODE_COHORT": "a",
                                   "ANALYSE_NODE_COHORT_FROM_CDR": "true"}, r)
