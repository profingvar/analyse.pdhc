"""The question form: measurement, clinic and period instead of code."""
from __future__ import annotations

from datetime import datetime

import pytest

from app import auth
from app.analyse import choices as ch
from app.models.audit import AnalyseAudit
from app.node.reader import NodeReader, ReadError
from app.node.selection import month_of, select
from app.privacy.disclosure import DisclosurePolicy
from app.spec import AnalysisSpec, spec_hash
from app.testing import synth
from tests.nodeserver import PROJECT, PROJECT_KEY, SECRET, Node

K5 = DisclosurePolicy(k_min=5)
A, B = "unit-a", "unit-b"
OLD_HASH = ("sha256:682a78b1d5acc8db591d7c55b6b2c4b43"
            "59e7adee8af13a606d9ac3463c5e7fc")


def _spec(**over):
    return AnalysisSpec.model_validate({
        "title": "t", "purpose": "statistics", "sources": ["cdr1"],
        "cohort": {"include": [{"observation": "x", "op": ">=", "value": 0}]},
        "variables": [{"name": "v", "from": "x", "agg": "mean"}],
        "analyses": [{"type": "describe", "vars": ["v"]}], **over})


def _rows(n, clinic, when="2026-03-10T08:00:00Z", start=0, concept="x"):
    return [{"patient_guid": f"p{i}", "concept": concept, "value": 1.0,
             "clinic": clinic, "effective_at": when}
            for i in range(start, start + n)]


# ── the node's selection ──────────────────────────────────────────────

def test_without_a_choice_nothing_changes():
    rows = _rows(3, None)
    assert select(rows, _spec(), K5) == (rows, True)


def test_only_the_chosen_clinic_is_counted():
    kept, safe = select(_rows(6, A) + _rows(6, B, start=6), _spec(clinics=[A]), K5)
    assert safe and {r["clinic"] for r in kept} == {A} and len(kept) == 6


@pytest.mark.parametrize("others,safe", [(0, True), (1, False), (4, False), (5, True)])
def test_a_small_remainder_withholds_the_clinic(others, safe):
    rows = _rows(20, A) + _rows(others, B, start=20)
    assert select(rows, _spec(clinics=[A]), K5)[1] is safe


@pytest.mark.parametrize("others,safe", [(0, True), (4, False), (5, True)])
def test_a_small_remainder_withholds_the_period(others, safe):
    rows = _rows(20, A) + _rows(others, A, "2025-01-01T08:00:00Z", start=20)
    period = {"from": "2026-01", "to": "2026-12"}
    assert select(rows, _spec(period=period), K5)[1] is safe


def test_a_patient_seen_at_both_clinics_counts_as_left_out():
    """Their average differs between the two questions, so it would show."""
    rows = _rows(20, A) + _rows(1, B)
    assert select(rows, _spec(clinics=[A]), K5)[1] is False


def test_another_measurement_does_not_affect_the_answer():
    rows = _rows(20, A) + _rows(2, B, start=20, concept="y")
    kept, safe = select(rows, _spec(clinics=[A]), K5)
    assert safe and len(kept) == 20


def test_a_source_that_cannot_tell_clinics_apart_refuses():
    with pytest.raises(ReadError):
        select(_rows(6, None), _spec(clinics=[A]), K5)


@pytest.mark.parametrize("when,month", [
    ("2026-02-28T23:30:00Z", "2026-03"),          # after midnight in Sweden
    ("2026-02-28T22:30:00+00:00", "2026-02"),
    ("2026-02-28", "2026-02"), ("skräp", None), (None, None)])
def test_months_are_swedish_months(when, month):
    assert month_of(when) == month


def test_an_undated_value_is_outside_every_period():
    rows = _rows(6, A) + _rows(6, A, None, start=6)
    kept, _ = select(rows, _spec(period={"from": "2026-01", "to": "2026-12"}), K5)
    assert len(kept) == 6


# ── the question format ───────────────────────────────────────────────

def test_hashes_of_older_questions_are_unchanged():
    """Computed with the code as it stood before clinics and period existed."""
    assert spec_hash(_spec()) == OLD_HASH
    assert spec_hash(_spec(clinics=[A])) != OLD_HASH
    assert spec_hash(_spec(clinics=[A, B])) == spec_hash(_spec(clinics=[B, A]))


@pytest.mark.parametrize("bad", [
    {"period": {"from": "2026-05", "to": "2026-01"}},
    {"period": {"from": "2026-05-01", "to": "2026-05-02"}}, {"clinics": []}])
def test_bad_choices_are_refused(bad):
    with pytest.raises(ValueError):
        _spec(**bad)


