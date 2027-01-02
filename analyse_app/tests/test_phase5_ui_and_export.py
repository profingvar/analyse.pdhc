"""Phase 5b — the question form, answer view, inline SVG charts and F13
exports for F8 (forest plot), F11 (Kaplan-Meier) and F12 (multivariable
regression).

The answer tests drive the REAL node and coordinator code (``app/testing/
synth``) over a small synthetic population that, unlike the default one,
also holds coded 0/1 answers — an event, a follow-up time and a smoker flag —
so a survival curve and a logistic model have something to answer. Every
patient id is a ``TEST-P`` id; no figure here describes a real patient.
"""
from __future__ import annotations

import json
import random
import re
from datetime import datetime, timedelta

import pytest

from app import auth
from app.analyse import choices as ch
from app.coordinator.merge import RunResult
from app.privacy.disclosure import SUPPRESSED
from app.spec import AnalysisSpec
from app.testing import synth

EXTERNAL = re.compile(
    r"""(?:src|href)\s*=\s*["']?(?:https?:)?//|@import|<link[^>]+stylesheet""",
    re.IGNORECASE)
FORBIDDEN = ("TEST-P", "synthtok", "patient_guid", '"pid"', "federation_token",
             "consent_flags")
GUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-"
                  r"[0-9a-f]{12}\b", re.IGNORECASE)

# Concepts of the synthetic population below.
X, FU, EV, SM = "x", "fu", "ev", "sm"


def _choices(coded=True) -> ch.Choices:
    return ch.Choices(
        measures={X: {"name": "Vikt", "unit": "kg", "units": ["kg"]},
                  FU: {"name": "Uppföljningstid", "unit": "d",
                       "units": ["d"]}},
        coded=({EV: {"name": "Återinläggning"}, SM: {"name": "Rökare"}}
               if coded else {}),
        clinics={f"enhet-{i}": f"Enhet {i}" for i in (1, 2, 3)},
        periods=ch.periods(2025, datetime(2026, 12, 30)),
        unrestricted=True)


def _build(**form):
    raw, asked = ch.build({"measure": X, **form}, _choices(),
                          ["cdr1", "cdr2", "cdr3"])
    AnalysisSpec.model_validate(raw)            # every built spec is valid
    return raw, asked


def _population(nodes=3, per=300, seed=5):
    """Three sources; each patient has a weight, a follow-up time, an event
    flag and a smoker flag.

    The follow-up is SCHEDULED rather than drawn: in each of six 14-day
    intervals 20 patients have the event and 10 are censored (half of each
    are smokers), and the rest are censored together at day 100-109. Random
    times put a stray interval of 1..k-1 events just before the tail on some
    source, and the engine then widens that source's grid — and with it the
    pooled one — until the curve is a single step (see the Phase 5b notes).
    A schedule keeps the curve at 14-day resolution and the test about the
    page, not about luck."""
    rnd = random.Random(seed)
    start = datetime(2026, 1, 1)
    out = []
    for i in range(nodes):
        rows = []
        for j in range(per):
            pid = f"{synth.PATIENT_PREFIX}{i:02d}{j:05d}"
            smoker = float(j % 2)
            weight = rnd.gauss(80 + 2 * i + 3 * smoker, 12)
            block, pos = divmod(j, 30)
            if block < 6 and pos < 20:
                fu, event = 14 * block + 3 + pos % 5, 1.0
            elif block < 6:
                fu, event = 14 * block + 8 + pos % 5, 0.0
            else:
                fu, event = 100 + j % 10, 0.0
            demo = {"sex": rnd.choice(["female", "male"]),
                    "birth_year": rnd.randrange(1940, 2000),
                    "birth_month": rnd.randrange(1, 13),
                    "federation_token": f"synthtok-{i:02d}-{j:05d}",
                    "consent_flags": dict(synth._CONSENT_ALL)}
            when = (start + timedelta(days=rnd.randrange(300))).isoformat() + "Z"
            for concept, value in ((X, round(weight, 2)), (FU, fu),
                                   (EV, event), (SM, smoker)):
                rows.append({"patient_guid": pid, "concept": concept,
                             "value": value, "unit": "",
                             "effective_at": when,
                             "clinic": f"enhet-{i + 1}",
                             "meta": {"author_org": f"org-{i}"},
                             "demographics": demo})
        out.append(synth.SynthSource(node_id=f"cdr{i + 1}", rows=rows,
                                     policy=synth._policy(f"cdr{i + 1}")))
    return out


