"""T-0044: compare a measurement between the answers to a question.

Spec, node, disclosure, form and page. The page tests run the real node and
coordinator code over a small synthetic population.
"""
from __future__ import annotations

import json
import re

import pytest
from werkzeug.datastructures import MultiDict

from app.analyse import choices as ch
from app.coordinator import combine
from app.coordinator.merge import _vars_of
from app.engine import compare_groups as cg
from app.node.runner import DispatchError, _dispatch
from app.privacy.disclosure import DisclosurePolicy, safe_group_comparison
from app.spec import AnalysisSpec, canonical_json
from app.testing import synth
from tests.test_analysis_two_roads_t0043 import _go, _run as run_page
from tests.test_phase5_ui_and_export import (
    EV, SM, X, _cards, _choices, _run_id, population)  # noqa: F401 - fixture

P = DisclosurePolicy()
CODED, SMOKER = f"coded:{EV}", f"coded:{SM}"
AGE_GROUPS = [{"name": "Under 65 år", "where": {"g": {"gt": 1961}}},
              {"name": "65 år och äldre", "where": {"g": {"lte": 1961}}}]


def _spec(group_from="g", sources=("cdr1",), **over):
    flat = group_from.startswith("demographics.")
    return {"title": "t", "purpose": "statistics", "sources": list(sources),
            "cohort": {"include": [{"observation": X, "op": ">=", "value": -1e12}]},
            "variables": [
                {"name": "x", "from": X, "agg": "mean"},
                {"name": "g", "from": group_from,
                 **({} if flat else {"agg": "last"})}],
            "analyses": [{"type": "compare_groups", "vars": ["x"],
                          "group_by": "g"}], **over}


# ── the spec ──────────────────────────────────────────────────────────

def test_group_by_needs_no_declared_groups():
    spec = AnalysisSpec.model_validate(_spec())
    assert spec.analyses[0].group_by == "g" and spec.groups == []
    assert _vars_of(spec.analyses[0]) == ["x", "g"]


@pytest.mark.parametrize("over, message", [
    ({"analyses": [{"type": "compare_groups", "vars": ["x"], "group_by": "nope"}]},
     "unknown variable 'nope'"),
    ({"analyses": [{"type": "compare_groups", "vars": ["x"], "group_by": ""}]},
     "unknown variable ''"),
    ({"analyses": [{"type": "compare_groups", "vars": ["x"], "group_by": "x"}]},
     "must differ"),
    ({"groups": AGE_GROUPS}, "not both"),
    ({"groups": AGE_GROUPS[:1]}, "not both"),
    ({"analyses": [{"type": "compare_groups", "vars": ["x"]}]},
     "at least two groups"),
    ({"analyses": [{"type": "compare_groups", "vars": ["x"]}],
      "groups": AGE_GROUPS[:1]}, "at least two groups"),
])
def test_ambiguous_or_incomplete_specs_are_refused(over, message):
    with pytest.raises(ValueError, match=message):
        AnalysisSpec.model_validate(_spec(**over))


def test_an_age_split_is_serialised_as_before():
    """Stored hashes still match, and an older node still accepts it."""
    spec = AnalysisSpec.model_validate(_spec(
        groups=AGE_GROUPS, analyses=[{"type": "compare_groups", "vars": ["x"]}]))
    assert _vars_of(spec.analyses[0]) == ["x"]
    assert spec.model_dump(mode="json")["analyses"] == [
        {"type": "compare_groups", "vars": ["x"]}]
    assert "group_by" not in canonical_json(spec)
    grouped = AnalysisSpec.model_validate(_spec())
    assert '"group_by":"g"' in canonical_json(grouped)
    assert AnalysisSpec.model_validate(json.loads(canonical_json(grouped))) == grouped


# ── the node ──────────────────────────────────────────────────────────

def _node(answers, **over):
    spec = AnalysisSpec.model_validate(_spec(**over))
    frame = [{"pid": str(i), "x": float(i), "g": a} for i, a in enumerate(answers)]
    return _dispatch(cg, spec.analyses[0], frame, [], spec,
                     synth._policy("cdr1"), P)


