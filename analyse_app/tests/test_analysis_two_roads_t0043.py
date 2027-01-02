"""T-0043: /analysis starts with two roads and shows only the fields needed.

The page's own script runs under Node against a small DOM built from the real
HTML. What the form would then send (HTML's own rules: disabled controls are
left out, an empty required one stops the form) is posted to the real route.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from html.parser import HTMLParser

import pytest
from werkzeug.datastructures import MultiDict

from app.analyse import choices as ch
from app.node.cohort_criteria import members
from app.spec import AnalysisSpec
from app.spec.models import ANY_ANSWER
from tests.test_phase5_ui_and_export import (
    EV, FU, SM, X, _choices, population)  # noqa: F401 - fixture

CODED, SMOKER = f"coded:{EV}", f"coded:{SM}"
ALWAYS = {"clinic", "period", "age_min", "age_max", "sex", "consent",
          "min_completeness", "dedup", "k_min", "ci_level", "road", "analysis"}

#: (road, analysis) -> the step 3 fields on show.
FIELDS = {
    ("continuous", "describe"): {"measure", "agg"},
    ("continuous", "histogram"): {"measure", "agg"},
    ("continuous", "compare_groups"): {"measure", "agg", "compare_by",
                                       "compare_category"},
    ("continuous", "over_time"): {"measure", "trend_step"},
    ("continuous", "paired_change"): {"measure", "improved_when"},
    ("continuous", "correlation"): {"measure", "measure2", "agg"},
    ("continuous", "completeness"): {"measure", "measure2", "agg"},
    ("continuous", "forest"): {"measure", "agg", "forest_group", "compare_var"},
    ("continuous", "kaplan_meier"): {"measure", "km_event", "km_group", "km_step"},
    ("continuous", "multivariable"): {"measure", "agg", "predictors"},
    ("choice", "frequency"): {"category"},
    ("choice", "crosstab"): {"category", "category2"},
    # agg stays: it decides how explanatory MEASUREMENTS are counted.
    ("choice", "multivariable"): {"outcome_binary", "agg", "predictors"},
}
REQUIRED = {"correlation": {"measure", "measure2"},
            "kaplan_meier": {"measure", "km_event"}}
CHOICES = {"correlation": {"measure2": FU}, "kaplan_meier": {"km_event": CODED},
           "crosstab": {"category": CODED, "category2": "sex"}}


class _Tree(HTMLParser):
    VOID = {"input", "meta", "link", "br", "hr", "img"}

    def __init__(self):
        super().__init__()
        self.root = {"tag": "root", "attrs": {}, "kids": [], "text": ""}
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = {"tag": tag, "attrs": {k: v or "" for k, v in attrs},
                "kids": [], "text": ""}
        if tag == "option" and self.stack[-1]["tag"] == "option":
            self.stack.pop()
        self.stack[-1]["kids"].append(node)
        if tag not in self.VOID:
            self.stack.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i]["tag"] == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        self.stack[-1]["text"] += data


_DOM = r"""
const nodes = [];
function make(t, parent) {
  const a = t.attrs, n = { tag: t.tag, a, parent, text: t.text, on: {}, dataset: {},
    hidden: "hidden" in a, disabled: "disabled" in a, required: "required" in a };
  for (const k in a) if (k.startsWith("data-"))
    n.dataset[k.slice(5).replace(/-(.)/g, (_, c) => c.toUpperCase())] = a[k];
  nodes.push(n);
  n.kids = t.kids.map(k => make(k, n));
  let checked = "checked" in a;
  Object.defineProperty(n, "checked", { get: () => checked, set(v) {
    if (v && a.type === "radio") nodes.forEach(o => { if (o !== n && o.a.type === "radio"
      && o.a.name === a.name) o.checked = false; });
    checked = v; } });
  if (t.tag === "select") {
    const opts = []; (function walk(x) { x.kids.forEach(k => { if (k.tag === "option") opts.push(k); walk(k); }); })(n);
    let v = ((opts.find(o => "selected" in o.a) || opts[0] || {a: {}}).a.value) ?? "";
    Object.defineProperty(n, "value", { get: () => v, set(x) {
      if (!opts.some(o => o.a.value === x)) throw Error(`${a.id} has no option ${x}`); v = x; } });
  } else n.value = a.value ?? (a.type === "checkbox" ? "on" : "");
  Object.defineProperty(n, "textContent", { get: () => n.text, set(x) { n.text = x; } });
  n.addEventListener = (e, f) => { n.on[e] = f; };
  n.querySelectorAll = sel => nodes.filter(o => {
    let p = o.parent; while (p && p !== n) p = p.parent;
    return p && sel.split(",").some(s => { s = s.trim();
      const m = s.match(/^\[([\w-]+)(?:=([\w-]+))?\]$/);
      return m ? m[1] in o.a && (!m[2] || o.a[m[1]] === m[2]) : o.tag === s; }); });
  return n;
}
make(TREE, null);
const $id = id => nodes.find(n => n.a.id === id) || null;
const win = {};
globalThis.document = { getElementById: $id };
globalThis.window = { addEventListener: (e, f) => { win[e] = f; } };
const form = $id("question-form");
const shown = n => { for (; n; n = n.parent) if (n.hidden) return false; return true; };
const controls = () => form.querySelectorAll("select, input");
const radio = (name, value, road) => controls().find(c => c.a.name === name &&
  c.a.value === value && (!road || c.dataset.road === road));