@pytest.fixture
def population(monkeypatch):
    """The synthetic run and the form both see the coded answers."""
    from app.routes import analysis
    sources = _population()
    monkeypatch.setattr(synth, "build", lambda **kw: sources)
    monkeypatch.setattr(analysis, "_choices", lambda: _choices())
    return sources


def _ask(client, **form):
    r = client.post("/analysis/ask", data={"measure": X, **form})
    return r.status_code, r.get_data(as_text=True)


def _cards(page: str) -> list[str]:
    return re.findall(r'<section class="card result".*?</section>', page,
                      re.DOTALL)


def _svgs(text: str) -> list[str]:
    return re.findall(r"<svg.*?</svg>", text, re.DOTALL)


def _run_id(page: str) -> str:
    m = re.search(r"/analysis/([a-z]{24})/export\.csv", page)
    assert m, "the answer page offers no export"
    return m.group(1)


def _no_patient_data(text: str) -> None:
    for bad in FORBIDDEN:
        assert bad not in text, bad
    assert not GUID.search(text)


def _caption_inside(svg: str, k: int) -> None:
    desc = re.search(r"<desc>(.*?)</desc>", svg, re.DOTALL).group(1)
    assert f"Anonymity threshold: k ≥ {k}" in desc
    assert re.search(r'<text[^>]*class="anonymity"[^>]*>Anonymity '
                     rf'threshold: k ≥ {k}', svg)


def _as_user(monkeypatch, guid, *affiliations, admin=True):
    monkeypatch.setattr(auth, "_DEV_BLOB", {
        **auth._DEV_BLOB, "user_guid": guid, "is_su_admin": admin,
        "affiliations": [
            {"role": role, "care_unit_guid": unit, "care_unit_name": unit}
            for role, unit in affiliations]})


def _render(pooled, kind, k=5, level=0.95, spec=None, **kw):
    from app.routes.analysis import _render_result
    result = RunResult(results=[{
        "kind": kind, "exactness": "exact", "pooled": pooled,
        "analysis_index": 0,
        "metadata": {"effective_k": k, "ci_level": level,
                     "anonymity": f"Anonymity threshold: k ≥ {k} · "
                                  f"Secondary suppression active"}}],
        provenance={"effective_k": k, "ci_level": level})
    return _render_result(result, "synthetic", "sv", spec, **kw)["blocks"][0]


# ═══════════════════════════════════════════════════════════════════════
# 1. The question form
# ═══════════════════════════════════════════════════════════════════════

class TestQuestionForm:
    def test_the_three_phase_5_questions_are_offered(self, client):
        page = client.get("/analysis").get_data(as_text=True)
        for kind in ("forest", "kaplan_meier", "multivariable"):
            assert f'name="analysis" value="{kind}"' in page, kind
        assert "Skogsdiagram" in page and "Kaplan–Meier" in page
        # Release 1 questions are still there.
        for kind in ("describe", "histogram", "frequency", "completeness",
                     "correlation", "crosstab", "compare_groups",
                     "over_time", "paired_change"):
            assert f'name="analysis" value="{kind}"' in page, kind

    def test_phase_5_fields(self, client, population):
        page = client.get("/analysis").get_data(as_text=True)
        for name in ("forest_group", "compare_var", "km_event", "km_group",
                     "km_step", "family", "outcome_binary"):
            assert f'name="{name}"' in page, name
        for group in ("node", "clinic"):
            assert f'<option value="{group}"' in page
        for fam in ("gaussian", "binomial"):
            assert f'<option value="{fam}"' in page
        steps = re.search(r'<select id="km_step".*?</select>', page,
                          re.DOTALL).group(0)
        opts = re.findall(r'<option value="(\d+)"( selected)?', steps)
        assert [int(v) for v, _ in opts] == list(ch.KM_STEPS)
        assert [v for v, s in opts if s] == ["30"]
        # Yes/no answers are offered for the event, comparison and outcome.
        for key in (f"coded:{EV}", f"coded:{SM}"):
            assert f'<option value="{key}"' in page
        # Predictors are checkboxes, keys only.
        boxes = re.findall(r'name="predictors" value="([^"]+)"', page)
        assert set(boxes) == {f"measure:{X}", f"measure:{FU}", f"coded:{EV}",
                              f"coded:{SM}", f"count:{X}", f"count:{FU}",
                              "birth_year"}

    def test_without_coded_answers_the_form_says_so(self, client):
        page = client.get("/analysis").get_data(as_text=True)
        assert "Det finns inga ja/nej-svar" in page

    def test_k_ci_filters_and_dedup_are_unchanged(self, client):
        page = client.get("/analysis").get_data(as_text=True)
        assert re.findall(r'<option value="(\d+)"[^>]*>k = ', page) == \
            ["5", "10", "20"]
        for name in ("ci_level", "age_min", "age_max", "min_completeness",
                     "consent", "clinic", "period"):
            assert f'name="{name}"' in page
        assert 'name="dedup" value="1"' in page

    def test_the_form_loads_nothing_from_another_origin(self, client,
                                                       population):
        page = client.get("/analysis").get_data(as_text=True)
        assert not EXTERNAL.search(page)
        assert not re.search(r"<script[^>]*src", page)   # inline only (T-0043)


