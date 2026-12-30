# Phase 5a — engine: forest plot, Kaplan-Meier, multivariable (2026-12-30)

Implements the consent-mapping decision and Phase 5a (engine) of
`pdhc-knowledge/architecture/analyse-renovation-plan.md`. On `main` since
`7f2a3ee`; not deployed. Phase 5b (branch `feat/analyse-phase5b-ui-and-docs`,
not merged) adds the `/analysis` form, answer cards, inline SVG charts and
F13 exports for all three; see `docs/technical.md` ("Form-to-spec builder",
"Answer view") and `docs/user_manual.md`. A spec file, the CLI or the API can
request them as well.

## Consent mapping (Martin, 2026-12-30)

`statistics` needs the `quality_followup` flag only. Quality follow-up includes
statistics (Statistical Process Control; quality follow-up under the Swedish
Patient Data Act, PDL). `quality_registry` also needs `quality_followup`, and
`research` needs `research`. Blocks (`sparr_active`,
`opt_out_secondary_use`) still refuse, fail-closed.

## Common rules

All three follow the Phase 3 architecture (`local` → `merge` → `finalize`,
`app/engine/`):

- `effective_k = max(spec k_min, coordinator request, node policy k_min)` at
  each node and again at the coordinator.
- `ci_level` is 0.90, 0.95 or 0.99 (default 0.95).
- Every merged result carries `metadata.effective_k`, `metadata.ci_level` and
  `metadata.anonymity`.
- Only sums and counts over at least `effective_k` patients leave a node. No
  patient row, identifier or raw value. Tests check this with the identifier
  scanner and by checking that no raw value appears among the payload's
  numbers.
- The node policy lists the types as `forest`, `kaplan_meier` and
  `multivariable` (`ALL_ANALYSES`).

## F8 — `forest`

Spec: `variable`; `group_by` `node` (default) or `clinic`; optional
`compare_var` (a declared variable coded 0/1 or false/true) and
`reference_group` (0 or 1, default 0).

- **Site estimate.** With no `compare_var`, the estimate is the mean with SE
  `sd/√n`. With `compare_var`, it is the mean difference
  `mean(other) − mean(reference)` with the Welch SE `√(sd₁²/n₁ + sd₀²/n₀)`.
  Each node sends n, mean and SD per arm. This lets the coordinator merge the
  same clinic seen by two nodes exactly.
- **Suppression.** A site, or either arm, with fewer than `max(k, 2)`
  patients is suppressed at the node. If any node suppresses a site, the
  merged site is suppressed too.
- **By clinic.** The node reads each row's care unit and gives each patient
  the unit most of their rows name. The GUID stays at the node. Labels are
  `clinics[i]` (position in `spec.clinics`) or `clinic-<10 hex of
  sha256(GUID)>`. Difference guard: when the patients left out (small clinics
  plus patients with no stated clinic) number 1..k−1, the node withholds
  every clinic.
- **Pooling.** Normal quantiles, as in Cochrane / RevMan inverse-variance
  meta-analysis:
  - Fixed effect: `ŷ = Σwᵢyᵢ/Σwᵢ`, `wᵢ = 1/SEᵢ²`, `SE = 1/√Σwᵢ`.
  - Heterogeneity: `Q = Σwᵢ(yᵢ−ŷ)²`, `df = sites−1`,
    `p_heterogeneity = P(χ²_df ≥ Q)`, `I² = max(0, (Q−df)/Q)·100`,
    `τ² = max(0, (Q−df)/(Σwᵢ − Σwᵢ²/Σwᵢ))` (DerSimonian-Laird).
  - Random effects: `wᵢ* = 1/(SEᵢ² + τ²)`.
  - Per site: `ci_low` / `ci_high`, `weight_fixed_pct` and
    `weight_random_pct`.
