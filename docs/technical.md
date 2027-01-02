# analyse.pdhc — technical documentation

## Purpose

analyse.pdhc is the platform's **federated group-analysis** service. It
answers questions about groups of patients held in several pseudonymised CDRs
without moving a patient row out of the CDR that holds it, and it applies
statistical disclosure control at every step.

It also hosts the older **researcher cohort engine** (`/api/cohort…`) and the
**gateway-facing federated endpoints** (`/api/v1/observations`,
`/api/v1/stats`, `/api/v1/canonical/<table>`, `/api/v1/openehr/*`), described
at the end of this document.

It is gated on the **analysis phase** of a PDHC account. Single-patient
care-delivery views live in the clinical dashboard and are deliberately absent.

## Architecture

```
                       analyse.pdhc  (coordinator, web UI)
 browser ── SSO ──▶  /analysis  question form ──▶ form-to-spec builder
                     /analysis/expert  JSON spec ─┐
                                                  ▼
                                   AnalysisSpec (validated, hashed)
                                                  │ sealed, HMAC-signed request
                    ┌─────────────────────────────┼─────────────────────────────┐
                    ▼                             ▼                             ▼
            node (cdr2)                    node (cdr3)                   node (cdrnorrland)
   policy → spärr → consent flags   ...same path...                ...same path...
   → filters → read → pseudonymise
   → project → cohort → compute
   → suppress (effective k)
   → HLL sketch (optional)
                    │ k-safe partial aggregates only, signed
                    └─────────────────────────────┼─────────────────────────────┘
                                                  ▼
                       coordinator merge: strictest policy, disclosure again,
                       exact pooling, HLL union, provenance
                                                  ▼
                       answer view (cards, inline SVG)  →  analysis_run  →  exports
```

- **Coordinator** (`app/coordinator/`): dispatches a spec to every node,
  merges the partials (`merge.py::combine`) and finalises each analysis under
  the **strictest** contributing policy. A node that does not answer degrades
  its own source; it does not fail the run.
- **Node** (`app/node/`): runs beside one CDR (one node per CDR, ADR-0005).
  The organisation that owns the CDR sets its policy, and the coordinator
  cannot relax it. `runner.py::run_spec` is the whole node path.
- **Wire** (`app/transport/`, ADR-0011): coordinator↔node requests and answers
  are sealed and HMAC-signed with `ANALYSE_TRANSPORT_SECRET`. Each project has
  its own pseudonymisation key (`ANALYSE_PROJECT_KEY_<PROJECT>`), so pseudonyms
  differ between projects.
- **Engines** (`app/engine/`): one module per analysis with `local` (node),
  `merge` (coordinator) and `finalize` (disclosure + statistics).
- **Web surface** (`app/routes/analysis.py`, `app/ui/`, `app/templates/`):
  server-rendered Flask/Jinja with inline SVG (ADR-0009). No JavaScript build
  chain and no external script, stylesheet or font.

## Common Pseudonymised CDR Format v1.0

All analytical CDRs (cdr2, cdr3, cdrnorrland and future regional CDRs) share
one published schema, specified in `cdr.pdhc` at
`cdr_app/docs/pseudonymised_cdr_format.md` and produced by `mirror.pdhc`
(transform rule set `RULES = 4` in `mirror/transform.py`). The fields the node
reads, and how (`app/node/reader.py`):

| Field | FHIR representation | Used for |
|---|---|---|
| Pseudonymous patient id | `Patient.id` / subject reference | Never leaves the node; re-pseudonymised per project before projection |
| `birth_year`, `birth_month` | `Patient.birthDate` as `YYYY-MM` | Age filter (birthday taken as the 1st of the month; 1 July when the month is unknown) and the F7 age split |
| `sex` | `Patient.gender` (`female`, `male`, `other`, `unknown`) | Sex filter and categories |
| `federation_token` | extension `urn:pdhc:fhir:extension:federation-token` (`valueString`) | HyperLogLog deduplication only; never attached to a record |
| `consent_flags` | complex extension `urn:pdhc:fhir:extension:consent-flags` (6 sub-extensions) | Fail-closed consent gate at the node |
| Observations | FHIR R5 allowlist, dates truncated to days, clinic GUID kept | The measurements themselves |

Top-level keys and JSON `valueString` extensions are accepted as fallbacks.

## The analysis specification