# ═══════════════════════════════════════════════════════════════════════
# 2. Form → spec
# ═══════════════════════════════════════════════════════════════════════

class TestFormToSpec:
    def test_forest_by_node(self):
        raw, asked = _build(analysis="forest")
        assert raw["analyses"] == [{"type": "forest", "variable": "Vikt",
                                    "group_by": "node"}]
        assert asked["f_number"] == "F8"
        assert raw["purpose"] == "statistics"

    def test_forest_by_clinic_with_a_comparison(self):
        raw, _ = _build(analysis="forest", forest_group="clinic",
                        compare_var=f"coded:{SM}")
        [a] = raw["analyses"]
        assert a == {"type": "forest", "variable": "Vikt",
                     "group_by": "clinic", "compare_var": "Rökare"}
        assert {"name": "Rökare", "from": SM, "agg": "last"} in \
            raw["variables"]

    def test_kaplan_meier_defaults(self):
        raw, asked = _build(analysis="kaplan_meier", measure=FU,
                            km_event=f"coded:{EV}")
        [a] = raw["analyses"]
        assert a == {"type": "kaplan_meier", "time": "Uppföljningstid",
                     "event": "Återinläggning"}           # step 30 implied
        assert raw["variables"] == [
            {"name": "Uppföljningstid", "from": FU, "agg": "last"},
            {"name": "Återinläggning", "from": EV, "agg": "last"}]
        assert asked["f_number"] == "F11"
        assert asked["agg"] == ch.AGGS["last"]

    def test_kaplan_meier_with_groups_and_a_step(self):
        raw, _ = _build(analysis="kaplan_meier", measure=FU,
                        km_event=f"coded:{EV}", km_group=f"coded:{SM}",
                        km_step="14", k_min="10", ci_level="0.90")
        [a] = raw["analyses"]
        assert a["group_by"] == "Rökare" and a["time_step"] == 14
        assert raw["k_min"] == 10 and raw["ci_level"] == 0.90

    def test_kaplan_meier_by_sex(self):
        raw, _ = _build(analysis="kaplan_meier", measure=FU,
                        km_event=f"coded:{EV}", km_group="sex")
        assert raw["analyses"][0]["group_by"] == "Kön"
        assert {"name": "Kön", "from": "demographics.sex"} in raw["variables"]

    def test_multivariable_gaussian(self):
        raw, asked = _build(analysis="multivariable",
                            predictors=[f"coded:{SM}", "birth_year",
                                        f"measure:{FU}"])
        [a] = raw["analyses"]
        assert a == {"type": "multivariable", "outcome": "Vikt",
                     "predictors": ["Rökare", "Födelseår", "Uppföljningstid"],
                     "family": "gaussian"}
        assert {"name": "Födelseår", "from": "demographics.birth_year"} in \
            raw["variables"]
        assert {"name": "Uppföljningstid", "from": FU, "agg": "mean"} in \
            raw["variables"]
        assert asked["f_number"] == "F12"

    def test_multivariable_binomial(self):
        raw, _ = _build(analysis="multivariable", family="binomial",
                        outcome_binary=f"coded:{EV}",
                        predictors=[f"measure:{X}", f"coded:{SM}"])
        [a] = raw["analyses"]
        assert a == {"type": "multivariable", "outcome": "Återinläggning",
                     "predictors": ["Vikt", "Rökare"], "family": "binomial"}
        assert "beta" not in a
        # The cohort is still "has the chosen measurement".
        assert raw["cohort"]["include"][0]["observation"] == X

    def test_same_names_are_made_unique(self):
        c = _choices()
        c.measures[FU]["name"] = "Vikt"
        raw, _ = ch.build({"measure": X, "analysis": "multivariable",
                           "predictors": [f"measure:{FU}"]}, c, ["cdr1"])
        spec = AnalysisSpec.model_validate(raw)
        assert spec.analyses[0].predictors == ["Vikt (2)"]

    def test_phase_5_keeps_filters_and_dedup(self):
        raw, _ = _build(analysis="forest", age_min="40", sex=["female"],
                        dedup="1", consent="research")
        assert raw["filters"] == {"age_min": 40, "sex": ["female"],
                                  "consent": "research"}
        assert raw["linkage"] == "federation_sketch"

    @pytest.mark.parametrize("bad", [
        {"analysis": "forest", "forest_group": "region"},
        {"analysis": "forest", "compare_var": "coded:nope"},
        {"analysis": "forest", "compare_var": f"count:{X}"},
        {"analysis": "kaplan_meier"},
        {"analysis": "kaplan_meier", "km_event": "sex"},
        {"analysis": "kaplan_meier", "km_event": f"coded:{EV}",
         "km_step": "31"},
        {"analysis": "kaplan_meier", "km_event": f"coded:{EV}",
         "km_step": "abc"},
        {"analysis": "kaplan_meier", "km_event": f"coded:{EV}",
         "km_group": "coded:nope"},
        {"analysis": "kaplan_meier", "km_event": f"coded:{EV}",
         "km_group": f"coded:{EV}"},
        {"analysis": "multivariable"},
        {"analysis": "multivariable", "predictors": ["Vikt"]},
        {"analysis": "multivariable", "predictors": [f"measure:{X}"]},
        {"analysis": "multivariable", "predictors": ["birth_year",
                                                     "birth_year"]},
        {"analysis": "multivariable", "predictors": ["birth_year"] * 11},
        {"analysis": "multivariable", "family": "poisson",
         "predictors": ["birth_year"]},
        {"analysis": "multivariable", "family": "binomial",
         "predictors": ["birth_year"]},
        {"analysis": "multivariable", "family": "binomial",
         "outcome_binary": f"coded:{EV}", "predictors": [f"coded:{EV}"]},
    ])
    def test_a_choice_not_on_offer_is_refused(self, bad):
        with pytest.raises(ch.BadChoice):
            _build(**bad)

    def test_eleven_distinct_predictors_are_refused(self):
        form = {"measure": X, "analysis": "multivariable",
                "predictors": [f"p{i}" for i in range(11)]}
        with pytest.raises(ch.BadChoice, match="högst 10"):
            ch.build(form, _choices(), ["cdr1"])

    def test_a_refused_choice_is_a_400(self, client, population):
        status, page = _ask(client, analysis="multivariable",
                            predictors="nonsense")
        assert status == 400 and 'role="alert"' in page