- **Fewer than 2 sites.** With fewer than 2 non-suppressed sites, `fixed`,
  `random`, `heterogeneity` and `status` are `"insufficient_sites"`, and the
  per-site rows are still returned. A site with SE = 0 cannot be weighted and
  is left out of pooling, with a note.

## F11 — `kaplan_meier`

Spec: `time` (numeric, for example `agg: time_to_first_event` in days from the
index event); `event` (coded 0/1 or false/true, 1 = event, 0 = censored);
optional `group_by` (a categorical variable, at most 12 values); optional
`time_step` (default 30, in the units of `time`).

**The privacy-preserving coarsening rule** (`app/engine/kaplan_meier.py`):

1. **Grid.** Intervals are `[j·w, (j+1)·w)` with `w = time_step·2ᵐ`,
   `m = 0…10`. A coarser grid is always an exact union of a finer one.
2. **Tail.** On a grid, the curve stops before the first interval whose
   `n_at_risk < k`.
3. **Small events.** A grid is acceptable only if every reported interval has
   `n_events = 0` or `n_events ≥ k` (and there are at most 512 intervals). The
   node takes the smallest `m` at which every stratum it can show is
   acceptable. It uses one `m` for all strata. A stratum that is acceptable at
   no `m` (for example 1..k−1 events in total) is not shown.
4. **Strata.** A stratum with fewer than k patients is dropped. When the
   dropped strata together hold 1..k−1 patients, the node withholds its whole
   curve.
5. **Last interval.** Its `n_censored` counts everyone censored in or after
   it, so the number still under follow-up (1..k−1 by rule 2) cannot be
   worked out by subtraction.

As a result, an event is only ever reported as one of at least k events in an
interval at least `time_step` wide, while at least k patients were at risk.
Exact event times are never sent.

**Coordinator.** The coordinator re-bins every node to the widest grid any
node used. It keeps only the intervals every contributing node fully covers,
sums the counts, and applies rules 2–3 again to the pooled counts. Per
stratum it computes:

- `survival`: the product-limit estimate at the end of each interval.
  Censorings in an interval count as at risk for that interval.
- `se`: the Greenwood SE.
- `ci_low` / `ci_high`: the log-log CI, clamped to [0, 1]. Both are `null`
  where S is 0 or 1.
- `median`: the end of the first interval where S ≤ 0.5, else `null`.

With 2 or more strata, it also runs the log-rank test (`chi2`, `df`, `p`)
from the pooled `(n_at_risk, n_events)` alone. It uses the hypergeometric
variance with ties within an interval, over the intervals every stratum
covers (`compared_until`).

## F12 — `multivariable`

Spec: `outcome`; `predictors` (1–10, numeric or coded 0/1); `family`
`gaussian` (default) or `binomial`. Complete cases only.

**Node suppression** (fail-closed; the whole partial is suppressed):

- n is below `max(k, p+2)`, where p is the number of predictors + 1;
- a 0/1 predictor has 1..k−1 patients in either category;
- for `binomial`, there are fewer than k events or fewer than k non-events.

**Gaussian.** One round, exact. Each node sends `n`, `xtx`, `xty`, `yty`,
`sum_y` and `col_names`. The coordinator sums them and solves the normal
equations. The inverse is pure Python with partial pivoting on the
unit-diagonal matrix. A singular or collinear matrix gives
`status: "singular"` with no coefficients. Output per predictor: `beta`,
`se`, `t`, `p`, `ci_low` and `ci_high` (Student t, n−p df). Overall: `r2`,
`adj_r2`, `f_stat`, `f_p` and `n`.

**Binomial.** Federated Newton-Raphson (IRLS):

- **Each round.** Every node returns `n`, `n_events`, `xtwx`, `score` and
  `log_lik` at the coefficients in the spec's `beta` (zeros in the first
  round). The coordinator sums them and takes the step
  `β ← β + (XᵀWX)⁻¹·score`.
