"""T-0040: the question form tells similar concepts apart, and says how many
readings each has, without exposing a small group or a Clinical Note."""
from __future__ import annotations

import re
from datetime import datetime

import pytest

from app import auth
from app.analyse import choices as ch
from app.analyse import federation
from app.analyse.clinical_note import CONCEPT_GUID as NOTE

BP = "64928bff-9a46-472a-bbf1-dcfc694f945b"
SBP = "abf6ba5f-0b82-4163-94ec-4b6eb111cd2b"
YES_NO = "77777777-0b82-4163-94ec-4b6eb111cd2b"


def _c(guid, name, observations, patients, units=("mmHg",), **over):
    return {"binding": "plan_concept", "concept_guid": guid, "display": name,
            "code_canonical": f"urn:pdhc:concept/{guid}",
            "observations": observations, "patients": patients,
            "units": {u: observations or 1 for u in units},
            "first_seen": "2025-06-01T00:00:00", **over}


@pytest.fixture
def held(app, monkeypatch):
    """held({source: [concepts] or None}) sets what the sources answer."""
    calls = []

    def setup(sources, k=5):
        def fake(registry, *, path, cdr_ids, **_):
            calls.append(path)
            return federation.FanoutResponse("complete", [
                federation.FanoutResult(
                    s, "", "", c is not None, 200,
                    None if c is None else
                    {"concepts": c, "clinics": ["enhet-1"], "k_min": k}, 1)
                for s, c in sources.items()], [], [])
        monkeypatch.setattr(federation, "fanout", fake)
        monkeypatch.setattr("app.routes.analysis._can_run_live", lambda: True)
        monkeypatch.setattr("app.routes.analysis._live_sources",
                            lambda: list(sources))
        return calls
    monkeypatch.setattr("app.analyse.concept_display.fill_displays",
                        lambda *a, **k: 0)
    monkeypatch.setattr(ch, "clinic_names", lambda base: {})
    return setup


def _page(client):
    r = client.get("/analysis")
    assert r.status_code == 200
    return r.get_data(as_text=True)


def _options(page, select):
    body = re.search(rf'<select id="{select}".*?</select>', page, re.S).group(0)
    return {v: (title, text.replace("\u00a0", " ")) for v, title, text in
            re.findall(r'<option value="([^"]+)"[^>]*? title="([^"]*)"[^>]*>'
                       r'([^<]*)</option>', body)}


def test_similar_names_are_told_apart_in_both_measure_lists(held, client):
    calls = held({"cdr2": [_c(BP, "bp_systolic", 3000, 50),
                           _c(SBP, "systolic-blood-pressure", 12, 6)],
                  "cdr3": [_c(BP, "bp_systolic", 400, 20)]})
    page = _page(client)
    for select in ("measure", "measure2"):
        assert _options(page, select) == {
            BP: (BP, "bp_systolic (mmHg) · 3 400 mätningar · 64928bff…"),
            SBP: (SBP, "systolic-blood-pressure (mmHg) · 12 mätningar · abf6ba5f…")}
    assert calls == ["/api/v1/concept-inventory"]      # no extra request


def test_every_other_concept_list_names_the_guid(held, client):
    held({"cdr2": [_c(BP, "bp_systolic", 3400, 50),
                   _c(YES_NO, "Rökare", 60, 40, units=())]})
    page = _page(client)
    want = (YES_NO, "Rökare · 60 mätningar · 77777777…")
    for select in ("category", "category2", "km_event", "km_group",
                   "compare_var", "outcome_binary"):
        assert _options(page, select)[f"coded:{YES_NO}"] == want
    assert _options(page, "category")[f"count:{BP}"][1] == \
        "Antal mätningar av bp_systolic · 64928bff…"
    boxes = page.split('id="predictors"')[1].split("</div>")[0]
    assert f'title="{BP}"' in boxes and "64928bff…" in boxes
    assert "Rökare · 60" in boxes and "demographics." not in boxes


def test_guids_that_start_alike_are_shown_in_full():
    a, b = (f"00000000-0000-4000-8000-00000000000{i}" for i in (1, 2))
    c = ch.Choices(measures={g: {"name": "x", "unit": "u"} for g in (a, b, BP)})
    assert c.label(a).endswith(a) and c.label(b).endswith(b)
    assert c.label(BP) == "x (u) · 64928bff…"


@pytest.mark.parametrize("patients", ["<5", "<10", 4, 1, 0, None, "50", True, 7.0])
def test_a_small_or_unreadable_group_shows_no_number(held, client, patients):
    held({"cdr2": [_c(BP, "bp_systolic", 98765, patients)]})
    page = _page(client)
    assert _options(page, "measure")[BP][1] == \
        "bp_systolic (mmHg) · antal visas inte · 64928bff…"
    assert "98765" not in page and "98\u00a0765" not in page


def test_exactly_five_patients_is_enough(held, client):
    held({"cdr2": [_c(BP, "bp_systolic", 9, 5)]})
    assert "· 9 mätningar ·" in _options(_page(client), "measure")[BP][1]