Every question becomes an `AnalysisSpec` (`app/spec/models.py`, schema in
`docs/analyse/analysis-spec-v1.schema.json`). Unknown keys are an error. Nodes
execute nothing else: no free-form query reaches a CDR. Its canonical JSON is
hashed (`sha256:…`) and the hash identifies the question in results, audit
rows and exports. Fields left at their defaults are omitted from the canonical
form, so specs written before a field existed keep their hash.

Phase 3 fields (all optional):

| Field | Values | Meaning |
|---|---|---|
| `k_min` | integer ≥ 1, default 5 | Requested anonymity threshold |
| `ci_level` | 0.90, 0.95, 0.99; default 0.95 | Level of every interval and band |
| `filters.age_min`, `filters.age_max` | 0–120 | Age at `filters.reference_date` (default: end of `period`, else today) |
| `filters.sex` | list of `female`, `male`, `other`, `unknown` | Allowed values |
| `filters.consent` | `quality_followup`, `research` | Extra consent flag the patient's own block must allow |
| `filters.min_completeness` | 0.0–1.0 | Share of the spec's declared observation variables with a value |
| `linkage: federation_sketch` | | Nodes attach a HyperLogLog sketch; the result carries `deduplication` |

Analyses: `describe`, `histogram`, `frequency`, `completeness`, `correlation`,
`crosstab` (`row`, `col`), `compare_groups` (`vars`, optional `group_by`),
`over_time`, `paired_change` (`before`, `after`, optional
`improved_when: lower|higher`).

`compare_groups` takes its groups from the spec's `groups` (at least two) or,
with `group_by`, from the answers to a declared variable: one group per
distinct answer, labelled as in `crosstab`. Giving both is refused. `group_by`
is left out of the serialised spec when unset, so older hashes still match and
an older node still accepts an age split. A node older than T-0044 refuses a
spec with `group_by`, so the nodes and the coordinator are deployed together.

Phase 5a analyses (engine only; the `/analysis` form does not offer them
yet — see `docs/analyse/phase5-engine.md`):

| Type | Fields |
|---|---|
| `forest` (F8) | `variable`; `group_by`: `node` (default) or `clinic`; optional `compare_var` (coded 0/1) and `reference_group` (0 or 1, default 0) |
| `kaplan_meier` (F11) | `time`, `event` (coded 0/1); optional `group_by` (a categorical variable), `time_step` (> 0, default 30, units of `time`) |
| `multivariable` (F12) | `outcome`; `predictors` (1–10); `family`: `gaussian` (default) or `binomial`; `beta` is set by the coordinator between logistic rounds |

## Disclosure control

### Effective k

`effective_k = max(spec.k_min, coordinator request, node policy k_min)` at each
node, and the coordinator applies the same rule over the merged result using
the strictest contributing policy. A request can make an answer stricter,
never looser. Every merged result carries `metadata.effective_k`,
`metadata.ci_level` and `metadata.anonymity`
(`"Anonymity threshold: k ≥ 10 · Secondary suppression active"`), and the
provenance carries `effective_k` and `ci_level`.

### Primary and secondary suppression

- A count of 1..k−1 is published as the sentinel `<k` (rendered as `<5`,
  `<10`, …). It never means zero.
- Where totals are published (cross-tables), a line with exactly one hidden
  cell gets a second hidden cell, so the first cannot be recovered by
  subtraction (`privacy/disclosure.py::suppress_table`). Margins below k are
  hidden too.
- Per-source figures follow the same rules as the pooled one; if any source
  has something to hide, no source's figure is shown, since the hidden one
  would be the pooled figure minus the others.
- A group comparison is withheld whole when any group is below k. The
  exception is `compare_groups` with `group_by` and three or more answers,
  whose groups are disjoint by construction: groups below k are withheld, then
  the next-smallest, until at least two are withheld and they hold at least k
  patients together. If fewer than two groups are left, the whole comparison
  is withheld (`privacy/disclosure.py::safe_group_comparison`). The result
  says `groups_withheld: true`, never which or how many, and no per-source
  figures are then shown. Declared `groups` may overlap and keep the strict
  rule.
- Small sources may be pooled when together they reach k; when they do not,
  they are left out of that analysis with a note.

### Difference-attack guard

A question that differs from a wider one by a few patients would reveal those
patients' values by subtraction. Each node therefore withholds its whole
figure (`n_patients = "withheld"`) when the chosen clinics, the period, or any
cohort filter — or the patients removed by only that filter — leaves out
between 1 and k−1 patients (`app/node/selection.py::difference_safe`).
Periods are whole months, chosen from fixed lists in the form.