- **Convergence.** The fit has converged when the largest step is below
  1e-6. There are at most 12 rounds. If `XᵀWX` is singular, a 1e-6 ridge is
  added and noted. Otherwise the status is `"non_convergent"` with no
  coefficients.
- **Rounds over the wire.** Each round is an ordinary signed spec
  (`app/coordinator/iterate.py`, called from `run_distributed`). Every node
  verifies, policy-checks and audits it like a first run.
  `engine/multivariable.py::irls` is the in-process driver.
- **Output.** Per predictor: `beta`, `se`, `z`, `p`, `odds_ratio` and
  `or_ci_low` / `or_ci_high` (Wald, normal quantiles). Overall: `pseudo_r2`
  (McFadden), `log_lik`, `n`, `n_events`, `converged` and `iterations`.
  Per-source columns show only `n` and `n_events`, because one round is a
  step at the pooled coefficients.

## Verification

`analyse_app/tests/test_phase5_engine.py` (82 tests):

- **F8:** checked against an independent numpy fixed-effect and
  DerSimonian-Laird derivation, `scipy.stats.norm.interval` and
  `scipy.stats.ttest_ind(equal_var=False)` at 90 / 95 / 99 %.
- **F11:** S(t) and the log-log CI checked against `scipy.stats.ecdf`, the
  2-group log-rank against `scipy.stats.logrank`, and the 3-group log-rank
  against a numpy reference. Tail truncation, small-event coarsening,
  small-strata withholding and the 3-node pooling were also tested.
- **F12:** OLS checked against `numpy.linalg.lstsq`, `scipy.stats.t` / `f`
  and `linregress`. Logistic regression checked against
  `scipy.optimize.minimize` (exact MLE) at 90 / 95 / 99 %. One node and three
  nodes give identical coefficients. Also tested: small-class suppression,
  separation reported as `non_convergent`, the 12-round cap, and multi-round
  runs through the node runner and `combine`.
- **Wire payloads:** the identifier scanner is clean, there is no
  `patient_guid` or `pid`, and no raw value appears among the payload's
  numbers.

## Design notes and open points

1. **Log-rank range (unverified whether acceptable to Martin).** The log-rank
   test covers only the intervals every stratum covers. Past a stratum's
   truncation point its at-risk count is unknown by rule 2. With 3+ strata
   this can differ from a test on the full data.
2. **Difference attacks on strata (limitation).** The KM stratum guard and the
   forest clinic guard count patients, like the other engines. They do not
   compare a grouped curve with an ungrouped one interval by interval. A
   stratum or clinic shown on its own always has at least k patients.
3. **Logistic rounds.** A coordinator chooses `beta` each round. A malicious
   signing coordinator could probe with chosen coefficients. The rounds are
   capped at 12 by this coordinator, `beta` is bounded to ±1000 by the spec,
   and each round is signed and audited at the node. A node-side round limit
   per run is not implemented.
4. **Node policies.** A policy that omits `permitted_analyses` permits every
   type, so it will permit `forest`, `kaplan_meier` and `multivariable` once
   deployed.
5. **Superseded code.** `engine/regression.py` (#659) is superseded.
   `kaplan_meier.py` now owns the `kaplan_meier` kind in the registry.
   `linear_regression` stays registered but no spec type reaches it.
6. **Categorical predictors.** F12 needs predictors coded numerically, for
   example 0/1 dummies. A categorical value such as `sex` is dropped as an
   incomplete case. Phase 5b did not add dummy coding: the form offers numeric
   and 0/1 predictors only, because a spec variable cannot recode values.
7. **Coarse pooled curves (found in Phase 5b, needs a decision).** Rule 3
   often forces several doublings at a node, because the interval just
   before the tail is cut tends to hold 1..k−1 events. The coordinator
   re-bins to the widest grid, so one such source can reduce the pooled
   curve to one or two steps. One option is to cut the tail at that interval
   instead of doubling. That is an engine change, not made in Phase 5b.