@pytest.mark.parametrize("answers, sizes", [
    ([0, 1.0, 1, 2.0, "2"], {"0": 1, "1": 2, "2": 2}),
    ([True, False, True], {"True": 2, "False": 1}),
    (["female", "male", "female"], {"female": 2, "male": 1}),
    (["at0005", "at0006", "at0005"], {"at0005": 2, "at0006": 1}),
    ([1, None, 0, None, "", " "], {"1": 1, "0": 1}),
])
def test_one_group_per_answer(answers, sizes):
    data = _node(answers).data
    assert {k: g["n"] for k, g in data["groups"].items()} == sizes
    assert data["by_answer"] is True


def test_labels_are_the_cross_tables():
    from app.engine import crosstab
    answers = [0, 1.0, True, "female", "at0005", 2.5]
    table = crosstab.local(answers, ["c"] * len(answers)).data["cells"]
    assert set(_node(answers).data["groups"]) == set(table)


@pytest.mark.parametrize("answers", [[None, None], [], ["", "   "]])
def test_no_answers_is_explained_without_a_number(answers):
    with pytest.raises(DispatchError, match="no answers") as e:
        _node(answers)
    assert not re.search(r"\d", str(e.value))


@pytest.mark.parametrize("answers, expected_n", [([1, 1, 1], 3), ([1, None], 1)])
def test_single_answer_node_contributes_to_federated_pool(answers, expected_n):
    part = _node(answers)
    assert {k: g["n"] for k, g in part.data["groups"].items()} == {"1": expected_n}
    # A pooled result with only one group overall is suppressed at finalization.
    res = cg.finalize(part, DisclosurePolicy(k_min=5))
    assert res.pooled["suppressed"] is True


def test_two_single_answer_nodes_pool_into_valid_comparison():
    p1 = cg.local({"a": [120, 122, 124, 126, 128]},
                  source="cdr2", k_min=5, by_answer=True)
    p2 = cg.local({"b": [140, 142, 144, 146, 148]},
                  source="cdr3", k_min=5, by_answer=True)
    merged = cg.merge([p1, p2])
    res = cg.finalize(merged, DisclosurePolicy(k_min=5))
    assert res.pooled["suppressed"] is False
    assert set(res.pooled["groups"]) == {"a", "b"}
    assert res.pooled["groups"]["a"]["mean"] == pytest.approx(124.0)
    assert res.pooled["groups"]["b"]["mean"] == pytest.approx(144.0)
    assert "a vs b" in res.pooled["comparisons"]


# ── disclosure ────────────────────────────────────────────────────────

@pytest.mark.parametrize("sizes, shown", [
    ({"a": 20, "b": 30}, "ab"),
    ({"a": 20, "b": 3}, None),
    ({"a": 9, "b": 8, "c": 7}, "abc"),
    ({"a": 20, "b": 9, "c": 2}, None),                     # only one is left
    ({"a": 20, "b": 30, "c": 9, "d": 40, "e": 2}, "abd"),  # one small + next
    ({"a": 20, "b": 30, "c": 3, "d": 40, "e": 2}, "abd"),  # both small
    ({"a": 20, "b": 30, "c": 2, "d": 40, "e": 2}, "bd"),   # 4 together: one more
    ({"a": 20, "b": 30, "c": 3, "d": 0}, None),            # an empty one hides nobody
    ({"a": 2, "b": 30, "c": 3, "d": 4}, None),
])
def test_which_answer_groups_are_released(sizes, shown):
    gate = safe_group_comparison(sizes, P, disjoint=True)
    assert gate["suppressed"] is (shown is None)
    if shown is not None:
        assert set(sizes) - gate.get("withheld", set()) == set(shown)


def test_what_subtraction_gives_back_is_never_small():
    """Every size combination: at least two groups, and k patients, hidden."""
    from itertools import product
    for ns in product([0, 1, 2, 3, 4, 5, 6, 12], repeat=4):
        sizes = dict(zip("abcd", ns))
        gate = safe_group_comparison(sizes, P, disjoint=True)
        if gate["suppressed"]:
            continue
        out = gate.get("withheld", set())
        assert all(n >= 5 for g, n in sizes.items() if g not in out)
        assert len(sizes) - len(out) >= 2
        assert not out or (len(out) >= 2 and sum(sizes[g] for g in out) >= 5)


def test_declared_groups_may_overlap_and_stay_strict():
    sizes = {"a": 20, "b": 30, "c": 3, "d": 40, "e": 2}
    assert safe_group_comparison(sizes, P)["suppressed"] is True
    part = cg.local({g: [float(i) for i in range(n)] for g, n in sizes.items()})
    assert cg.finalize(cg.merge([part]), P).pooled == {"suppressed": True}


