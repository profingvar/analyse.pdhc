"""Phase 3 engine upgrades (analyse renovation plan, approved 2026-12-30).

Covers, in order:

1. configurable anonymity: effective_k = max(requested, node floor), never
   looser, stamped on every result together with the confidence level;
2. constrained cohort filters: month-accurate age, sex, the patient's own
   consent flags (fail-closed, eps fallback when absent), minimum
   completeness — each under the difference-attack guard;
3. HyperLogLog deduplication of travelling patients, with overlap suppression;
4. F5 exact OLS + 90/95/99 % band, checked against scipy.stats;
5. F6 cross-tab + χ² + Cramér's V with primary and secondary suppression;
6. F7 / F9 confidence levels;
7. F10 paired before–after change, checked against scipy.stats.ttest_rel.
"""
from __future__ import annotations

import json
import math
import random
from datetime import date

import pytest
from pydantic import ValidationError
from scipy import stats as st

from app.coordinator.merge import combine, deduplicate
from app.engine import REGISTRY, compare_groups, correlation, crosstab, \
    over_time, paired_change
from app.engine.base import Partial
from app.node import run_spec
from app.node.policy import ALL_ANALYSES, NodePolicy
from app.node.reader import _extended_demographics
from app.node.selection import (
    WITHHELD, age_at, consent_allows, difference_safe, reference_date,
)
from app.privacy import ProjectKey
from app.privacy.disclosure import (
    SUPPRESSED, DisclosurePolicy, effective_k,
)
from app.privacy.hll import HLLError, HyperLogLog, sketch_of, union_estimate
from app.privacy.projection import ProjectionError, build_allowlist
from app.spec import AnalysisSpec, spec_hash

KEY = ProjectKey("proj", b"k" * 32)


def _policy(k=5, extra=""):
    return NodePolicy.load(f"""
node_id: n1
cdr_base_url: http://cdr
permitted_purposes: [statistics, research, quality_registry]
k_min: {k}
{extra}
""", is_text=True)


def _spec(**over):
    base = {
        "title": "t", "purpose": "statistics", "sources": ["n1"],
        "cohort": {"include": [{"observation": "x", "op": ">=", "value": 0}]},
        "variables": [{"name": "v", "from": "x", "agg": "mean"}],
        "analyses": [{"type": "describe", "vars": ["v"]}],
    }
    base.update(over)
    return AnalysisSpec.model_validate(base)


class FakeReader:
    def __init__(self, rows, demographics=None):
        self.rows = rows
        self.demo = demographics or {}
        self.obs_asked: list[str] | None = None
        self.demo_kw: dict | None = None

    def excluded_by_spärr(self, guids, ips_base_url, **kw):
        return set()

    def read_observations(self, *, purpose, patient_guids, **kw):
        self.obs_asked = sorted(patient_guids)
        wanted = set(patient_guids)
        return [dict(r) for r in self.rows if r["patient_guid"] in wanted]

    def read_demographics(self, *, purpose, patient_guids, **kw):
        self.demo_kw = dict(kw)
        wanted = set(patient_guids)
        return {g: dict(d) for g, d in self.demo.items() if g in wanted}


def _rows(guids, concept="x", value=lambda i: 2.0 + i):
    return [{"patient_guid": g, "concept": concept, "value": value(i),
             "effective_at": "2026-05-01T08:00:00Z"}
            for i, g in enumerate(guids)]


def _guids(n, prefix="p"):
    return [f"{prefix}{i:03d}" for i in range(n)]


def _run(spec, reader, cohort, policy=None, requested=None):
    return run_spec(spec, policy or _policy(), reader, project_key=KEY,
                    ips_base_url="http://ips", cohort=cohort,
                    requested_disclosure=requested)


# ═══════════════════════════════════════════════════════════════════════
# 1. effective_k and ci_level
# ═══════════════════════════════════════════════════════════════════════

class TestEffectiveK:

    @pytest.mark.parametrize("requested,floor,expected", [
        (None, 5, 5), (1, 5, 5), (3, 5, 5), (5, 5, 5), (10, 5, 10),
        (20, 5, 20), (5, 10, 10), (20, 10, 20)])
    def test_effective_k_is_the_max_of_request_and_floor(
            self, requested, floor, expected):
        assert effective_k(requested, floor) == expected
        assert _policy(floor).effective_k(requested) == expected

    @pytest.mark.parametrize("asked", [1, 2, 3, 4, 5, 9])
    def test_a_request_can_never_loosen_the_node_floor(self, asked):
        got = _policy(10).disclosure(DisclosurePolicy.requested(asked))
        assert got.k_min == 10
        assert got.floor == 10

    def test_a_request_can_make_it_stricter(self):
        got = _policy(5).disclosure(DisclosurePolicy.requested(20))
        assert got.k_min == 20
        # correlations keep their higher minimum, raised with k
        assert got.correlation_min_n == 20

    def test_a_low_request_is_not_an_error(self):
        # Before Phase 3 the node built DisclosurePolicy(k_min=3) with the
        # platform floor, which raised instead of being ignored.
        DisclosurePolicy.requested(3)
        with pytest.raises(Exception):
            DisclosurePolicy.requested(0)

    @pytest.mark.parametrize("spec_k,floor,expected",
                             [(3, 10, 10), (5, 5, 5), (20, 5, 20)])
    def test_node_stamps_effective_k(self, spec_k, floor, expected):
        g = _guids(30)
        run = _run(_spec(k_min=spec_k), FakeReader(_rows(g)), g,
                   policy=_policy(floor))
        assert run.effective_k == expected
        assert run.to_json()["effective_k"] == expected
        assert run.to_json()["ci_level"] == 0.95

    def test_wire_request_spec_request_and_floor_all_combine_upwards(self):
        g = _guids(30)
        run = _run(_spec(k_min=7), FakeReader(_rows(g)), g,
                   policy=_policy(5),
                   requested=DisclosurePolicy.requested(12))
        assert run.effective_k == 12

    def test_a_stricter_k_suppresses_what_a_looser_one_shows(self):
        g = _guids(7)
        partial_k5 = _run(_spec(k_min=5), FakeReader(_rows(g)), g).partials
        partial_k10 = _run(_spec(k_min=10), FakeReader(_rows(g)), g).partials
        res5 = combine(_spec(k_min=5), [_node_run(partial_k5, 7)],
                       coordinator_version="t")
        res10 = combine(_spec(k_min=10), [_node_run(partial_k10, 7)],
                        coordinator_version="t")
        assert res5.results[0]["pooled"]["n"] == 7
        # At k=10 the source's 7 patients cannot be shown at all: it is left
        # out of the analysis rather than published below the threshold.
        assert all(r["pooled"].get("n") in (SUPPRESSED, None)
                   for r in res10.results)
        assert any("too few patients" in n for n in res10.notes)

    def test_every_result_carries_effective_k_and_ci_level(self):
        g = _guids(40)
        spec = _spec(k_min=10, ci_level=0.99,
                     variables=[{"name": "v", "from": "x", "agg": "mean"},
                                {"name": "w", "from": "y", "agg": "mean"}],
                     analyses=[{"type": "describe", "vars": ["v"]},
                               {"type": "correlation", "vars": ["v", "w"]},
                               {"type": "paired_change", "before": "v",
                                "after": "w"}])
        rows = _rows(g) + _rows(g, "y", lambda i: 1.0 + 0.5 * i + (i % 3))
        run = _run(spec, FakeReader(rows), g)
        res = combine(spec, [run.to_json()], coordinator_version="t",
                      node_policies={"n1": DisclosurePolicy(k_min=5, floor=5)})
        assert len(res.results) == 3
        for r in res.results:
            assert r["metadata"]["effective_k"] == 10
            assert r["metadata"]["ci_level"] == 0.99
            assert "k ≥ 10" in r["metadata"]["anonymity"]
        assert res.provenance["effective_k"] == 10
        assert res.provenance["ci_level"] == 0.99

    def test_coordinator_never_goes_below_a_node_floor(self):
        g = _guids(30)
        spec = _spec(k_min=3)
        run = _run(spec, FakeReader(_rows(g)), g, policy=_policy(8))
        res = combine(spec, [run.to_json()], coordinator_version="t",
                      node_policies={"n1": DisclosurePolicy(k_min=8, floor=8)})
        assert res.results[0]["metadata"]["effective_k"] == 8