### Consent, fail-closed

Patients with an active spärr for the source are never read. When a spec has
filters or uses `federation_sketch`, or the node policy sets
`local_consent_flags: true`, the node reads each patient's own
`consent_flags` block before any observation: `sparr_active` and
`opt_out_secondary_use` must be explicitly false and the purpose's flag(s)
true. An unreadable block excludes the patient. An absent block keeps the
existing eps.pdhc consent join (the CDR read is purpose-declared). Excluded
patients' observations are never read.

Purpose → flag (`app/node/selection.py::PURPOSE_CONSENT_FLAGS`):

| Purpose | Flag needed |
|---|---|
| `research` | `research` |
| `quality_registry` | `quality_followup` |
| `statistics` | `quality_followup` — confirmed by Martin 2026-12-30: quality follow-up includes statistics (Statistical Process Control; quality follow-up under the Swedish Patient Data Act, PDL) |

Every question from the `/analysis` form, including F8, F11 and F12, is a
`statistics` question. The form's consent filter can add `research` or
`quality_followup` as an extra requirement; it never removes the purpose's
own flag.

### No scatter, no extremes

Charts never plot one mark per patient. Correlation is shown as a fitted line
and a band; ranges are coarsened (see F5). Observation counts in node notes
are not published, because notes bypass the disclosure pass.

## Statistics

All intervals use Student's t at the spec's `ci_level` (`app/engine/ci.py`).

| | Method | Exact across sources? |
|---|---|---|
| F1 `describe` | n, Σx, Σx² → mean, SD, t-interval; median and IQR from a t-digest | Mean/SD/CI exact; quantiles approximate |
| F2 `histogram` | Fixed bins, counts add; bins chosen from the published mean and SD | Exact |
| F3 `frequency` | Category counts | Exact |
| F4 `completeness` | Missing per declared variable | Exact |
| F5 `correlation` | See below | Pearson and OLS exact; Spearman approximate |
| F6 `crosstab` | R×C counts; Pearson χ², p, Cramér's V | Exact; χ² withheld when any cell is hidden |
| F7 `compare_groups` | Per-group mean + CI; Welch difference, CI, t, p; standardised mean difference | Exact |
| F9 `over_time` | Mean and CI per day-offset bin relative to the index event | Exact |
| F10 `paired_change` | Per patient Δ = after − before at the node; n, ΣΔ, ΣΔ² → mean change, CI, paired t, Cohen's d_z; up/down/unchanged counts | Exact; direction counts all hidden if any is 1..k−1 |
| F8 `forest` | Per site n, mean, SD (per arm) → estimate + SE; fixed-effect and DerSimonian-Laird random-effects pooling; Q, I², τ²; weights. Normal quantiles | Exact given the per-site estimates; site or arm below k suppressed; clinic difference guard |
| F11 `kaplan_meier` | Per interval n at risk, events, censored → S(t), Greenwood SE, log-log CI, median, log-rank. Normal quantiles | Exact on the common grid; tail truncated below k; intervals doubled until each has 0 or ≥ k events |
| F12 `multivariable` | Gaussian: XᵀX, Xᵀy, yᵀy, Σy → OLS with t-intervals, R², adjusted R², F. Binomial: federated Newton-Raphson (≤ 12 signed rounds) → coefficients, Wald CI, odds ratios, McFadden pseudo-R² | Exact (OLS in one round; logistic equals the pooled MLE); whole node suppressed below max(k, p+2), a 0/1 predictor category below k, or (binomial) events or non-events below k |

Phase 5a details and the exact privacy rules: `docs/analyse/phase5-engine.md`.

### F8: forest plot and meta-analysis

A site is a source (`group_by: node`) or a patient's majority care unit
(`group_by: clinic`, labelled `clinics[i]` or `clinic-<hash>`, never the
GUID). Each node sends n, mean and SD per arm, so the same clinic seen by two
nodes merges exactly. Without `compare_var` the site estimate is the mean,
with SE = SD/√n. With it, the estimate is mean(1) − mean(0), with the Welch
SE √(SD₁²/n₁ + SD₀²/n₀). Pooling uses inverse-variance weights
wᵢ = 1/SEᵢ², as in Cochrane / RevMan:

- fixed effect ŷ = Σwᵢyᵢ / Σwᵢ, SE = 1/√Σwᵢ;
- Q = Σwᵢ(yᵢ − ŷ)², df = sites − 1, p = P(χ²_df ≥ Q),
  I² = max(0, (Q − df)/Q)·100;
- τ² = max(0, (Q − df) / (Σwᵢ − Σwᵢ²/Σwᵢ)) (DerSimonian-Laird), and random
  effects with wᵢ* = 1/(SEᵢ² + τ²).

A site or arm below max(k, 2) is suppressed. When the patients left out of
the clinic grouping number 1..k−1, the node withholds every clinic.

### F11: Kaplan-Meier, interval doubling and tail truncation

Exact event times never leave a node. Each node counts, per interval
[j·w, (j+1)·w) with w = time_step·2ᵐ (m = 0…10), the patients at risk, the
events and the censored. It picks the smallest m at which, in every stratum
it can show:

1. the curve stops before the first interval with fewer than k at risk (the
   **tail truncation**), and
2. every reported interval has 0 or ≥ k events (at most 512 intervals).

A coarser grid is always an exact union of a finer one. A stratum with fewer
than k patients, or acceptable at no m, is dropped. If the dropped strata
together hold 1..k−1 patients, the node withholds the whole curve. The last
interval's censored count absorbs everyone censored in or after it, so the
1..k−1 still followed cannot be worked out. The coordinator re-bins every
node to the widest grid, keeps the intervals every node fully covers, sums
them and applies rules 1–2 again. From the pooled counts it computes the
product-limit S(t), the Greenwood SE, the log-log CI (normal quantile,
clamped to [0, 1], `null` at S = 0 or 1), the median (end of the first
interval with S ≤ 0.5), and for ≥ 2 strata the log-rank χ². The log-rank uses
the hypergeometric variance with ties, over the intervals every stratum
covers.

### F12: multivariable regression

Complete cases only. A whole node is suppressed when n < max(k, p + 2), when
a 0/1 predictor has 1..k−1 patients in a category, or (binomial) when events
or non-events number fewer than k.

- **Gaussian, one round.** Each node sends n, XᵀX, Xᵀy, yᵀy and Σy: sufficient
  statistics that sum across nodes. The coordinator solves the normal
  equations exactly (pure-Python inverse with partial pivoting on the
  unit-diagonal-scaled matrix). It reports β, SE, t, p and a Student-t CI on
  n − p df, plus R², adjusted R², F and p. A singular matrix gives
  `status: singular`.
- **Binomial, federated IRLS.** Each round is an ordinary signed spec
  carrying the current β (zeros in the first round). Every node returns n,
  n_events, XᵀWX, the score Xᵀ(y − μ) and the log-likelihood at that β. The
  coordinator sums them and steps β ← β + (XᵀWX)⁻¹·score. The fit has
  converged when the largest step is below 1e-6, with at most 12 rounds. A
  singular XᵀWX gets a 1e-6 ridge, which is noted. Otherwise the result is
  `non_convergent` with no coefficients. The output is β, SE, z, p, a Wald CI
  (normal quantile), the odds ratio with its CI, McFadden's pseudo-R² =
  1 − ℓ/ℓ₀, the log-likelihood, n, n_events, converged and iterations. The
  coefficients equal a fit on the pooled data.

### F5: exact federated OLS with a confidence band

Each node sends only n, Σx, Σy, Σx², Σy², Σxy per pair. The coordinator sums
them and computes, exactly as on pooled data:

- slope b = S_xy / S_xx, intercept a = ȳ − b·x̄, r, R²;
- residual SE s = √(SSE / (n − 2)), slope SE, slope t, p and slope CI;
- a 21-point pointwise confidence band
  ŷ(x) ± t(ci_level, n − 2) · s · √(1/n + (x − x̄)² / S_xx).

