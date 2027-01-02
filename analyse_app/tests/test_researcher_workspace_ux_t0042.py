"""T-0042: the researcher workspace starts with ALL material.

The page's own script is run under Node with a stub DOM, so the predicate
checked against the API is the one the controls really produce.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest

ALL = {"cdr_ids": [], "demographics": {}, "conditions": []}


@pytest.fixture
def html(client):
    r = client.get("/researcher")
    assert r.status_code == 200
    return r.get_data(as_text=True)


def _tag(html, el_id):
    return re.search(rf'<input[^>]*id="{el_id}"[^>]*>', html).group(0)


# --- markup -----------------------------------------------------------------

def test_available_data_shows_only_federated_sources(html):
    for gone in ("b.excluded", "cdr1", "not federated", "greyed, with"):
        assert gone not in html
    assert "b.cdrs" in html and "<b>Total</b>" in html


def test_demographics_card_replaces_the_starters_above_sources(html):
    assert "Start from a question" not in html and "STARTERS" not in html
    order = [html.index(f"<h2>{h}</h2>") for h in (
        "Available data", "Demographics", "Sources", "Cohort predicate",
        "Preview", "Cohort", "Recent cohorts")]
    assert order == sorted(order)


def test_controls_default_to_everyone(html):
    for el_id in ("age-min", "age-max"):
        tag = _tag(html, el_id)
        for attr in ('type="number"', 'min="0"', 'max="120"', 'placeholder="All"'):
            assert attr in tag
        assert " value=" not in tag
    for sex in ("male", "female"):
        tag = _tag(html, f"sex-{sex}")
        assert f'value="{sex}"' in tag and " checked" in tag


def test_initial_predicate_is_all_material(html):
    text = re.search(r'<textarea id="filter"[^>]*>(.*?)</textarea>', html, re.S).group(1)
    assert json.loads(text) == ALL


# --- behaviour --------------------------------------------------------------

_STUB = r"""
const els = {}, sent = [];
function el(over) {
  return Object.assign({ value: "", checked: false, textContent: "", innerHTML: "",
    validity: { badInput: false }, children: [], on: {}, boxes: [],
    addEventListener(t, f) { this.on[t] = f; },
    fire(t) { return this.on[t] && this.on[t](); },
    appendChild(c) { this.children.push(c); },
    querySelector() { return el(); },
    querySelectorAll() { return this.boxes; } }, over);
}
const E = (id) => els[id] || (els[id] = el());
let ready;
globalThis.document = { getElementById: E, createElement: () => el(),
  addEventListener: (t, f) => { ready = f; } };