# ═══════════════════════════════════════════════════════════════════════
# 3. Answer view and inline SVG, through the real node + coordinator
# ═══════════════════════════════════════════════════════════════════════

class TestForestAnswer:
    def test_forest_plot_by_node_with_a_comparison(self, client, population):
        status, page = _ask(client, analysis="forest",
                            compare_var=f"coded:{SM}", ci_level="0.99")
        assert status == 200
        [card] = _cards(page)
        [svg] = _svgs(card)
        assert svg.count('class="site-estimate"') == 3
        assert svg.count('class="pooled-diamond"') == 2
        assert 'class="reference"' in svg
        assert "Skattning [99% KI]" in svg
        _caption_inside(svg, 5)
        for text in ("Sammanvägt, fast effekt", "DerSimonian–Laird",
                     "Cochrans Q", "I²", "τ²", "p (heterogenitet)",
                     "Vikt fast %", "Vikt slump %", "Skillnad i medelvärde",
                     "99% KI"):
            assert text in card, text
        assert "<circle" not in card
        _no_patient_data(card)

    def test_forest_by_clinic_uses_the_clinic_names(self, client,
                                                    population):
        status, page = _ask(client, analysis="forest",
                            forest_group="clinic", clinic="enhet-2")
        assert status == 200
        [card] = _cards(page)
        assert "Enhet 2" in card
        assert "enhet-2" not in card              # the key never shows

    def test_suppressed_site_and_insufficient_sites(self, app):
        pooled = {"measure": "mean", "group_by": "node", "ci_level": 0.95,
                  "n_sites": 1, "n": 40, "suppressed": False,
                  "status": "insufficient_sites",
                  "fixed": "insufficient_sites",
                  "random": "insufficient_sites",
                  "heterogeneity": "insufficient_sites",
                  "sites": [{"site": "cdr1", "suppressed": False, "n": 40,
                             "estimate": 10.0, "se": 0.5, "ci_low": 9.02,
                             "ci_high": 10.98, "ci_level": 0.95,
                             "weight_fixed_pct": None,
                             "weight_random_pct": None},
                            {"site": "cdr2", "suppressed": True}]}
        with app.test_request_context():
            b = _render(pooled, "forest", k=10)
        assert "Färre än två platser" in b["sentence"]
        assert "1 plats(er) visas inte" in b["sentence"]
        assert "dold: &lt;10 patienter" in b["svg"]
        assert "pooled-diamond" not in b["svg"]
        assert "&lt;10" in b["table"]
        _caption_inside(b["svg"], 10)

    def test_no_sites_at_all(self, app):
        with app.test_request_context():
            b = _render({"sites": [], "suppressed": True}, "forest")
        assert "Inget skogsdiagram" in b["sentence"] and b["svg"] is None


