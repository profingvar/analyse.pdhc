"""T-0022: no Clinical Note leaves analyse.pdhc, whatever a CDR sends.

Each note below carries ONE marker, so a guard that wants two would fail.
"""
from __future__ import annotations

import copy
import json
from unittest.mock import patch

import pytest

from app.analyse import measure_counts
from app.analyse.clinical_note import may_be_clinical_note
from app.analyse.federation import FanoutResponse, FanoutResult, concat_series
from app.node.reader import NodeReader, ReadError
from tests.conftest import make_app

GUID = "00000000-0000-4000-8000-00000000c101"
NOTE_TEXT = "free text about the patient"
HEADERS = {"X-Source-Service": "gateway.pdhc", "X-Service-Key": "gw",
           "X-Access-Purpose": "statistics"}


def _obs(**over):
    return {"resourceType": "Observation", "id": "o1", "status": "final",
            "category": [{"coding": [{"code": "vital-signs"}]}],
            "code": {"coding": [{"system": "http://loinc.org", "code": "8867-4"}],
                     "text": "Heart rate"},
            "subject": {"reference": "Patient/p1"},
            "basedOn": [{"identifier": {"value": "sr-1"}}],
            "effectiveDateTime": "2026-12-01T08:00:00Z",
            "valueQuantity": {"value": 61, "unit": "/min"}, **over}


def _note(**over):
    note = _obs(valueString=NOTE_TEXT, **over)
    del note["valueQuantity"]
    return note


def _code(system, code):
    return {"code": {"coding": [{"system": system, "code": code}]}}


NOTES = {
    "guid": _note(**_code("https://plan.pdhc.se/concepts", GUID)),
    "guid-upper": _note(**_code("urn:pdhc:concept", GUID.upper())),
    "guid-in-uri": _note(**_code(None, f"urn:pdhc:concept/{GUID}")),
    "loinc": _note(**_code("http://loinc.org", "34109-9")),
    "loinc-canonicalised": _note(
        **_code("https://termbank.pdhc.se/CodeSystem/loinc", "34109-9")),
    "loinc-no-system": _note(code={"coding": [{"code": " 34109-9 "}]}),
    "loinc-second-coding": _note(code={"coding": [
        {"system": "http://loinc.org", "code": "8867-4"},
        {"system": "http://loinc.org", "code": "34109-9"}]}),
    "category": _note(category=[{"coding": [{"code": "clinical-note"}]}]),
    "category-case": _note(category=[{"coding": [{"code": "Clinical-Note"}]}]),
    "category-second": _note(category=[
        {"coding": [{"code": "vital-signs"}]},
        {"coding": [{"code": "clinical-note"}]}]),
    "category-not-a-list": _note(category={"coding": {"code": "clinical-note"}}),
}
NORMAL = {
    "measurement": _obs(),
    "text answer": _note(),
    "prose naming a marker": _note(note=[{"text": "see system/clinical-note"}]),
    "other loinc": _obs(**_code("http://loinc.org", "34109-90")),
    "other guid": _obs(**_code("urn:pdhc:concept", GUID[:-1] + "2")),
    "longer category": _obs(category=[{"coding": [{"code": "clinical-note-x"}]}]),
    "no code": {"resourceType": "Observation",
                "basedOn": [{"identifier": {"value": "sr-1"}}]},
}
each_note = pytest.mark.parametrize("note", NOTES.values(), ids=NOTES.keys())


def _results(*bodies):
    return [FanoutResult(cdr_id=f"cdr{i}", base_url="http://x", region_label="r",
                         ok=True, status_code=200, body=b, elapsed_ms=1)
            for i, b in enumerate(bodies, 3)]


def _bundle(*resources):
    return {"resourceType": "Bundle", "entry": [{"resource": r} for r in resources]}


def _get(module, url, *bodies):
    fan = FanoutResponse(mode="complete", results=_results(*bodies),
                         succeeded=[], failed=[])
    app = make_app(GATEWAY_PDHC_SERVICE_KEY="gw",
                   CDR_ENDPOINTS=[{"cdr_id": "cdr3", "base_url": "http://x"}])
    with patch(f"app.analyse.{module}.fanout", return_value=fan):
        r = app.test_client().get(url, headers=HEADERS)
    assert r.status_code == 200
    assert NOTE_TEXT not in r.get_data(as_text=True)
    return r.get_json()


