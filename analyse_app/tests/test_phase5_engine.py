"""Phase 5a engine (analyse renovation plan, Phase 5 — 2026-12-30).

Covers, in order:

0. the confirmed `statistics` consent mapping (quality follow-up only);
1. F8 forest plot: per-site estimates, fixed-effect and DerSimonian-Laird
   random-effects pooling, Q / I² / τ², checked against independent numpy /
   scipy reference values at 90 / 95 / 99 %;
2. F11 Kaplan-Meier: S(t), Greenwood + log-log CI and the log-rank test
   against scipy.stats.ecdf / scipy.stats.logrank, the median against its
   definition, and the tail / small-event coarsening rules;
3. F12 multivariable: OLS against numpy.linalg.lstsq + scipy.stats, logistic
   against scipy.optimize.minimize (exact MLE), single node vs three nodes,
   small-class suppression, non-convergence, and multi-round runs over the
   node runner;
4. spec / policy / merge wiring and wire payloads free of identifiers and raw
   values.
"""
from __future__ import annotations

import json
import math
import random
import uuid

import numpy as np
import pytest
from pydantic import ValidationError
from scipy import optimize
from scipy import stats as st

from app.coordinator.iterate import needs_rounds, run_rounds, with_betas
from app.coordinator.merge import combine
from app.engine import REGISTRY, forest, kaplan_meier as km, multivariable as mv
from app.engine.base import Partial
from app.node import run_spec
from app.node.policy import ALL_ANALYSES, NodePolicy
from app.node.selection import PURPOSE_CONSENT_FLAGS, consent_allows
from app.privacy import ProjectKey
from app.privacy.disclosure import DisclosurePolicy
from app.spec import AnalysisSpec
from app.testing import assert_clean, scan_object

KEY = ProjectKey("proj", b"k" * 32)
LEVELS = (0.90, 0.95, 0.99)
P5 = DisclosurePolicy(k_min=5)


def _policy(node="n1", k=5, extra=""):
    return NodePolicy.load(f"""
node_id: {node}
cdr_base_url: http://cdr
permitted_purposes: [statistics, research, quality_registry]
k_min: {k}
{extra}
""", is_text=True)


class FakeReader:
    def __init__(self, rows, demographics=None):
        self.rows = rows
        self.demo = demographics or {}
        self.with_clinic = None

    def excluded_by_spärr(self, guids, ips_base_url, **kw):
        return set()

    def read_observations(self, *, purpose, patient_guids, **kw):
        self.with_clinic = kw.get("with_clinic")
        wanted = set(patient_guids)
        return [dict(r) for r in self.rows if r["patient_guid"] in wanted]

    def read_demographics(self, *, purpose, patient_guids, **kw):
        wanted = set(patient_guids)
        return {g: dict(d) for g, d in self.demo.items() if g in wanted}


def _guid() -> str:
    return str(uuid.uuid4())


def _patients(records, clinic_of=None):
    """records: list of dicts concept -> value, one per patient. Returns
    (guids, long rows)."""
    guids, rows = [], []
    for rec in records:
        g = _guid()
        guids.append(g)
        for concept, value in rec.items():
            if value is None:
                continue
            row = {"patient_guid": g, "concept": concept, "value": value,
                   "effective_at": "2026-05-01T08:00:00Z"}
            if clinic_of is not None:
                row["clinic"] = clinic_of(len(guids) - 1)
            rows.append(row)
    return guids, rows


def _spec(variables, analyses, **over):
    base = {
        "title": "t", "purpose": "statistics", "sources": ["n1"],
        "cohort": {"include": [{"observation": variables[0][1], "op": ">=",
                                "value": -1e9}]},
        "variables": [{"name": n, "from": c, "agg": "mean"}
                      for n, c in variables],
        "analyses": analyses,
    }
    base.update(over)
    return AnalysisSpec.model_validate(base)


def _run(spec, records, node="n1", k=5, clinic_of=None, demo=None):
    guids, rows = _patients(records, clinic_of)
    reader = FakeReader(rows, demo(guids) if demo else None)
    run = run_spec(spec, _policy(node, k), reader, project_key=KEY,
                   ips_base_url="http://ips", cohort=guids)
    return run, reader