def _node_run(partials, n, node="n1"):
    return {"node_id": node, "partials": partials, "n_patients": n,
            "may_pool": True, "notes": []}


class TestSpecFields:

    @pytest.mark.parametrize("level", [0.90, 0.95, 0.99, 0.9])
    def test_known_ci_levels_validate(self, level):
        assert _spec(ci_level=level).ci_level in (0.90, 0.95, 0.99)

    @pytest.mark.parametrize("level", [0.8, 0.975, 1.0, 0.0])
    def test_unknown_ci_levels_are_refused(self, level):
        with pytest.raises(ValidationError):
            _spec(ci_level=level)

    def test_k_must_be_positive(self):
        with pytest.raises(ValidationError):
            _spec(k_min=0)

    def test_defaults_keep_the_old_hash(self):
        assert spec_hash(_spec()) == spec_hash(_spec(k_min=5, ci_level=0.95))
        assert spec_hash(_spec()) != spec_hash(_spec(k_min=10))
        assert spec_hash(_spec()) != spec_hash(_spec(ci_level=0.99))

    def test_filter_sex_order_does_not_change_the_hash(self):
        a = _spec(filters={"sex": ["female", "male"]})
        b = _spec(filters={"sex": ["male", "female"]})
        assert spec_hash(a) == spec_hash(b)

    def test_filters_validate(self):
        with pytest.raises(ValidationError):
            _spec(filters={"age_min": 60, "age_max": 18})
        with pytest.raises(ValidationError):
            _spec(filters={"sex": ["female", "female"]})
        with pytest.raises(ValidationError):
            _spec(filters={"sex": ["woman"]})
        with pytest.raises(ValidationError):
            _spec(filters={"min_completeness": 1.5})
        with pytest.raises(ValidationError):
            _spec(filters={"unknown": 1})

    def test_new_analyses_reference_declared_variables(self):
        with pytest.raises(ValidationError, match="unknown variable"):
            _spec(analyses=[{"type": "crosstab", "row": "v", "col": "nope"}])
        with pytest.raises(ValidationError, match="unknown variable"):
            _spec(analyses=[{"type": "paired_change", "before": "nope",
                             "after": "v"}])

    def test_new_analyses_are_registered_and_permitted(self):
        assert {"crosstab", "paired_change"} <= set(REGISTRY)
        assert {"crosstab", "paired_change"} <= ALL_ANALYSES


# ═══════════════════════════════════════════════════════════════════════
# 2. cohort filters
# ═══════════════════════════════════════════════════════════════════════

class TestAge:

    def test_birth_month_decides_the_age_at_the_reference_date(self):
        assert age_at(2000, 6, date(2026, 5, 31)) == 25
        assert age_at(2000, 6, date(2026, 6, 1)) == 26
        assert age_at(2000, 12, date(2026, 11, 30)) == 25
        assert age_at(2000, 1, date(2026, 1, 1)) == 26

    def test_without_a_month_the_birthday_is_mid_year(self):
        assert age_at(2000, None, date(2026, 6, 30)) == 25
        assert age_at(2000, None, date(2026, 7, 1)) == 26

    def test_unknown_or_future_birth_is_no_age(self):
        assert age_at(None, 3, date(2026, 1, 1)) is None
        assert age_at(2030, 1, date(2026, 1, 1)) is None

    def test_reference_date_defaults(self):
        assert reference_date(_spec(filters={"reference_date": "2026-03-15"})) \
            == date(2026, 3, 15)
        assert reference_date(_spec(period={"from": "2025-01", "to": "2026-02"},
                                    filters={"age_min": 1})) == date(2026, 2, 28)
        assert reference_date(_spec(period={"from": "2025-01", "to": "2025-12"},
                                    filters={"age_min": 1})) \
            == date(2025, 12, 31)
        assert reference_date(_spec(), today=date(2026, 1, 2)) \
            == date(2026, 1, 2)

    def _cohort(self):
        """20 patients born 2008: ten in March, ten in September. At
        2026-06-30 the March ones are 18 and the September ones 17 — which a
        year-only computation (mid-year birthday) would call 17 for all."""
        g = _guids(20)
        demo = {x: {"sex": "female", "birth_year": 2008,
                    "birth_month": 3 if i < 10 else 9}
                for i, x in enumerate(g)}
        return g, demo

    def test_age_filter_uses_birth_month(self):
        g, demo = self._cohort()
        reader = FakeReader(_rows(g), demo)
        spec = _spec(filters={"age_min": 18, "reference_date": "2026-06-30"})
        run = _run(spec, reader, g)
        assert run.n_patients == 10
        assert reader.demo_kw["extended"] is True

    def test_age_filter_without_month_falls_back_to_mid_year(self):
        g, demo = self._cohort()
        for d in demo.values():
            d["birth_month"] = None
        spec = _spec(filters={"age_max": 17, "reference_date": "2026-06-30"})
        run = _run(spec, FakeReader(_rows(g), demo), g)
        assert run.n_patients == 20

    def test_a_filter_leaving_out_one_to_k_minus_one_withholds_the_node(self):
        g, demo = self._cohort()
        for x in g[:17]:
            demo[x]["birth_month"] = 3
        # 3 born in September are left out: 0 < 3 < 5
        spec = _spec(filters={"age_min": 18, "reference_date": "2026-06-30"})
        run = _run(spec, FakeReader(_rows(g), demo), g)
        assert run.n_patients == WITHHELD
        assert run.partials == []

    def test_the_guard_uses_effective_k_not_the_floor(self):
        g, demo = self._cohort()
        for x in g[:14]:
            demo[x]["birth_month"] = 3
        # 6 left out: safe at k=5, a difference attack at k=10
        f = {"age_min": 18, "reference_date": "2026-06-30"}
        assert _run(_spec(filters=f), FakeReader(_rows(g), demo),
                    g).n_patients == 14
        assert _run(_spec(filters=f, k_min=10), FakeReader(_rows(g), demo),
                    g).n_patients == WITHHELD

    def test_a_patient_with_unknown_age_fails_an_age_filter(self):
        g, demo = self._cohort()
        for x in g[10:]:
            demo[x]["birth_year"] = None
        spec = _spec(filters={"age_min": 0, "reference_date": "2026-06-30"})
        assert _run(spec, FakeReader(_rows(g), demo), g).n_patients == 10