class TestKaplanMeierAnswer:
    def test_curves_ribbons_and_log_rank(self, client, population):
        status, page = _ask(client, analysis="kaplan_meier", measure=FU,
                            km_event=f"coded:{EV}", km_group=f"coded:{SM}",
                            km_step="14", ci_level="0.90")
        assert status == 200
        [card] = _cards(page)
        [svg] = _svgs(card)
        assert svg.count('class="km-step"') == 2           # two strata
        assert 'class="ci-band"' in svg
        assert ">100%<" in svg and ">0%<" in svg
        _caption_inside(svg, 5)
        for text in ("I riskzonen", "Händelser", "Censurerade", "S(t)",
                     "90% KI", "Mediantid", "Log-rank-test", "χ²",
                     "Svansen är avkortad"):
            assert text in card, text
        # Interval widths are the step doubled, never an exact time.
        widths = {int(b) - int(a) for a, b in
                  re.findall(r"<td>(\d+)–(\d+)</td>", card)}
        assert widths and all(w % 14 == 0 and (w // 14) & (w // 14 - 1) == 0
                              for w in widths)
        assert "<circle" not in svg
        _no_patient_data(card)

    def test_single_curve_has_no_log_rank(self, client, population):
        status, page = _ask(client, analysis="kaplan_meier", measure=FU,
                            km_event=f"coded:{EV}")
        assert status == 200
        [card] = _cards(page)
        assert _svgs(card)[0].count('class="km-step"') == 1
        assert "Log-rank" not in card
        assert "Alla" in card

    def test_suppressed_curve(self, app):
        with app.test_request_context():
            b = _render({"step": 30, "strata": [], "n": 0,
                         "suppressed": True, "logrank": None,
                         "ci_level": 0.95}, "kaplan_meier", k=20)
        assert "Ingen överlevnadskurva" in b["sentence"]
        assert "färre än 20" in b["sentence"]
        assert b["svg"] is None


class TestMultivariableAnswer:
    def test_linear_coefficients(self, client, population):
        status, page = _ask(client, analysis="multivariable",
                            predictors=[f"coded:{SM}", "birth_year"])
        assert status == 200
        [card] = _cards(page)
        [svg] = _svgs(card)
        assert svg.count('class="coefficient"') == 2     # no intercept
        assert 'class="null-line"' in svg and "β = 0" in svg
        _caption_inside(svg, 5)
        for text in ("Konstant (intercept)", "SE", "95% KI", "R²",
                     "Justerat R²", "p (F)", "Patienter (n)"):
            assert text in card, text
        _no_patient_data(card)

    def test_logistic_odds_ratios(self, client, population):
        status, page = _ask(client, analysis="multivariable",
                            family="binomial", outcome_binary=f"coded:{EV}",
                            predictors=[f"measure:{X}", f"coded:{SM}"])
        assert status == 200
        [card] = _cards(page)
        [svg] = _svgs(card)
        assert svg.count('class="coefficient"') == 2
        assert "OR = 1" in svg and "logaritmisk" in svg
        _caption_inside(svg, 5)
        for text in ("Oddskvot (OR)", "OR 95% KI", "z", "Pseudo-R² (McFadden)",
                     "Log-likelihood", "Med utfallet", "Konvergerade",
                     "Iterationer"):
            assert text in card, text
        assert "<td>ja</td>" in card                  # converged, multi-round
        _no_patient_data(card)

    @pytest.mark.parametrize("status,said", [
        ("suppressed", "Modellen visas inte"),
        ("singular", "hänger för tätt ihop"),
        ("non_convergent", "konvergerade inte")])
    def test_no_coefficients_without_a_fit(self, app, status, said):
        with app.test_request_context():
            b = _render({"suppressed": status == "suppressed",
                         "family": "binomial", "status": status},
                        "multivariable")
        assert said in b["sentence"]
        assert b["svg"] is None and b["table"] is None


class TestChartsDirectly:
    def test_forest_squares_scale_with_weight(self):
        from app.ui import charts
        svg = charts.forest(
            [{"label": "a", "estimate": 1, "low": 0, "high": 2,
              "weight": 80},
             {"label": "b", "estimate": 1, "low": 0, "high": 2,
              "weight": 20}], [], title="t", level=0.95, caption="cap")
        sizes = [float(w) for w in re.findall(
            r'class="site-estimate"[^>]*width="([\d.]+)"', svg)]
        assert sizes[0] > sizes[1]

    def test_survival_stays_within_0_and_100_percent(self):
        from app.ui import charts
        svg = charts.survival(
            [{"name": "", "intervals": [
                {"start": 0, "end": 30, "survival": 0.8, "ci_low": 0.7,
                 "ci_high": 0.9},
                {"start": 30, "end": 60, "survival": 0.5, "ci_low": 0.4,
                 "ci_high": 0.6}]}], title="t", level=0.95)
        ys = [float(y) for y in re.findall(r',([\d.]+)', re.search(
            r'class="km-step" points="([^"]+)"', svg).group(1))]
        from app.ui.charts import PAD_T, H, PAD_B
        assert all(PAD_T - 0.01 <= y <= H - PAD_B + 0.01 for y in ys)

    def test_empty_inputs_say_so(self):
        from app.ui import charts
        assert "nothing to show" in charts.forest([], [], title="t",
                                                  level=0.95)
        assert "no curve" in charts.survival([], title="t", level=0.95)
        assert "nothing to show" in charts.coefficients([], title="t",
                                                        level=0.95)


# ═══════════════════════════════════════════════════════════════════════
# 4. F13 exports
# ═══════════════════════════════════════════════════════════════════════

ASKS = {
    "forest": dict(analysis="forest", compare_var=f"coded:{SM}"),
    "kaplan_meier": dict(analysis="kaplan_meier", measure=FU,
                         km_event=f"coded:{EV}", km_group=f"coded:{SM}"),
    "multivariable": dict(analysis="multivariable", family="binomial",
                          outcome_binary=f"coded:{EV}",
                          predictors=[f"measure:{X}", f"coded:{SM}"]),
}


@pytest.mark.parametrize("kind", sorted(ASKS))
class TestExports:
    def test_csv(self, client, population, kind):
        status, page = _ask(client, k_min="10", ci_level="0.99", **ASKS[kind])
        assert status == 200
        r = client.get(f"/analysis/{_run_id(page)}/export.csv")
        assert r.status_code == 200 and r.mimetype == "text/csv"
        body = r.get_data(as_text=True)
        head = [ln for ln in body.splitlines() if ln.startswith("#")]
        assert head[0] == ("# Anonymity threshold: k ≥ 10 · Secondary "
                           "suppression active")
        assert "# effective_k: 10" in head and "# ci_level: 0.99" in head
        assert f"0,{kind}," in body
        expected = {"forest": "random.estimate",
                    "kaplan_meier": "strata[0].intervals[0].survival",
                    "multivariable": "coefficients[1].odds_ratio"}[kind]
        assert f",{expected}," in body
        _no_patient_data(body)

    def test_receipt(self, client, population, kind):
        _, page = _ask(client, **ASKS[kind])
        r = client.get(f"/analysis/{_run_id(page)}/receipt.json")
        assert r.status_code == 200 and r.mimetype == "application/json"
        rec = json.loads(r.get_data(as_text=True))
        assert rec["anonymity"].startswith("Anonymity threshold: k ≥ 5")
        assert rec["results"][0]["kind"] == kind
        spec = AnalysisSpec.model_validate(rec["spec"])
        from app.spec import spec_hash
        assert spec_hash(spec) == rec["spec_hash"]
        assert spec.analyses[0].type == kind
        _no_patient_data(r.get_data(as_text=True))

    def test_chart_svg(self, client, population, kind):
        _, page = _ask(client, k_min="20", **ASKS[kind])
        r = client.get(f"/analysis/{_run_id(page)}/chart/0.svg")
        assert r.status_code == 200 and r.mimetype == "image/svg+xml"
        svg = r.get_data(as_text=True)
        assert svg.startswith('<?xml version="1.0" encoding="UTF-8"?>\n<svg')
        _caption_inside(svg, 20)
        assert "<circle" not in svg and "<script" not in svg
        assert not EXTERNAL.search(svg)
        _no_patient_data(svg)
        panel = re.search(r'<details class="card export">.*?</details>',
                          page, re.DOTALL).group(0)
        assert "chart/0.svg" in panel

    def test_only_the_owner_may_export(self, client, population,
                                       monkeypatch, kind):
        _, page = _ask(client, **ASKS[kind])
        run_id = _run_id(page)
        _as_user(monkeypatch, "11111111-2222-4333-8444-555555555555")
        for path in ("export.csv", "receipt.json", "chart/0.svg"):
            assert client.get(f"/analysis/{run_id}/{path}").status_code == 404

    def test_a_role_without_follow_up_cannot_export(self, client, population,
                                                    monkeypatch, kind):
        _, page = _ask(client, **ASKS[kind])
        run_id = _run_id(page)
        _as_user(monkeypatch, auth._DEV_BLOB["user_guid"],
                 ("other_care", "enhet-1"), admin=False)
        for path in ("export.csv", "receipt.json", "chart/0.svg"):
            assert client.get(f"/analysis/{run_id}/{path}").status_code == 403

    def test_the_stored_run_holds_no_patient_data(self, app, client,
                                                   population, kind):
        from app.extensions import db
        from app.models.run import AnalysisRun
        _, page = _ask(client, **ASKS[kind])
        with app.app_context():
            row = db.session.get(AnalysisRun, _run_id(page))
            _no_patient_data(json.dumps(row.result_json, ensure_ascii=False))


def test_suppressed_values_export_as_hidden(client, population):
    """A KM interval count can never be <k, but a withheld forest site is
    exported as hidden, like any other suppressed figure."""
    from app.ui import recipes
    body = recipes.run_csv(
        {"results": [{"kind": "forest", "pooled": {
            "sites": [{"site": "cdr1", "suppressed": True,
                       "n": SUPPRESSED}]},
            "metadata": {"anonymity": "Anonymity threshold: k ≥ 5"}}],
         "provenance": {"effective_k": 5}},
        spec_hash="sha256:x", mode="synthetic", run_id="r" * 24)
    assert "0,forest,sites[0].suppressed,True" in body
    assert "0,forest,sites[0].n,<k" in body