def _numbers(obj):
    out = []
    if isinstance(obj, dict):
        for v in obj.values():
            out += _numbers(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            out += _numbers(v)
    elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
        out.append(float(obj))
    return out


# ═══════════════════════════════════════════════════════════════════════
# 0. statistics → quality_followup (confirmed by Martin 2026-12-30)
# ═══════════════════════════════════════════════════════════════════════

class TestStatisticsConsentMapping:

    OK = {"quality_followup": True, "research": True,
          "sparr_active": False, "opt_out_secondary_use": False}

    def test_mapping_is_quality_followup_only(self):
        assert PURPOSE_CONSENT_FLAGS["statistics"] == ("quality_followup",)

    def test_quality_followup_without_research_is_allowed(self):
        flags = {**self.OK, "research": False}
        assert consent_allows({"consent_flags": flags}, "statistics")
        # ...but research itself still needs the research flag.
        assert not consent_allows({"consent_flags": flags}, "research")

    def test_no_quality_followup_is_refused(self):
        flags = {**self.OK, "quality_followup": False}
        assert not consent_allows({"consent_flags": flags}, "statistics")
        missing = {k: v for k, v in self.OK.items()
                   if k != "quality_followup"}
        assert not consent_allows({"consent_flags": missing}, "statistics")

    def test_blocks_still_refuse(self):
        for bad in ({"sparr_active": True}, {"opt_out_secondary_use": True}):
            assert not consent_allows(
                {"consent_flags": {**self.OK, **bad, "research": False}},
                "statistics")

    def test_research_declined_patients_are_counted_at_the_node(self):
        spec = _spec([("v", "x")], [{"type": "describe", "vars": ["v"]}])
        recs = [{"x": float(i)} for i in range(20)]

        def demo(guids):
            return {g: {"sex": "female", "birth_year": 1970,
                        "consent_flags": {**self.OK,
                                          "research": i % 2 == 0}}
                    for i, g in enumerate(guids)}
        guids, rows = _patients(recs)
        run = run_spec(spec, _policy(extra="local_consent_flags: true"),
                       FakeReader(rows, demo(guids)), project_key=KEY,
                       ips_base_url="http://ips", cohort=guids)
        assert run.n_patients == 20
        assert "consent_flags" not in run.excluded


# ═══════════════════════════════════════════════════════════════════════
# 1. F8 forest plot
# ═══════════════════════════════════════════════════════════════════════

def _ref_meta(y, se, level):
    """Independent numpy re-derivation of FE + DerSimonian-Laird."""
    y, se = np.asarray(y, float), np.asarray(se, float)
    z = st.norm.ppf(0.5 + level / 2)
    w = 1 / se ** 2
    fe = np.sum(w * y) / np.sum(w)
    fe_se = np.sqrt(1 / np.sum(w))
    q = np.sum(w * (y - fe) ** 2)
    df = len(y) - 1
    c = np.sum(w) - np.sum(w ** 2) / np.sum(w)
    tau2 = max(0.0, (q - df) / c)
    i2 = max(0.0, (q - df) / q) * 100 if q > 0 else 0.0
    wr = 1 / (se ** 2 + tau2)
    re = np.sum(wr * y) / np.sum(wr)
    re_se = np.sqrt(1 / np.sum(wr))
    return {"fe": fe, "fe_se": fe_se, "fe_ci": (fe - z * fe_se, fe + z * fe_se),
            "re": re, "re_se": re_se, "re_ci": (re - z * re_se, re + z * re_se),
            "q": q, "df": df, "p": st.chi2.sf(q, df), "i2": i2, "tau2": tau2,
            "wf": 100 * w / w.sum(), "wr": 100 * wr / wr.sum()}


class TestForestPooling:

    # A heterogeneous set (log risk ratios of a classic 6-trial example).
    Y = [-0.889, -1.585, -1.348, -1.442, -0.218, -0.786]
    SE = [0.571, 0.441, 0.415, 0.141, 0.227, 0.084]

    @pytest.mark.parametrize("level", LEVELS)
    def test_matches_reference(self, level):
        got = forest.pool(self.Y, self.SE, level)
        ref = _ref_meta(self.Y, self.SE, level)
        assert got["fixed"]["estimate"] == pytest.approx(ref["fe"], rel=1e-12)
        assert got["fixed"]["se"] == pytest.approx(ref["fe_se"], rel=1e-12)
        assert got["fixed"]["ci_low"] == pytest.approx(ref["fe_ci"][0])
        assert got["fixed"]["ci_high"] == pytest.approx(ref["fe_ci"][1])
        assert got["random"]["estimate"] == pytest.approx(ref["re"], rel=1e-12)
        assert got["random"]["se"] == pytest.approx(ref["re_se"], rel=1e-12)
        assert got["random"]["ci_low"] == pytest.approx(ref["re_ci"][0])
        assert got["random"]["ci_high"] == pytest.approx(ref["re_ci"][1])
        h = got["heterogeneity"]
        assert h["q"] == pytest.approx(ref["q"], rel=1e-12)
        assert h["df"] == 5
        assert h["p_heterogeneity"] == pytest.approx(ref["p"], rel=1e-9)
        assert h["i2"] == pytest.approx(ref["i2"], rel=1e-12)
        assert h["tau2"] == pytest.approx(ref["tau2"], rel=1e-12)
        assert got["weight_fixed_pct"] == pytest.approx(list(ref["wf"]))
        assert got["weight_random_pct"] == pytest.approx(list(ref["wr"]))
        assert sum(got["weight_fixed_pct"]) == pytest.approx(100)
        assert sum(got["weight_random_pct"]) == pytest.approx(100)

    def test_ci_matches_scipy_norm_interval(self):
        got = forest.pool(self.Y, self.SE, 0.99)["fixed"]
        lo, hi = st.norm.interval(0.99, loc=got["estimate"], scale=got["se"])
        assert (got["ci_low"], got["ci_high"]) == pytest.approx((lo, hi))

    def test_homogeneous_sites_have_zero_tau2_and_equal_models(self):
        got = forest.pool([1.0, 1.0, 1.0], [0.2, 0.3, 0.4])
        assert got["heterogeneity"]["tau2"] == 0
        assert got["heterogeneity"]["i2"] == 0
        assert got["random"]["estimate"] == pytest.approx(
            got["fixed"]["estimate"])


def _site_values(rnd, n, mu, sd=2.0):
    return [round(rnd.gauss(mu, sd), 3) for _ in range(n)]


class TestForestEndToEnd:

    def _nodes(self, two_arm=False):
        rnd = random.Random(11)
        out = {}
        for i, (n, mu) in enumerate([(40, 10.0), (25, 11.5), (60, 9.0),
                                     (30, 12.0)]):
            vals = _site_values(rnd, n, mu)
            arms = [j % 2 for j in range(n)] if two_arm else None
            if two_arm:
                vals = [v + (1.5 + i * 0.3) * a for v, a in zip(vals, arms)]
            out[f"n{i}"] = (vals, arms)
        return out

    @pytest.mark.parametrize("level", LEVELS)
    def test_single_arm_sites_and_pooling(self, level):
        nodes = self._nodes()
        parts = [forest.local(v, source=s, k_min=5) for s, (v, _) in
                 nodes.items()]
        res = forest.finalize(forest.merge(parts), P5, ci_level=level)
        rows = {r["site"]: r for r in res.pooled["sites"]}
        y, se = [], []
        for s, (v, _) in nodes.items():
            arr = np.array(v)
            m, e = arr.mean(), arr.std(ddof=1) / np.sqrt(len(arr))
            assert rows[s]["estimate"] == pytest.approx(m, rel=1e-12)
            assert rows[s]["se"] == pytest.approx(e, rel=1e-12)
            lo, hi = st.norm.interval(level, loc=m, scale=e)
            assert (rows[s]["ci_low"], rows[s]["ci_high"]) == \
                pytest.approx((lo, hi))
            y.append(m)
            se.append(e)
        ref = _ref_meta(y, se, level)
        assert res.pooled["status"] == "ok"
        assert res.pooled["fixed"]["estimate"] == pytest.approx(ref["fe"])
        assert res.pooled["random"]["estimate"] == pytest.approx(ref["re"])
        assert res.pooled["heterogeneity"]["tau2"] == pytest.approx(
            ref["tau2"])
        assert res.pooled["heterogeneity"]["i2"] == pytest.approx(ref["i2"])

    def test_two_arm_mean_difference_and_welch_se(self):
        nodes = self._nodes(two_arm=True)
        parts = [forest.local(v, source=s, k_min=5, compare=a)
                 for s, (v, a) in nodes.items()]
        res = forest.finalize(forest.merge(parts), P5)
        assert res.pooled["measure"] == "mean_difference"
        for row in res.pooled["sites"]:
            v, a = nodes[row["site"]]
            g1 = [x for x, g in zip(v, a) if g == 1]
            g0 = [x for x, g in zip(v, a) if g == 0]
            t = st.ttest_ind(g1, g0, equal_var=False)
            diff = np.mean(g1) - np.mean(g0)
            assert row["estimate"] == pytest.approx(diff)
            assert row["se"] == pytest.approx(diff / t.statistic)
            assert row["n_reference"] == len(g0)

    def test_reference_group_flips_the_sign(self):
        v, a = self._nodes(two_arm=True)["n0"]
        r0 = forest.finalize(forest.merge([forest.local(
            v, source="n0", compare=a, reference_group=0)]), P5)
        r1 = forest.finalize(forest.merge([forest.local(
            v, source="n0", compare=a, reference_group=1)]), P5)
        assert r0.pooled["sites"][0]["estimate"] == pytest.approx(
            -r1.pooled["sites"][0]["estimate"])

    def test_small_site_and_small_arm_are_suppressed(self):
        small = forest.local([1.0, 2.0, 3.0, 4.0], source="tiny", k_min=5)
        assert small.data["sites"]["tiny"] == {"suppressed": True}
        arm = forest.local([float(i) for i in range(20)], source="a",
                           k_min=5, compare=[1] * 17 + [0] * 3)
        assert arm.data["sites"]["a"] == {"suppressed": True}
        assert "mean" not in json.dumps(small.to_json())

    def test_fewer_than_two_sites_is_insufficient(self):
        rnd = random.Random(2)
        one = forest.local(_site_values(rnd, 30, 5.0), source="only")
        tiny = forest.local([1.0, 2.0], source="tiny")
        res = forest.finalize(forest.merge([one, tiny]), P5)
        assert res.pooled["status"] == forest.INSUFFICIENT
        for key in ("fixed", "random", "heterogeneity"):
            assert res.pooled[key] == forest.INSUFFICIENT
        shown = [r for r in res.pooled["sites"] if not r["suppressed"]]
        assert len(shown) == 1 and shown[0]["site"] == "only"

    def test_same_site_from_two_nodes_merges_exactly(self):
        rnd = random.Random(5)
        a, b = _site_values(rnd, 20, 3.0), _site_values(rnd, 30, 4.0)
        pa = forest.local(a, sites=["clinics[0]"] * 20, group_by="clinic",
                          source="n1")
        pb = forest.local(b, sites=["clinics[0]"] * 30, group_by="clinic",
                          source="n2")
        row = forest.finalize(forest.merge([pa, pb]), P5).pooled["sites"][0]
        both = np.array(a + b)
        assert row["estimate"] == pytest.approx(both.mean(), rel=1e-12)
        assert row["se"] == pytest.approx(
            both.std(ddof=1) / np.sqrt(len(both)), rel=1e-12)


class TestForestByClinicAtTheNode:

    CLINICS = [_guid() for _ in range(3)]

    def _records(self, sizes):
        rnd = random.Random(9)
        recs, owner = [], []
        for c, n in enumerate(sizes):
            for _ in range(n):
                recs.append({"x": round(rnd.gauss(5 + c, 1), 3)})
                owner.append(self.CLINICS[c])
        return recs, owner

    def _spec(self, clinics_listed=True):
        over = {"clinics": self.CLINICS[:2]} if clinics_listed else {}
        return _spec([("v", "x")], [{"type": "forest", "variable": "v",
                                     "group_by": "clinic"}], **over)

    def test_clinic_guids_never_leave_the_node(self):
        recs, owner = self._records([20, 15, 12])
        run, reader = _run(self._spec(clinics_listed=False), recs,
                           clinic_of=lambda i: owner[i])
        assert reader.with_clinic is True
        blob = run.to_json()
        assert_clean(blob, where="forest-by-clinic node run")
        labels = set(blob["partials"][0]["data"]["sites"])
        assert len(labels) == 3
        assert all(lbl.startswith("clinic-") for lbl in labels)
        for g in self.CLINICS:
            assert g not in json.dumps(blob)

    def test_listed_clinics_are_labelled_by_position(self):
        recs, owner = self._records([20, 15, 0])
        run, _ = _run(self._spec(), recs, clinic_of=lambda i: owner[i])
        labels = set(run.partials[0]["data"]["sites"])
        assert labels == {"clinics[0]", "clinics[1]"}

    def test_difference_guard_withholds_every_clinic(self):
        # A 3-patient clinic would be "all clinics" minus the other two.
        recs, owner = self._records([20, 15, 3])
        run, _ = _run(self._spec(clinics_listed=False), recs,
                      clinic_of=lambda i: owner[i])
        data = run.partials[0]["data"]
        assert data["withheld"] is True
        assert all(s == {"suppressed": True} for s in data["sites"].values())

    def test_enough_left_out_is_not_withheld(self):
        recs, owner = self._records([20, 15, 0])
        recs += [{"x": 1.0}] * 4 + [{"x": 2.0}] * 4
        owner += [self.CLINICS[2]] * 4 + [self.CLINICS[2]] * 4
        run, _ = _run(self._spec(clinics_listed=False), recs,
                      clinic_of=lambda i: owner[i], k=5)
        data = run.partials[0]["data"]
        assert data["withheld"] is False
        # the 8-patient clinic has n >= k, so it is shown too
        assert sum(1 for s in data["sites"].values()
                   if not s.get("suppressed")) == 3

    def test_no_clinic_on_the_rows_is_a_reportable_reason(self):
        recs, _ = self._records([20, 15, 12])
        run, _ = _run(self._spec(clinics_listed=False), recs)
        assert not run.partials
        assert any("care unit" in n for n in run.notes)


# ═══════════════════════════════════════════════════════════════════════
# 2. F11 Kaplan-Meier
# ═══════════════════════════════════════════════════════════════════════

def _survival_data(rnd, n, scale, cens_scale=400.0):
    out = []
    for _ in range(n):
        t = rnd.expovariate(1 / scale)
        c = rnd.expovariate(1 / cens_scale)
        out.append((round(min(t, c), 2), int(t <= c)))
    return out


def _censored(pairs, step):
    """Bin-index times, the convention the engine reports on."""
    j = np.array([math.floor(t / step) for t, _ in pairs], float)
    e = np.array([e for _, e in pairs], bool)
    return st.CensoredData(uncensored=j[e], right=j[~e])


class TestKaplanMeierAgainstScipy:

    STEP = 10.0

    @pytest.mark.parametrize("level", LEVELS)
    def test_survival_and_greenwood_loglog_ci(self, level):
        rnd = random.Random(21)
        pairs = _survival_data(rnd, 300, 150.0)
        part = km.local([t for t, _ in pairs], [e for _, e in pairs],
                        time_step=self.STEP, k_min=1)
        assert part.data["m"] == 0
        res = km.finalize(km.merge([part]),
                          DisclosurePolicy(k_min=1, floor=1), ci_level=level)
        rows = res.pooled["strata"][0]["intervals"]
        ref = st.ecdf(_censored(pairs, self.STEP))
        ci = ref.sf.confidence_interval(level, method="log-log")
        checked = 0
        for j, row in enumerate(rows):
            assert row["start"] == j * self.STEP
            s_ref = float(ref.sf.evaluate(j))
            assert row["survival"] == pytest.approx(s_ref, abs=1e-12)
            if 0 < row["survival"] < 1 and row["n_at_risk"] > \
                    row["n_events"]:
                assert row["ci_low"] == pytest.approx(
                    float(ci.low.evaluate(j)), abs=1e-9)
                assert row["ci_high"] == pytest.approx(
                    float(ci.high.evaluate(j)), abs=1e-9)
                assert 0 <= row["ci_low"] <= row["survival"] <= \
                    row["ci_high"] <= 1
                checked += 1
        assert checked > 10

    def test_greenwood_se_and_median_by_definition(self):
        rnd = random.Random(4)
        pairs = _survival_data(rnd, 200, 60.0)
        part = km.local([t for t, _ in pairs], [e for _, e in pairs],
                        time_step=5, k_min=1)
        res = km.finalize(km.merge([part]),
                          DisclosurePolicy(k_min=1, floor=1))
        stratum = res.pooled["strata"][0]
        s, acc, median = 1.0, 0.0, None
        for row in stratum["intervals"]:
            n, d = row["n_at_risk"], row["n_events"]
            s *= 1 - d / n
            if n > d:
                acc += d / (n * (n - d))
            assert row["se"] == pytest.approx(s * math.sqrt(acc)) \
                or s in (0.0, 1.0)
            if median is None and s <= 0.5:
                median = row["end"]
        assert median is not None
        assert stratum["median"] == median

    def test_two_group_logrank_matches_scipy(self):
        rnd = random.Random(8)
        a = _survival_data(rnd, 150, 80.0)
        b = _survival_data(rnd, 150, 130.0)
        times = [t for t, _ in a + b]
        events = [e for _, e in a + b]
        groups = ["a"] * 150 + ["b"] * 150
        part = km.local(times, events, strata=groups, time_step=self.STEP,
                        k_min=1)
        res = km.finalize(km.merge([part]),
                          DisclosurePolicy(k_min=1, floor=1))
        lr = res.pooled["logrank"]
        ref = st.logrank(_censored(a, self.STEP), _censored(b, self.STEP))
        assert lr["df"] == 1
        assert lr["chi2"] == pytest.approx(ref.statistic ** 2, rel=1e-9)
        assert lr["p"] == pytest.approx(ref.pvalue, rel=1e-9)

    def test_three_group_logrank_matches_reference_formula(self):
        rnd = random.Random(13)
        data = {g: _survival_data(rnd, 120, s)
                for g, s in (("a", 60.0), ("b", 90.0), ("c", 140.0))}
        times, events, groups = [], [], []
        for g, pairs in data.items():
            times += [t for t, _ in pairs]
            events += [e for _, e in pairs]
            groups += [g] * len(pairs)
        part = km.local(times, events, strata=groups, time_step=self.STEP,
                        k_min=1)
        res = km.finalize(km.merge([part]),
                          DisclosurePolicy(k_min=1, floor=1))
        lr = res.pooled["logrank"]
        # Reference: K-sample log-rank over bin-index times, numpy, over the
        # intervals every stratum's curve covers (beyond them a stratum's
        # at-risk count is unknown by rule 2).
        limit = lr["intervals_compared"]
        bins = {g: np.array([math.floor(t / self.STEP) for t, _ in p])
                for g, p in data.items()}
        evs = {g: np.array([e for _, e in p]) for g, p in data.items()}
        labels = sorted(data)
        o_e = np.zeros(3)
        v = np.zeros((3, 3))
        for t in sorted(set(np.concatenate(list(bins.values())))):
            if t >= limit:
                break
            ns = np.array([(bins[g] >= t).sum() for g in labels], float)
            ds = np.array([((bins[g] == t) & (evs[g] == 1)).sum()
                           for g in labels], float)
            n, d = ns.sum(), ds.sum()
            if d == 0 or n < 2:
                continue
            o_e += ds - d * ns / n
            v += d * (n - d) / (n - 1) * (np.diag(ns / n)
                                          - np.outer(ns, ns) / n ** 2)
        chi2 = o_e[:2] @ np.linalg.solve(v[:2, :2], o_e[:2])
        assert lr["df"] == 2
        assert lr["chi2"] == pytest.approx(chi2, rel=1e-9)
        assert lr["p"] == pytest.approx(st.chi2.sf(chi2, 2), rel=1e-9)


class TestKaplanMeierPrivacy:

    def test_rules_hold_on_every_reported_interval(self):
        rnd = random.Random(31)
        pairs = _survival_data(rnd, 80, 200.0, cens_scale=150.0)
        for k in (5, 10, 20):
            part = km.local([t for t, _ in pairs], [e for _, e in pairs],
                            time_step=7, k_min=k)
            for bins in part.data["strata"].values():
                assert all(b[0] >= k for b in bins)
                assert all(b[1] == 0 or b[1] >= k for b in bins)
            res = km.finalize(km.merge([part]), DisclosurePolicy(k_min=k))
            for s in res.pooled["strata"]:
                for row in s["intervals"]:
                    assert row["n_at_risk"] >= k
                    assert row["n_events"] == 0 or row["n_events"] >= k

    def test_sparse_events_widen_the_intervals(self):
        rnd = random.Random(3)
        pairs = _survival_data(rnd, 100, 500.0, cens_scale=300.0)
        part = km.local([t for t, _ in pairs], [e for _, e in pairs],
                        time_step=1, k_min=5)
        assert part.data["m"] > 0
        assert part.data["step"] == 2 ** part.data["m"]

    def test_tail_is_truncated_and_last_censoring_absorbs_the_rest(self):
        times = [float(t) for t in range(40)]
        events = [1 if t % 4 == 0 else 0 for t in range(40)]
        part = km.local(times, events, time_step=40, k_min=5)
        bins = part.data["strata"]["all"]
        last = bins[-1]
        assert last[2] == last[0] - last[1]
        # One interval covers everything: 10 events, 30 censored "in or
        # after" — nothing about who remained.
        assert bins == [[40, 10, 30]]

    def test_too_few_events_in_total_hides_the_curve(self):
        times = [float(t) for t in range(30)]
        events = [1, 1, 1] + [0] * 27
        part = km.local(times, events, time_step=1, k_min=5)
        assert part.data["strata"] == {}
        res = km.finalize(km.merge([part]), P5)
        assert res.pooled["suppressed"] is True

    def test_small_stratum_withholds_the_node(self):
        rnd = random.Random(6)
        pairs = _survival_data(rnd, 60, 50.0)
        groups = ["a"] * 30 + ["b"] * 27 + ["c"] * 3
        part = km.local([t for t, _ in pairs], [e for _, e in pairs],
                        strata=groups, time_step=10, k_min=5)
        assert part.data["withheld"] is True
        assert part.data["strata"] == {}

    def test_no_exact_time_crosses_the_wire(self):
        rnd = random.Random(17)
        pairs = [(t + 0.123457, e)
                 for t, e in _survival_data(rnd, 200, 90.0)]
        part = km.local([t for t, _ in pairs], [e for _, e in pairs],
                        time_step=10, k_min=5)
        numbers = set(_numbers(part.to_json()))
        assert not numbers & {t for t, _ in pairs}

    def test_event_must_be_binary(self):
        with pytest.raises(km.KMInputError):
            km.local([1.0, 2.0], [0, 2])


class TestKaplanMeierFederated:

    def test_split_nodes_pool_to_the_single_node_curve(self):
        rnd = random.Random(41)
        pairs = _survival_data(rnd, 600, 120.0)
        groups = ["a" if i % 3 else "b" for i in range(600)]
        whole = km.local([t for t, _ in pairs], [e for _, e in pairs],
                         strata=groups, time_step=10, k_min=5)
        parts = []
        for n in range(3):
            idx = range(n, 600, 3)
            parts.append(km.local([pairs[i][0] for i in idx],
                                  [pairs[i][1] for i in idx],
                                  strata=[groups[i] for i in idx],
                                  time_step=10, k_min=5, source=f"n{n}"))
        merged = km.merge(parts)
        big_m = merged.data["m"]
        # Reference: the raw data binned at the pooled width.
        for label, bins in merged.data["strata"].items():
            sel = [p for p, g in zip(pairs, groups) if g == label]
            ref = km.base_bins(sel, 10 * 2 ** big_m)
            for j, b in enumerate(bins):
                assert b[0] == ref[j][0]
                assert b[1] == ref[j][1]
        res = km.finalize(merged, P5)
        assert len(res.pooled["strata"]) == 2
        assert res.pooled["logrank"]["chi2"] is not None
        # The same as a single node, wherever the two grids agree.
        if whole.data["m"] == big_m:
            one = km.finalize(km.merge([whole]), P5)
            a = one.pooled["strata"][0]["intervals"]
            b = res.pooled["strata"][0]["intervals"]
            for x, y in zip(a, b):
                assert x["survival"] == pytest.approx(y["survival"])

    def test_via_runner_and_combine(self):
        rnd = random.Random(2)
        spec = _spec([("t", "days"), ("e", "event"), ("g", "arm")],
                     [{"type": "kaplan_meier", "time": "t", "event": "e",
                       "group_by": "g", "time_step": 14}],
                     sources=["n1", "n2"], k_min=6, ci_level=0.9)
        runs = []
        for node in ("n1", "n2"):
            recs = []
            for i, (t, e) in enumerate(_survival_data(rnd, 120, 100.0)):
                recs.append({"days": t, "event": e, "arm": i % 2})
            run, _ = _run(spec, recs, node=node)
            assert run.effective_k == 6
            assert_clean(run.to_json(), where=node)
            runs.append(run.to_json())
        out = combine(spec, runs, coordinator_version="t").to_json()
        r = out["results"][0]
        assert r["kind"] == "kaplan_meier"
        assert r["metadata"]["effective_k"] == 6
        assert r["metadata"]["ci_level"] == 0.9
        assert "anonymity" in r["metadata"]
        assert r["vars"] == ["t", "e", "g"]
        assert {s["stratum"] for s in r["pooled"]["strata"]} == {"0", "1"}
        assert r["pooled"]["logrank"]["df"] == 1


# ═══════════════════════════════════════════════════════════════════════
# 3. F12 multivariable
# ═══════════════════════════════════════════════════════════════════════

def _linear_data(seed, n=300):
    rnd = random.Random(seed)
    rows, y = [], []
    for _ in range(n):
        x1 = rnd.gauss(50, 10)
        x2 = float(rnd.random() < 0.4)
        x3 = rnd.gauss(0, 1)
        rows.append([x1, x2, x3])
        y.append(2.0 + 0.3 * x1 - 1.5 * x2 + 0.8 * x3 + rnd.gauss(0, 2))
    return rows, y


def _cols(rows):
    return [[r[j] for r in rows] for j in range(len(rows[0]))]


NAMES = ["age", "smoker", "score"]


def _split_fit(rows, y, family, nodes, policy=P5, level=0.95):
    if family == "gaussian":
        parts = [mv.local([y[i] for i in range(n, len(y), nodes)],
                          _cols([rows[i] for i in range(n, len(y), nodes)]),
                          names=NAMES, family="gaussian", source=f"n{n}")
                 for n in range(nodes)]
        return mv.finalize(mv.merge(parts), policy, ci_level=level)

    def round_fn(beta):
        return [mv.local([y[i] for i in range(n, len(y), nodes)],
                         _cols([rows[i] for i in range(n, len(y), nodes)]),
                         names=NAMES, family="binomial", beta=beta,
                         source=f"n{n}") for n in range(nodes)]
    return mv.irls(round_fn, len(NAMES) + 1, policy, ci_level=level)


class TestGaussian:

    @pytest.mark.parametrize("level", LEVELS)
    def test_matches_lstsq_and_scipy(self, level):
        rows, y = _linear_data(1)
        res = _split_fit(rows, y, "gaussian", 1, level=level).pooled
        X = np.column_stack([np.ones(len(y)), np.array(rows)])
        Y = np.array(y)
        beta, *_ = np.linalg.lstsq(X, Y, rcond=None)
        n, p = X.shape
        resid = Y - X @ beta
        s2 = resid @ resid / (n - p)
        cov = s2 * np.linalg.inv(X.T @ X)
        se = np.sqrt(np.diag(cov))
        tc = st.t.ppf(0.5 + level / 2, n - p)
        for i, c in enumerate(res["coefficients"]):
            assert c["beta"] == pytest.approx(beta[i], rel=1e-9, abs=1e-9)
            assert c["se"] == pytest.approx(se[i], rel=1e-9)
            assert c["t"] == pytest.approx(beta[i] / se[i], rel=1e-9)
            assert c["p"] == pytest.approx(
                2 * st.t.sf(abs(beta[i] / se[i]), n - p), rel=1e-6, abs=1e-300)
            assert c["ci_low"] == pytest.approx(beta[i] - tc * se[i],
                                                rel=1e-9, abs=1e-9)
            assert c["ci_high"] == pytest.approx(beta[i] + tc * se[i],
                                                 rel=1e-9, abs=1e-9)
        tss = ((Y - Y.mean()) ** 2).sum()
        r2 = 1 - (resid @ resid) / tss
        assert res["r2"] == pytest.approx(r2, rel=1e-9)
        assert res["adj_r2"] == pytest.approx(
            1 - (1 - r2) * (n - 1) / (n - p), rel=1e-9)
        f = ((tss - resid @ resid) / (p - 1)) / s2
        assert res["f_stat"] == pytest.approx(f, rel=1e-9)
        assert res["f_p"] == pytest.approx(st.f.sf(f, p - 1, n - p),
                                           abs=1e-12)
        assert res["n"] == n

    def test_simple_regression_agrees_with_linregress(self):
        rnd = random.Random(7)
        x = [rnd.gauss(0, 1) for _ in range(100)]
        y = [3 * v + rnd.gauss(0, 1) for v in x]
        res = mv.finalize(mv.merge([mv.local(y, [x], names=["x"])]), P5)
        ref = st.linregress(x, y)
        slope = res.pooled["coefficients"][1]
        assert slope["beta"] == pytest.approx(ref.slope)
        assert slope["se"] == pytest.approx(ref.stderr)
        assert slope["p"] == pytest.approx(ref.pvalue, abs=1e-15)

    def test_one_node_equals_three_nodes(self):
        rows, y = _linear_data(2)
        one = _split_fit(rows, y, "gaussian", 1).pooled
        three = _split_fit(rows, y, "gaussian", 3).pooled
        for a, b in zip(one["coefficients"], three["coefficients"]):
            for key in ("beta", "se", "t", "p", "ci_low", "ci_high"):
                assert a[key] == pytest.approx(b[key], rel=1e-9, abs=1e-12)
        assert one["r2"] == pytest.approx(three["r2"], rel=1e-12)

    def test_collinear_predictors_are_reported_not_solved(self):
        rows, y = _linear_data(3, 60)
        rows = [r + [2 * r[0] + 1] for r in rows]
        res = mv.finalize(mv.merge([mv.local(
            y, _cols(rows), names=NAMES + ["dup"])]), P5)
        assert res.pooled["status"] == "singular"
        assert "coefficients" not in res.pooled

    def test_too_few_cases_for_the_predictors(self):
        rows, y = _linear_data(4, 12)
        cols = _cols(rows)
        cols += [[random.random() for _ in y] for _ in range(7)]
        part = mv.local(y, cols, names=NAMES + [f"z{i}" for i in range(7)],
                        k_min=5)
        assert part.data["suppressed"] is True
        assert "xtx" not in part.data

    def test_small_binary_category_is_suppressed(self):
        rows, y = _linear_data(5, 100)
        for i, r in enumerate(rows):
            r[1] = 1.0 if i < 3 else 0.0
        part = mv.local(y, _cols(rows), names=NAMES, k_min=5)
        assert part.data["suppressed"] is True
        # ...and a node that suppresses does not contribute to the pool.
        rows2, y2 = _linear_data(6, 100)
        ok = mv.local(y2, _cols(rows2), names=NAMES, source="n2")
        merged = mv.merge([Partial(kind=mv.KIND, source="n1",
                                   data=part.data), ok])
        assert merged.data["n"] == 100
        assert merged.data["sources_suppressed"] == 1


def _logistic_data(seed, n=400):
    rnd = random.Random(seed)
    rows, y = [], []
    for _ in range(n):
        x1 = rnd.gauss(50, 10)
        x2 = float(rnd.random() < 0.45)
        x3 = rnd.gauss(0, 1)
        eta = -4.0 + 0.07 * x1 + 0.9 * x2 - 0.6 * x3
        rows.append([x1, x2, x3])
        y.append(float(rnd.random() < 1 / (1 + math.exp(-eta))))
    return rows, y


def _scipy_logit(rows, y):
    X = np.column_stack([np.ones(len(y)), np.array(rows)])
    Y = np.array(y)

    def nll(b):
        eta = X @ b
        return -(Y @ eta - np.logaddexp(0, eta).sum())

    def grad(b):
        mu = 1 / (1 + np.exp(-(X @ b)))
        return -(X.T @ (Y - mu))

    opt = optimize.minimize(nll, np.zeros(X.shape[1]), jac=grad,
                            method="BFGS", options={"gtol": 1e-10,
                                                    "maxiter": 10000})
    mu = 1 / (1 + np.exp(-(X @ opt.x)))
    hess = X.T @ (X * (mu * (1 - mu))[:, None])
    return opt.x, np.sqrt(np.diag(np.linalg.inv(hess))), -opt.fun


class TestBinomial:

    @pytest.mark.parametrize("level", LEVELS)
    def test_matches_scipy_mle(self, level):
        rows, y = _logistic_data(1)
        res = _split_fit(rows, y, "binomial", 1, level=level).pooled
        assert res["status"] == "ok" and res["converged"] is True
        assert res["iterations"] <= mv.MAX_ITER
        beta, se, ll = _scipy_logit(rows, y)
        z = st.norm.ppf(0.5 + level / 2)
        for i, c in enumerate(res["coefficients"]):
            assert c["beta"] == pytest.approx(beta[i], rel=1e-5, abs=1e-6)
            assert c["se"] == pytest.approx(se[i], rel=1e-5)
            assert c["odds_ratio"] == pytest.approx(math.exp(beta[i]),
                                                    rel=1e-5)
            assert c["or_ci_low"] == pytest.approx(
                math.exp(beta[i] - z * se[i]), rel=1e-4)
            assert c["or_ci_high"] == pytest.approx(
                math.exp(beta[i] + z * se[i]), rel=1e-4)
            assert c["z"] == pytest.approx(beta[i] / se[i], rel=1e-4)
            assert c["p"] == pytest.approx(
                2 * st.norm.sf(abs(beta[i] / se[i])), rel=1e-3, abs=1e-12)
        assert res["log_lik"] == pytest.approx(ll, rel=1e-9)
        n, e = len(y), sum(y)
        ll0 = e * math.log(e / n) + (n - e) * math.log(1 - e / n)
        assert res["pseudo_r2"] == pytest.approx(1 - ll / ll0, rel=1e-8)
        assert res["n"] == n and res["n_events"] == e

    def test_one_node_equals_three_nodes(self):
        rows, y = _logistic_data(2)
        one = _split_fit(rows, y, "binomial", 1).pooled
        three = _split_fit(rows, y, "binomial", 3).pooled
        assert one["iterations"] == three["iterations"]
        for a, b in zip(one["coefficients"], three["coefficients"]):
            assert a["beta"] == pytest.approx(b["beta"], rel=1e-10,
                                              abs=1e-12)
            assert a["se"] == pytest.approx(b["se"], rel=1e-10)
        assert one["log_lik"] == pytest.approx(three["log_lik"], rel=1e-12)

    def test_small_event_class_is_suppressed(self):
        rows, y = _logistic_data(3, 100)
        y = [1.0 if i < 4 else 0.0 for i in range(100)]
        part = mv.local(y, _cols(rows), names=NAMES, family="binomial",
                        k_min=5)
        assert part.data["suppressed"] is True
        assert "xtwx" not in part.data
        y = [0.0 if i < 4 else 1.0 for i in range(100)]
        part = mv.local(y, _cols(rows), names=NAMES, family="binomial",
                        k_min=5)
        assert part.data["suppressed"] is True
        res = mv.finalize(mv.merge([part]), P5)
        assert res.pooled["suppressed"] is True

    def test_outcome_must_be_binary(self):
        with pytest.raises(mv.ModelInputError):
            mv.local([0.0, 2.0] * 10, [[1.0] * 20], names=["x"],
                     family="binomial")

    def test_complete_separation_is_non_convergent(self):
        rnd = random.Random(4)
        x = [rnd.gauss(0, 1) for _ in range(60)]
        y = [float(v > 0) for v in x]

        def round_fn(beta):
            return [mv.local(y, [x], names=["x"], family="binomial",
                             beta=beta)]
        res = mv.irls(round_fn, 2, P5)
        assert res.pooled["status"] == "non_convergent"
        assert res.pooled["converged"] is False
        assert "coefficients" not in res.pooled

    def test_round_reports_next_beta_until_converged(self):
        rows, y = _logistic_data(5)
        part = mv.local(y, _cols(rows), names=NAMES, family="binomial")
        res = mv.finalize(mv.merge([part]), P5)
        assert res.pooled["status"] == "iterating"
        assert len(res.pooled["next_beta"]) == 4
        assert "coefficients" not in res.pooled


class TestBinomialOverTheRunner:

    def _spec(self, **over):
        return _spec([("y", "outcome"), ("age", "a"), ("smoker", "s"),
                      ("score", "c")],
                     [{"type": "describe", "vars": ["age"]},
                      {"type": "multivariable", "outcome": "y",
                       "predictors": NAMES, "family": "binomial"}],
                     sources=["n1", "n2", "n3"], **over)

    def test_rounds_converge_to_the_pooled_mle(self):
        rows, y = _logistic_data(9, 450)
        spec = self._spec(ci_level=0.99)
        assert needs_rounds(spec)
        node_recs = {f"n{n}": [] for n in range(1, 4)}
        for i, (r, yy) in enumerate(zip(rows, y)):
            node_recs[f"n{i % 3 + 1}"].append(
                {"outcome": yy, "a": r[0], "s": r[1], "c": r[2]})
        guids_rows = {node: _patients(recs)
                      for node, recs in node_recs.items()}
        seen_betas = []

        def one_round(round_spec):
            seen_betas.append(round_spec.analyses[1].beta)
            runs = []
            for node, (guids, rws) in guids_rows.items():
                run = run_spec(round_spec, _policy(node), FakeReader(rws),
                               project_key=KEY, ips_base_url="http://ips",
                               cohort=guids)
                blob = run.to_json()
                assert_clean(blob, where=node)
                runs.append(blob)
            return combine(round_spec, runs, coordinator_version="t")

        out = run_rounds(spec, one_round).to_json()
        assert seen_betas[0] is None
        assert all(b is not None for b in seen_betas[1:])
        r = next(x for x in out["results"] if x["kind"] == "multivariable")
        assert r["pooled"]["status"] == "ok"
        assert r["pooled"]["iterations"] == len(seen_betas)
        assert out["provenance"]["rounds"] == len(seen_betas)
        assert r["metadata"]["ci_level"] == 0.99
        assert r["metadata"]["effective_k"] == 5
        beta, se, _ = _scipy_logit(rows, y)
        for i, c in enumerate(r["pooled"]["coefficients"]):
            assert c["beta"] == pytest.approx(beta[i], rel=1e-5, abs=1e-6)
            assert c["se"] == pytest.approx(se[i], rel=1e-5)
        # Per source: only sizes, never a one-source Newton step.
        for src, fig in r["by_source"].items():
            assert set(fig) == {"suppressed", "n", "n_events"}
        # The describe still answered.
        assert any(x["kind"] == "describe" for x in out["results"])

    def test_with_betas_revalidates(self):
        spec = self._spec()
        nxt = with_betas(spec, {1: [0.1, 0.2, 0.3, 0.4]})
        assert nxt.analyses[1].beta == [0.1, 0.2, 0.3, 0.4]
        with pytest.raises(ValidationError):
            with_betas(spec, {1: [0.1]})

    def test_rounds_stop_at_the_cap(self):
        spec = self._spec()
        calls = []

        def stuck(round_spec):
            calls.append(1)
            from app.coordinator.merge import RunResult
            return RunResult(results=[{
                "kind": "multivariable", "analysis_index": 1,
                "pooled": {"status": "iterating",
                           "next_beta": [0.0, 0.0, 0.0, 0.0]},
                "notes": []}])
        out = run_rounds(spec, stuck)
        assert len(calls) == mv.MAX_ITER
        assert out.results[0]["pooled"]["status"] == "non_convergent"
        assert "next_beta" not in out.results[0]["pooled"]


class TestGaussianOverTheRunner:

    def test_exact_across_nodes_with_metadata(self):
        rows, y = _linear_data(12, 240)
        spec = _spec([("y", "outcome"), ("age", "a"), ("smoker", "s"),
                      ("score", "c")],
                     [{"type": "multivariable", "outcome": "y",
                       "predictors": NAMES}],
                     sources=["n1", "n2"], k_min=8, ci_level=0.9)
        assert not needs_rounds(spec)
        runs = []
        for n in range(2):
            recs = [{"outcome": y[i], "a": rows[i][0], "s": rows[i][1],
                     "c": rows[i][2]} for i in range(n, 240, 2)]
            run, _ = _run(spec, recs, node=f"n{n + 1}")
            runs.append(run.to_json())
        out = combine(spec, runs, coordinator_version="t").to_json()
        r = out["results"][0]
        assert r["metadata"]["effective_k"] == 8
        assert r["metadata"]["ci_level"] == 0.9
        assert r["vars"] == ["y"] + NAMES
        ref = _split_fit(rows, y, "gaussian", 1, level=0.9).pooled
        for a, b in zip(r["pooled"]["coefficients"], ref["coefficients"]):
            assert a["beta"] == pytest.approx(b["beta"], rel=1e-9)
            assert a["ci_low"] == pytest.approx(b["ci_low"], rel=1e-9)


# ═══════════════════════════════════════════════════════════════════════
# 4. Spec, policy, wiring, wire payloads
# ═══════════════════════════════════════════════════════════════════════

class TestSpecAndPolicy:

    VARS = [("a", "x"), ("b", "y"), ("c", "z")]

    def test_new_types_are_registered_and_permitted(self):
        for kind in ("forest", "kaplan_meier", "multivariable"):
            assert kind in ALL_ANALYSES
            assert kind in REGISTRY
        assert REGISTRY["kaplan_meier"] is km

    def test_a_policy_can_leave_them_out(self):
        pol = NodePolicy.load("""
node_id: n1
cdr_base_url: u
permitted_purposes: [statistics]
permitted_analyses: [describe]
""", is_text=True)
        spec = _spec(self.VARS, [{"type": "forest", "variable": "a"}])
        with pytest.raises(Exception, match="forest"):
            pol.check(spec)

    @pytest.mark.parametrize("analysis", [
        {"type": "forest", "variable": "nope"},
        {"type": "forest", "variable": "a", "compare_var": "nope"},
        {"type": "kaplan_meier", "time": "a", "event": "nope"},
        {"type": "kaplan_meier", "time": "a", "event": "b",
         "group_by": "nope"},
        {"type": "multivariable", "outcome": "a", "predictors": ["nope"]},
    ])
    def test_unknown_variables_are_refused(self, analysis):
        with pytest.raises(ValidationError, match="unknown variable"):
            _spec(self.VARS, [analysis])

    @pytest.mark.parametrize("analysis", [
        {"type": "forest", "variable": "a", "compare_var": "a"},
        {"type": "forest", "variable": "a", "reference_group": 1},
        {"type": "forest", "variable": "a", "group_by": "region"},
        {"type": "kaplan_meier", "time": "a", "event": "a"},
        {"type": "kaplan_meier", "time": "a", "event": "b", "time_step": 0},
        {"type": "multivariable", "outcome": "a", "predictors": []},
        {"type": "multivariable", "outcome": "a",
         "predictors": [f"p{i}" for i in range(11)]},
        {"type": "multivariable", "outcome": "a", "predictors": ["b", "b"]},
        {"type": "multivariable", "outcome": "a", "predictors": ["a"]},
        {"type": "multivariable", "outcome": "a", "predictors": ["b"],
         "family": "poisson"},
        {"type": "multivariable", "outcome": "a", "predictors": ["b"],
         "beta": [0.0, 0.0]},
        {"type": "multivariable", "outcome": "a", "predictors": ["b"],
         "family": "binomial", "beta": [0.0]},
        {"type": "multivariable", "outcome": "a", "predictors": ["b"],
         "family": "binomial", "beta": [0.0, 1e9]},
    ])
    def test_malformed_analyses_are_refused(self, analysis):
        with pytest.raises(ValidationError):
            _spec(self.VARS, [analysis])

    def test_defaults(self):
        s = _spec(self.VARS, [{"type": "forest", "variable": "a"},
                              {"type": "kaplan_meier", "time": "a",
                               "event": "b"},
                              {"type": "multivariable", "outcome": "a",
                               "predictors": ["b", "c"]}])
        f, k, m = s.analyses
        assert (f.group_by, f.compare_var, f.reference_group) == \
            ("node", None, 0)
        assert k.group_by is None and k.time_step is None
        assert m.family == "gaussian" and m.beta is None
        assert s.ci_level == 0.95

    def test_schema_file_is_current(self):
        from pathlib import Path
        from app.spec.schema import json_schema_text
        path = (Path(__file__).resolve().parents[2] / "docs" / "analyse"
                / "analysis-spec-v1.schema.json")
        assert path.read_text(encoding="utf-8") == json_schema_text()
        for name in ("Forest", "KaplanMeier", "Multivariable"):
            assert name in json.loads(path.read_text())["$defs"]


class TestForestOverTheRunner:

    def test_per_node_sites_with_metadata(self):
        rnd = random.Random(14)
        spec = _spec([("v", "x"), ("arm", "treated")],
                     [{"type": "forest", "variable": "v",
                       "compare_var": "arm"}],
                     sources=["n1", "n2", "n3"], k_min=7, ci_level=0.99)
        runs = []
        for i, node in enumerate(("n1", "n2", "n3")):
            recs = [{"x": round(rnd.gauss(5 + i, 2) + 1.2 * (j % 2), 3),
                     "treated": j % 2} for j in range(40 + 10 * i)]
            run, _ = _run(spec, recs, node=node)
            assert_clean(run.to_json(), where=node)
            runs.append(run.to_json())
        out = combine(spec, runs, coordinator_version="t").to_json()
        r = out["results"][0]
        assert r["kind"] == "forest"
        assert r["metadata"] == {"effective_k": 7, "ci_level": 0.99,
                                 "anonymity": r["metadata"]["anonymity"]}
        assert r["pooled"]["status"] == "ok"
        assert {s["site"] for s in r["pooled"]["sites"]} == \
            {"n1", "n2", "n3"}
        assert r["pooled"]["heterogeneity"]["df"] == 2
        assert r["vars"] == ["v", "arm"]


class TestWirePayloads:

    def test_no_identifiers_or_raw_values_leave_a_node(self):
        rnd = random.Random(99)
        recs = []
        for i in range(60):
            recs.append({"x": round(rnd.gauss(40, 7), 4) + 0.0001,
                         "t": round(rnd.uniform(1, 300), 3) + 0.0007,
                         "e": i % 3 == 0 and 1 or 0,
                         "g": i % 2,
                         "z": round(rnd.gauss(0, 1), 4) + 0.00003})
        spec = _spec([("v", "x"), ("time", "t"), ("ev", "e"), ("grp", "g"),
                      ("zz", "z")],
                     [{"type": "forest", "variable": "v"},
                      {"type": "forest", "variable": "v",
                       "compare_var": "grp"},
                      {"type": "kaplan_meier", "time": "time",
                       "event": "ev", "group_by": "grp"},
                      {"type": "multivariable", "outcome": "v",
                       "predictors": ["zz", "grp"]},
                      {"type": "multivariable", "outcome": "ev",
                       "predictors": ["zz", "grp"], "family": "binomial"}])
        run, _ = _run(spec, recs)
        blob = run.to_json()
        assert len(blob["partials"]) == 5
        assert scan_object(blob) == []
        text = json.dumps(blob)
        assert "patient_guid" not in text and '"pid"' not in text
        raw = {r[c] for r in recs for c in ("x", "t", "z")}
        assert not set(_numbers(blob)) & raw