class TestSex:

    def test_sex_filter_keeps_only_the_allowed_values(self):
        g = _guids(20)
        demo = {x: {"sex": "female" if i % 2 else "male", "birth_year": 1970}
                for i, x in enumerate(g)}
        run = _run(_spec(filters={"sex": ["female"]}),
                   FakeReader(_rows(g), demo), g)
        assert run.n_patients == 10

    def test_missing_sex_counts_as_unknown(self):
        g = _guids(20)
        demo = {x: {"sex": None if i < 6 else "male", "birth_year": 1970}
                for i, x in enumerate(g)}
        assert _run(_spec(filters={"sex": ["unknown"]}),
                    FakeReader(_rows(g), demo), g).n_patients == 6
        assert _run(_spec(filters={"sex": ["male", "unknown"]}),
                    FakeReader(_rows(g), demo), g).n_patients == 20

    def test_sex_filter_leaving_out_a_few_withholds(self):
        g = _guids(20)
        demo = {x: {"sex": "female" if i > 1 else "male", "birth_year": 1970}
                for i, x in enumerate(g)}
        run = _run(_spec(filters={"sex": ["female"]}),
                   FakeReader(_rows(g), demo), g)
        assert run.n_patients == WITHHELD


class TestDifferenceGuard:

    def test_patients_only_one_filter_removes_are_guarded(self):
        # age removes 50, sex removes the same 50 plus 2 more: "age" vs
        # "age and sex" would differ by those 2.
        age = {f"a{i}" for i in range(50)}
        sex = age | {"x1", "x2"}
        assert not difference_safe({"age": age, "sex": sex}, 5)
        assert difference_safe({"age": age, "sex": age}, 5)
        assert difference_safe({}, 5)
        assert not difference_safe({"age": {"a"}}, 5)


class TestConsentFlags:

    OK = {"quality_followup": True, "research": True,
          "sparr_active": False, "opt_out_secondary_use": False}

    def test_the_rule_is_fail_closed(self):
        ok = {"consent_flags": dict(self.OK)}
        assert consent_allows(ok, "statistics")
        assert consent_allows(ok, "research")
        assert consent_allows({"consent_flags": {**self.OK,
                                                 "research": False}},
                              "quality_registry")
        for bad in ({"sparr_active": True}, {"opt_out_secondary_use": True},
                    {"quality_followup": False}):
            assert not consent_allows({"consent_flags": {**self.OK, **bad}},
                                      "statistics"), bad
        # Confirmed 2026-12-30: statistics is quality follow-up (SPC), so a
        # patient who declined research only is still included.
        assert consent_allows({"consent_flags": {**self.OK,
                                                 "research": False}},
                              "statistics")
        assert not consent_allows({"consent_flags": {**self.OK,
                                                     "research": False}},
                                  "research")
        # A flag that is missing is not a yes.
        assert not consent_allows({"consent_flags": {}}, "research")
        # A block that could not be read is not a yes.
        assert not consent_allows({"consent_flags": None}, "research")
        assert not consent_allows({"consent_flags": "yes"}, "research")
        # An unknown purpose is not a yes.
        assert not consent_allows({"consent_flags": dict(self.OK)}, "care")

    def test_no_block_falls_back_to_eps(self):
        """No block at all: the CDR read already ran the ips consent join."""
        assert consent_allows({}, "research")
        assert consent_allows(None, "research")
        # ...but an explicit consent filter cannot be shown without a block.
        assert not consent_allows({}, "research", "quality_followup")

    def _cohort(self):
        g = _guids(30)
        demo = {}
        for i, x in enumerate(g):
            flags = dict(self.OK)
            if i < 5:
                flags["sparr_active"] = True
            elif i < 10:
                flags["opt_out_secondary_use"] = True
            elif i < 15:
                flags["research"] = False
            demo[x] = {"sex": "female", "birth_year": 1970,
                       "consent_flags": flags}
        return g, demo

    def test_opted_out_patients_are_never_read(self):
        g, demo = self._cohort()
        reader = FakeReader(_rows(g), demo)
        run = _run(_spec(purpose="research"), reader, g,
                   policy=_policy(extra="local_consent_flags: true"))
        assert run.n_patients == 15
        assert run.excluded["consent_flags"] == 15
        # The observation read was never asked about the excluded patients.
        assert reader.obs_asked == sorted(g[15:])

    def test_quality_registry_needs_only_quality_followup(self):
        g, demo = self._cohort()
        run = _run(_spec(purpose="quality_registry"),
                   FakeReader(_rows(g), demo), g,
                   policy=_policy(extra="local_consent_flags: true"))
        assert run.n_patients == 20

    def test_without_the_policy_or_filters_flags_are_not_read(self):
        g, demo = self._cohort()
        reader = FakeReader(_rows(g), demo)
        run = _run(_spec(purpose="research"), reader, g)
        assert reader.demo_kw is None
        assert run.n_patients == 30

    def test_filters_read_and_enforce_flags(self):
        g, demo = self._cohort()
        run = _run(_spec(purpose="research", filters={"sex": ["female"]}),
                   FakeReader(_rows(g), demo), g)
        assert run.n_patients == 15

    def test_patients_without_a_block_keep_the_eps_fallback(self):
        g = _guids(20)
        demo = {x: {"sex": "female", "birth_year": 1970} for x in g}
        run = _run(_spec(purpose="research"), FakeReader(_rows(g), demo), g,
                   policy=_policy(extra="local_consent_flags: true"))
        assert run.n_patients == 20
        assert "consent_flags" not in run.excluded

    def test_explicit_consent_filter_needs_a_block(self):
        g = _guids(20)
        demo = {x: {"sex": "female", "birth_year": 1970} for x in g}
        for x in g[:10]:
            demo[x]["consent_flags"] = dict(self.OK)
        run = _run(_spec(purpose="research",
                         filters={"consent": "quality_followup"}),
                   FakeReader(_rows(g), demo), g)
        assert run.n_patients == 10

    def test_everyone_opted_out_is_a_note_not_a_figure(self):
        g = _guids(10)
        demo = {x: {"consent_flags": {**self.OK, "sparr_active": True}}
                for x in g}
        run = _run(_spec(purpose="research"), FakeReader(_rows(g), demo), g,
                   policy=_policy(extra="local_consent_flags: true"))
        assert run.partials == []
        assert any("consent settings" in n for n in run.notes)

    def test_flags_and_token_never_reach_the_frame(self):
        g = _guids(20)
        demo = {x: {"sex": "female", "birth_year": 1970,
                    "consent_flags": dict(self.OK),
                    "federation_token": f"tok-{x}"} for x in g}
        spec = _spec(purpose="research",
                     variables=[{"name": "v", "from": "x", "agg": "mean"},
                                {"name": "s", "from": "demographics.sex"}],
                     analyses=[{"type": "frequency", "vars": ["s"]}],
                     linkage="federation_sketch")
        run = _run(spec, FakeReader(_rows(g), demo), g)
        blob = json.dumps(run.to_json())
        assert "tok-" not in blob
        assert "opt_out" not in blob and "sparr_active" not in blob

    def test_projection_refuses_the_token_and_the_block(self):
        for field in ("demographics.federation_token",
                      "demographics.consent_flags"):
            spec = _spec(variables=[{"name": "v", "from": "x", "agg": "mean"},
                                    {"name": "t", "from": field}])
            with pytest.raises(ProjectionError):
                build_allowlist(spec)