The band is evaluated over a **coarsened** x range: each node sends its 5th–95th
percentile of x rounded outward to a power-of-ten step of the spread (never
its true minimum or maximum, which are single patients' values), and only when
it has at least k values; the coordinator takes the widest. The UI draws the
line and band (`app/ui/charts.py::regression`) and no points.

## Travelling patients (Q1): HyperLogLog deduplication

Under `linkage: federation_sketch` each node builds a HyperLogLog sketch
(`app/privacy/hll.py`) of the study-scoped `federation_token`s of the patients
it analysed. No token leaves the node. A node sends a sketch only when it has
at least effective_k tokened patients, and only when 0 or at least effective_k
patients lack a token.

The coordinator (`merge.py::deduplicate`) unions the sketches and reports:

- `n_sum` — patients summed over sources (a traveller counted once per region);
- `n_unique_estimated` — the union estimate (never above `n_sum`);
- `overlap_estimated` and `pairwise_overlap` for each pair of sources;
- `relative_error` ≈ 1.04 / √(2^p).

Every overlap figure of 1..k−1 is published as `<k`; when the total overlap
is hidden, `n_unique_estimated` is hidden as well, since it would give the
overlap back by subtraction. The analysis figures themselves are still summed
per source; the sketch only reports the overlap.

## Node policy

One YAML file per node, owned by the organisation behind the CDR; full
reference in `docs/analyse/node-policy.md`. Key fields: `node_id`,
`cdr_base_url`, `source_clinic_id`, `permitted_purposes` (empty means the node
answers nothing), `permitted_analyses`, `k_min` (the floor), `may_pool`,
`may_use_other_orgs_rows`, `data_mode` (`synthetic` unless explicitly live) and
`local_consent_flags`. An unknown key fails the load.

## Web surface (`/analysis`)

| Route | Gate | What |
|---|---|---|
| `GET /analysis` | `follow_up_required` | Question form |
| `POST /analysis/ask` | `follow_up_required` | Build spec, run, render answer, keep the run |
| `GET /analysis/expert` | `researcher_required` | JSON workspace |
| `POST /analysis/run` | `researcher_required` | Run a JSON spec (HTML or `?format=json`); response carries `run_id` |
| `POST /analysis/export.csv` | `researcher_required` | Older direct aggregate CSV of a posted spec |
| `GET /analysis/<run_id>/export.csv` | `follow_up_required` + owner | F13 aggregate CSV |
| `GET /analysis/<run_id>/receipt.json` | `follow_up_required` + owner | F13 analysis receipt |
| `GET /analysis/<run_id>/chart/<i>.svg` | `follow_up_required` + owner | F13 chart of card *i* |

`follow_up_required` admits researchers and administrators, and care staff in
a follow-up role (doctor, nurse, quality registry reporter, local quality
lead) for their own care units only. The form sends **keys, never a spec**: a
clinic, period, measurement, level or filter value that was not on offer is
refused with 400 (`app/analyse/choices.py::build`). State-changing requests are
POSTs from same-site pages; the session cookie is `SameSite=Lax`.

**Concept labels (T-0040).** `Choices.label` shows name, unit, readings and GUID.
The label is display only; specs keep using `name`, so hashes do not change.
Readings come from the `/api/v1/concept-inventory` answers the form already
fetches, so they cost no extra request. Each source is floored on its own: its
readings count only if it reports a whole number of patients at or above
`max(5, its own k_min)`; `"<5"`, a missing or a malformed value withholds them.
Patient counts are not added across sources. Callers limited to their own
clinics get no counts, since the total minus their own clinic could expose a
small neighbour. A concept any source marks as a Clinical Note is not offered.

### Form-to-spec builder

`choices.build` maps the form to an `AnalysisSpec`. Every question is about
patients with at least one value of the chosen measurement (the cohort
criterion). Specifics:

- F1/F2: `describe`, then a second run adds a `histogram` with bins derived
  from the published mean and SD (both runs are logged).
- F3/F6: categories are sex (`demographics.sex`), coded answers (concepts
  without a unit), and "number of measurements" per measurement (`agg: count`).
- F5: two measurements; the same measurement twice means first value against
  latest value.
- F7: two groups split on `demographics.birth_year` at an age limit relative to
  the end of the period.
- F9: `index_event` = the measurement itself (day 0 = the patient's first
  value), bins of 7, 30 or 91 days.
- F10: `before` = first value, `after` = latest value.
- F8 (Phase 5b): `forest` with `variable` = the measurement, `group_by` ∈
  {`node`, `clinic`} (form key `forest_group`), optional `compare_var` = a
  coded answer (`Choices.binaries`, `agg: last`).
- F11 (Phase 5b): `kaplan_meier` with `time` = the measurement (`agg: last`,
  the patient's latest recorded follow-up time), `event` = a coded answer
  (`km_event`, required), optional `group_by` = any category of F3/F6
  (`km_group`), and `time_step` ∈ {7, 14, 30, 60, 90, 180, 365} (`km_step`;
  30 is the default and is omitted from the spec).
- F12 (Phase 5b): `multivariable` with `family` ∈ {`gaussian`, `binomial`}.
  Gaussian: the outcome is the measurement. Binomial: the outcome is a coded
  answer (`outcome_binary`). `predictors` are 1–10 distinct keys from
  `Choices.predictors`: `measure:<guid>` (aggregated by the form's `agg`),
  `coded:<guid>`, `count:<guid>` and `birth_year`
  (`demographics.birth_year`). A predictor equal to the outcome is refused.
  `beta` is never set by the form; the coordinator sets it between rounds.
- Phase 5b yes/no variables are coded answers only: the form does not recode
  anything. A coded answer that is not 0/1 is refused by the node's engine
  and the page reports it. Variable names are made unique (`name (2)`) when
  two different concepts share a display name.
- `k_min` ∈ {5, 10, 20}, `ci_level` ∈ {0.90, 0.95, 0.99}; the defaults are
  omitted from the spec so a default question keeps its old hash.

### Answer view

Each result card (`templates/_analysis_card.html`) shows a template sentence
(`app/ui/sentences.py`, never free text, no causal wording), inline SVG with
`<title>`/`<desc>`, the same figures as a table, an exactness line and the
stamp `metadata.anonymity · CI level NN%`. Intervals are read from the
engine's `ci_low`/`ci_high`/`ci` at the selected level, falling back to `ci95`
for older results. The deduplication banner (`_analysis_dedup.html`) appears
when the result has `deduplication`.

Phase 5b cards (`app/routes/analysis.py::_forest_block`, `_km_block`,
`_mv_block`; charts in `app/ui/charts.py`). On these cards the engine's own
notes, for example a hidden group or a withheld source, are also listed.

- **F8** `charts.forest`: one row per site with a CI whisker and a square
  whose side grows with √(weight) (random-effects weight, else fixed). A
  suppressed site is a labelled row reading `<k`, not a gap. Below the sites
  come the fixed-effect and DerSimonian-Laird diamonds. A dashed reference
  line sits at 0 for a mean difference, and at the pooled random-effects mean
  otherwise. The table has n (per arm), estimate, SE, CI and both weights,
  then Q, df, p, I² and τ². `insufficient_sites` draws the sites without
  diamonds and says why. A `clinics[i]` label is shown as the clinic's name
  on the answer page, and as "Klinik i+1" in a re-rendered SVG export. A
  clinic not listed in the spec (an unrestricted user asking about all
  clinics) stays `clinic-<10 hex>`.
- **F11** `charts.survival`: S(t) from 0 to 100 % as a step function. S is
  reported at the end of each interval, so the curve holds its level across
  an interval and steps down at its end. The log-log CI of interval j is
  shaded from its end to the next step. A tick marks the truncation point,
  with one colour and dash pattern per stratum, a legend and a dashed 50 %
  line. There are no censoring marks, because each would be a patient. The
  tables hold, per stratum: n, median ("ej nådd" if not reached) and "shown
  until"; per interval: n at risk, events, censored, S(t) and CI; with ≥ 2
  strata, the log-rank χ², df, p and `compared_until`. A note always states
  that the tail is truncated below k at risk.
- **F12** `charts.coefficients`: one row per predictor, without the
  intercept (which is in the table). Gaussian: β with a null line at 0.
  Binomial: the odds ratio on a log axis with a null line at 1. The tables:
  Gaussian β, SE, CI, t, p plus R², adjusted R², F(df₁, df₂), p and n;
  binomial β, OR, OR CI, z, p plus McFadden pseudo-R², log-likelihood, n,
  n_events, converged and iterations. `suppressed`, `singular` and
  `non_convergent` render a sentence and no chart or table.

In synthetic mode a binomial model runs through
`app/coordinator/iterate.py::run_rounds`, just as `run_distributed` does over
the wire, so the form's logistic regression converges there too.

### F13 exports and the `analysis_run` table

An export is of a run the person has already seen, never a fresh query.
`POST /analysis/ask` and `POST /analysis/run` store the finalised
`RunResult.to_json()` in `analysis_run` (migration `0004_analysis_run`):
`run_id` (24 random lowercase letters, about 112 bits), `owner_user_guid`,
`created_at`, `mode`, `spec_hash`, `spec_json`, `result_json`. The stored
result is post-disclosure: aggregates, `<k` markers, notes and provenance only.
Rows older than 24 hours are pruned on the next write and can no longer be
exported.

Export routes return 404 for an unknown, expired or someone else's run (the
same answer in each case), and write an `analyse_audit` row with
`event_type = "analysis_export"`.

- **CSV** (`recipes.run_csv`): `#` header lines (anonymity caption,
  `effective_k`, `ci_level`, `spec_hash`, `run_id`, data mode, run time, an
  aggregate-only statement), then `analysis_index, analysis, key, value` for
  the pooled results and the deduplication summary. Per-source figures and the
  t-digest are not exported.
- **Receipt** (`recipes.receipt`): `receipt_version`, `run_id`, `timestamp`,
  `data_mode`, `anonymity`, `effective_k`, `ci_level`, `spec_hash`, the
  canonical `spec`, `participating_nodes`, `provenance`, pooled `results`,
  `deduplication`, `notes`. Rerunning `spec` reproduces `spec_hash`.
- **SVG**: the card's chart re-rendered from the stored result, with the
  anonymity line in `<desc>` and as a `<text class="anonymity">` element.

F8, F11 and F12 need no export code of their own. Their pooled results are
aggregates by construction: a forest plot's per-site n, mean and SD (each
over at least k patients), Kaplan-Meier interval counts (each event count 0
or ≥ k, each at-risk count ≥ k), and model coefficients and fit statistics.
They flatten into the same CSV keys (for example `random.estimate`,
`strata[0].intervals[3].survival`, `coefficients[1].odds_ratio`). Per-source
figures, including the per-source forest and Kaplan-Meier partials, are not
exported. A logistic model's per-round `next_beta` never reaches a stored
result.

The UI puts the links inside a `<details>` panel that first states that the
files contain aggregate, k-anonymised statistics only; no script is needed.

## Synthetic data and test cohorts

With no nodes configured (`ANALYSE_NODES` and `ANALYSE_TRANSPORT_SECRET`
unset) the web surface runs the real node and coordinator code over a
generated federation (`app/testing/synth.py`: 3 sources, 400 patients, seed 0)
and labels every answer and export "SYNTHETIC". Synthetic patients carry
birth year and month, sex, an all-allowing consent block and a federation
token, with every eighth patient present in all three sources so
deduplication has an overlap to find. Identifiers are `TEST-P…`, which the
identifier scanner (`app/testing/scanner.py`) flags on sight.

For end-to-end tests against real CDRs, `sim.pdhc` provides
`sim generate-analysis-cohort` (one PlanDefinition, evenly spread care-plan
starts, 50–100 % completeness, consent flags, optional travelling patients
across two CDRs via `--travel-fraction` and `--second-cdr`). See the sim.pdhc
user manual.

## Authentication (app/auth.py)

- `has_analysis_access(blob)` = `is_su_admin` OR (`user_type ==
  "professional"` AND `"analysis"` in the session phases).
- One `before_request` loader: public paths (`/auth/*`, `/healthz`,
  `/api/v1/health`, `/static/*`) → service key (`KNOWN_SERVICES`) →
  `AUTH_MODE=off` development blob → SSO bearer **re-validated on every
  request** against sso.pdhc → `has_analysis_access`.
- Service callers get a machine blob with no clinical roles, so they reach
  only the federated `/api/v1/*` endpoints.
- Web login: `/auth/login` → sso.pdhc with an anti-CSRF `state` →
  `/auth/callback` → session; `/auth/logout` clears and revokes.

## Gateway-facing endpoints and the cohort engine

- `app/analyse/callers.py` decides which authenticated service may call which
  endpoint: `PATIENT_DATA_CALLERS` (`/api/v1/canonical/<table>`,
  `/api/v1/openehr/*`, `/api/v1/observations`) and `AGGREGATE_CALLERS`
  (`/api/v1/stats`). Both contain `gateway.pdhc`.
- The patient-data endpoints require a declared `X-Access-Purpose`
  (`research`, `statistics`, `quality_registry`; `research` also needs
  `X-Research-Project-Guids`), forwarded to every CDR's consent gate
  (`app/analyse/purpose.py`).
- The cohort engine (`app/routes/researcher.py`) resolves a JSON predicate
  across the CDRs (`app/analyse/federation.py::fanout`), passes members through
  eps.pdhc's analysis filter (fails closed with 503) and serves aggregate
  views. Row-level legacy endpoints are off by default.

## Data model (app/models)

| Table | Contents |
|---|---|
| `users` | Local mirror of SSO callers; `flask create-su` bootstrap |
| `cohort` | Persisted researcher cohort definitions |
| `analyse_audit` | Access log: one row per read, run (`analysis_run`) and export (`analysis_export`), with `spec_hash` and a payload snapshot; counts suppressed |
| `disclosure_outbox` | Research-export disclosures waiting for record.pdhc |
| `analysis_run` | Phase 4: finalised aggregate results kept 24 h for export |

`JSONB` is real JSONB on PostgreSQL and plain JSON on SQLite (tests). Alembic
head: `0004_analysis_run`.

## Configuration

Variable names only; values live in the host's `.env` (see
`analyse_app/.env.example`): `AUTH_MODE`, `SSO_*`, `SECRET_KEY`,
`DATABASE_URL`, `GATEWAY_PDHC_SERVICE_KEY`, `ANALYSE_PDHC_SERVICE_KEY`,
`EPS_BASE_URL` / `EPS_API_KEY`, `CDR_ENDPOINTS`, `CDR_FANOUT_TIMEOUT`,
`ANALYSE_NODES`, `ANALYSE_TRANSPORT_SECRET`, `ANALYSE_PROJECT_ID`,
`ANALYSE_PROJECT_KEY_<PROJECT>`.