globalThis.window = {};
globalThis.fetch = async (url, o) => {
  if (o && o.method === "POST") sent.push({ url, body: JSON.parse(o.body) });
  return { status: 500, json: async () => null };
};
E("filter").value = INITIAL;
E("sex-male").value = "male"; E("sex-female").value = "female";
E("sex-male").checked = E("sex-female").checked = true;
E("minm").value = "0";
const set = (id, v) => { E(id)[typeof v === "boolean" ? "checked" : "value"] = v; E(id).fire("input"); };
const filter = () => JSON.parse(E("filter").value);
"""


def _run(html, steps):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    script = re.search(r"<script>(.*)</script>", html, re.S).group(1)
    initial = re.search(r'<textarea id="filter"[^>]*>(.*?)</textarea>', html, re.S).group(1)
    code = (_STUB.replace("INITIAL", json.dumps(initial)) + script
            + "\nready();\n(async () => {\nconst out = await (async () => {" + steps
            + "})();\nconsole.log(JSON.stringify(out));\n})();")
    r = subprocess.run([node, "-"], input=code, capture_output=True,  # noqa: S603
                       text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@pytest.mark.parametrize("steps, demographics", [
    ('set("age-min", "40");', {"age_min": 40}),
    ('set("age-max", "70");', {"age_max": 70}),
    ('set("age-min", "0"); set("age-max", "70");', {"age_min": 0, "age_max": 70}),
    ('set("age-min", "40"); set("age-min", "");', {}),
    ('set("sex-female", false);', {"sex": "male"}),
    ('set("sex-male", false);', {"sex": "female"}),
    ('set("sex-male", false); set("sex-male", true);', {}),
])
def test_controls_write_a_predicate_both_endpoints_accept(
        html, client, ips_patients, monkeypatch, steps, demographics):
    from app.routes import researcher as r

    filt = _run(html, steps + "return filter();")
    assert filt == {**ALL, "demographics": demographics}

    ips_patients({"a"})
    asked = []
    ips = r._ips_client()
    monkeypatch.setattr(ips, "search_patients",
                        lambda **kw: asked.append(kw) or {"a"}, raising=False)
    monkeypatch.setattr(r, "_ips_client", lambda: ips)
    monkeypatch.setattr(r, "_measure_counts", lambda cdr_ids: ({}, []))
    monkeypatch.setattr(r, "_fill_concept_displays", lambda c, u: 0)
    assert client.post("/api/cohort/preview", json=filt).status_code == 200
    assert client.post("/api/cohort", json=filt).status_code == 201
    for kw in asked:
        assert {k: kw[k] for k in ("age_min", "age_max", "sex")} == {
            "age_min": None, "age_max": None, "sex": None, **demographics}
    assert len(asked) == 2


def test_other_predicate_keys_survive_a_control_change(html):
    out = _run(html, """
      E("filter").value = JSON.stringify({cdr_ids: [], demographics: {region: "AC"}, conditions: ["x"]});
      E("filter").fire("input"); set("age-min", "50"); return filter();""")
    assert out == {"cdr_ids": [], "conditions": ["x"],
                   "demographics": {"region": "AC", "age_min": 50}}


def test_hand_edits_show_in_the_controls(html):
    out = _run(html, """
      E("filter").value = '{"demographics": {"age_min": 30, "sex": "female"}}';
      E("filter").fire("input");
      return [E("age-min").value, E("age-max").value, E("sex-male").checked, E("sex-female").checked];""")
    assert out == [30, "", False, True]


@pytest.mark.parametrize("steps, message", [
    ('set("sex-male", false); set("sex-female", false);', "at least one gender"),
    ('set("age-min", "70"); set("age-max", "40");', "must not exceed"),
    ('set("age-min", "40.5");', "whole number"),
    ('set("age-max", "121");', "whole number"),
])
def test_an_impossible_choice_is_explained_and_not_sent(html, steps, message):
    status, after, sent = _run(html, steps + """
      const s = E("status").textContent;
      await E("preview").fire("click"); await E("define").fire("click");
      return [s, E("status").textContent, sent];""")
    assert message in status and message in after
    assert sent == []


def test_default_run_sends_all_material(html):
    sent = _run(html, 'await E("preview").fire("click"); await E("define").fire("click"); return sent;')
    assert [s["url"] for s in sent] == ["/api/cohort/preview", "/api/cohort"]
    assert all(s["body"] == {**ALL, "min_measures": 0} for s in sent)


def test_reset_restores_all_material(html):
    out = _run(html, """
      E("srcs").boxes = [el({value: "cdr2", checked: false}), el({value: "cdr3", checked: true})];
      set("age-min", "40"); set("age-max", "70"); set("sex-male", false);
      E("minm").value = "7"; E("reset").fire("click");
      return { filter: filter(), ages: [E("age-min").value, E("age-max").value],
        sexes: [E("sex-male").checked, E("sex-female").checked],
        sources: E("srcs").boxes.map(b => b.checked), min: E("minm").value,
        label: E("minm-out").textContent, status: E("status").textContent };""")
    assert out == {"filter": ALL, "ages": ["", ""], "sexes": [True, True],
                   "sources": [True, True], "min": "0",
                   "label": "0 — include all", "status": ""}