class TestReaderExtendedDemographics:

    def test_reads_month_flags_and_token_only_when_present(self):
        res = {"resourceType": "Patient", "id": "p1", "gender": "female",
               "birthDate": "1971-03",
               "consent_flags": {"research": True, "sparr_active": False,
                                 "consent_version": "1.0", "x": "y"},
               "federation_token": "abc"}
        out = _extended_demographics(res)
        assert out == {"birth_month": 3,
                       "consent_flags": {"research": True,
                                         "sparr_active": False},
                       "federation_token": "abc"}
        assert _extended_demographics(
            {"birthDate": "1971"}) == {"birth_month": None}

    def test_flags_from_an_extension_and_unreadable_blocks(self):
        ext = {"extension": [{"url": "https://pdhc.se/fhir/consent-flags",
                              "valueString": json.dumps(
                                  {"research": True})}]}
        assert _extended_demographics(ext)["consent_flags"] == \
            {"research": True}
        bad = {"consent_flags": "not json"}
        assert _extended_demographics(bad)["consent_flags"] is None
        assert _extended_demographics({"consent_flags": None})[
            "consent_flags"] is None

    def test_birth_month_field_wins_and_is_range_checked(self):
        assert _extended_demographics({"birth_month": 11})["birth_month"] == 11
        assert _extended_demographics({"birth_month": 13})["birth_month"] \
            is None


class TestCompleteness:

    def _spec(self, minimum, **over):
        return _spec(variables=[{"name": "a", "from": "x", "agg": "mean"},
                                {"name": "b", "from": "y", "agg": "mean"}],
                     analyses=[{"type": "describe", "vars": ["a"]}],
                     filters={"min_completeness": minimum}, **over)

    def test_patients_below_the_minimum_are_left_out(self):
        g = _guids(20)
        rows = _rows(g) + _rows(g[:12], "y")
        run = _run(self._spec(1.0), FakeReader(rows), g)
        assert run.n_patients == 12
        run = _run(self._spec(0.5), FakeReader(rows), g)
        assert run.n_patients == 20

    def test_a_minimum_leaving_out_a_few_withholds(self):
        g = _guids(20)
        rows = _rows(g) + _rows(g[:17], "y")
        run = _run(self._spec(1.0), FakeReader(rows), g)
        assert run.n_patients == WITHHELD
        assert run.partials == []


# ═══════════════════════════════════════════════════════════════════════
# 3. HyperLogLog
# ═══════════════════════════════════════════════════════════════════════

def _tokens(lo, hi):
    return [f"fed-{i:06d}" for i in range(lo, hi)]


class TestHyperLogLog:

    @pytest.mark.parametrize("n", [50, 1000, 20000])
    def test_estimate_is_close(self, n):
        est = sketch_of(_tokens(0, n)).count()
        assert abs(est - n) <= max(3, 0.05 * n)

    def test_duplicates_do_not_count(self):
        s = sketch_of(_tokens(0, 500) * 3)
        assert abs(s.count() - 500) <= 25

    def test_merge_is_the_union(self):
        a = sketch_of(_tokens(0, 6000))
        b = sketch_of(_tokens(4000, 10000))
        assert abs(union_estimate([a, b]) - 10000) <= 500
        # Merging equals sketching the union directly, register for register.
        assert a.merge(b).registers == sketch_of(_tokens(0, 10000)).registers

    def test_deterministic_and_round_trips(self):
        a = sketch_of(_tokens(0, 300))
        b = sketch_of(list(reversed(_tokens(0, 300))))
        assert a.registers == b.registers
        back = HyperLogLog.from_json(json.loads(json.dumps(a.to_json())))
        assert back.registers == a.registers and back.p == a.p

    def test_no_token_is_in_the_wire_form(self):
        toks = _tokens(0, 200)
        blob = json.dumps(sketch_of(toks).to_json())
        assert not any(t in blob for t in toks)

    def test_bad_sketches_are_refused(self):
        with pytest.raises(HLLError):
            HyperLogLog(p=3)
        with pytest.raises(HLLError):
            HyperLogLog(p=10).merge(HyperLogLog(p=12))
        with pytest.raises(HLLError):
            HyperLogLog.from_json({"type": "bloom"})
        with pytest.raises(HLLError):
            HyperLogLog.from_json({"type": "hll", "hash": "md5", "p": 12})
        with pytest.raises(HLLError):
            HyperLogLog.from_json({"type": "hll", "hash": "sha256-64",
                                   "p": 12, "registers": "AAAA"})


