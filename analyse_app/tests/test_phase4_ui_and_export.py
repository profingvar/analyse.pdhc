"""Phase 4 — the non-expert question form, the answer view and F13 exports.

Plan: pdhc-knowledge/architecture/analyse-renovation-plan.md (approved
2026-12-30). Everything here runs against the synthetic federation (three
sources driven through the REAL node and coordinator code), so no figure in
these tests describes a real patient.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

import pytest

from app import auth
from app.analyse import choices as ch
from app.coordinator.merge import RunResult, SourceStatus
from app.privacy.disclosure import SUPPRESSED
from app.spec import AnalysisSpec

G1, G2 = "measure-one", "measure-two"
EXTERNAL = re.compile(
    r"""(?:src|href)\s*=\s*["']?(?:https?:)?//|@import|<link[^>]+stylesheet""",
    re.IGNORECASE)


def _choices(**over) -> ch.Choices:
    return ch.Choices(
        measures={G1: {"name": "Vikt", "unit": "kg", "units": ["kg"]},
                  G2: {"name": "Längd", "unit": "cm", "units": ["cm"]}},
        clinics={"enhet-1": "Enhet 1"},
        periods=ch.periods(2026, datetime(2026, 12, 27)),
        unrestricted=True, **over)


def _build(**form):
    raw, asked = ch.build({"measure": G1, **form}, _choices(), ["cdr1", "cdr2"])
    AnalysisSpec.model_validate(raw)            # every built spec is valid
    return raw, asked


def _ask(client, **form):
    data = {"measure": "x", **form}
    r = client.post("/analysis/ask", data=data)
    return r.status_code, r.get_data(as_text=True)


def _run_id(page: str) -> str:
    m = re.search(r"/analysis/([a-z]{24})/export\.csv", page)
    assert m, "the answer page offers no export"
    return m.group(1)


def _cards(page: str) -> list[str]:
    return re.findall(r'<section class="card result".*?</section>', page,
                      re.DOTALL)


def _as_user(monkeypatch, guid, *affiliations, admin=True):
    monkeypatch.setattr(auth, "_DEV_BLOB", {
        **auth._DEV_BLOB, "user_guid": guid, "is_su_admin": admin,
        "affiliations": [
            {"role": role, "care_unit_guid": unit, "care_unit_name": unit}
            for role, unit in affiliations]})


# ── the question form ─────────────────────────────────────────────────

class TestQuestionForm:
    def test_every_release_1_question_is_offered(self, client):
        page = client.get("/analysis").get_data(as_text=True)
        for kind in ("describe", "histogram", "frequency", "completeness",
                     "correlation", "crosstab", "compare_groups",
                     "over_time", "paired_change"):
            assert f'name="analysis" value="{kind}"' in page, kind

    def test_anonymity_selector_offers_5_10_20_with_5_as_default(self, client):
        page = client.get("/analysis").get_data(as_text=True)
        sel = re.search(r'<select id="k_min".*?</select>', page, re.DOTALL)
        assert sel
        opts = re.findall(r'<option value="(\d+)"( selected)?', sel.group(0))
        assert [v for v, _ in opts] == ["5", "10", "20"]
        assert [v for v, s in opts if s] == ["5"]
        assert "minst sin egen lägsta nivå" in page   # the node floor note

    def test_confidence_selector_offers_90_95_99_with_95_as_default(self, client):
        page = client.get("/analysis").get_data(as_text=True)
        sel = re.search(r'<select id="ci_level".*?</select>', page, re.DOTALL)
        opts = re.findall(r'<option value="([\d.]+)"( selected)?', sel.group(0))
        assert [v for v, _ in opts] == ["0.90", "0.95", "0.99"]
        assert [v for v, s in opts if s] == ["0.95"]

    def test_the_cohort_filter_bar_is_complete(self, client):
        page = client.get("/analysis").get_data(as_text=True)
        for name in ("age_min", "age_max", "min_completeness", "clinic",
                     "period"):
            assert f'name="{name}"' in page, name
        for sex in ("female", "male", "other", "unknown"):
            assert f'name="sex" value="{sex}"' in page
        for purpose in ("quality_followup", "research"):
            assert f'<option value="{purpose}"' in page
        assert 'name="dedup" value="1"' in page
        assert "travelling-patient deduplication" in page

    def test_the_form_loads_nothing_from_another_origin(self, client):
        page = client.get("/analysis").get_data(as_text=True)
        assert not EXTERNAL.search(page)
        assert not re.search(r"<script[^>]*src", page)   # inline only (T-0043)

    def test_the_form_still_posts_to_the_same_gated_route(self, client):
        page = client.get("/analysis").get_data(as_text=True)
        assert 'action="/analysis/ask"' in page and 'method="post"' in page