## Running and testing

- Local container: copy `analyse_app/.env.example` to `analyse_app/.env`, fill
  the secrets, run `./start.sh`. Migrations run in the container entrypoint.
- Tests (offline, hermetic): see `readme.md`. On 2026-12-30: 1011 passed,
  20 skipped.

## Ports

All ports bind to `127.0.0.1`; external traffic arrives through the reverse
proxy.

| Port | Service |
|---|---|
| 9110 | Flask application (gunicorn) |
| 9111 | PostgreSQL |

## Open points

- Resolved 2026-12-30: `statistics` needs `quality_followup` only (see
  Consent, fail-closed).
- Phase 5a (F8, F11, F12 engine) is on `main`. Phase 5b (form, answer view,
  charts, exports, manuals) is on branch `feat/analyse-phase5b-ui-and-docs`:
  not merged and not deployed. A node policy that omits `permitted_analyses`
  permits every analysis type, so it would permit the three new types once
  deployed; an operator who wants otherwise must list the permitted types.
- F11 resolution (found in Phase 5b testing, needs a decision): rule 2
  (0 or ≥ k events per interval) often forces many doublings, because the
  interval just before the tail is cut tends to hold 1..k−1 events. The
  coordinator then re-bins every node to the widest grid, so one such source
  can reduce the pooled curve to one or two steps. One option is to truncate
  the tail at that interval instead of widening the grid. That is an engine
  change and is not made here.