def _values(n, base=10.0):
    return [base + i % 7 for i in range(n)]


def _result(*sources, k=5):
    """Each source: {answer: number of patients} -> the coordinator's answer."""
    names = [f"cdr{i + 1}" for i in range(len(sources))]
    spec = AnalysisSpec.model_validate(_spec(sources=names, k_min=k))
    runs = []
    for name, sizes in zip(names, sources):
        p = cg.local({a: _values(n, 10.0 + 3 * j) for j, (a, n)
                      in enumerate(sizes.items())}, source=name, by_answer=True)
        p.analysis_index = 0
        runs.append({"node_id": name, "n_patients": sum(sizes.values()),
                     "may_pool": True, "partials": [p.to_json()]})
    return combine(spec, runs, coordinator_version="t").results[0]


def test_five_answers_pool_exactly_and_in_order():
    r = _result({"10": 8, "2": 9, "1": 7}, {"3": 6, "1": 9, "2": 8, "4": 11, "10": 5})
    pooled = r["pooled"]
    assert list(pooled["groups"]) == ["1", "2", "3", "4", "10"]
    assert pooled["groups"]["1"]["n"] == 16
    assert len(pooled["comparisons"]) == 10 and "2 vs 10" in pooled["comparisons"]
    assert "groups_withheld" not in pooled
    assert r["by_source"]["cdr1"]["groups"]["10"]["n"] == 8
    assert r["vars"] == ["x", "g"]


def test_pooled_welch_equals_the_raw_data():
    from scipy import stats
    got = _result({"1": 8, "2": 9, "3": 7}, {"1": 11, "2": 8, "3": 6})
    a, b = _values(8) + _values(11), _values(9, 13.0) + _values(8, 13.0)
    want = stats.ttest_ind(b, a, equal_var=False)
    comp = got["pooled"]["comparisons"]["1 vs 2"]
    assert comp["p_value"] == pytest.approx(want.pvalue)
    assert comp["ci"] == pytest.approx(list(want.confidence_interval(0.95)))


def test_a_rare_answer_leaves_no_trace():
    r = _result({"alfa": 21, "beta": 32, "gamma": 43, "ovanlig": 9, "sällsynt": 2})
    pooled = r["pooled"]
    assert set(pooled["groups"]) == {"alfa", "beta", "gamma"}
    assert len(pooled["comparisons"]) == 3 and pooled["groups_withheld"] is True
    text = json.dumps(r, ensure_ascii=False)
    assert "ovanlig" not in text and "sällsynt" not in text
    [note] = [n for n in r["notes"] if "not shown" in n]
    assert not re.search(r"\d", note)


def test_too_few_left_withholds_everything():
    r = _result({"a": 20, "b": 9, "c": 2})
    assert r["pooled"] == {"suppressed": True}
    assert r["by_source"] == {"cdr1": {"suppressed": True}}
    assert not any(re.search(r"\d", n) for n in r["notes"])


@pytest.mark.parametrize("sources", [
    # Rare overall: no source may show it, or what is left of it.
    ({"a": 20, "b": 30, "c": 40, "d": 9, "e": 2}, {"a": 20, "b": 30, "c": 9}),
    # Safe together, small at one source.
    ({"a": 20, "b": 30, "c": 3, "d": 12}, {"a": 20, "b": 30, "c": 4, "d": 12}),
])
def test_no_source_shows_what_is_withheld_anywhere(sources):
    r = _result(*sources)
    assert r["pooled"]["suppressed"] is False
    assert r["by_source"] == {"cdr1": {"suppressed": True},
                              "cdr2": {"suppressed": True}}


def test_the_strictest_threshold_governs():
    assert set(_result({"a": 20, "b": 30, "c": 12, "d": 8}, k=10)
               ["pooled"]["groups"]) == {"a", "b"}


# ── the form's spec ───────────────────────────────────────────────────

def _build(**form):
    raw, asked = ch.build({"analysis": "compare_groups", "measure": X, **form},
                          _choices(), ["cdr1"])
    return AnalysisSpec.model_validate(raw), raw, asked