def test_the_reader_asks_for_the_clinic_only_when_needed(monkeypatch):
    asked = []

    class R:
        status_code = 200

        @staticmethod
        def json():
            return {"entry": [{"resource": {
                "resourceType": "Observation", "subject": {"reference": "Patient/p1"},
                "meta": {"tag": [{"system": "urn:pdhc:patient-org-guid", "code": A}]}}}]}
    monkeypatch.setattr("app.node.reader.requests.get",
                        lambda url, params=None, **k: asked.append(params) or R)
    reader = NodeReader("http://cdr", "k")
    [row] = reader.read_observations(purpose="statistics", patient_guids=["p1"],
                                     with_clinic=True)
    reader.read_observations(purpose="statistics", patient_guids=["p1"])
    assert row["clinic"] == A
    assert asked[0]["_pdhc_patient_org"] == "1" and "_pdhc_patient_org" not in asked[1]


# ── the choices ───────────────────────────────────────────────────────

def test_periods_are_fixed_and_cover_the_data():
    p = ch.periods(2025, datetime(2026, 2, 3))
    assert p["last12"]["range"] == ("2025-02", "2026-01")
    assert p["2025Q4"]["range"] == ("2025-10", "2025-12")
    assert "2026Q1" in p and "2026Q2" not in p and "2024" not in p


def test_intervals_cover_the_spread():
    b = ch.bins_for(129.0, 5.0)
    assert b["width"] == 5 and b["range"][0] <= 114 and b["range"][1] >= 144
    assert ch.bins_for(1.0, 0) is None and ch.bins_for(None, None) is None


# ── the page, against real nodes ──────────────────────────────────────

X = "11111111-1111-4111-8111-111111111111"


@pytest.fixture
def live(app, monkeypatch):
    """Two sources, one clinic each: 100 patients at enhet-1, 100 at enhet-2,
    and three more at enhet-3 in the second source."""
    monkeypatch.setenv(f"ANALYSE_PROJECT_KEY_{PROJECT.upper()}", PROJECT_KEY)
    sources = synth.build(nodes=2, patients=200, seed=11, concept=X,
                          blocked_fraction=0)
    ids = sorted({r["patient_guid"] for r in sources[1].rows})[:3]
    for r in sources[1].rows:
        if r["patient_guid"] in ids:
            r["clinic"] = "enhet-3"
    nodes = [Node(s) for s in sources]
    app.config.update(ANALYSE_NODES={n.node_id: n.base_url for n in nodes},
                      ANALYSE_TRANSPORT_SECRET=SECRET, ANALYSE_PROJECT_ID=PROJECT)

    def held(config, sources, own):
        names = {f"enhet-{i}": f"Enhet {i}" for i in (1, 2, 3)}
        return ch.Choices(
            measures={X: {"name": "Vikt", "unit": "kg", "units": ["kg"]}},
            clinics=own if own is not None else names,
            periods=ch.periods(2026, datetime(2026, 12, 27)),
            unrestricted=own is None)
    monkeypatch.setattr(ch, "load", held)
    yield app
    for n in nodes:
        n.close()


def _as(monkeypatch, *affiliations, admin=False):
    monkeypatch.setattr(auth, "_DEV_BLOB", {
        **auth._DEV_BLOB, "is_su_admin": admin, "affiliations": [
            {"role": role, "care_unit_guid": unit, "care_unit_name": unit.title()}
            for role, unit in affiliations]})


def _ask(client, **form):
    r = client.post("/analysis/ask", data={"measure": X, **form})
    return r.status_code, r.get_data(as_text=True)


def test_an_answer_has_a_sentence_and_a_chart(live, client):
    status, page = _ask(client)
    assert status == 200
    assert "Vikt i genomsnitt" in page and "<svg" in page
    assert "Alla kliniker" in page and "200 patienter" in page


def test_one_clinic_is_answered_from_its_own_patients(live, client):
    _, page = _ask(client, clinic="enhet-1")
    assert "Bland 100 patienter" in page and "inga värden" in page


def test_a_clinic_whose_neighbour_is_small_gets_no_figure(live, client):
    """enhet-2 has 97 patients, but all minus enhet-2 would show enhet-3's 3."""
    _, page = _ask(client, clinic="enhet-2")
    assert "Det går inte att visa" in page and "skulle gå att räkna ut" in page
    assert "97" not in page and "i genomsnitt" not in page