# ── the form becomes a spec ───────────────────────────────────────────

class TestFormToSpec:
    def test_the_original_form_builds_the_original_spec(self):
        raw, asked = _build()
        assert raw["analyses"] == [{"type": "describe", "vars": ["Vikt"]}]
        for key in ("k_min", "ci_level", "filters", "linkage"):
            assert key not in raw
        assert raw["title"].startswith("Vikt: ")
        assert asked["analysis"] == "describe"

    def test_crosstab(self):
        raw, _ = _build(analysis="crosstab", category="sex",
                        category2=f"count:{G1}")
        assert raw["analyses"] == [{"type": "crosstab", "row": "Kön",
                                    "col": "Antal mätningar av Vikt"}]
        froms = {v["name"]: v for v in raw["variables"]}
        assert froms["Kön"]["from"] == "demographics.sex"
        assert "agg" not in froms["Kön"]
        assert froms["Antal mätningar av Vikt"]["agg"] == "count"

    def test_crosstab_needs_two_different_answers(self):
        with pytest.raises(ch.BadChoice):
            _build(analysis="crosstab", category="sex", category2="sex")
        with pytest.raises(ch.BadChoice):
            _build(analysis="crosstab", category="nope", category2="sex")

    def test_paired_change(self):
        raw, _ = _build(analysis="paired_change", improved_when="lower")
        [a] = raw["analyses"]
        assert a["type"] == "paired_change" and a["improved_when"] == "lower"
        aggs = {v["name"]: v["agg"] for v in raw["variables"]}
        assert aggs[a["before"]] == "first" and aggs[a["after"]] == "last"
        raw, _ = _build(analysis="paired_change")
        assert "improved_when" not in raw["analyses"][0]

    def test_correlation_with_k_ci_filters_and_dedup(self):
        raw, asked = _build(
            analysis="correlation", measure2=G2, k_min="10", ci_level="0.99",
            age_min="18", age_max="80", sex=["female", "male"],
            consent="research", min_completeness="50", dedup="1")
        assert raw["analyses"] == [{"type": "correlation", "method": "pearson",
                                    "vars": ["Vikt", "Längd"]}]
        assert raw["k_min"] == 10 and raw["ci_level"] == 0.99
        assert raw["filters"] == {"age_min": 18, "age_max": 80,
                                  "sex": ["female", "male"],
                                  "consent": "research",
                                  "min_completeness": 0.5}
        assert raw["linkage"] == "federation_sketch"
        spec = AnalysisSpec.model_validate(raw)
        assert spec.k_min == 10 and spec.ci_level == 0.99
        assert asked["k_min"] == 10 and asked["dedup"] is True

    def test_correlation_of_one_measure_is_first_against_latest(self):
        raw, _ = _build(analysis="correlation", measure2=G1)
        assert [v["agg"] for v in raw["variables"]] == ["first", "last"]

    def test_correlation_needs_a_second_measure(self):
        with pytest.raises(ch.BadChoice):
            _build(analysis="correlation")

    def test_every_sex_is_no_filter_at_all(self):
        raw, _ = _build(sex=["female", "male", "other", "unknown"])
        assert "filters" not in raw

    def test_compare_groups_splits_by_age(self):
        raw, _ = _build(analysis="compare_groups", split_age="65",
                        period="2026")
        assert [g["name"] for g in raw["groups"]] == ["Under 65 år",
                                                      "65 år och äldre"]
        assert raw["groups"][0]["where"]["födelseår"] == {"gt": 2026 - 65}

    def test_over_time_has_an_index_event(self):
        raw, _ = _build(analysis="over_time", trend_step="week")
        assert raw["index_event"] == {"observation": G1}
        assert raw["analyses"][0]["bin_days"] == 7

    @pytest.mark.parametrize("bad", [
        {"k_min": "7"}, {"k_min": "x"}, {"ci_level": "0.80"},
        {"analysis": "regression"}, {"age_min": "50", "age_max": "40"},
        {"age_min": "-1"}, {"sex": ["female", "robot"]},
        {"consent": "marketing"}, {"min_completeness": "120"},
        {"analysis": "compare_groups", "split_age": "33"},
        {"analysis": "over_time", "trend_step": "decade"},
        {"analysis": "paired_change", "improved_when": "sideways"}])
    def test_a_choice_not_on_offer_is_refused(self, bad):
        with pytest.raises(ch.BadChoice):
            _build(**bad)

    def test_a_refused_choice_is_a_400_with_the_reason(self, client):
        status, page = _ask(client, k_min="3")
        assert status == 400 and 'role="alert"' in page