# --- the named-patient endpoints -------------------------------------------

OBSERVATIONS = "/api/v1/observations?service_request=sr-1&patient=p1"


@each_note
def test_observations_drops_the_note_and_keeps_the_rest(note):
    body = _get("observations_search", OBSERVATIONS,
                _bundle(note, _obs()), _bundle(note))
    assert body["entry"] == [{"resource": _obs()}]
    assert body["total"] == 1


@pytest.mark.parametrize("obs", [o for k, o in NORMAL.items()
                                 if NOTE_TEXT not in json.dumps(o)])
def test_observations_passes_a_normal_one_unchanged(obs):
    before = copy.deepcopy(obs)
    body = _get("observations_search", OBSERVATIONS, _bundle(obs))
    assert body["entry"] == [{"resource": before}]


@pytest.mark.parametrize("marker", [
    {"metric": GUID}, {"code_canonical": f"urn:pdhc:concept/{GUID.upper()}"},
    {"code": "http://loinc.org|34109-9"}, {"category": "CLINICAL-NOTE"},
    {"raw_json": NOTES["category"]}])
def test_canonical_rows_drop_the_note(marker):
    ok = {"guid": "g1", "metric": "heart_rate", "value": 61}
    body = _get("canonical", "/api/v1/canonical/health_observations?patient_guid=p1",
                {"rows": [{"guid": "g2", "value_string": NOTE_TEXT, **marker}, ok]})
    assert body["rows"] == [{**ok, "_cdr_id": "cdr3"}]
    assert body["total"] == 1


@pytest.mark.parametrize("url", ["/api/v1/openehr/composition?patient=p1",
                                 "/api/v1/openehr/ehr/p1/compositions"])
@each_note
def test_compositions_drop_the_note(url, note):
    ok = {"guid": "c1", "content": [_obs()]}
    body = _get("openehr", url, {"compositions": [{"content": [note]}, ok]})
    assert body["compositions"] == [{**ok, "_cdr_id": "cdr3"}]


# --- the researcher workspace ----------------------------------------------

@each_note
def test_row_level_series_drop_the_note(note):
    rows = concat_series(_results(_bundle(note, _obs())))
    assert rows == [{**_obs(), "_cdr_id": "cdr3", "_region_label": "r"}]


@each_note
def test_measure_counts_leave_the_note_out(note):
    counts, _ = measure_counts.collect(_results(
        _bundle(note, _obs()),
        {"resourceType": "PdhcCounts", "counts": [
            {"patient": "p1", "code": f"urn:pdhc:concept/{GUID}", "n": 4},
            {"patient": "p1", "code": "http://loinc.org/8867-4", "n": 2}]}))
    assert counts == {"p1": {"http://loinc.org/8867-4": 3}}


# --- the node ---------------------------------------------------------------

@each_note
def test_the_node_never_reads_a_note_as_a_value(note):
    reader = NodeReader(base_url="http://x", service_key="k")
    rows = reader._rows(_bundle(note, _obs()), allowed={"p1"})
    assert [r["value"] for r in rows] == [61]


def test_a_note_for_an_unasked_patient_is_still_refused():
    reader = NodeReader(base_url="http://x", service_key="k")
    with pytest.raises(ReadError):
        reader._rows(_bundle(NOTES["guid"]), allowed={"p2"})


# --- the rule itself --------------------------------------------------------

@each_note
def test_any_single_marker_is_enough(note):
    assert may_be_clinical_note(note)


@pytest.mark.parametrize("obs", NORMAL.values(), ids=NORMAL.keys())
def test_nothing_else_is_taken_for_a_note(obs):
    assert not may_be_clinical_note(obs)


@pytest.mark.parametrize("value", [None, {}, [], "", 5])
def test_odd_input_does_not_raise(value):
    assert not may_be_clinical_note(value)