def _sketch_run(node, lo, hi, *, untokened=0):
    blob = sketch_of(_tokens(lo, hi)).to_json()
    blob["untokened"] = untokened
    return {"node_id": node, "partials": [], "n_patients": hi - lo + untokened,
            "may_pool": True, "notes": [], "federation_sketch": blob}


class TestDeduplication:

    def test_travelling_patients_are_counted_once(self):
        runs = [_sketch_run("stockholm", 0, 3000),
                _sketch_run("norrland", 2700, 4000)]
        notes: list[str] = []
        d = deduplicate(runs, 5, notes)
        assert d["n_sum"] == 4300
        assert abs(d["n_unique_estimated"] - 4000) <= 200
        assert abs(d["overlap_estimated"] - 300) <= 200
        assert isinstance(d["pairwise_overlap"]["norrland|stockholm"], int)
        assert any("ESTIMATED" in n for n in notes)

    # Small sets sit in HLL's linear-counting range, where the estimate is
    # exact for these (deterministic) tokens — so the overlaps below are 3
    # and 8 exactly, and what is tested is the suppression rule.

    def test_a_small_overlap_is_suppressed_with_the_unique_count(self):
        runs = [_sketch_run("a", 0, 100), _sketch_run("b", 97, 200)]
        d = deduplicate(runs, 5, [])
        assert d["overlap_estimated"] == SUPPRESSED
        assert d["n_unique_estimated"] == SUPPRESSED
        assert d["pairwise_overlap"]["a|b"] == SUPPRESSED
        assert d["n_sum"] == 203

    def test_a_small_overlap_is_suppressed_at_effective_k(self):
        runs = [_sketch_run("a", 0, 100), _sketch_run("b", 92, 200)]
        assert deduplicate(runs, 5, [])["overlap_estimated"] == 8
        assert deduplicate(runs, 10, [])["overlap_estimated"] == SUPPRESSED

    def test_untokened_patients_count_as_distinct(self):
        runs = [_sketch_run("a", 0, 100, untokened=20),
                _sketch_run("b", 1000, 1100)]
        d = deduplicate(runs, 5, [])
        assert d["n_sum"] == 220
        assert d["overlap_estimated"] in (0, SUPPRESSED) \
            or d["overlap_estimated"] < 5

    def test_sources_without_a_sketch_are_named(self):
        runs = [_sketch_run("a", 0, 100),
                {"node_id": "b", "partials": [], "n_patients": 50,
                 "may_pool": True, "notes": []}]
        d = deduplicate(runs, 5, [])
        assert d["sources_without_sketch"] == ["b"]
        assert d["sources"] == ["a"]

    def test_node_attaches_a_sketch_and_combine_reports_it(self):
        def node(name, guids, token_ids):
            demo = {x: {"sex": "female", "birth_year": 1970,
                        "federation_token": f"fed-{t:06d}"}
                    for x, t in zip(guids, token_ids)}
            spec = _spec(linkage="federation_sketch", sources=["a", "b"])
            pol = NodePolicy.load(f"""
node_id: {name}
cdr_base_url: http://cdr
permitted_purposes: [statistics]
""", is_text=True)
            return _run(spec, FakeReader(_rows(guids), demo), guids,
                        policy=pol).to_json()

        a = node("a", _guids(60, "a"), range(0, 60))
        b = node("b", _guids(50, "b"), range(30, 80))   # 30 travel
        assert "federation_sketch" in a and "federation_sketch" in b
        assert "fed-0000" not in json.dumps(a)
        spec = _spec(linkage="federation_sketch", sources=["a", "b"])
        res = combine(spec, [a, b], coordinator_version="t").to_json()
        d = res["deduplication"]
        assert d["n_sum"] == 110
        assert abs(d["n_unique_estimated"] - 80) <= 4
        assert abs(d["overlap_estimated"] - 30) <= 4

    def test_too_few_tokens_send_no_sketch(self):
        g = _guids(20)
        demo = {x: {"federation_token": f"fed-{i}"}
                for i, x in enumerate(g[:3])}
        run = _run(_spec(linkage="federation_sketch"),
                   FakeReader(_rows(g), demo), g)
        assert run.federation_sketch is None
        assert any("federation token" in n for n in run.notes)

    def test_without_federation_linkage_there_is_no_deduplication(self):
        res = combine(_spec(), [_sketch_run("a", 0, 100)],
                      coordinator_version="t").to_json()
        assert "deduplication" not in res


# ═══════════════════════════════════════════════════════════════════════
# 4. F5 — exact OLS + confidence band
# ═══════════════════════════════════════════════════════════════════════

def _xy(n=120, seed=7):
    rng = random.Random(seed)
    xs = [rng.uniform(20, 80) for _ in range(n)]
    ys = [3.0 + 0.4 * x + rng.gauss(0, 5) for x in xs]
    return xs, ys


def _federated_correlation(xs, ys, order=("age", "hba1c"), splits=(40, 90)):
    """Three nodes, merged, as the coordinator would."""
    cuts = [0, *splits, len(xs)]
    parts = []
    for i in range(3):
        sl = slice(cuts[i], cuts[i + 1])
        parts.append(correlation.local(
            {"age": xs[sl], "hba1c": ys[sl]}, source=f"n{i}",
            order=list(order)))
    return correlation.merge(parts)