- F12 categorical predictors: the form offers numeric and 0/1 predictors
  only. Dummy coding of a category such as sex is not available, because a
  variable cannot recode values today.
- The synthetic federation (no nodes configured) has no coded 0/1 answers,
  so the form cannot ask F11 or a logistic F12 there. The Phase 5b tests use
  their own synthetic population with coded answers.
- F13 in the plan mentions a `record.pdhc` disclosure id in the receipt. The
  receipt does not carry one yet: aggregate exports are logged in
  `analyse_audit` but are not sent to record.pdhc as disclosures. Unverified
  whether aggregate exports need one.
- The plan mentions PNG chart download; only SVG is offered.
- Node policy changes on the server (node_cdr2, node_cdr3, cdrnorrland) are an
  operator step and are not part of this repository change.

## Clinical Note Exclusion & Derived Coded Signals (T-0022, T-0023)

- **Fail-closed free-text exclusion (T-0022):** `analyse_app/app/analyse/clinical_note.py` (`may_be_clinical_note`) drops any FHIR `Observation` carrying a Clinical Note marker (concept GUID `00000000-0000-4000-8000-00000000c101`, LOINC `34109-9`, or category `clinical-note`, case-insensitive) across all six patient-level and node surfaces: `observations_search.py`, `canonical.py`, `openehr.py`, `federation.py` (`concat_series`), `measure_counts.py`, and `node/reader.py` (`tests/test_clinical_note_guard_t0022.py`).
- **Derived coded signals (T-0023):** Structured coded signals extracted inside `cdr1` (`00000000-0000-4000-8000-00000000c201`–`c206`, `valueBoolean` and `valueCodeableConcept`, zero free text) mirror to `cdr2` as ordinary pseudonymised observations and are automatically discoverable for `k`-anonymous federated analyses (F1–F13).