@pytest.mark.parametrize("key, name, var", [
    (CODED, "Återinläggning", {"from": EV, "agg": "last"}),
    ("sex", "Kön", {"from": "demographics.sex"}),
    (f"count:{X}", "Antal mätningar av Vikt", {"from": X, "agg": "count"}),
])
@pytest.mark.parametrize("by", [{"compare_by": "category"}, {}])
def test_grouping_by_an_answer(key, name, var, by):
    _, raw, asked = _build(compare_category=key, **by)
    assert raw["analyses"] == [{"type": "compare_groups", "vars": ["Vikt"],
                                "group_by": name}]
    assert raw["variables"][1] == {"name": name, **var} and "groups" not in raw
    assert asked["about"] == f"Vikt, uppdelat på {name}"
    assert raw["title"].startswith("Jämför grupper. Vikt, uppdelat på ")


@pytest.mark.parametrize("form", [
    {}, {"split_age": "75"}, {"compare_by": "age", "split_age": "75"},
    {"compare_by": "age", "split_age": "75", "compare_category": CODED}])
def test_an_age_limit_still_means_an_age_limit(form):
    _, raw, _ = _build(**form)
    age = form.get("split_age", "65")
    assert [g["name"] for g in raw["groups"]] == [f"Under {age} år",
                                                  f"{age} år och äldre"]
    assert raw["analyses"] == [{"type": "compare_groups", "vars": ["Vikt"]}]


@pytest.mark.parametrize("form", [
    {"compare_by": "category"}, {"compare_category": "coded:not-offered"},
    {"compare_by": "category", "compare_category": f"measure:{X}"},
    {"compare_by": "clinic", "compare_category": CODED},
    {"compare_by": "age", "split_age": "33"}])
def test_a_grouping_that_was_not_offered_is_refused(form):
    with pytest.raises(ch.BadChoice):
        _build(**form)


# ── the page ──────────────────────────────────────────────────────────

@pytest.fixture
def html(client, population):  # noqa: F811
    return client.get("/analysis").get_data(as_text=True)


def test_the_form_shows_one_way_to_group_at_a_time(html):
    assert "Jämför grupper" in html and "Jämför åldersgrupper" not in html
    steps = (_go("continuous", "compare_groups") + "const a = state();"
             'pick("compare_by", "age"); const b = state();'
             'pick("compare_by", "category"); const c = state();'
             'pick("analysis", "describe", "continuous"); return [a, b, c, state()];')
    answer, age, back, other = run_page(html, steps)
    for s in (answer, back):
        assert "compare_category" in s["enabled"] and "split_age" not in s["enabled"]
        assert dict(s["sent"])["compare_category"] == CODED
    assert "split_age" in age["enabled"] and "compare_category" not in age["enabled"]
    assert not {"compare_by", "compare_category", "split_age"} & set(other["enabled"])
    for s in (answer, age, back, other):
        assert set(s["visible"]) == set(s["enabled"])


def test_without_coded_answers_sex_is_the_default(client):
    page = client.get("/analysis").get_data(as_text=True)
    s = run_page(page, _go("continuous", "compare_groups") + "return state();")
    assert dict(s["sent"])["compare_category"] == "sex"


def test_the_answers_are_listed_with_their_guid(html):
    select = re.search(r'<select id="compare_category".*?</select>', html, re.S).group(0)
    assert all(c["label"] in select for c in _choices().categories().values())
    assert f'title="{EV}"' in select


@pytest.mark.parametrize("form, now", [
    ({"compare_by": "age", "split_age": "33"}, "age"),
    ({"split_age": "33"}, "age"),
    ({"compare_by": "category", "compare_category": SMOKER, "k_min": "7"}, "category")])
def test_an_error_keeps_the_grouping(client, population, form, now):  # noqa: F811
    r = client.post("/analysis/ask", data={"analysis": "compare_groups",
                                           "measure": X, **form})
    assert r.status_code == 400
    sent = dict(run_page(r.get_data(as_text=True))["sent"])
    assert sent["compare_by"] == now
    assert sent.get("compare_category") == form.get("compare_category")


@pytest.mark.parametrize("by, labels", [
    ("age", ("Under 65 år", "65 år och äldre")), ("category", ("0", "1"))])