# ── the answer view ───────────────────────────────────────────────────

class TestAnswerView:
    def test_every_card_carries_the_anonymity_stamp_and_ci_level(self, client):
        status, page = _ask(client, analysis="paired_change", k_min="10",
                            ci_level="0.90")
        assert status == 200
        cards = _cards(page)
        assert cards
        for card in cards:
            assert ("Anonymity threshold: k ≥ 10 · Secondary suppression "
                    "active · CI level 90%") in card

    def test_the_answer_page_loads_nothing_from_another_origin(self, client):
        _, page = _ask(client, analysis="correlation", measure2="x")
        assert not EXTERNAL.search(page)
        assert "<script" not in page

    def test_f5_draws_the_line_and_band_and_never_a_patient(self, client):
        status, page = _ask(client, analysis="correlation", measure2="x",
                            ci_level="0.99")
        assert status == 200
        [card] = _cards(page)
        assert 'class="ols-line"' in card and 'class="ci-band"' in card
        assert "99% confidence band" in card
        # No scatter: no per-patient mark of any kind.
        assert "<circle" not in card and "<ellipse" not in card
        for stat in ("Lutning", "Skärningspunkt", "R²", "p (lutning)",
                     "Lutningens 99% KI", "Patienter (n)"):
            assert stat in card, stat

    def test_f5_suppressed_pair_says_so_and_draws_nothing(self, app):
        from app.routes.analysis import _render_result
        result = RunResult(results=[{
            "kind": "correlation", "exactness": "exact",
            "pooled": {"a|b": {"n": SUPPRESSED, "r": None,
                               "suppressed": True}},
            "metadata": {"effective_k": 5, "ci_level": 0.95,
                         "anonymity": "Anonymity threshold: k ≥ 5"}}],
            provenance={"effective_k": 5, "ci_level": 0.95})
        with app.test_request_context():
            [b] = _render_result(result, "synthetic", "sv")["blocks"]
        assert "För få patienter" in b["sentence"]
        assert b["svg"] is None

    def test_f6_crosstab_with_totals_and_chi_square(self, client):
        _, page = _ask(client, analysis="crosstab", category="sex",
                       category2="count:x")
        [card] = _cards(page)
        assert '<table class="figures crosstab">' in card
        assert "<tfoot>" in card and "Totalt" in card
        assert "Kvinna" in card and "Man" in card
        assert "Chi-två" in card and "Cramérs V" in card
        # Numeric categories in reading order, not text order.
        heads = re.findall(r'<th scope="col">(\d+)</th>', card)
        assert heads == sorted(heads, key=int)

    def test_f6_suppressed_cells_are_marked_and_chi_square_withheld(self, client):
        _, page = _ask(client, analysis="crosstab", category="sex",
                       category2="count:x", k_min="20")
        [card] = _cards(page)
        assert '<td class="suppressed"' in card and "&lt;20" in card
        assert "withheld due to cell suppression" in card
        assert "Chi-två =" not in card

    def test_f7_intervals_at_the_selected_level(self, client):
        _, page = _ask(client, analysis="compare_groups", ci_level="0.90")
        [card] = _cards(page)
        assert "90% KI" in card and "90 % konfidensintervall" in card
        assert "95 % konfidensintervall" not in card
        assert "<svg" in card

    def test_f7_older_results_with_only_ci95_still_render(self, app):
        from app.routes.analysis import _render_result
        result = RunResult(results=[{
            "kind": "compare_groups", "exactness": "exact",
            "pooled": {"suppressed": False,
                       "groups": {"A": {"n": 20, "mean": 1.0,
                                        "ci95": [0.5, 1.5]},
                                  "B": {"n": 30, "mean": 2.0,
                                        "ci95": [1.5, 2.5]}},
                       "comparisons": {"A vs B": {"difference": 1.0,
                                                  "ci95": [0.2, 1.8]}}}}],
            provenance={"k_min_applied": 5})
        with app.test_request_context():
            [b] = _render_result(result, "synthetic", "sv")["blocks"]
        assert "95% KI" in b["table"] and "0.50–1.50" in b["table"]
        assert "95 % konfidensintervall 0.2–1.8" in b["sentence"]

    def test_f9_intervals_at_the_selected_level(self, client):
        _, page = _ask(client, analysis="over_time", trend_step="week",
                       ci_level="0.99")
        [card] = _cards(page)
        assert "99% KI" in card and "CI level 99%" in card
        assert "<polygon" in card                  # the band

    def test_f10_paired_change(self, client):
        _, page = _ask(client, analysis="paired_change",
                       improved_when="lower")
        [card] = _cards(page)
        for label in ("Medelförändring", "95% KI", "Parat t-test: t", "p",
                      "Effektstorlek (d_z)", "Ökade", "Minskade",
                      "Andel förbättrade (lägre är bättre)"):
            assert label in card, label
        assert "konfidensintervall" in card

    def test_f10_hidden_direction_counts_stay_hidden(self, app):
        from app.routes.analysis import _render_result
        pooled = {"suppressed": False, "n": 40, "mean_change": -1.2,
                  "sd_change": 2.0, "se": 0.3, "dof": 39, "t": -4.0,
                  "p_value": 0.0003, "effect_size_dz": -0.6,
                  "ci": [-1.8, -0.6], "ci_low": -1.8, "ci_high": -0.6,
                  "ci_level": 0.95, "n_increased": SUPPRESSED,
                  "n_decreased": SUPPRESSED, "n_unchanged": SUPPRESSED,
                  "pct_increased": SUPPRESSED, "pct_decreased": SUPPRESSED,
                  "pct_improved": SUPPRESSED, "improved_when": "lower",
                  "unpaired": 0}
        result = RunResult(results=[{"kind": "paired_change",
                                     "exactness": "exact", "pooled": pooled}],
                           provenance={"effective_k": 10})
        with app.test_request_context():
            [b] = _render_result(result, "synthetic", "sv")["blocks"]
        assert "&lt;10" in b["table"]
        assert "förbättrades" not in b["sentence"]
        assert any("för liten" in n for n in b["notes"])

    def test_q1_deduplication_banner(self, client):
        _, page = _ask(client, dedup="1")
        assert '<div class="dedup"' in page
        assert "Summa över källorna" in page
        assert "Uppskattat antal unika patienter" in page

    def test_q1_hidden_overlap_hides_the_unique_count(self, app):
        from app.routes.analysis import _render_result
        result = RunResult(
            results=[], provenance={"effective_k": 5},
            deduplication={"method": "hyperloglog", "n_sum": 120,
                           "n_unique_estimated": SUPPRESSED,
                           "overlap_estimated": SUPPRESSED,
                           "pairwise_overlap": {"a|b": SUPPRESSED},
                           "sources": ["a", "b"],
                           "sources_without_sketch": []})
        with app.test_request_context():
            d = _render_result(result, "synthetic", "sv")["dedup"]
        assert d["n_unique"] is None and d["n_sum"] == 120
        assert d["overlap"] == "<5" and d["pairs"][0]["overlap"] == "<5"
        assert any("visas inte" in line for line in d["lines"])

    def test_no_dedup_banner_without_the_checkbox(self, client):
        _, page = _ask(client)
        assert '<div class="dedup"' not in page


