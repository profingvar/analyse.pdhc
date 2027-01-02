"""The coordinator's web surface (#722).

`app/ui/` — charts, question cards, sentences, recipes, i18n — was built for
Phase 3 (#655–#658), tested, and imported by nothing. #714 found why: it
renders ENGINE output, and the coordinator had no route. Only
`cli_analyse.py` could reach it, so there was no page for a person to use and
#688's usability acceptance could not be performed at all.

This is that page.

## Where the numbers come from

Two paths, and the page always says which one it used:

* **Configured nodes** — when `ANALYSE_NODES` and `ANALYSE_TRANSPORT_SECRET`
  are both set, the spec is fanned out for real through the sealed
  coordinator↔node wire.
* **Synthetic** — otherwise. `app/testing/synth` drives the *real* node and
  coordinator code over generated data; it is not a mock of the engine, it is
  the engine over data nobody's health depends on.

Synthetic is the honest default rather than an error page, for two reasons.
The brief makes `data_mode: synthetic` the default everywhere and says plainly
that it must not be possible to point this tool at real patients by
forgetting a flag. And #688 asks whether a clinician can get an answer out of
this — a question about cards, sentences and suppression, none of which needs
real data to evaluate.

Every response is labelled, and a synthetic run says so on the page and in the
provenance. A number whose origin is ambiguous is worse than no number.
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from flask import (
    Blueprint, Response, current_app, g, jsonify, render_template, request,
)

from app.analyse import choices as ch
from app.services.role_guards import (
    follow_up_required, may_analyse_all, own_clinics, researcher_required,
)
from app.spec.models import AnalysisSpec
from app.privacy.disclosure import SUPPRESSED, anonymity_caption
from app.ui import charts, recipes, sentences

bp = Blueprint("analysis", __name__, url_prefix="/analysis")

#: Kept small on purpose — a synthetic population is for judging the page, not
#: for benchmarking. 3 sources mirrors the federation property tests.
SYNTH_NODES, SYNTH_PATIENTS, SYNTH_SEED = 3, 400, 0

#: The concept `app/testing/synth` writes on every row. The example spec below
#: MUST use it: a default that matches nothing returns an empty result, and a
#: page whose own example produces no answer teaches the reader that the tool
#: does not work.
SYNTH_CONCEPT = "x"


def _live_sources() -> list[str]:
    from app.transport.client import endpoints_from_config
    try:
        return [e.node_id for e in endpoints_from_config(current_app.config)]
    except ValueError:
        return []


def _can_run_live() -> bool:
    """A real fan-out needs both the nodes and the secret that seals the wire.

    The secret has no default by design: one that fell back to a development
    constant would ship working and attest nothing.
    """
    return bool(_live_sources()
                and current_app.config.get("ANALYSE_TRANSPORT_SECRET"))


def _run(spec: AnalysisSpec) -> tuple[Any, str]:
    """(result, mode). `mode` is reported to the user, never inferred by them."""
    if _can_run_live():
        from app.coordinator import run_configured
        project = current_app.config.get("ANALYSE_PROJECT_ID")
        if not project:
            raise RuntimeError("ANALYSE_PROJECT_ID is not set, so the nodes "
                               "cannot tell which project key to use")
        result = run_configured(current_app.config, spec, project_id=project)
        _log_run(spec, result)
        return result, "live"

    from app.testing import synth
    sources = synth.build(nodes=SYNTH_NODES, patients=SYNTH_PATIENTS,
                          seed=SYNTH_SEED)
    from app.coordinator.iterate import needs_rounds, run_rounds
    if needs_rounds(spec):
        # F12 logistic: federated Newton-Raphson, one round per step, just
        # as run_distributed does over the wire.
        return run_rounds(spec, lambda s: synth.run(s, sources)), "synthetic"
    return synth.run(spec, sources), "synthetic"


def _log_run(spec: AnalysisSpec, result) -> None:
    """Who asked what of which sources. Before the answer is shown: a run on
    real sources that cannot be logged is not delivered."""
    from app.coordinator.merge import holds_suppressed
    from app.privacy.disclosure import DisclosurePolicy
    from app.services.audit import _org_ids, _session_id, _user_guid
    from app.services.run_audit import record_run
    blob = getattr(g, "access_blob", None)
    k_min = (result.provenance or {}).get("k_min_applied") or 5
    record_run(user_guid=_user_guid(blob), user_org_guids=_org_ids(blob),
               session_id=_session_id(blob), spec=spec,
               sources={s.source: s.n_patients for s in result.sources},
               policy=DisclosurePolicy(k_min=k_min),
               suppression_applied=(
                   any(isinstance(s.n_patients, str) for s in result.sources)
                   or holds_suppressed(result.results)
                   or SUPPRESSED in json.dumps(result.results, default=str)))


def _title_for(r: dict[str, Any], kind: str) -> str:
    """A chart titled "histogram" tells the reader nothing they cannot see.
    Prefer the variable the analysis was about."""
    return _var_of(r) or kind


def _var_of(r: dict[str, Any]) -> str | None:
    """`vars` is what the coordinator sends; the others are older shapes."""
    names = r.get("vars") or []
    return ((r.get("by_source") or {}).get("var") or r.get("var")
            or (", ".join(names) if names else None))


def _show(v: Any, k_min: int) -> Any:
    """Render a withheld count the way the sentence promises it.

    `SUPPRESSED` is the literal "<k" — a sentinel, compared by identity all
    over the engine, with the "k" never substituted for anything. The
    suppression sentence meanwhile tells the reader that small groups "are
    shown as <5". So the page explained a notation it did not then use, and
    "k" is jargon besides. Substituted here, at the edge, so the sentinel
    stays a sentinel and k_min stays out of a module-level constant.
    """
    return f"<{k_min}" if v == SUPPRESSED else v


def _pct_label(level: Any) -> str:
    return f"{round(float(level) * 100)}%" if isinstance(level, (int, float)) \
        else "95%"


def _stamp(r: dict[str, Any], k_min: int, ci_level: Any) -> str:
    """The line every card, chart, table and export carries (plan §4):
    the anonymity threshold the figures were released under, and the
    confidence level of every interval on the card."""
    meta = r.get("metadata") or {}
    caption = meta.get("anonymity") or anonymity_caption(k_min)
    return f"{caption} · CI level {_pct_label(meta.get('ci_level', ci_level))}"


def _block(kind: str) -> dict[str, Any]:
    return {"kind": kind, "svg": None, "table": None, "sentence": None,
            "notes": [], "exactness": None, "html": None, "stamp": None,
            "title": None, "index": None}


def _fmt(v: Any, dp: int = 2) -> str:
    if v is None:
        return "–"
    if isinstance(v, str):
        return v
    if isinstance(v, float):
        return f"{v:.{dp}f}"
    return str(v)


def _p(v: Any) -> str:
    if not isinstance(v, (int, float)):
        return "–"
    return "< 0.001" if v < 0.001 else f"{v:.3f}"


def _interval(d: dict[str, Any]) -> tuple[Any, Any]:
    """The interval at the run's level, falling back to the original ci95
    (results from before Phase 3, and engines that only compute 95 %)."""
    lo, hi = d.get("ci_low"), d.get("ci_high")
    if lo is None and d.get("ci"):
        lo, hi = d["ci"]
    if lo is None:
        lo, hi = (d.get("ci95") or [None, None])
    return lo, hi


def _freq_block(block, pooled, k_min, lang):
    """Counts as a table, plus the sentence that explains a withheld one.

    #724: this rendered as a bare heading. The card carried an exactness
    line and no figures, so on the one card where a category had been
    withheld the reader was told the numbers were exact and shown none.
    """
    counts = pooled.get("counts") or {}
    if not counts:
        return
    cross = pooled.get("cross")
    head = ("Grupp", "Patienter") if lang == "sv" else ("Group", "Patients")
    block["table"] = charts.data_table(
        list(head), [[_label(k, lang), _show(v, k_min)]
                     for k, v in counts.items()],
        caption="Frekvens" if lang == "sv" else "Frequency")
    if any(v == SUPPRESSED for v in counts.values()):
        block["sentence"] = sentences.suppression_sentence(k_min, lang)
    elif cross:
        block["sentence"] = None


def _corr_block(block, pooled, k_min, lang, caption):
    """F5: per pair, the sentence, the exact OLS statistics and the fitted
    line with its confidence band. Never a scatter."""
    lines, tables, svgs = [], [], []
    for pair, stats in pooled.items():
        a, _, b = str(pair).partition("|")
        fit = stats.get("regression") if isinstance(stats, dict) else None
        if fit:
            a, b = fit.get("x", a), fit.get("y", b)
        lines.append(sentences.correlation_sentence(a, b or pair, stats, lang))
        if not isinstance(stats, dict) or stats.get("suppressed") or not fit:
            continue
        pct = _pct_label(fit.get("ci_level"))
        lo, hi = fit.get("slope_ci") or [None, None]
        rows = [
            ["n" if lang == "en" else "Patienter (n)", _show(fit.get("n"), k_min)],
            ["Lutning (slope)" if lang == "sv" else "Slope", _fmt(fit.get("slope"), 3)],
            [f"Lutningens {pct} KI" if lang == "sv" else f"Slope {pct} CI",
             f"{_fmt(lo, 3)} – {_fmt(hi, 3)}"],
            ["Skärningspunkt (intercept)" if lang == "sv" else "Intercept",
             _fmt(fit.get("intercept"), 3)],
            ["r", _fmt(fit.get("r"), 3)],
            ["R²", _fmt(fit.get("r_squared"), 3)],
            ["p (lutning)" if lang == "sv" else "p (slope)", _p(fit.get("p_value"))],
        ]
        tables.append(charts.data_table(
            ["Mått" if lang == "sv" else "Statistic",
             "Värde" if lang == "sv" else "Value"], rows,
            caption=f"{b} mot {a}" if lang == "sv" else f"{b} on {a}"))
        svgs.append(charts.regression(
            fit, title=f"{b} mot {a}" if lang == "sv" else f"{b} on {a}",
            x_label=a, y_label=b, caption=caption))
    block["sentence"] = " ".join(lines) if lines else None
    block["svg"] = "".join(svgs) or None
    block["table"] = "".join(tables) or None


#: Category labels a reader should not have to translate.
_LABELS_SV = {"female": "Kvinna", "male": "Man", "other": "Annat",
              "unknown": "Okänt", "(missing)": "(saknas)"}


def _label(v: Any, lang: str) -> str:
    return _LABELS_SV.get(str(v), str(v)) if lang == "sv" else str(v)


def _natural(labels: list) -> list[int]:
    """Index order that puts "2" before "10". The engine sorts labels as
    text, which is right for its own bookkeeping and wrong for a reader."""
    def key(i):
        v = str(labels[i])
        try:
            return (0, float(v), "")
        except ValueError:
            return (1, 0.0, v.lower())
    return sorted(range(len(labels)), key=key)


def _crosstab_html(pooled, k_min, lang) -> str:
    """F6: the contingency table itself, hidden cells marked as hidden."""
    import html as _h
    rows0, cols0 = pooled.get("rows") or [], pooled.get("cols") or []
    cells0 = pooled.get("cells") or []
    rt0, ct0 = pooled.get("row_totals") or [], pooled.get("col_totals") or []
    ri, ci = _natural(rows0), _natural(cols0)
    rows = [_label(rows0[i], lang) for i in ri]
    cols = [_label(cols0[j], lang) for j in ci]
    cells = [[cells0[i][j] for j in ci] for i in ri]
    rt = [rt0[i] for i in ri if i < len(rt0)]
    ct = [ct0[j] for j in ci if j < len(ct0)]
    total = "Totalt" if lang == "sv" else "Total"

    def td(v, cls=""):
        if v == SUPPRESSED:
            return (f'<td class="suppressed" title="dolt: färre än {k_min} '
                    f'patienter eller skyddar en annan dold cell">'
                    f'&lt;{k_min}</td>')
        return f'<td class="num{cls}">{_h.escape(_fmt(v))}</td>'

    head = "".join(f'<th scope="col">{_h.escape(str(c))}</th>' for c in cols)
    body = []
    for i, r in enumerate(rows):
        row = "".join(td(cells[i][j]) for j in range(len(cols)))
        body.append(f'<tr><th scope="row">{_h.escape(str(r))}</th>{row}'
                    f'{td(rt[i] if i < len(rt) else None, " total")}</tr>')
    foot = "".join(td(v, " total") for v in ct)
    return (f'<table class="figures crosstab"><caption>'
            f'{"Korstabell" if lang == "sv" else "Cross-table"}</caption>'
            f'<thead><tr><td></td>{head}<th scope="col">{total}</th></tr></thead>'
            f'<tbody>{"".join(body)}</tbody>'
            f'<tfoot><tr><th scope="row">{total}</th>{foot}'
            f'{td(pooled.get("n"), " total")}</tr></tfoot></table>')


def _crosstab_block(block, pooled, k_min, lang):
    if pooled.get("suppressed"):
        block["sentence"] = (
            "Tabellen visas inte: för få patienter har svarat på båda frågorna."
            if lang == "sv" else
            "The table is not shown: too few patients answered both.")
        return
    block["html"] = _crosstab_html(pooled, k_min, lang)
    said = []
    chi = pooled.get("chi_square")
    if chi:
        said.append(
            (f"Chi-två = {chi['statistic']:.2f} (frihetsgrader {chi['dof']}, "
             f"p = {_p(chi['p_value'])}), Cramérs V = "
             f"{_fmt(chi.get('cramers_v'), 2)}. Det beskriver hur långt "
             f"tabellen ligger från att svaren är oberoende, inte varför.")
            if lang == "sv" else
            (f"Chi-square = {chi['statistic']:.2f} (df {chi['dof']}, "
             f"p = {_p(chi['p_value'])}), Cramér's V = "
             f"{_fmt(chi.get('cramers_v'), 2)}. It describes how far the "
             f"table is from independence, not why."))
    elif pooled.get("primary_suppressed"):
        said.append(
            "Chi-två och Cramérs V visas inte (withheld due to cell "
            "suppression): med dolda celler skulle testet kunna användas "
            "för att räkna ut dem." if lang == "sv" else
            "Chi-square and Cramér's V withheld due to cell suppression.")
    if pooled.get("primary_suppressed") or pooled.get("secondary_suppressed"):
        said.append(sentences.suppression_sentence(k_min, lang))
    block["sentence"] = " ".join(said) or None


#: Longest group name the interval plot has room for; the table has it whole.
_PLOT_LABEL = 26


def _group_order(groups, spec, a) -> list[str]:
    """Answers in natural order, declared groups as declared. Decided here as
    well as in the engine: a stored run comes back from JSONB with its keys
    in another order."""
    if getattr(a, "group_by", None):
        from app.engine.compare_groups import answer_order
        return sorted(groups, key=answer_order)
    declared = [g.name for g in getattr(spec, "groups", None) or []]
    return ([n for n in declared if n in groups]
            + [n for n in groups if n not in declared])


def _pairs(names, comps, lang) -> list[tuple[str, str, dict[str, Any]]]:
    """(reference, other, comparison) in the order of the groups. The engine
    may have met two groups the other way round; the sign follows its key."""
    out = []
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            for ref, other in ((a, b), (b, a)):
                comp = comps.get(f"{ref} vs {other}")
                if comp:
                    out.append((_label(ref, lang), _label(other, lang), comp))
                    break
    return out


def _compare_block(block, pooled, k_min, lang, caption=None, spec=None,
                   analysis=None):
    groups = pooled.get("groups") or {}
    names = _group_order(groups, spec, analysis)
    pairs = _pairs(names, pooled.get("comparisons") or {}, lang)
    pct = _pct_label(pooled.get("ci_level", 0.95))
    head = (("Grupp", "Patienter", "Medel", f"{pct} KI")
            if lang == "sv" else ("Group", "Patients", "Mean", f"{pct} CI"))
    rows, marks = [], []
    for name in names:
        g = groups[name]
        name = _label(name, lang)
        lo, hi = _interval(g)
        rows.append([name, _show(g.get("n"), k_min),
                     None if g.get("mean") is None else round(g["mean"], 2),
                     "" if lo is None else f"{lo:.2f}–{hi:.2f}"])
        short = (name if len(name) <= _PLOT_LABEL
                 else name[:_PLOT_LABEL - 1] + "…")
        marks.append({"label": short, "estimate": g.get("mean"),
                      "low": lo, "high": hi,
                      "note": "dolt" if lang == "sv" else "hidden"})
    if rows:
        block["table"] = charts.data_table(
            list(head), rows,
            caption="Grupper" if lang == "sv" else "Groups")
        block["svg"] = charts.intervals(
            marks, title=("Medelvärde per grupp" if lang == "sv"
                          else "Mean per group"),
            level=pooled.get("ci_level", 0.95), caption=caption)
    # Three groups make three pairs; five make ten, which is a table to read
    # and not a paragraph.
    said = []
    if len(pairs) <= 3:
        said = [sentences.comparison_sentence(a, b, comp, lang,
                                              disclaimer=len(pairs) == 1)
                for a, b, comp in pairs]
    if len(pairs) > 1:
        said.append(sentences.many_comparisons_sentence(lang))
        block["table"] += charts.data_table(
            ["Jämförelse", "Skillnad i medel", f"{pct} KI",
             "Standardiserad skillnad", "p"] if lang == "sv" else
            ["Comparison", "Difference in mean", f"{pct} CI",
             "Standardised difference", "p"],
            [[f"{b} jämfört med {a}" if lang == "sv"
              else f"{b} compared with {a}",
              _fmt(comp.get("difference")),
              "–" if _interval(comp)[0] is None else
              "{:.2f} – {:.2f}".format(*_interval(comp)),
              _fmt(comp.get("smd")), _p(comp.get("p_value"))]
             for a, b, comp in pairs],
            caption=("Skillnader mellan grupperna" if lang == "sv"
                     else "Differences between the groups"))
    if pooled.get("groups_withheld"):
        block["notes"].append(sentences.withheld_groups_sentence(lang))
    if pooled.get("suppressed") or any(
            isinstance(g, dict) and g.get("suppressed")
            for g in groups.values()):
        said.append(sentences.suppression_sentence(k_min, lang))
    block["sentence"] = " ".join(said) if said else None


def _over_time_block(block, pooled, k_min, lang, title, caption=None) -> None:
    points = []
    for b in pooled["bins"]:
        lo, hi = _interval(b)
        point = {"mean": b["mean"]}
        if lo is not None:
            point.update(ci_low=lo, ci_high=hi)
        points.append(point)
    block["svg"] = charts.curve(
        [{"name": "", "points": points}], title=title,
        x_label=("dagar sedan indexhändelse" if lang == "sv"
                 else "days since index event"), caption=caption)

    def cell(v):
        return "" if v is None else (
            f"{v:.2f}" if isinstance(v, float) else _show(v, k_min))
    pct = _pct_label(pooled.get("ci_level", 0.95))
    head = (("Period", "Patienter", "Medelvärde", f"{pct} KI") if lang == "sv"
            else ("Period", "Patients", "Mean", f"{pct} CI"))

    def ci_cell(b):
        lo, hi = _interval(b)
        return "" if lo is None else f"{lo:.2f}–{hi:.2f}"
    block["table"] = charts.data_table(
        list(head), [[b["label"], cell(b["n"]), cell(b["mean"]), ci_cell(b)]
                     for b in pooled["bins"]], caption=title)
    if any(b["n"] == SUPPRESSED for b in pooled["bins"]):
        block["sentence"] = sentences.suppression_sentence(k_min, lang)


def _paired_block(block, pooled, k_min, lang, before, after, caption=None):
    """F10: mean change with its interval, the paired t-test, the effect
    size and — when every direction group is large enough — how many
    went up, down or nowhere."""
    block["sentence"] = sentences.paired_change_sentence(
        before, after, pooled, lang)
    if pooled.get("suppressed"):
        return
    pct = _pct_label(pooled.get("ci_level", 0.95))
    lo, hi = _interval(pooled)
    sv = lang == "sv"

    def share(key):
        v = pooled.get(key)
        return _show(v, k_min) if v == SUPPRESSED else (
            "–" if v is None else f"{v:.0f} %")
    improved = pooled.get("improved_when")
    rows = [
        ["Patienter med båda värdena" if sv else "Patients with both values",
         _show(pooled.get("n"), k_min)],
        ["Medelförändring" if sv else "Mean change",
         _fmt(pooled.get("mean_change"))],
        [f"{pct} KI" if sv else f"{pct} CI", f"{_fmt(lo)} – {_fmt(hi)}"],
        ["Parat t-test: t" if sv else "Paired t-test: t", _fmt(pooled.get("t"))],
        ["Frihetsgrader" if sv else "Degrees of freedom", _fmt(pooled.get("dof"))],
        ["p", _p(pooled.get("p_value"))],
        ["Effektstorlek (d_z)" if sv else "Standardised change (d_z)",
         _fmt(pooled.get("effect_size_dz"))],
        ["Ökade" if sv else "Increased", _show(pooled.get("n_increased"), k_min)],
        ["Minskade" if sv else "Decreased", _show(pooled.get("n_decreased"), k_min)],
        ["Oförändrade" if sv else "Unchanged", _show(pooled.get("n_unchanged"), k_min)],
        ["Andel som ökade" if sv else "% increased", share("pct_increased")],
        ["Andel som minskade" if sv else "% decreased", share("pct_decreased")],
    ]
    if improved:
        rows.append([("Andel förbättrade (" + ("lägre" if improved == "lower"
                                               else "högre") + " är bättre)")
                     if sv else f"% improved ({improved} is better)",
                     share("pct_improved")])
    if pooled.get("pct_increased") == SUPPRESSED:
        block["notes"].append(
            "Hur många som ökade eller minskade visas inte: en av grupperna "
            "är för liten för att beskrivas säkert." if sv else
            "How many went up or down is not shown: one group is too small.")
    block["table"] = charts.data_table(
        ["Mått" if sv else "Statistic", "Värde" if sv else "Value"], rows,
        caption=f"{before} → {after}")
    block["svg"] = charts.intervals(
        [{"label": "Medelförändring" if sv else "Mean change",
          "estimate": pooled.get("mean_change"), "low": lo, "high": hi}],
        title=f"{before} → {after}", level=pooled.get("ci_level"),
        zero_line=True, caption=caption)



# ── Phase 5b: F8 forest plot, F11 Kaplan-Meier, F12 multivariable ────

def _site_label(site: Any, lang: str,
                names: dict[str, str] | None = None) -> str:
    """A forest row's name. `clinics[i]` is the i-th clinic of the spec
    (the GUID never left the node); the page that asked knows its name."""
    site = str(site)
    if names and site in names:
        return names[site]
    if site.startswith("clinics[") and site.endswith("]"):
        n = site[len("clinics["):-1]
        if n.isdigit():
            return (f"Klinik {int(n) + 1}" if lang == "sv"
                    else f"Clinic {int(n) + 1}")
    return site


def _forest_block(block, pooled, k_min, lang, caption, site_names=None):
    sv = lang == "sv"
    pct = _pct_label(pooled.get("ci_level", 0.95))
    two_arm = pooled.get("measure") == "mean_difference"
    sites = pooled.get("sites") or []
    if not sites:
        block["sentence"] = (
            "Inget skogsdiagram kan visas: ingen källa kunde visa en plats "
            "med tillräckligt många patienter." if sv else
            "No forest plot can be shown: no site had enough patients.")
        return
    marks, rows = [], []
    hidden = 0
    for s in sites:
        label = _site_label(s.get("site"), lang, site_names)
        if s.get("suppressed"):
            hidden += 1
            marks.append({"label": label, "suppressed": True})
            rows.append([label, f"<{k_min}", "dold" if sv else "hidden",
                         "–", "–", "–", "–"])
            continue
        lo, hi = _interval(s)
        marks.append({"label": label, "estimate": s.get("estimate"),
                      "low": lo, "high": hi,
                      "weight": s.get("weight_random_pct")
                      if s.get("weight_random_pct") is not None
                      else s.get("weight_fixed_pct")})
        n = _show(s.get("n"), k_min)
        if two_arm:
            n = (f"{n} ({_show(s.get('n_reference'), k_min)} + "
                 f"{_show(s.get('n_comparison'), k_min)})")
        rows.append([label, n, _fmt(s.get("estimate")), _fmt(s.get("se"), 3),
                     f"{_fmt(lo)} – {_fmt(hi)}",
                     _fmt(s.get("weight_fixed_pct"), 1),
                     _fmt(s.get("weight_random_pct"), 1)])
    ok = pooled.get("status") == "ok"
    pooled_marks, pooled_rows = [], []
    for key, sv_name, en_name in (
            ("fixed", "Sammanvägt, fast effekt",
             "Pooled, fixed effect"),
            ("random", "Sammanvägt, slumpeffekt (DerSimonian–Laird)",
             "Pooled, random effects (DerSimonian–Laird)")):
        m = pooled.get(key)
        name = sv_name if sv else en_name
        if not (ok and isinstance(m, dict)):
            continue
        lo, hi = _interval(m)
        pooled_marks.append({"label": name, "estimate": m.get("estimate"),
                             "low": lo, "high": hi})
        pooled_rows.append([name, _show(pooled.get("n"), k_min),
                            _fmt(m.get("estimate")), _fmt(m.get("se"), 3),
                            f"{_fmt(lo)} – {_fmt(hi)}",
                            "100" if key == "fixed" else "–",
                            "100" if key == "random" else "–"])
    what = (("Skillnad i medelvärde" if sv else "Mean difference")
            if two_arm else ("Medelvärde" if sv else "Mean"))
    block["svg"] = charts.forest(
        marks, pooled_marks,
        title=(f"Skogsdiagram: {what.lower()} per plats" if sv
               else f"Forest plot: {what.lower()} per site"),
        level=pooled.get("ci_level", 0.95),
        reference=0.0 if two_arm else (
            pooled_marks[-1]["estimate"] if pooled_marks else None),
        reference_label=((
            "Streckad linje: ingen skillnad (0)" if sv
            else "Dashed line: no difference (0)") if two_arm else ((
                "Streckad linje: sammanvägt medelvärde (slumpeffekt)" if sv
                else "Dashed line: pooled mean (random effects)")
                if pooled_marks else "")),
        k_min=k_min, caption=caption,
        labels=({"site": "Plats", "estimate": f"Skattning [{pct} KI]",
                 "weight": "Vikt", "hidden": "dold: &lt;{k} patienter",
                 "not_pooled": "ej sammanvägt"} if sv else None))
    head = (["Plats", "Patienter", what, "SE", f"{pct} KI", "Vikt fast %",
             "Vikt slump %"] if sv else
            ["Site", "Patients", what, "SE", f"{pct} CI", "Weight fixed %",
             "Weight random %"])
    tables = [charts.data_table(head, rows + pooled_rows,
                                caption="Platser" if sv else "Sites")]
    het = pooled.get("heterogeneity")
    said = []
    if ok and isinstance(het, dict):
        tables.append(charts.data_table(
            ["Mått" if sv else "Statistic", "Värde" if sv else "Value"],
            [["Cochrans Q" if sv else "Cochran's Q", _fmt(het.get("q"))],
             ["Frihetsgrader (df)" if sv else "Degrees of freedom (df)",
              _fmt(het.get("df"))],
             ["p (heterogenitet)" if sv else "p (heterogeneity)",
              _p(het.get("p_heterogeneity"))],
             ["I²", f"{_fmt(het.get('i2'), 1)} %"],
             ["τ²", _fmt(het.get("tau2"), 4)]],
            caption="Heterogenitet" if sv else "Heterogeneity"))
        r = pooled.get("random") or {}
        lo, hi = _interval(r)
        said.append(
            (f"Sammanvägt (slumpeffekt): {_fmt(r.get('estimate'))} "
             f"({pct} KI {_fmt(lo)} – {_fmt(hi)}). I² = "
             f"{_fmt(het.get('i2'), 0)} %: så stor del av spridningen mellan "
             f"platserna som inte förklaras av slumpen.") if sv else
            (f"Pooled (random effects): {_fmt(r.get('estimate'))} "
             f"({pct} CI {_fmt(lo)} – {_fmt(hi)}). I² = "
             f"{_fmt(het.get('i2'), 0)}%: the share of the variation between "
             f"sites that is not explained by chance."))
    else:
        said.append(
            "Färre än två platser kan visas, så ingen sammanvägning och "
            "inget heterogenitetstest görs." if sv else
            "Fewer than two sites can be shown, so nothing is pooled and "
            "heterogeneity is not tested.")
    if hidden:
        said.append(
            f"{hidden} plats(er) visas inte: färre än {k_min} patienter "
            f"(i någon av grupperna)." if sv else
            f"{hidden} site(s) hidden: fewer than {k_min} patients "
            f"(in one of the groups).")
    block["table"] = "".join(tables)
    block["sentence"] = " ".join(said)


def _km_block(block, pooled, k_min, lang, caption, time_name=None):
    sv = lang == "sv"
    strata = pooled.get("strata") or []
    if pooled.get("suppressed") or not strata:
        block["sentence"] = (
            "Ingen överlevnadskurva kan visas: för få patienter eller för få "
            f"händelser (färre än {k_min}) för att beskrivas säkert."
            if sv else
            "No survival curve can be shown: too few patients or events "
            f"(fewer than {k_min}) to describe safely.")
        return
    pct = _pct_label(pooled.get("ci_level", 0.95))
    single = len(strata) == 1 and str(strata[0].get("stratum")) in (
        "", "all", "None")

    def name(s):
        if single:
            return "Alla" if sv else "All"
        return _label(s.get("stratum"), lang)
    block["svg"] = charts.survival(
        [{"name": name(s), "intervals": s.get("intervals") or []}
         for s in strata],
        title=("Andel utan händelsen över tid" if sv
               else "Share without the event over time"),
        level=pooled.get("ci_level", 0.95),
        x_label=(f"tid ({time_name})" if sv else f"time ({time_name})")
        if time_name else ("tid" if sv else "time"),
        y_label="andel utan händelsen" if sv else "share without the event",
        caption=caption)
    rows = []
    for s in strata:
        for iv in s.get("intervals") or []:
            lo, hi = iv.get("ci_low"), iv.get("ci_high")
            rows.append([name(s), f"{_fmt(iv.get('start'), 0)}–"
                                  f"{_fmt(iv.get('end'), 0)}",
                         _show(iv.get("n_at_risk"), k_min),
                         _show(iv.get("n_events"), k_min),
                         _show(iv.get("n_censored"), k_min),
                         f"{iv['survival'] * 100:.1f} %"
                         if isinstance(iv.get("survival"), (int, float))
                         else "–",
                         "–" if lo is None else
                         f"{lo * 100:.1f} – {hi * 100:.1f} %"])
    head = (["Grupp", "Intervall", "I riskzonen", "Händelser", "Censurerade",
             "S(t)", f"{pct} KI"] if sv else
            ["Group", "Interval", "At risk", "Events", "Censored", "S(t)",
             f"{pct} CI"])
    summary = [[name(s), _show(s.get("n"), k_min),
                _fmt(s.get("median"), 0) if s.get("median") is not None
                else ("ej nådd" if sv else "not reached"),
                _fmt(s.get("followed_until"), 0)] for s in strata]
    tables = [charts.data_table(
        ["Grupp", "Patienter", "Mediantid", "Kurvan visas till"] if sv else
        ["Group", "Patients", "Median time", "Curve shown until"], summary,
        caption="Sammanfattning" if sv else "Summary"),
        charts.data_table(head, rows,
                          caption=(f"Intervall om {_fmt(pooled.get('step'), 0)}"
                                   if sv else
                                   f"Intervals of {_fmt(pooled.get('step'), 0)}"))]
    said = []
    lr = pooled.get("logrank")
    if isinstance(lr, dict) and len(strata) >= 2:
        tables.append(charts.data_table(
            ["Mått" if sv else "Statistic", "Värde" if sv else "Value"],
            [["χ²", _fmt(lr.get("chi2"))], ["df", _fmt(lr.get("df"))],
             ["p", _p(lr.get("p"))],
             ["Jämfört till" if sv else "Compared until",
              _fmt(lr.get("compared_until"), 0)]],
            caption="Log-rank-test" if sv else "Log-rank test"))
        said.append(
            (f"Log-rank-test: χ² = {_fmt(lr.get('chi2'))} (df "
             f"{lr.get('df')}, p = {_p(lr.get('p'))}), över tiden som alla "
             f"grupper täcker (till {_fmt(lr.get('compared_until'), 0)}). "
             f"Det beskriver om kurvorna skiljer sig, inte varför.") if sv
            else
            (f"Log-rank test: χ² = {_fmt(lr.get('chi2'))} (df {lr.get('df')}, "
             f"p = {_p(lr.get('p'))}), over the time every group covers "
             f"(until {_fmt(lr.get('compared_until'), 0)}). It describes "
             f"whether the curves differ, not why."))
    block["table"] = "".join(tables)
    block["notes"].append(
        f"Svansen är avkortad: varje kurva slutar där färre än {k_min} "
        f"patienter återstår under uppföljning. Tider visas bara som "
        f"intervall om minst {_fmt(pooled.get('step'), 0)}, och inget "
        f"intervall visar färre än {k_min} händelser." if sv else
        f"The tail is truncated: each curve stops where fewer than {k_min} "
        f"patients remain under follow-up. Times are shown only as intervals "
        f"of at least {_fmt(pooled.get('step'), 0)}, and no interval shows "
        f"fewer than {k_min} events.")
    block["sentence"] = " ".join(said) or None


_MV_STATUS = {
    "suppressed": ("Modellen visas inte: för få patienter för så många "
                   "variabler, en ja/nej-variabel har för få i någon grupp, "
                   "eller för få med eller utan utfallet.",
                   "The model is not shown: too few patients for this many "
                   "predictors, too few in a yes/no group, or too few with "
                   "or without the outcome."),
    "singular": ("Modellen kan inte skattas: de förklarande variablerna "
                 "hänger för tätt ihop. Ta bort någon av dem.",
                 "The model cannot be fitted: the predictors are too "
                 "closely related. Remove one of them."),
    "non_convergent": ("Modellen konvergerade inte, så inga koefficienter "
                       "visas. Det händer när en variabel nästan helt "
                       "skiljer dem med och utan utfallet åt.",
                       "The fit did not converge, so no coefficients are "
                       "shown. This happens when a predictor almost "
                       "separates those with and without the outcome."),
}


def _mv_block(block, pooled, k_min, lang, caption):
    sv = lang == "sv"
    status = pooled.get("status")
    if pooled.get("suppressed") or status != "ok":
        block["sentence"] = _MV_STATUS.get(status or "suppressed",
                                           _MV_STATUS["suppressed"])[
            0 if sv else 1]
        return
    logistic = pooled.get("family") == "binomial"
    pct = _pct_label(pooled.get("ci_level", 0.95))
    coefs = pooled.get("coefficients") or []

    def label(c):
        n = c.get("name")
        return ("Konstant (intercept)" if sv else "Intercept") \
            if n == "(intercept)" else n
    rows, marks = [], []
    for c in coefs:
        if logistic:
            rows.append([label(c), _fmt(c.get("beta"), 3),
                         _fmt(c.get("odds_ratio"), 3),
                         f"{_fmt(c.get('or_ci_low'), 3)} – "
                         f"{_fmt(c.get('or_ci_high'), 3)}",
                         _fmt(c.get("z")), _p(c.get("p"))])
        else:
            rows.append([label(c), _fmt(c.get("beta"), 3),
                         _fmt(c.get("se"), 3),
                         f"{_fmt(c.get('ci_low'), 3)} – "
                         f"{_fmt(c.get('ci_high'), 3)}",
                         _fmt(c.get("t")), _p(c.get("p"))])
        if c.get("name") == "(intercept)":
            continue                  # on another scale; it is in the table
        if logistic:
            marks.append({"label": label(c), "estimate": c.get("odds_ratio"),
                          "low": c.get("or_ci_low"),
                          "high": c.get("or_ci_high")})
        else:
            marks.append({"label": label(c), "estimate": c.get("beta"),
                          "low": c.get("ci_low"), "high": c.get("ci_high")})
    head = ((["Variabel", "β", "Oddskvot (OR)", f"OR {pct} KI", "z", "p"]
             if sv else ["Variable", "β", "Odds ratio (OR)", f"OR {pct} CI",
                         "z", "p"]) if logistic else
            (["Variabel", "β", "SE", f"{pct} KI", "t", "p"] if sv else
             ["Variable", "β", "SE", f"{pct} CI", "t", "p"]))
    if logistic:
        fit = [["Pseudo-R² (McFadden)", _fmt(pooled.get("pseudo_r2"), 3)],
               ["Log-likelihood", _fmt(pooled.get("log_lik"))],
               ["Patienter (n)" if sv else "Patients (n)",
                _show(pooled.get("n"), k_min)],
               ["Med utfallet" if sv else "With the outcome",
                _show(pooled.get("n_events"), k_min)],
               ["Konvergerade" if sv else "Converged",
                ("ja" if sv else "yes") if pooled.get("converged")
                else ("nej" if sv else "no")],
               ["Iterationer" if sv else "Iterations",
                _fmt(pooled.get("iterations"))]]
    else:
        f_df = pooled.get("f_df") or [None, None]
        fit = [["R²", _fmt(pooled.get("r2"), 3)],
               ["Justerat R²" if sv else "Adjusted R²",
                _fmt(pooled.get("adj_r2"), 3)],
               [f"F ({_fmt(f_df[0])}, {_fmt(f_df[1])})",
                _fmt(pooled.get("f_stat"))],
               ["p (F)", _p(pooled.get("f_p"))],
               ["Patienter (n)" if sv else "Patients (n)",
                _show(pooled.get("n"), k_min)]]
    block["table"] = (
        charts.data_table(head, rows,
                          caption="Koefficienter" if sv else "Coefficients")
        + charts.data_table(["Mått" if sv else "Statistic",
                             "Värde" if sv else "Value"], fit,
                            caption="Modellen" if sv else "The model"))
    block["svg"] = charts.coefficients(
        marks, title=(("Oddskvoter" if sv else "Odds ratios") if logistic
                      else ("Koefficienter (β)" if sv
                            else "Coefficients (β)")),
        level=pooled.get("ci_level", 0.95),
        null_value=1.0 if logistic else 0.0, log_scale=logistic,
        x_label=((("Streckad linje: ingen effekt (OR = 1), logaritmisk skala"
                   if sv else "Dashed line: no effect (OR = 1), log scale")
                  if logistic else
                  ("Streckad linje: ingen effekt (β = 0)" if sv
                   else "Dashed line: no effect (β = 0)"))),
        caption=caption)
    block["sentence"] = (
        ("Varje variabel är justerad för de andra i modellen. "
         if sv else "Each predictor is adjusted for the others. ")
        + ("En regression beskriver hur värdena hänger ihop, inte att det ena "
           "orsakar det andra." if sv else
           "A regression describes how the values move together, not that "
           "one causes the other."))
    if pooled.get("ridge"):
        block["notes"].append(
            "Modellen var nästan singulär; en mycket liten stabilisering "
            "(ridge) lades till." if sv else
            "The model was nearly singular; a very small ridge was added.")


def _completeness_block(block, pooled, lang):
    miss = pooled.get("missingness") or {}
    head = (("Variabel", "Saknas", "Av", "Andel saknad")
            if lang == "sv" else ("Variable", "Missing", "Of", "% missing"))
    rows = [[v, m.get("missing"), m.get("total"),
             f"{m.get('percent_missing', 0):.1f} %"
             if isinstance(m.get("percent_missing", 0), (int, float))
             else m.get("percent_missing")] for v, m in miss.items()]
    if rows:
        block["table"] = charts.data_table(
            list(head), rows,
            caption="Täckning" if lang == "sv" else "Completeness")
    n_p, n_r = pooled.get("n_patients"), pooled.get("n_rows")
    if n_p is not None:
        block["sentence"] = (
            f"{n_p} patienter och {n_r} observationer ingår."
            if lang == "sv" else
            f"{n_p} patients and {n_r} observations are included.")


_TITLES = {
    "sv": {"describe": "Sammanfattning", "histogram": "Fördelning",
           "frequency": "Andelar", "completeness": "Täckning",
           "correlation": "Samband och regressionslinje",
           "crosstab": "Korstabell", "compare_groups": "Jämförelse av grupper",
           "over_time": "Förlopp över tid",
           "paired_change": "Förändring före och efter",
           "forest": "Skogsdiagram och sammanvägning",
           "kaplan_meier": "Överlevnadskurva (Kaplan–Meier)",
           "multivariable": "Regression med flera variabler"},
    "en": {"describe": "Summary", "histogram": "Distribution",
           "frequency": "Frequencies", "completeness": "Completeness",
           "correlation": "Correlation and regression line",
           "crosstab": "Cross-table", "compare_groups": "Group comparison",
           "over_time": "Over time", "paired_change": "Before and after",
           "forest": "Forest plot and pooling",
           "kaplan_meier": "Survival curve (Kaplan–Meier)",
           "multivariable": "Multivariable regression"},
}


def _dedup_view(dedup: dict[str, Any] | None, k_min: int,
                lang: str) -> dict[str, Any] | None:
    """Q1: what the travelling-patient banner says, in words."""
    if not dedup:
        return None
    sv = lang == "sv"
    unique = dedup.get("n_unique_estimated")
    overlap = dedup.get("overlap_estimated")
    out = {"n_sum": dedup.get("n_sum"), "n_unique": None,
           "overlap": None, "pairs": [], "lines": [],
           "error": dedup.get("relative_error"),
           "missing": dedup.get("sources_without_sketch") or []}
    if dedup.get("n_sum") is None:
        out["lines"].append(
            "Ingen källa skickade en patientskiss, så patienter som finns i "
            "flera källor kan inte uppskattas." if sv else
            "No source sent a patient sketch; overlap cannot be estimated.")
        return out
    if unique == SUPPRESSED:
        out["lines"].append(
            f"Antal unika patienter visas inte: färre än {k_min} patienter "
            f"finns i mer än en källa, och en så liten grupp skulle kunna "
            f"identifieras." if sv else
            f"Unique patients not shown: fewer than {k_min} patients appear "
            f"in more than one source.")
    else:
        out["n_unique"] = unique
    out["overlap"] = _show(overlap, k_min)
    for pair, v in (dedup.get("pairwise_overlap") or {}).items():
        a, _, b = pair.partition("|")
        out["pairs"].append({"a": a, "b": b, "overlap": _show(v, k_min)})
    return out


def _result_k(result) -> int:
    prov = getattr(result, "provenance", {}) or {}
    return prov.get("effective_k") or prov.get("k_min_applied") or 5


def _render_result(result, mode: str, lang: str, spec: Any = None,
                   site_names: dict[str, str] | None = None
                   ) -> dict[str, Any]:
    """Engine output → what a person reads. This is app/ui's whole purpose.

    #722 wired two of the seven analysis kinds. #724 wired the rest: every
    kind the spec language can express now renders something, and a card
    never carries a reassurance about figures it is not showing. Phase 4
    added F5 (line + band), F6, F10, the selected CI level throughout, the
    anonymity stamp on every card and the travelling-patient banner.
    """
    prov = dict(getattr(result, "provenance", {}) or {})
    prov["data_mode"] = mode
    k_min = _result_k(result)
    ci_level = prov.get("ci_level") or getattr(spec, "ci_level", 0.95)
    titles = _TITLES.get(lang, _TITLES["sv"])

    blocks: list[dict[str, Any]] = []
    for i, r in enumerate(getattr(result, "results", []) or []):
        kind = r.get("kind")
        pooled = r.get("pooled") or {}
        block = _block(kind)
        block["index"] = i
        block["stamp"] = _stamp(r, k_min, ci_level)
        block["title"] = titles.get(kind, kind)
        caption = block["stamp"]
        try:
            if kind == "describe":
                var = _var_of(r) or "värdet"
                shown = dict(pooled)
                # describe computes a 95 % interval; the run may ask for
                # another level. Same t-interval, same sums — at the level
                # the card is stamped with.
                if (not pooled.get("suppressed")
                        and isinstance(pooled.get("sd"), (int, float))
                        and isinstance(pooled.get("n"), int)
                        and pooled["n"] > 1):
                    from app.engine.ci import t_interval
                    shown["ci"] = t_interval(
                        pooled["mean"], pooled["sd"] / pooled["n"] ** 0.5,
                        pooled["n"] - 1, ci_level)
                    shown["ci_level"] = ci_level
                block["sentence"] = sentences.describe_sentence(
                    var, shown, lang=lang)
                block["title"] = f"{titles['describe']}: {var}"
            elif kind == "histogram" and pooled.get("bins"):
                # charts.histogram takes (bins, *, title, y_label) — there is
                # no lang argument, and passing one raised a TypeError that
                # the per-block catch turned into "(could not render)". The
                # chart silently did not appear, which is the fourth thing
                # #688 sets out to check.
                block["svg"] = charts.histogram(
                    pooled["bins"], title=_title_for(r, kind),
                    y_label="patienter" if lang == "sv" else "patients",
                    k_min=k_min, caption=caption)
                # data_table's own docstring calls itself "always rendered
                # with the chart" — the accessibility requirement and the
                # "let me check the picture" requirement at once. It was not
                # being rendered with the chart.
                head = ("Intervall", "Patienter") if lang == "sv" else \
                       ("Range", "Patients")
                block["table"] = charts.data_table(
                    list(head),
                    [[b.get("label"), _show(b.get("count"), k_min)]
                     for b in pooled["bins"]],
                    caption=_title_for(r, kind))
                if any(b.get("count") == SUPPRESSED for b in pooled["bins"]):
                    block["sentence"] = sentences.suppression_sentence(
                        k_min, lang)
            elif kind == "frequency":
                _freq_block(block, pooled, k_min, lang)
            elif kind == "correlation":
                _corr_block(block, pooled, k_min, lang, caption)
            elif kind == "crosstab":
                _crosstab_block(block, pooled, k_min, lang)
            elif kind == "compare_groups":
                _compare_block(block, pooled, k_min, lang, caption, spec,
                               _analysis_of(spec, r))
            elif kind == "over_time" and pooled.get("bins"):
                # Until 2026-12-24 this asked for `series`, which the engine
                # has never produced, so no trend was ever drawn.
                _over_time_block(block, pooled, k_min, lang,
                                 _title_for(r, kind), caption)
            elif kind == "paired_change":
                a = _analysis_of(spec, r)
                _paired_block(block, pooled, k_min, lang,
                              getattr(a, "before", None) or "före",
                              getattr(a, "after", None) or "efter", caption)
            elif kind == "completeness":
                _completeness_block(block, pooled, lang)
            elif kind == "forest":
                _forest_block(block, pooled, k_min, lang, caption,
                              site_names)
            elif kind == "kaplan_meier":
                a = _analysis_of(spec, r)
                _km_block(block, pooled, k_min, lang, caption,
                          getattr(a, "time", None)
                          or (r.get("vars") or [None])[0])
            elif kind == "multivariable":
                _mv_block(block, pooled, k_min, lang, caption)
            if kind in ("forest", "kaplan_meier", "multivariable"):
                # Phase 5b: the engine's own account of what it left out
                # (a hidden group, a withheld source, a ridge) is part of
                # the answer, so it is shown on the card, in its words.
                block["notes"].extend(
                    n for n in (r.get("notes") or [])
                    if isinstance(n, str) and n not in block["notes"])
        except Exception as e:                       # noqa: BLE001
            # A renderer that raises must not take the whole page with it —
            # the numbers are still correct and the reader should see them.
            block["sentence"] = f"(could not render: {type(e).__name__})"

        # Exactness qualifies figures. On a card with no figures it is not a
        # qualification, it is a claim about nothing — and the frequency card
        # showed exactly that. Attach it only where something was rendered.
        if r.get("exactness") and (block["svg"] or block["table"]
                                   or block["sentence"] or block["html"]):
            block["exactness"] = sentences.exactness_sentence(
                r["exactness"], lang)
        if not (block["svg"] or block["table"] or block["sentence"]
                or block["html"]):
            block["sentence"] = (
                f"Ingen utdata att visa för '{kind}'." if lang == "sv"
                else f"No output to show for '{kind}'.")
        blocks.append(block)

    # #725: the node's own explanation of why it returned less than was asked.
    notes = list(getattr(result, "notes", []) or [])
    # The double-counting warning the brief requires. It was written, tested,
    # and never called, so a linkage: none run warned nobody.
    if spec is not None:
        warn = sentences.linkage_sentence(
            getattr(getattr(spec, "linkage", None), "value", "") or "",
            len(getattr(spec, "sources", []) or []), lang)
        if warn:
            notes.insert(0, warn)

    return {
        "blocks": blocks,
        "notes": notes,
        "sources": [{"source": s.source, "ok": s.ok, "reason": s.reason,
                     "n_patients": _show(s.n_patients, k_min)}
                    for s in (getattr(result, "sources", []) or [])],
        "provenance": recipes.provenance_rows({"provenance": prov}),
        "mode": mode,
        "anonymity": anonymity_caption(k_min),
        "effective_k": k_min,
        "ci_level": ci_level,
        "ci_label": _pct_label(ci_level),
        "dedup": _dedup_view(getattr(result, "deduplication", None),
                             k_min, lang),
    }


def _analysis_of(spec, r):
    idx = r.get("analysis_index")
    if spec is None or not isinstance(idx, int):
        return None
    analyses = getattr(spec, "analyses", []) or []
    return analyses[idx] if idx < len(analyses) else None


# ── the question form ─────────────────────────────────────────────────

def _choices() -> ch.Choices:
    own = None if may_analyse_all() else own_clinics()
    if _can_run_live():
        return ch.load(current_app.config, _live_sources(), own)
    now = datetime.now()
    return ch.Choices(
        measures={SYNTH_CONCEPT: {"name": "Påhittat mätvärde", "unit": "L",
                                  "units": ["L"]}},
        clinics=(own if own is not None else
                 {f"enhet-{i + 1}": f"Enhet {i + 1}"
                  for i in range(SYNTH_NODES)}),
        periods=ch.periods(now.year - 1, now), unrestricted=own is None)


def _form_page(choices, form=None, error=None, status=200):
    categories = choices.categories()
    return render_template(
        "analysis_question.html", c=choices, form=form or {}, error=error,
        aggs=ch.AGGS, live=_can_run_live(), expert=may_analyse_all(),
        analyses=ch.ANALYSES, k_levels=ch.K_LEVELS, ci_levels=ch.CI_LEVELS,
        sexes=ch.SEXES, consents=ch.CONSENTS, age_splits=ch.AGE_SPLITS,
        trend_steps=ch.TREND_STEPS, improved=ch.IMPROVED,
        categories=categories,
        compare_cat=((form or {}).get("compare_category")
                     or next((c for c in categories if c.startswith("coded:")),
                             ch.SEX_CATEGORY)),
        compare_by=ch.COMPARE_BY, compare_by_now=ch.compare_by(form or {}),
        forest_groups=ch.FOREST_GROUPS, km_steps=ch.KM_STEPS,
        km_default_step=ch.KM_DEFAULT_STEP, families=ch.FAMILIES,
        max_predictors=ch.MAX_PREDICTORS, binaries=choices.binaries(),
        predictors=choices.predictors(),
        roads=ch.ROADS, road=ch.road_of(form or {}),
        chosen_sexes=(form.getlist("sex") if hasattr(form, "getlist")
                      else []),
        chosen_predictors=(form.getlist("predictors")
                           if hasattr(form, "getlist") else [])), status


@bp.get("")
@follow_up_required
def question():
    return _form_page(_choices())


def _outcome(result, k_min: int) -> list[dict[str, str]]:
    """What each source did, in words a reader can act on."""
    out = []
    for s in result.sources:
        if not s.ok:
            said = "svarade inte och ingår inte"
        elif s.n_patients == "withheld":
            said = ("ingår inte: urvalet utelämnar så få patienter att deras "
                    "värden skulle gå att räkna ut")
        elif isinstance(s.n_patients, str):
            said = f"färre än {k_min} patienter"
        elif s.n_patients == 0:
            said = "inga värden för det här valet"
        else:
            said = f"{s.n_patients} patienter"
        out.append({"source": s.source, "said": said})
    return out


# ── stored runs, for export (Phase 4, F13) ───────────────────────────

def _caller_guid() -> str | None:
    from app.services.audit import _user_guid
    return _user_guid(getattr(g, "access_blob", None))


def _store_run(spec: AnalysisSpec, result, mode: str) -> str | None:
    """Keep the finalised aggregates so the person can export what they
    saw. Never a reason to lose the answer: a store that fails leaves the
    page without export links, not without figures."""
    from app.extensions import db
    from app.models.run import (
        RUN_EXPORT_TTL_HOURS, AnalysisRun, new_run_id)
    from app.spec import canonical_json, spec_hash
    from datetime import timedelta, timezone
    owner = _caller_guid()
    if not owner:
        return None
    try:
        cutoff = datetime.now(timezone.utc) - timedelta(
            hours=RUN_EXPORT_TTL_HOURS)
        AnalysisRun.query.filter(AnalysisRun.created_at < cutoff).delete()
        row = AnalysisRun(
            run_id=new_run_id(), owner_user_guid=owner, mode=mode, spec_hash=spec_hash(spec),
            spec_json=json.loads(canonical_json(spec)),
            result_json=json.loads(json.dumps(result.to_json(),
                                              default=str)))
        db.session.add(row)
        db.session.commit()
        return row.run_id
    except Exception:                                # noqa: BLE001
        db.session.rollback()
        current_app.logger.exception("could not keep the run for export")
        return None


def _owned_run(run_id: str):
    """The run, if it exists, has not expired and was asked by the caller.

    Anything else is a 404 — the same answer whether the run is someone
    else's, expired or never existed, so an export URL tells a stranger
    nothing. The rule is the result view's: the page was rendered for the
    person who asked, and only they get its figures as a file."""
    from flask import abort
    from app.extensions import db
    from app.models.run import AnalysisRun, valid_run_id
    if not valid_run_id(run_id):
        abort(404)
    row = db.session.get(AnalysisRun, str(run_id))
    owner = _caller_guid()
    if row is None or not owner or row.owner_user_guid != owner \
            or row.expired():
        abort(404)
    return row


def _restore(row):
    """A stored run back into the shapes the renderers take."""
    from app.coordinator.merge import RunResult, SourceStatus
    data = row.result_json or {}
    result = RunResult(
        results=list(data.get("results") or []),
        sources=[SourceStatus(**s) for s in data.get("sources") or []],
        provenance=dict(data.get("provenance") or {}),
        notes=list(data.get("notes") or []),
        deduplication=data.get("deduplication"))
    return AnalysisSpec.model_validate(row.spec_json), result


def _log_export(row, what: str) -> None:
    """An export is a disclosure of aggregates; it is logged like a run."""
    from app.extensions import db
    from app.models.audit import AnalyseAudit
    from app.services.audit import _org_ids, _session_id
    blob = getattr(g, "access_blob", None)
    try:
        db.session.add(AnalyseAudit(
            user_guid=_caller_guid(), user_org_guids=_org_ids(blob),
            route=f"GET /analysis/<run_id>/{what}", patient_guid=None,
            n_rows_returned=None, response_status=200,
            session_id=_session_id(blob), event_type="analysis_export",
            spec_hash=row.spec_hash,
            payload_snapshot={"run_id": row.run_id, "export": what,
                              "mode": row.mode}))
        db.session.commit()
    except Exception:                                # noqa: BLE001
        db.session.rollback()
        current_app.logger.exception("export audit write failed")


@bp.post("/ask")
@follow_up_required
def ask():
    choices = _choices()
    sources = (_live_sources() if _can_run_live()
               else [f"cdr{i + 1}" for i in range(SYNTH_NODES)])
    try:
        raw, asked = ch.build(request.form, choices, sources)
    except ch.BadChoice as e:
        return _form_page(choices, request.form, str(e), 400)
    try:
        spec = AnalysisSpec.model_validate(raw)
        result, mode = _run(spec)
        # The intervals of the chart come from the mean and spread just
        # published, so a chart needs a second question. Both are logged.
        if asked["analysis"] in ("describe", "histogram"):
            pooled = ((result.results[0].get("pooled") or {})
                      if result.results else {})
            bins = (None if pooled.get("suppressed")
                    else ch.bins_for(pooled.get("mean"), pooled.get("sd")))
            if bins:
                raw["analyses"].append({"type": "histogram", "bins": bins,
                                        "var": asked["measure"]})
                spec = AnalysisSpec.model_validate(raw)
                result, mode = _run(spec)
    except Exception:                                # noqa: BLE001
        current_app.logger.exception("question form run failed")
        return _form_page(choices, request.form,
                          "Analysen kunde inte köras just nu. Inget resultat "
                          "visas. Försök igen om en stund.", 502)
    site_names = ({f"clinics[{i}]": choices.clinics.get(c, c)
                   for i, c in enumerate(spec.clinics)}
                  if spec.clinics else None)
    payload = _render_result(result, mode, "sv", spec, site_names)
    if asked["analysis"] in ("describe", "histogram"):
        for b in payload["blocks"]:
            if b["kind"] == "histogram":
                b["title"] = "Så fördelar sig patienterna"
    k_min = payload["effective_k"]
    pooled = (result.results[0].get("pooled") or {}) if result.results else {}
    return render_template(
        "analysis_answer.html", spec=spec, asked=asked, form=request.form,
        k_min=k_min, outcome=_outcome(result, k_min),
        run_id=_store_run(spec, result, mode),
        has_figure=isinstance(pooled.get("mean"), (int, float)), **payload)


@bp.get("/expert")
@researcher_required
def workspace():
    live = _can_run_live()
    return render_template(
        "analysis_workspace.html",
        live=live,
        sources=_live_sources(),
        synth_nodes=SYNTH_NODES, synth_patients=SYNTH_PATIENTS,
        example=json.dumps(_live_example(_live_sources()) if live
                           else _EXAMPLE_SPEC, indent=2, ensure_ascii=False))


@bp.post("/run")
@researcher_required
def run():
    lang = (request.args.get("lang") or "sv")[:2]
    raw = request.get_json(silent=True)
    if raw is None:
        try:
            raw = json.loads(request.form.get("spec") or "")
        except ValueError:
            return jsonify(error="bad_spec",
                           message="That is not valid JSON."), 400
    try:
        spec = AnalysisSpec.model_validate(raw)
    except Exception as e:                           # pydantic ValidationError
        # The spec's validators carry the reasoning ("index_event is required
        # when window_days or over_time is used — day offsets have no zero
        # point without it"). Passing them through is more use than a generic
        # "invalid spec".
        return jsonify(error="invalid_spec", message=str(e)), 400

    try:
        result, mode = _run(spec)
    except Exception as e:                           # noqa: BLE001
        return jsonify(error="run_failed", message=str(e)), 502

    payload = _render_result(result, mode, lang, spec)
    payload["run_id"] = _store_run(spec, result, mode)
    if request.accept_mimetypes.best == "application/json" or \
            request.args.get("format") == "json":
        return jsonify(payload)
    return render_template("analysis_result.html", spec=spec, **payload)


@bp.post("/export.csv")
@researcher_required
def export_csv():
    """Aggregates only. There is no per-patient export from this surface."""
    raw = request.get_json(silent=True) or {}
    try:
        spec = AnalysisSpec.model_validate(raw)
    except Exception as e:
        return jsonify(error="invalid_spec", message=str(e)), 400
    result, mode = _run(spec)
    body = recipes.aggregates_csv({"results": getattr(result, "results", []),
                                   "provenance": {"data_mode": mode}})
    return Response(body, mimetype="text/csv", headers={
        "Content-Disposition": 'attachment; filename="aggregates.csv"'})


def _attachment(name: str) -> dict[str, str]:
    return {"Content-Disposition": f'attachment; filename="{name}"',
            "Cache-Control": "no-store"}


@bp.get("/<run_id>/export.csv")
@follow_up_required
def run_export_csv(run_id):
    """F13: the k-safe aggregate tables of a run the caller has seen."""
    row = _owned_run(run_id)
    spec, result = _restore(row)
    body = recipes.run_csv(row.result_json, spec_hash=row.spec_hash,
                           mode=row.mode, run_id=row.run_id,
                           created_at=row.created_at)
    _log_export(row, "export.csv")
    return Response(body, mimetype="text/csv",
                    headers=_attachment(f"analysis-{row.run_id[:8]}.csv"))


@bp.get("/<run_id>/receipt.json")
@follow_up_required
def run_receipt(run_id):
    """F13: the reproducible receipt — spec, hash, threshold, level,
    sources, time and the pooled aggregates. No patient-level data."""
    row = _owned_run(run_id)
    body = recipes.receipt(row.spec_json, row.result_json,
                           spec_hash=row.spec_hash, mode=row.mode,
                           run_id=row.run_id, created_at=row.created_at)
    _log_export(row, "receipt.json")
    return Response(json.dumps(body, ensure_ascii=False, indent=2,
                               default=str),
                    mimetype="application/json",
                    headers=_attachment(f"analysis-{row.run_id[:8]}-receipt.json"))


@bp.get("/<run_id>/chart/<int:index>.svg")
@follow_up_required
def run_chart_svg(run_id, index):
    """F13: a card's chart as a standalone SVG, anonymity caption inside."""
    row = _owned_run(run_id)
    spec, result = _restore(row)
    payload = _render_result(result, row.mode, "sv", spec)
    blocks = [b for b in payload["blocks"] if b["index"] == index]
    if not blocks or not (blocks[0]["svg"] or "").startswith("<svg"):
        from flask import abort
        abort(404)
    _log_export(row, f"chart/{index}.svg")
    svg = blocks[0]["svg"]
    if "<svg" in svg[4:]:
        # A card with several charts (one per pair): take the first.
        svg = svg[:svg.index("</svg>") + len("</svg>")]
    return Response('<?xml version="1.0" encoding="UTF-8"?>\n' + svg,
                    mimetype="image/svg+xml",
                    headers=_attachment(
                        f"analysis-{row.run_id[:8]}-chart-{index}.svg"))