def test_what_the_form_sends_is_answered(html, client, by, labels):
    s = run_page(html, f'set("measure", "{X}");' + _go("continuous", "compare_groups")
                 + f'pick("compare_by", "{by}"); return state();')
    page = client.post("/analysis/ask", data=MultiDict(s["sent"])).get_data(as_text=True)
    [card] = _cards(page)
    assert all(f">{x}<" in card for x in labels)
    assert card.count("<table") == 1 and "högre än i" in card or "lägre än i" in card


def _answer(client, population, answers, **form):  # noqa: F811
    """Give patient j of every source `answers(j)`; None means no answer."""
    for source in population:
        kept = []
        for row in source.rows:
            if row["concept"] == SM:
                value = answers(int(row["patient_guid"][-5:]))
                if value is None:
                    continue
                row["value"] = value
            kept.append(row)
        source.rows = kept
    r = client.post("/analysis/ask", data={
        "analysis": "compare_groups", "measure": X, "compare_by": "category",
        "compare_category": SMOKER, **form})
    page = r.get_data(as_text=True)
    assert r.status_code == 200, page
    return page


def test_sex_is_shown_in_swedish(client, population):  # noqa: F811
    page = _answer(client, population, lambda j: 1, compare_category="sex")
    [card] = _cards(page)
    assert "I gruppen Man" in card and "än i Kvinna" in card and "female" not in card


def test_five_answers_make_a_readable_card(client, population):  # noqa: F811
    levels = ["10", "2", "1", "3", "ett svar som är för långt för diagrammet"]
    page = _answer(client, population, lambda j: levels[j % 5])
    [card] = _cards(page)
    first, pairs = re.findall(r"<table.*?</table>", card, re.S)
    at = [first.index(f">{x}<") for x in ("1", "2", "3", "10", levels[4])]
    assert at == sorted(at)
    assert pairs.count("jämfört med") == 10
    assert "I gruppen" not in card and card.count("inte en orsak") == 1
    svg = re.search(r"<svg.*?</svg>", card, re.S).group(0)
    assert svg.count('class="ci"') == 5 and "ett svar som är för långt…" in svg
    assert "visas inte, för att skydda" not in card


def test_three_answers_get_sentences_and_one_disclaimer(client, population):  # noqa: F811
    [card] = _cards(_answer(client, population, lambda j: j % 3))
    assert card.count("I gruppen") == 3 and card.count("inte en orsak") == 1


def test_a_rare_answer_is_withheld_and_said_so(client, population):  # noqa: F811
    # Per source 1 "sällsynt" and 20 "ovanlig": 3 and 60 in all.
    page = _answer(client, population, lambda j: (
        "sällsynt" if j == 0 else "ovanlig" if j <= 20 else "abc"[j % 3]))
    [card] = _cards(page)
    assert "sällsynt" not in page and "ovanlig" not in page
    assert "Vissa svarsgrupper visas inte" in card
    csv = client.get(f"/analysis/{_run_id(page)}/export.csv").get_data(as_text=True)
    receipt = client.get(f"/analysis/{_run_id(page)}/receipt.json").get_data(as_text=True)
    for export in (csv, receipt):
        assert "sällsynt" not in export and "ovanlig" not in export


def test_patients_without_an_answer_are_in_no_group(client, population):  # noqa: F811
    [card] = _cards(_answer(client, population, lambda j: [1, 0, None][j % 3]))
    table = re.search(r"<table.*?</table>", card, re.S).group(0)
    assert table.count(">300<") == 2 and "saknas" not in table


def test_a_stored_run_keeps_its_order(client, population):  # noqa: F811
    """JSONB returns object keys in its own order."""
    from app.routes.analysis import _render_result
    from app.coordinator.merge import RunResult
    r = _result({str(a): 15 for a in (1, 2, 3, 10)})
    r["pooled"]["groups"] = dict(reversed(r["pooled"]["groups"].items()))
    spec = AnalysisSpec.model_validate(_spec())
    [b] = _render_result(RunResult(results=[r]), "synthetic", "en", spec)["blocks"]
    at = [b["table"].index(f">{x}<") for x in ("1", "2", "3", "10")]
    assert at == sorted(at) and b["table"].count("compared with") == 6


def test_a_withheld_group_is_logged_as_suppression():
    from app.coordinator.merge import holds_suppressed
    r = _result({"a": 20, "b": 30, "c": 40, "d": 9, "e": 2})
    assert holds_suppressed([r]) and not holds_suppressed([_result({"a": 20, "b": 30})])