const change = () => form.on.change();
const pick = (name, value, road) => { const r = radio(name, value, road);
  if (r.disabled || !shown(r)) throw Error("cannot click " + value); r.checked = true; change(); };
const set = (id, v) => { const c = $id(id);
  if (c.disabled || !shown(c)) throw Error("cannot reach " + id); c.value = v; change(); };
const tick = v => { const c = radio("predictors", v);
  if (c.disabled || !shown(c)) throw Error("cannot tick " + v); c.checked = true; change(); };
const names = f => [...new Set(controls().filter(f).map(c => c.a.name))];
const state = () => ({
  road: controls().find(c => c.a.name === "road" && c.checked).a.value,
  analysis: controls().find(c => c.a.name === "analysis" && c.checked).a.value,
  kinds: controls().filter(c => c.a.name === "analysis" && shown(c)).map(c => c.a.value),
  visible: names(shown), enabled: names(c => !c.disabled), required: names(c => c.required),
  hiddenRequired: names(c => c.required && !shown(c)), family: $id("family").value,
  blocked: names(c => c.required && !c.disabled && !c.value),
  sent: controls().filter(c => !c.disabled && (!["radio", "checkbox"].includes(c.a.type) || c.checked))
    .map(c => [c.a.name, c.value]) });
"""


def _run(html, steps="return state();"):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    tree = _Tree()
    tree.feed(html)
    script = re.search(r"<script>(.*)</script>", html, re.S).group(1)
    code = (_DOM.replace("TREE", json.dumps(tree.root), 1) + script
            + "\nconsole.log(JSON.stringify((() => {" + steps + "})()));")
    r = subprocess.run([node, "-"], input=code, capture_output=True,  # noqa: S603
                       text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def _go(road, analysis):
    return (f'pick("road", "{road}"); pick("analysis", "{analysis}", "{road}");')


@pytest.fixture
def html(client, population):  # noqa: F811
    return client.get("/analysis").get_data(as_text=True)


# ── markup ────────────────────────────────────────────────────────────

def test_five_steps_and_no_catch_all_boxes(html):
    at = [html.index(t) for t in (
        "1. Välj typ av data", "2. Vad vill du veta?", "3. Välj mätvärde",
        "4. Vilka patienter", "5. Skydd och säkerhet")]
    assert at == sorted(at)
    assert "Bara för vissa frågor" not in html and "3b." not in html


def test_every_question_is_on_a_road():
    assert {k for kinds in ch.ROADS.values() for k in kinds} == set(ch.ANALYSES)
    assert set(FIELDS) == {(r, k) for r, kinds in ch.ROADS.items() for k in kinds}


def test_protection_is_folded_until_it_is_changed(client, html):
    fold = re.search(r"<details class=\"fold\"(.*?)>.*?</details>", html, re.S)
    assert fold.group(1) == "" and "k = 5 · 95 % KI" in fold.group(0)
    page = client.post("/analysis/ask", data={"k_min": "10"}).get_data(as_text=True)
    assert '<details class="fold" open>' in page and "k = 10 · 95 % KI" in page


# ── behaviour ─────────────────────────────────────────────────────────

def test_the_page_opens_on_the_first_road(html):
    s = _run(html)
    assert (s["road"], s["analysis"]) == ("continuous", "describe")
    assert s["kinds"] == list(ch.ROADS["continuous"])


def test_switching_roads_picks_a_default_and_swaps_the_questions(html):
    a, b = _run(html, 'pick("road", "choice"); const a = state();'
                      'pick("road", "continuous"); return [a, state()];')
    assert a["analysis"] == "frequency" and a["kinds"] == list(ch.ROADS["choice"])
    assert b["analysis"] == "describe" and b["kinds"] == list(ch.ROADS["continuous"])


@pytest.mark.parametrize("road, analysis", FIELDS)
def test_only_the_fields_the_question_needs(html, road, analysis):
    s = _run(html, _go(road, analysis) + "return state();")
    want = FIELDS[road, analysis]
    assert set(s["visible"]) == want | ALWAYS
    family = {"family"} if analysis == "multivariable" else set()
    assert set(s["enabled"]) == want | ALWAYS | family
    assert s["hiddenRequired"] == []
    assert set(s["required"]) == (
        ({"outcome_binary"} if analysis == "multivariable" else set())
        if road == "choice" else REQUIRED.get(analysis, {"measure"}))


def test_the_family_follows_the_road(html):
    a, b = _run(html, _go("choice", "multivariable") + "const a = state().family;"
                + _go("continuous", "multivariable") + "return [a, state().family];")
    assert (a, b) == ("binomial", "gaussian")


def test_sex_alone_asks_among_whom(html):
    a, b = _run(html, 'pick("road", "choice"); set("category", "sex"); const a = state();'
                      f'set("category", "{CODED}"); return [a, state()];')
    assert "measure" in a["visible"] and a["required"] == ["measure"]
    assert "measure" not in b["visible"] and b["required"] == []


def test_without_yes_no_answers_those_questions_are_off(client):
    page = client.get("/analysis").get_data(as_text=True)
    assert "Det finns inga ja/nej-svar" in page
    for road, kind in (("choice", "multivariable"), ("continuous", "kaplan_meier")):
        assert _run(page, f'return radio("analysis", "{kind}", "{road}").disabled;')
    assert not _run(page, 'return radio("analysis", "multivariable", "continuous").disabled;')
    s = _run(page, 'pick("road", "choice"); return state();')
    assert s["blocked"] == []
    r = client.post("/analysis/ask", data=MultiDict(s["sent"]))
    assert r.status_code == 200


def test_the_back_button_restores_the_right_fields(html):
    s = _run(html, 'radio("road", "choice").checked = true;'
                   'radio("analysis", "crosstab").checked = true; win.pageshow(); return state();')
    assert s["analysis"] == "crosstab"
    assert {"category", "category2"} <= set(s["visible"]) and "measure" not in s["visible"]


# ── the round trip: what the browser sends, answered ──────────────────

@pytest.mark.parametrize("road, analysis", FIELDS)
def test_what_the_form_sends_is_answered(html, client, road, analysis):
    # A measure chosen first must not follow along to the other road.
    steps = f'set("measure", "{X}");' + _go(road, analysis)
    values = dict(CHOICES.get(analysis, {}))
    if analysis == "multivariable" and road == "choice":
        values["outcome_binary"] = CODED
    steps += "".join(f'set("{k}", "{v}");' for k, v in values.items())
    if analysis == "multivariable":
        steps += f'tick("{SMOKER}");'
    s = _run(html, steps + "return state();")
    assert s["blocked"] == []
    sent = MultiDict(s["sent"])
    assert ("measure" in sent) is (road == "continuous")
    r = client.post("/analysis/ask", data=sent)
    page = r.get_data(as_text=True)
    assert r.status_code == 200, page
    assert 'class="card result"' in page and "None" not in page
    assert "900" in page or "300 patienter" in page


@pytest.mark.parametrize("form, road, analysis, visible", [
    ({"analysis": "crosstab", "category": CODED, "category2": CODED},
     "choice", "crosstab", "category2"),
    ({"analysis": "multivariable", "family": "binomial", "outcome_binary": CODED},
     "choice", "multivariable", "outcome_binary"),
    ({"analysis": "multivariable", "family": "gaussian", "measure": FU},
     "continuous", "multivariable", "measure"),
    ({"analysis": "correlation", "measure": FU}, "continuous", "correlation", "measure"),
])
def test_an_error_returns_to_the_same_road_and_choices(
        client, population, form, road, analysis, visible):  # noqa: F811
    r = client.post("/analysis/ask", data=form)
    assert r.status_code == 400
    s = _run(r.get_data(as_text=True))
    assert (s["road"], s["analysis"]) == (road, analysis)
    assert dict(s["sent"])[visible] == form[visible]


# ── who is counted when no measure is sent ────────────────────────────

def _build(**form):
    raw, asked = ch.build(form, _choices(), ["cdr1"])
    return AnalysisSpec.model_validate(raw), raw, asked


def test_the_answers_themselves_decide_who_is_included():
    def include(**form):
        return [(c["observation"], c["op"]) for c in
                _build(**form)[1]["cohort"]["include"]]
    assert include(analysis="frequency", category=CODED) == [(EV, "!=")]
    assert include(analysis="frequency", category=f"count:{X}") == [(X, ">=")]
    assert include(analysis="crosstab", category=CODED, category2="sex") == [(EV, "!=")]
    assert include(analysis="crosstab", category=CODED, category2=SMOKER) == \
        [(EV, "!="), (SM, "!=")]
    assert include(analysis="multivariable", family="binomial",
                   outcome_binary=CODED, predictors=[SMOKER]) == [(EV, "!=")]


def test_a_measure_that_is_sent_still_decides():
    _, raw, _ = _build(analysis="frequency", category=CODED, measure=X)
    assert raw["cohort"]["include"] == [
        {"observation": X, "op": ">=", "value": -1e12}]
    assert [v["from"] for v in raw["variables"]] == [X, EV]


@pytest.mark.parametrize("form", [
    {}, {"analysis": "describe"}, {"analysis": "multivariable", "family": "gaussian"},
    {"analysis": "frequency", "category": "sex"},
    {"analysis": "frequency", "category": CODED, "measure": "not-offered"}])
def test_a_missing_or_unknown_measure_is_refused(form):
    with pytest.raises(ch.BadChoice, match="Välj ett mätvärde"):
        _build(**form)


@pytest.mark.parametrize("value, counted", [
    (True, True), (False, True), ("Ja", True), (0, True), (3.0, True),
    (None, False), ("", False)])
def test_any_kind_of_answer_counts_as_an_answer(value, counted):
    """Note signals are booleans and codes, which are not numbers."""
    spec, _, _ = _build(analysis="frequency", category=CODED)
    rows = [{"pid": "p", "concept": EV, "value": value},
            {"pid": "q", "concept": SM, "value": True}]
    assert members(rows, spec) == ({"p"} if counted else set())


def test_an_ordinary_criterion_is_still_numeric():
    spec, raw, _ = _build(analysis="describe", measure=X)
    assert members([{"pid": "p", "concept": X, "value": True}], spec) == set()
    raw["cohort"]["include"] = [{"observation": X, "op": "!=", "value": 1}]
    assert ANY_ANSWER != 1 and members(
        [{"pid": "p", "concept": X, "value": "Ja"}],
        AnalysisSpec.model_validate(raw)) == set()


def test_boolean_and_coded_answers_get_a_figure(client, population):  # noqa: F811
    for source in population:
        for row in source.rows:
            if row["concept"] == EV:
                row["value"] = bool(row["value"])
            elif row["concept"] == SM:
                row["value"] = "at0005" if row["value"] else "at0006"
    for category, label in ((CODED, "True"), (SMOKER, "at0005")):
        r = client.post("/analysis/ask", data={"analysis": "frequency",
                                               "category": category})
        page = r.get_data(as_text=True)
        assert r.status_code == 200 and label in page and "300 patienter" in page