class TestOLS:

    @pytest.mark.parametrize("level", [0.90, 0.95, 0.99])
    def test_matches_scipy_linregress(self, level):
        xs, ys = _xy()
        merged = _federated_correlation(xs, ys)
        res = correlation.finalize(merged, DisclosurePolicy(), ci_level=level)
        fit = res.pooled["age|hba1c"]["regression"]
        ref = st.linregress(xs, ys)
        assert fit["x"] == "age" and fit["y"] == "hba1c"
        assert fit["n"] == len(xs)
        assert fit["slope"] == pytest.approx(ref.slope, rel=1e-9)
        assert fit["intercept"] == pytest.approx(ref.intercept, rel=1e-9)
        assert fit["r"] == pytest.approx(ref.rvalue, rel=1e-9)
        assert fit["r_squared"] == pytest.approx(ref.rvalue ** 2, rel=1e-9)
        assert fit["p_value"] == pytest.approx(ref.pvalue, rel=1e-6,
                                               abs=1e-300)
        assert fit["se_slope"] == pytest.approx(ref.stderr, rel=1e-9)
        assert fit["se_intercept"] == pytest.approx(ref.intercept_stderr,
                                                    rel=1e-9)
        t = st.t.ppf(0.5 + level / 2, len(xs) - 2)
        assert fit["slope_ci"][0] == pytest.approx(ref.slope - t * ref.stderr)
        assert fit["slope_ci"][1] == pytest.approx(ref.slope + t * ref.stderr)
        assert fit["ci_level"] == level
        assert res.pooled["age|hba1c"]["r"] == pytest.approx(ref.rvalue)

    @pytest.mark.parametrize("level", [0.90, 0.95, 0.99])
    def test_band_matches_the_textbook_formula(self, level):
        xs, ys = _xy()
        fit = correlation.finalize(_federated_correlation(xs, ys),
                                   DisclosurePolicy(), ci_level=level
                                   ).pooled["age|hba1c"]["regression"]
        ref = st.linregress(xs, ys)
        n = len(xs)
        x_bar = sum(xs) / n
        s_xx = sum((x - x_bar) ** 2 for x in xs)
        resid = [y - (ref.intercept + ref.slope * x) for x, y in zip(xs, ys)]
        s_e = math.sqrt(sum(r * r for r in resid) / (n - 2))
        t = st.t.ppf(0.5 + level / 2, n - 2)
        assert len(fit["band"]) == correlation.GRID_POINTS
        for pt in fit["band"]:
            y_hat = ref.intercept + ref.slope * pt["x"]
            half = t * s_e * math.sqrt(1 / n + (pt["x"] - x_bar) ** 2 / s_xx)
            assert pt["y_hat"] == pytest.approx(y_hat, rel=1e-9)
            assert pt["ci_low"] == pytest.approx(y_hat - half, rel=1e-9)
            assert pt["ci_high"] == pytest.approx(y_hat + half, rel=1e-9)

    def test_band_widens_with_the_level(self):
        xs, ys = _xy()
        merged = _federated_correlation(xs, ys)
        widths = []
        for level in (0.90, 0.95, 0.99):
            band = correlation.finalize(
                merged, DisclosurePolicy(), ci_level=level
            ).pooled["age|hba1c"]["regression"]["band"]
            widths.append(band[0]["ci_high"] - band[0]["ci_low"])
        assert widths[0] < widths[1] < widths[2]

    def test_band_range_is_coarsened_never_the_true_extremes(self):
        xs, ys = _xy()
        fit = correlation.finalize(_federated_correlation(xs, ys),
                                   DisclosurePolicy()
                                   ).pooled["age|hba1c"]["regression"]
        lo, hi = fit["x_range"]
        assert lo not in xs and hi not in xs
        assert lo == round(lo, 0) and hi == round(hi, 0)   # grid lines
        assert lo <= sorted(xs)[int(0.05 * len(xs))]
        assert hi >= sorted(xs)[int(0.95 * len(xs)) - 1]

    def test_spec_order_decides_x_and_y(self):
        xs, ys = _xy()
        merged = _federated_correlation(xs, ys, order=("hba1c", "age"))
        fit = correlation.finalize(merged, DisclosurePolicy()
                                   ).pooled["age|hba1c"]["regression"]
        ref = st.linregress(ys, xs)
        assert fit["x"] == "hba1c" and fit["y"] == "age"
        assert fit["slope"] == pytest.approx(ref.slope, rel=1e-9)

    def test_a_node_below_k_sends_no_range(self):
        part = correlation.local({"a": [1, 2, 3], "b": [2, 4, 7]}, k_min=5)
        assert part.data["ranges"]["a|b"] == {"a": None, "b": None}

    def test_below_the_correlation_minimum_there_is_no_line(self):
        xs, ys = _xy(n=9)
        res = correlation.finalize(
            correlation.merge([correlation.local({"a": xs, "b": ys})]),
            DisclosurePolicy())
        assert res.pooled["a|b"]["suppressed"] is True
        assert "regression" not in res.pooled["a|b"]

    def test_end_to_end_through_node_and_coordinator(self):
        xs, ys = _xy(n=60)
        g = _guids(60)
        rows = (_rows(g, "x", lambda i: xs[i])
                + _rows(g, "y", lambda i: ys[i]))
        spec = _spec(ci_level=0.90,
                     variables=[{"name": "age", "from": "x", "agg": "mean"},
                                {"name": "hba1c", "from": "y", "agg": "mean"}],
                     analyses=[{"type": "correlation",
                                "vars": ["age", "hba1c"]}])
        run = _run(spec, FakeReader(rows), g)
        res = combine(spec, [run.to_json()], coordinator_version="t")
        fit = res.results[0]["pooled"]["age|hba1c"]["regression"]
        assert fit["slope"] == pytest.approx(st.linregress(xs, ys).slope)
        assert fit["ci_level"] == 0.90


# ═══════════════════════════════════════════════════════════════════════
# 5. F6 — cross-tab + χ²
# ═══════════════════════════════════════════════════════════════════════

def _cat_values(table, rows, cols):
    a, b = [], []
    for i, r in enumerate(rows):
        for j, c in enumerate(cols):
            a += [r] * table[i][j]
            b += [c] * table[i][j]
    return a, b