#: plan.pdhc's "Systolic blood pressure".
SYSTOLIC = "abf6ba5f-0b82-4163-94ec-4b6eb111cd2b"


def _live_example(sources: list[str]) -> dict[str, Any]:
    """An example the configured nodes can answer. `statistics` is the purpose
    that every source permits."""
    return {
        "title": "Systoliskt blodtryck per källa",
        "purpose": "statistics",
        "sources": sources,
        "cohort": {"include": [
            {"observation": SYSTOLIC, "op": ">=", "value": 0}]},
        "variables": [{"name": "systoliskt blodtryck", "from": SYSTOLIC,
                       "agg": "mean"}],
        "analyses": [
            {"type": "describe", "vars": ["systoliskt blodtryck"]},
            {"type": "histogram", "var": "systoliskt blodtryck",
             "bins": {"range": [80, 200], "width": 10}},
            {"type": "completeness"}],
    }


#: Written against the synthetic vocabulary so the page's own example
#: actually answers.
_EXAMPLE_SPEC = {
    "title": "Mätvärde per källa",
    "purpose": "statistics",
    "sources": ["cdr1", "cdr2", "cdr3"],
    "cohort": {"include": [
        {"observation": SYNTH_CONCEPT, "op": ">=", "value": 0}]},
    "variables": [{"name": "matvarde", "from": SYNTH_CONCEPT, "agg": "mean"}],
    "analyses": [{"type": "describe", "vars": ["matvarde"]}],
}
