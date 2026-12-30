# Phase 3 — engine upgrades (2026-12-30)

Implements Phase 3 of `pdhc-knowledge/architecture/analyse-renovation-plan.md`
(approved by Martin 2026-12-30). Branch `feat/analyse-phase3-engine`; **not
deployed** and not merged. No node policy on the Mac mini has been changed —
that is Phase 4.

## Spec fields (all optional; defaults keep every existing spec hash)

| Field | Values | Meaning |
|---|---|---|
| `k_min` | integer ≥ 1, default 5 | Anonymity threshold **requested**. Each node applies `effective_k = max(k_min, coordinator request, node policy k_min)`; the coordinator applies the same rule. Never looser than a node's floor. |
| `ci_level` | 0.90 / 0.95 / 0.99, default 0.95 | Level of every interval and band. |
| `filters.age_min` / `age_max` | 0–120 | Age at `filters.reference_date` (default: end of `period`, else today) from `birth_year` + `birth_month`. Birthday = 1st of the birth month; with no month, 1 July. |
| `filters.sex` | list of `female`, `male`, `other`, `unknown` | No recorded sex counts as `unknown`. |
| `filters.consent` | `quality_followup` / `research` | Extra consent flag a patient's own block must allow. Needs a block. |
| `filters.min_completeness` | 0.0–1.0 | Share of the spec's declared observation variables with a value. |
| `linkage: federation_sketch` | | Nodes attach a HyperLogLog sketch; the result carries `deduplication`. |

New analyses: `crosstab` (`row`, `col`) and `paired_change` (`before`,
`after`, optional `improved_when: lower|higher`).

Every merged result carries `metadata.effective_k`, `metadata.ci_level` and
`metadata.anonymity` ("Anonymity threshold: k ≥ 10 · Secondary suppression
active"); `provenance` carries `effective_k` and `ci_level`.

## Disclosure rules added

- **Filters:** a node withholds its figure when any filter, or the patients
  only that filter removes, leaves out 1..effective_k−1 patients.
- **Consent flags (fail-closed):** read only when the spec has filters, uses
  `federation_sketch`, or the node policy sets `local_consent_flags: true`.
  A present block must have `sparr_active` and `opt_out_secondary_use` false
  and the purpose flag true; an unreadable block excludes. An absent block
  keeps the existing ips consent join (the eps fallback). Excluded patients'
  observations are never read.
- **HLL:** a node sends a sketch only for ≥ effective_k tokened patients and
  when 0 or ≥ effective_k patients lack a token. Every overlap figure of
  1..k−1 is hidden, and then so is `n_unique_estimated`.
- **F5:** the band is drawn over each node's P5–P95 of x rounded outward to a
  power-of-ten step (never true min/max); no range below k values.
- **F6:** primary + secondary suppression, margins below k hidden, and χ² /
  Cramér's V withheld whenever a cell is hidden.
- **F10:** direction counts (up/down/unchanged) all hidden when any is 1..k−1.

## Open points (unverified / need a decision)

1. **`statistics` purpose → consent flags — RESOLVED (Martin, 2026-12-30).**
   Quality follow-up includes statistics (Statistical Process Control theory;
   quality follow-up under the Swedish Patient Data Act, PDL), so
   `statistics` needs only `quality_followup` — the same flag as
   `quality_registry`. `research` still needs `research`. Until this decision
   the node required both flags, fail-closed. Implemented in
   `app/node/selection.py::PURPOSE_CONSENT_FLAGS` on branch
   `feat/analyse-phase5a-engine`.
2. **FHIR shape of the v1.0 fields (VERIFIED against `cdr.pdhc` `c111a4d`):**
   `birthDate` (`YYYY-MM`), `urn:pdhc:fhir:extension:federation-token`
   (`valueString`), and `urn:pdhc:fhir:extension:consent-flags` (FHIR R5
   complex extension with 6 sub-extensions) are parsed directly by
   `app/node/reader.py`, with fallback support for top-level keys and JSON
   `valueString` extensions.
3. The HLL sketch is attached once per node run (the cohort), not per
   partial; per-analysis missingness is not deduplicated.
4. `min_completeness` is measured against the spec's declared variables, not
   yet against a PlanDefinition's expected cadence.