class TestCrosstab:

    def test_chi_square_and_cramers_v_match_scipy(self):
        table = [[30, 12, 18], [10, 25, 20]]
        a, b = _cat_values(table, ["f", "m"], ["low", "mid", "high"])
        # split over two nodes, merged
        p = crosstab.merge([crosstab.local(a[:50], b[:50], source="n1"),
                            crosstab.local(a[50:], b[50:], source="n2")])
        res = crosstab.finalize(p, DisclosurePolicy())
        chi = res.pooled["chi_square"]
        # rows/cols are sorted: f, m × high, low, mid
        ref_table = [[18, 30, 12], [20, 10, 25]]
        ref = st.chi2_contingency(ref_table, correction=False)
        assert chi["statistic"] == pytest.approx(ref.statistic, rel=1e-12)
        assert chi["p_value"] == pytest.approx(ref.pvalue, rel=1e-9)
        assert chi["dof"] == ref.dof
        n = sum(map(sum, table))
        assert chi["cramers_v"] == pytest.approx(
            math.sqrt(ref.statistic / (n * 1)), rel=1e-12)
        from scipy.stats.contingency import association
        assert chi["cramers_v"] == pytest.approx(
            association(ref_table, method="cramer"), rel=1e-9)
        assert res.pooled["cells"] == ref_table
        assert res.pooled["row_totals"] == [60, 55]
        assert res.pooled["n"] == n

    def test_primary_and_secondary_suppression(self):
        table = [[30, 2, 18], [10, 25, 20], [15, 16, 17]]
        a, b = _cat_values(table, ["r0", "r1", "r2"], ["c0", "c1", "c2"])
        res = crosstab.finalize(crosstab.merge([crosstab.local(a, b)]),
                                DisclosurePolicy())
        cells = res.pooled["cells"]
        assert cells[0][1] == SUPPRESSED                 # primary
        assert res.pooled["primary_suppressed"] == 1
        assert res.pooled["secondary_suppressed"] >= 1
        # no row or column has exactly one hidden cell
        for line in cells + [list(c) for c in zip(*cells)]:
            assert sum(v == SUPPRESSED for v in line) != 1
        # χ² could reveal the hidden cells, so it is withheld
        assert res.pooled["chi_square"] is None
        assert any("chi-square" in n for n in res.notes)
        # percentages of hidden cells are hidden too
        assert res.pooled["row_pct"][0][1] == SUPPRESSED

    def test_a_small_margin_is_hidden(self):
        table = [[30, 20], [3, 0]]
        a, b = _cat_values(table, ["r0", "r1"], ["c0", "c1"])
        res = crosstab.finalize(crosstab.merge([crosstab.local(a, b)]),
                                DisclosurePolicy())
        assert res.pooled["row_totals"][1] == SUPPRESSED

    def test_k_follows_the_effective_threshold(self):
        table = [[30, 7], [10, 25]]
        a, b = _cat_values(table, ["r0", "r1"], ["c0", "c1"])
        p = crosstab.merge([crosstab.local(a, b)])
        assert crosstab.finalize(p, DisclosurePolicy()).pooled["cells"][0][1] \
            == 7
        strict = DisclosurePolicy(k_min=10, floor=10)
        assert crosstab.finalize(p, strict).pooled["cells"][0][1] == SUPPRESSED

    def test_too_few_patients_hides_the_table(self):
        res = crosstab.finalize(crosstab.local(["a", "b"], ["x", "y"]),
                                DisclosurePolicy())
        assert res.pooled["suppressed"] is True

    def test_missing_values_are_left_out_and_counted(self):
        p = crosstab.local(["a", None, "b", "a"], ["x", "y", None, "y"])
        assert p.data["n"] == 2 and p.data["missing"] == 2

    def test_end_to_end(self):
        g = _guids(60)
        rows = (_rows(g, "x", lambda i: float(i % 2))
                + _rows(g, "y", lambda i: float(i % 3)))
        spec = _spec(variables=[{"name": "a", "from": "x", "agg": "first"},
                                {"name": "b", "from": "y", "agg": "first"}],
                     analyses=[{"type": "crosstab", "row": "a", "col": "b"}])
        run = _run(spec, FakeReader(rows), g)
        res = combine(spec, [run.to_json()], coordinator_version="t")
        out = res.results[0]
        assert out["kind"] == "crosstab"
        assert out["pooled"]["n"] == 60
        assert out["pooled"]["cells"] == [[10, 10, 10], [10, 10, 10]]


# ═══════════════════════════════════════════════════════════════════════
# 6. F7 / F9 — confidence levels
# ═══════════════════════════════════════════════════════════════════════

class TestConfidenceLevels:

    def _groups(self):
        rng = random.Random(3)
        return {"a": [rng.gauss(10, 2) for _ in range(30)],
                "b": [rng.gauss(12, 3) for _ in range(25)]}

    @pytest.mark.parametrize("level", [0.90, 0.95, 0.99])
    def test_compare_groups_interval_matches_welch(self, level):
        g = self._groups()
        p = compare_groups.merge([compare_groups.local(g)])
        res = compare_groups.finalize(p, DisclosurePolicy(), ci_level=level)
        cmp_ = res.pooled["comparisons"]["a vs b"]
        a, b = g["a"], g["b"]
        va, vb = st.tvar(a), st.tvar(b)
        se = math.sqrt(va / len(a) + vb / len(b))
        dof = (va / len(a) + vb / len(b)) ** 2 / (
            (va / len(a)) ** 2 / (len(a) - 1)
            + (vb / len(b)) ** 2 / (len(b) - 1))
        diff = sum(b) / len(b) - sum(a) / len(a)
        t = st.t.ppf(0.5 + level / 2, dof)
        assert cmp_["ci_low"] == pytest.approx(diff - t * se)
        assert cmp_["ci_high"] == pytest.approx(diff + t * se)
        assert cmp_["ci_level"] == level
        # the 95 % key is unchanged for existing readers
        t95 = st.t.ppf(0.975, dof)
        assert cmp_["ci95"][0] == pytest.approx(diff - t95 * se)
        ref = st.ttest_ind(b, a, equal_var=False)
        assert cmp_["p_value"] == pytest.approx(ref.pvalue)
        # each group's mean carries its own CI for a mean + CI chart
        ga = res.pooled["groups"]["a"]
        half = st.t.ppf(0.5 + level / 2, len(a) - 1) * math.sqrt(
            va / len(a))
        assert ga["ci_low"] == pytest.approx(sum(a) / len(a) - half)
        assert res.pooled["ci_level"] == level

    @pytest.mark.parametrize("level", [0.90, 0.95, 0.99])
    def test_over_time_ribbon(self, level):
        rng = random.Random(5)
        pts = [(f"p{i}", d, rng.gauss(50, 5))
               for i in range(20) for d in (3, 10)]
        p = over_time.merge([over_time.local(pts, bin_days=7,
                                             range_days=(0, 14))])
        res = over_time.finalize(p, DisclosurePolicy(), ci_level=level)
        first = res.pooled["bins"][0]
        vals = [v for (_, d, v) in pts if d < 7]
        m = sum(vals) / len(vals)
        half = st.t.ppf(0.5 + level / 2, len(vals) - 1) * math.sqrt(
            st.tvar(vals) / len(vals))
        assert first["ci_low"] == pytest.approx(m - half)
        assert first["ci_high"] == pytest.approx(m + half)
        assert first["ci_level"] == level
        assert first["ci95"] is not None
        assert res.pooled["ci_level"] == level

    def test_hidden_bins_carry_no_interval(self):
        pts = [(f"p{i}", 3, 1.0 + i) for i in range(3)]
        res = over_time.finalize(over_time.merge(
            [over_time.local(pts, bin_days=7, range_days=(0, 7))]),
            DisclosurePolicy(), ci_level=0.99)
        b = res.pooled["bins"][0]
        assert b["mean"] == SUPPRESSED and b["ci"] is None
        assert b["ci_low"] is None and b["ci_level"] == 0.99

    def test_engines_without_intervals_are_untouched(self):
        g = _guids(20)
        spec = _spec(ci_level=0.99, analyses=[
            {"type": "frequency", "vars": ["v"]}])
        run = _run(spec, FakeReader(_rows(g, value=lambda i: 1.0)), g)
        res = combine(spec, [run.to_json()], coordinator_version="t")
        assert res.results[0]["pooled"]["counts"] == {"1.0": 20}
        assert res.results[0]["metadata"]["ci_level"] == 0.99