# ── F13 exports ───────────────────────────────────────────────────────

FORBIDDEN = ("TEST-P", "synthtok", "patient_guid", '"pid"', "federation_token",
             "consent_flags")
GUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-"
                  r"[0-9a-f]{12}\b", re.IGNORECASE)


def _no_patient_data(text: str) -> None:
    for bad in FORBIDDEN:
        assert bad not in text, bad
    assert not GUID.search(text)


class TestExports:
    def test_csv_carries_the_caption_and_the_aggregates(self, client):
        _, page = _ask(client, analysis="crosstab", category="sex",
                       category2="count:x", k_min="10", ci_level="0.99")
        r = client.get(f"/analysis/{_run_id(page)}/export.csv")
        assert r.status_code == 200 and r.mimetype == "text/csv"
        assert "attachment" in r.headers["Content-Disposition"]
        body = r.get_data(as_text=True)
        head = [ln for ln in body.splitlines() if ln.startswith("#")]
        assert head[0] == ("# Anonymity threshold: k ≥ 10 · Secondary "
                           "suppression active")
        assert "# effective_k: 10" in head and "# ci_level: 0.99" in head
        assert any(ln.startswith("# spec_hash: sha256:") for ln in head)
        assert any(ln.startswith("# exported_from_run_at: 20") for ln in head)
        assert "0,crosstab,cells[0][0]," in body
        _no_patient_data(body)

    def test_csv_exports_suppressed_cells_as_hidden(self, client):
        _, page = _ask(client, analysis="crosstab", category="sex",
                       category2="count:x", k_min="20")
        body = client.get(f"/analysis/{_run_id(page)}/export.csv") \
            .get_data(as_text=True)
        assert ",<k" in body

    def test_receipt_is_reproducible_and_aggregate_only(self, client):
        _, page = _ask(client, analysis="correlation", measure2="x",
                       ci_level="0.90", dedup="1")
        r = client.get(f"/analysis/{_run_id(page)}/receipt.json")
        assert r.status_code == 200 and r.mimetype == "application/json"
        rec = json.loads(r.get_data(as_text=True))
        assert rec["effective_k"] == 5 and rec["ci_level"] == 0.90
        assert rec["anonymity"].startswith("Anonymity threshold: k ≥ 5")
        assert rec["spec_hash"].startswith("sha256:")
        spec = AnalysisSpec.model_validate(rec["spec"])
        from app.spec import spec_hash
        assert spec_hash(spec) == rec["spec_hash"]       # reproducible
        assert {n["source"] for n in rec["participating_nodes"]} == \
            {"cdr1", "cdr2", "cdr3"}
        assert rec["results"][0]["kind"] == "correlation"
        assert rec["deduplication"]["n_sum"] > 0
        assert rec["timestamp"].startswith("20")
        _no_patient_data(r.get_data(as_text=True))

    def test_chart_svg_embeds_the_caption(self, client):
        _, page = _ask(client, analysis="correlation", measure2="x",
                       k_min="20")
        r = client.get(f"/analysis/{_run_id(page)}/chart/0.svg")
        assert r.status_code == 200 and r.mimetype == "image/svg+xml"
        svg = r.get_data(as_text=True)
        desc = re.search(r"<desc>(.*?)</desc>", svg, re.DOTALL).group(1)
        assert "Anonymity threshold: k ≥ 20" in desc
        assert re.search(r'<text[^>]*class="anonymity"[^>]*>Anonymity '
                         r'threshold: k ≥ 20', svg)
        assert "<circle" not in svg
        _no_patient_data(svg)

    def test_a_card_without_a_chart_has_no_svg_download(self, client):
        _, page = _ask(client, analysis="frequency", category="sex")
        assert client.get(
            f"/analysis/{_run_id(page)}/chart/0.svg").status_code == 404

    def test_export_buttons_sit_behind_a_reminder(self, client):
        _, page = _ask(client)
        panel = re.search(r'<details class="card export">.*?</details>',
                          page, re.DOTALL).group(0)
        assert "<summary>" in panel
        assert "k-anonymiserad statistik" in panel
        assert "aggregate k-anonymised statistics" in panel
        for path in ("export.csv", "receipt.json", "chart/1.svg"):
            assert path in panel, path

    def test_someone_else_cannot_export_my_run(self, client, monkeypatch):
        _, page = _ask(client)
        run_id = _run_id(page)
        _as_user(monkeypatch, "11111111-2222-4333-8444-555555555555")
        for path in ("export.csv", "receipt.json", "chart/1.svg"):
            assert client.get(f"/analysis/{run_id}/{path}").status_code == 404

    def test_a_role_without_follow_up_cannot_export(self, client, monkeypatch):
        _, page = _ask(client)
        run_id = _run_id(page)
        _as_user(monkeypatch, auth._DEV_BLOB["user_guid"],
                 ("other_care", "enhet-1"), admin=False)
        assert client.get(f"/analysis/{run_id}/export.csv").status_code == 403
        assert client.get(f"/analysis/{run_id}/receipt.json").status_code == 403

    @pytest.mark.parametrize("run_id", [
        "nosuchrunnosuchrunnosuch", "short", "../../etc/passwd",
        "ABCDEFGHIJKLMNOPQRSTUVWX"])
    def test_an_unknown_run_is_404(self, client, run_id):
        assert client.get(f"/analysis/{run_id}/export.csv").status_code == 404

    def test_an_expired_run_cannot_be_exported(self, app, client):
        from app.extensions import db
        from app.models.run import AnalysisRun
        _, page = _ask(client)
        run_id = _run_id(page)
        with app.app_context():
            row = db.session.get(AnalysisRun, run_id)
            row.created_at = datetime.now(timezone.utc) - timedelta(hours=25)
            db.session.commit()
        assert client.get(f"/analysis/{run_id}/export.csv").status_code == 404

    def test_an_export_is_audited(self, app, client):
        from app.models.audit import AnalyseAudit
        _, page = _ask(client)
        client.get(f"/analysis/{_run_id(page)}/receipt.json")
        with app.app_context():
            rows = AnalyseAudit.query.filter_by(
                event_type="analysis_export").all()
            assert len(rows) == 1
            assert rows[0].payload_snapshot["export"] == "receipt.json"
            assert rows[0].spec_hash.startswith("sha256:")

    def test_the_stored_run_holds_no_patient_data(self, app, client):
        from app.extensions import db
        from app.models.run import AnalysisRun
        _, page = _ask(client, analysis="paired_change", dedup="1",
                       age_min="18")
        with app.app_context():
            row = db.session.get(AnalysisRun, _run_id(page))
            _no_patient_data(json.dumps(row.result_json, ensure_ascii=False))

    def test_the_expert_run_returns_an_exportable_run(self, client):
        spec = {"title": "t", "purpose": "statistics",
                "sources": ["cdr1", "cdr2", "cdr3"],
                "cohort": {"include": [{"observation": "x", "op": ">=",
                                        "value": 0}]},
                "variables": [{"name": "v", "from": "x", "agg": "mean"}],
                "analyses": [{"type": "describe", "vars": ["v"]}],
                "k_min": 10}
        body = client.post("/analysis/run?format=json", json=spec).get_json()
        assert body["effective_k"] == 10 and body["run_id"]
        assert body["anonymity"].startswith("Anonymity threshold: k ≥ 10")
        r = client.get(f"/analysis/{body['run_id']}/export.csv")
        assert r.status_code == 200
        page = client.post("/analysis/run",
                           data={"spec": json.dumps(spec)}).get_data(as_text=True)
        assert "Anonymity threshold: k ≥ 10" in page
        assert '<details class="card export">' in page