def test_the_question_is_logged_with_clinic_and_period(live, client):
    _ask(client, clinic="enhet-1", period="2026")
    with live.app_context():
        rows = AnalyseAudit.query.filter_by(event_type="analysis_run").all()
        assert rows and all(
            r.payload_snapshot["clinics"] == ["enhet-1"]
            and r.payload_snapshot["period"] == {"from": "2026-01", "to": "2026-12"}
            for r in rows)


@pytest.mark.parametrize("form", [
    {"measure": "nej"}, {"clinic": "enhet-9"}, {"period": "2026-03-01"},
    {"agg": "slope"}])
def test_a_choice_not_on_offer_is_refused(live, client, form):
    status, page = _ask(client, **form)
    assert status == 400 and 'role="alert"' in page


def test_a_failed_run_shows_no_figure_and_keeps_the_choices(live, client):
    live.config["ANALYSE_PROJECT_ID"] = ""
    status, page = _ask(client, clinic="enhet-1")
    assert status == 502 and "kunde inte köras" in page
    assert 'value="enhet-1" selected' in page


# ── who may ask about what ────────────────────────────────────────────

def test_a_nurse_sees_and_reaches_only_their_own_clinic(live, client, monkeypatch):
    _as(monkeypatch, ("nurse", "enhet-1"))
    form = client.get("/analysis").get_data(as_text=True)
    assert "Enhet-1" in form and "enhet-2" not in form and "Alla " not in form
    assert _ask(client, clinic="enhet-2")[0] == 400
    _, page = _ask(client)                       # no clinic named: still theirs
    assert "Bland 100 patienter" in page and "Alla kliniker" not in page


def test_a_role_without_follow_up_gives_no_clinic(live, client, monkeypatch):
    _as(monkeypatch, ("doctor", "enhet-1"), ("other_care", "enhet-2"))
    assert "enhet-2" not in client.get("/analysis").get_data(as_text=True)
    _as(monkeypatch, ("other_care", "enhet-2"))
    assert client.get("/analysis").status_code == 403
    assert _ask(client)[0] == 403


def test_care_staff_cannot_write_questions_as_code(live, client, monkeypatch):
    _as(monkeypatch, ("doctor", "enhet-1"))
    assert client.get("/analysis/expert").status_code == 403
    assert client.post("/analysis/run", json={}).status_code == 403
    r = client.get("/")
    assert r.status_code == 302 and r.headers["Location"].endswith("/analysis")


def test_a_researcher_keeps_both_pages(live, client, monkeypatch):
    _as(monkeypatch, ("researcher", "enhet-1"))
    assert "Alla kliniker" in client.get("/analysis").get_data(as_text=True)
    assert client.get("/analysis/expert").status_code == 200
    assert client.get("/").status_code == 200


# ── where the lists come from ─────────────────────────────────────────

def _inventory(monkeypatch, bodies):
    from app.analyse import federation
    asked = {}

    def fake(registry, *, path, cdr_ids, **_):
        asked.update(path=path, cdr_ids=cdr_ids)
        return federation.FanoutResponse("complete", [
            federation.FanoutResult(k, "", "", b is not None, 200, b, 1)
            for k, b in bodies.items()], [], [])
    monkeypatch.setattr(federation, "fanout", fake)
    monkeypatch.setattr("app.analyse.concept_display.fill_displays", lambda *a, **k: 0)
    return asked


def _concept(guid, name, units, **over):
    return {"binding": "plan_concept", "concept_guid": guid, "display": name,
            "units": units, "first_seen": "2025-06-01T00:00:00", **over}


def test_the_lists_come_from_what_the_sources_hold(app, monkeypatch):
    _inventory(monkeypatch, {
        "cdr2": {"clinics": [A], "concepts": [
            _concept("g1", "Vikt", {"kg": 5}), _concept("g2", "Ja/nej", {})]},
        "cdr3": {"clinics": [B], "concepts": [_concept("g1", None, {"g": 9})]},
        "cdr4": None})
    monkeypatch.setattr(ch, "clinic_names", lambda base: {A: "Kliniken"})
    c = ch.load(app.config, ["cdr2", "cdr3", "cdr4"], None)
    assert c.measures == {"g1": {"name": "Vikt", "unit": "g", "units": ["g", "kg"]}}
    assert c.clinics == {A: "Kliniken", B: "Okänd klinik unit-b"}
    assert c.silent == ["cdr4"] and "2025" in c.periods


def test_own_clinics_are_never_widened_by_the_sources(app, monkeypatch):
    _inventory(monkeypatch, {"cdr2": {"clinics": [A, B], "concepts": []}})
    c = ch.load(app.config, ["cdr2"], {A: "Min"})
    assert c.clinics == {A: "Min"} and not c.unrestricted