# ═══════════════════════════════════════════════════════════════════════
# 7. F10 — paired change
# ═══════════════════════════════════════════════════════════════════════

def _pairs(n=40, seed=11):
    rng = random.Random(seed)
    before = [rng.gauss(60, 8) for _ in range(n)]
    after = [b - 4 + rng.gauss(0, 5) for b in before]
    return before, after


class TestPairedChange:

    @pytest.mark.parametrize("level", [0.90, 0.95, 0.99])
    def test_matches_scipy_paired_t_test(self, level):
        before, after = _pairs()
        p = paired_change.merge([
            paired_change.local(before[:15], after[:15], source="n1",
                                improved_when="lower"),
            paired_change.local(before[15:], after[15:], source="n2",
                                improved_when="lower")])
        res = paired_change.finalize(p, DisclosurePolicy(), ci_level=level)
        out = res.pooled
        ref = st.ttest_rel(after, before)
        deltas = [a - b for a, b in zip(after, before)]
        n = len(deltas)
        mean = sum(deltas) / n
        se = math.sqrt(st.tvar(deltas) / n)
        t = st.t.ppf(0.5 + level / 2, n - 1)
        assert out["n"] == n
        assert out["mean_change"] == pytest.approx(mean, rel=1e-9)
        assert out["t"] == pytest.approx(ref.statistic, rel=1e-9)
        assert out["p_value"] == pytest.approx(ref.pvalue, rel=1e-9)
        assert out["ci_low"] == pytest.approx(mean - t * se, rel=1e-9)
        assert out["ci_high"] == pytest.approx(mean + t * se, rel=1e-9)
        assert out["ci_level"] == level
        assert out["pct_improved"] == pytest.approx(
            100 * sum(d < 0 for d in deltas) / n)
        assert out["pct_improved"] == out["pct_decreased"]
        assert out["effect_size_dz"] == pytest.approx(
            mean / math.sqrt(st.tvar(deltas)))

    def test_unpaired_patients_are_left_out(self):
        p = paired_change.local([1.0, None, 3.0, 4.0], [2.0, 5.0, None, 3.0])
        assert p.data["n"] == 2 and p.data["unpaired"] == 2

    def test_too_few_pairs_suppresses(self):
        before, after = _pairs(n=4)
        res = paired_change.finalize(
            paired_change.local(before, after), DisclosurePolicy())
        assert res.pooled["suppressed"] is True
        assert res.pooled["n"] == SUPPRESSED
        assert "mean_change" not in res.pooled

    def test_a_small_direction_group_hides_all_percentages(self):
        before = [10.0] * 20
        after = [9.0] * 18 + [11.0] * 2          # 2 got worse: 0 < 2 < 5
        res = paired_change.finalize(
            paired_change.local(before, after, improved_when="lower"),
            DisclosurePolicy())
        out = res.pooled
        assert out["n"] == 20
        assert out["n_increased"] == SUPPRESSED
        assert out["n_decreased"] == SUPPRESSED
        assert out["pct_improved"] == SUPPRESSED

    def test_without_a_direction_there_is_no_pct_improved(self):
        before, after = _pairs()
        out = paired_change.finalize(paired_change.local(before, after),
                                     DisclosurePolicy()).pooled
        assert out["pct_improved"] is None
        assert out["pct_increased"] + out["pct_decreased"] == \
            pytest.approx(100.0)

    def test_end_to_end_through_node_and_coordinator(self):
        before, after = _pairs(n=30)
        g = _guids(30)
        rows = (_rows(g, "x", lambda i: before[i])
                + _rows(g, "y", lambda i: after[i]))
        spec = _spec(ci_level=0.99,
                     variables=[{"name": "before", "from": "x",
                                 "agg": "first"},
                                {"name": "after", "from": "y",
                                 "agg": "last"}],
                     analyses=[{"type": "paired_change", "before": "before",
                                "after": "after", "improved_when": "lower"}])
        run = _run(spec, FakeReader(rows), g)
        res = combine(spec, [run.to_json()], coordinator_version="t")
        out = res.results[0]
        assert out["kind"] == "paired_change"
        assert out["pooled"]["t"] == pytest.approx(
            st.ttest_rel(after, before).statistic)
        assert out["metadata"]["ci_level"] == 0.99
        # The partial that crossed the wire carries sums, not values.
        wire = json.dumps(run.to_json())
        assert not any(f"{v!r}" in wire for v in before[:5])


class TestCdrV1FhirPatientFormat:
    """Verify byte-for-byte alignment with cdr.pdhc c111a4d
    `pseudonymised_format.fhir_extensions` + `birth_date_text`."""

    def test_parses_cdr_v1_complex_consent_extension_and_federation_token(self):
        from app.node.reader import _extended_demographics, _birth_year_of, _sex_of
        from app.node.selection import consent_allows

        token = "a" * 64
        patient = {
            "resourceType": "Patient",
            "id": "pat-1",
            "gender": "female",
            "birthDate": "1982-04",
            "extension": [
                {
                    "url": "urn:pdhc:fhir:extension:federation-token",
                    "valueString": token,
                },
                {
                    "url": "urn:pdhc:fhir:extension:consent-flags",
                    "extension": [
                        {"url": "quality_followup", "valueBoolean": True},
                        {"url": "research", "valueBoolean": False},
                        {"url": "sparr_active", "valueBoolean": False},
                        {"url": "opt_out_secondary_use", "valueBoolean": False},
                        {"url": "consent_version", "valueString": "v1.0"},
                        {"url": "consent_updated_at", "valueString": "2026-12-30T08:00:00Z"},
                    ],
                },
            ],
        }
        assert _birth_year_of(patient) == 1982
        assert _sex_of(patient) == "female"
        demo = _extended_demographics(patient)
        assert demo["birth_month"] == 4
        assert demo["federation_token"] == token
        assert demo["consent_flags"] == {
            "quality_followup": True,
            "research": False,
            "sparr_active": False,
            "opt_out_secondary_use": False,
        }
        assert consent_allows(demo, "quality_registry") is True
        assert consent_allows(demo, "research") is False

    def test_malformed_empty_complex_consent_extension_fails_closed(self):
        from app.node.reader import _extended_demographics
        from app.node.selection import consent_allows

        patient = {
            "resourceType": "Patient",
            "id": "pat-2",
            "birthDate": "1980-01",
            "extension": [
                {
                    "url": "urn:pdhc:fhir:extension:consent-flags",
                    "extension": [],
                },
            ],
        }
        demo = _extended_demographics(patient)
        assert "consent_flags" in demo
        assert demo["consent_flags"] is None
        assert consent_allows(demo, "quality_registry") is False
        assert consent_allows(demo, "research") is False