def test_a_sources_own_higher_floor_is_respected(held, client):
    held({"cdr2": [_c(BP, "bp_systolic", 900, 8)]}, k=10)
    assert "antal visas inte" in _options(_page(client), "measure")[BP][1]


def test_a_small_source_is_left_out_of_the_total(held, client):
    """Neither its readings nor a total that contains them."""
    held({"cdr2": [_c(BP, "bp_systolic", 3400, 50)],
          "cdr3": [_c(BP, "bp_systolic", 17, "<5")]})
    page = _page(client).replace("\u00a0", " ")
    assert "· minst 3 400 mätningar ·" in page and "3 417" not in page


def test_small_sources_do_not_add_up_to_a_number(held, client):
    held({"cdr2": [_c(BP, "bp_systolic", 11, 4)],
          "cdr3": [_c(BP, "bp_systolic", 12, 4)]})
    assert "antal visas inte" in _options(_page(client), "measure")[BP][1]


def test_readings_in_a_source_without_units_count(held, client):
    held({"cdr2": [_c(BP, "bp_systolic", 1000, 50)],
          "cdr6": [_c(BP, None, 387000, 90, units=())]})
    assert "· 388 000 mätningar ·" in _options(_page(client), "measure")[BP][1]


def test_a_silent_source_makes_the_number_a_minimum(held, client):
    held({"cdr2": [_c(BP, "bp_systolic", 3400, 50)], "cdr3": None})
    page = _page(client)
    assert "minst 3 400" in _options(page, "measure")[BP][1]
    assert "Kunde inte läsa" in page


@pytest.mark.parametrize("bad", [None, "many", -1.5, [], {}])
def test_bad_counts_never_break_the_page(held, client, bad):
    c = _c(BP, "bp_systolic", 1, 50)
    c["observations"] = bad
    held({"cdr2": [c]})
    assert "antal visas inte" in _options(_page(client), "measure")[BP][1]


def test_counts_missing_altogether_never_break_the_page(held, client):
    c = _c(BP, "bp_systolic", 1, 50)
    del c["observations"], c["patients"]
    held({"cdr2": [c]})
    assert BP in _options(_page(client), "measure")


def test_all_sources_down_still_gives_a_page(held, client):
    held({"cdr2": None})
    assert "Det finns inga mätvärden" in _page(client)


def test_staff_limited_to_a_clinic_get_the_guid_but_no_count(held, client,
                                                             monkeypatch):
    """All clinics minus their own could leave a small neighbour's readings."""
    monkeypatch.setattr(auth, "_DEV_BLOB", {
        **auth._DEV_BLOB, "is_su_admin": False, "affiliations": [
            {"role": "nurse", "care_unit_guid": "enhet-1",
             "care_unit_name": "Enhet 1"}]})
    held({"cdr2": [_c(BP, "bp_systolic", 3400, 50)]})
    page = _page(client)
    assert _options(page, "measure")[BP] == (BP, "bp_systolic (mmHg) · 64928bff…")
    assert "3\u00a0400" not in page and "3400" not in page


@pytest.mark.parametrize("units", [("text",), ()])
@pytest.mark.parametrize("note", [
    {"guid": NOTE}, {"guid": NOTE.upper()},
    {"guid": SBP, "code": "34109-9"},
    {"guid": SBP, "code_canonical": "https://t/CodeSystem/loinc/34109-9"},
    {"guid": SBP, "category": "clinical-note"}])
def test_clinical_notes_are_never_listed_or_counted(held, client, note, units):
    note = dict(note)
    guid = note.pop("guid")
    held({"cdr2": [_c(BP, "bp_systolic", 3400, 50),
                   _c(guid, "Anteckning", 98765, 500, units, **note)],
          # The same concept, from a source that lost the marker.
          "cdr3": [_c(guid, "Anteckning", 98765, 500, units)]})
    page = _page(client)
    assert guid not in page and "Anteckning" not in page
    assert "98\u00a0765" not in page and "98765" not in page
    assert client.post("/analysis/ask", data={"measure": guid}).status_code == 400


def test_a_note_named_only_by_plan_is_dropped(held, client, monkeypatch):
    def fill(concepts, base):
        for c in concepts:
            c["display"] = c["display"] or "clinical-note"
    held({"cdr2": [_c(BP, "bp_systolic", 3400, 50), _c(SBP, None, 98765, 500)]})
    monkeypatch.setattr("app.analyse.concept_display.fill_displays", fill)
    assert list(_options(_page(client), "measure")) == [BP]


def test_the_question_itself_does_not_carry_the_label():
    """A count in the name would change the spec's hash with every reading."""
    c = ch.Choices(
        measures={BP: {"name": "bp_systolic", "unit": "mmHg", "units": ["mmHg"]}},
        coded={YES_NO: {"name": "Rökare"}}, unrestricted=True,
        periods=ch.periods(2026, datetime(2026, 12, 27)),
        readings={BP: ch.Readings(3400), YES_NO: ch.Readings(60)})
    for form in ({}, {"analysis": "frequency", "category": f"coded:{YES_NO}"}):
        spec, asked = ch.build({"measure": BP, **form}, c, ["cdr2"])
        assert "·" not in str(spec) + str(asked)
