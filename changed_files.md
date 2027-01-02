# changed_files.md — analyse.pdhc (append-only, Rule 17)

## 2026-08-07 — #538 scaffold + #539 port (new service, all files created)

### Bookkeeping / root
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/readme.md
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/progress.md
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/newtask.txt
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/changed_files.md
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/start.sh
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/docs/technical.md
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/docs/user_manual.md

### Container / packaging
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/Dockerfile
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/docker-compose.yml
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/entrypoint.sh
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/wsgi.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/requirements.txt
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/.env.example
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/.dockerignore
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/.gitignore

### App package
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/__init__.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/extensions.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/version.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/auth.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/models/__init__.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/models/audit.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/services/__init__.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/services/audit.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/services/ips_client.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/services/role_guards.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/services/session_headers.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/analyse/__init__.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/analyse/federation.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/analyse/aggregations.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/analyse/cohort.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/analyse/observations_search.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/analyse/stats.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/analyse/canonical.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/analyse/openehr.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/api/__init__.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/api/health.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/routes/__init__.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/routes/auth.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/routes/researcher.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/routes/views.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/templates/researcher_workspace.html

### Migrations
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/migrations/alembic.ini
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/migrations/env.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/migrations/script.py.mako
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/migrations/versions/0001_initial.py

### Tests
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/tests/__init__.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/tests/conftest.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/tests/test_health.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/tests/test_researcher_flow.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/tests/test_analyse_aux.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/tests/test_auth_gate.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/tests/test_sso_web.py
2026-08-07T18:03:33Z docs/cutover_runbook.md — cross-service deploy+cutover runbook (#540/#541/#542/#543/#547/#544)
- analyse.pdhc/docs/technical.md (Port Allocation section)

## 2026-09-02T15:05:46Z — #578 Stage 1: org-scoped clinical patient list (choose patient)
- analyse_app/app/services/patient_directory.py (new) — ips clinic-patients + demographics
- analyse_app/app/analyse/patient_list.py (new) — org-scoped, CDR-enriched, spärr-aware list
- analyse_app/app/routes/clinical.py (new) — GET /api/cdrs, GET /api/patients
- analyse_app/app/services/role_guards.py — clinical_required (care roles + admin)
- analyse_app/app/routes/views.py — landing→choose_patient; /researcher for the workspace
- analyse_app/app/__init__.py — register clinical_bp
- analyse_app/app/templates/choose_patient.html (new) — nav + CDR selector + patient table
- analyse_app/tests/{test_patient_list,test_clinical_api}.py (new); test_sso_web.py updated

## 2026-09-03T00:00:00Z — #579 Stage 2: per-patient dashboard + spärr enforcement + admin log
- analyse_app/app/analyse/patient_detail.py (new) — per-patient series assembler, spärr enforced on data
- analyse_app/app/routes/clinical.py — GET /api/patient/<guid>, GET /api/admin/sparr-log; audit exposure/hidden
- analyse_app/app/routes/views.py — /patient/<guid> shell, /admin/sparr-log (admin_required)
- analyse_app/app/templates/patient_detail.html (new) — demographics, spärr banner, CDR picker, per-series sparklines
- analyse_app/app/templates/sparr_log.html (new) — admin oversight over sparr_lift_exposure/sparr_hidden
- analyse_app/app/templates/choose_patient.html — Spärrlogg nav link
- analyse_app/tests/test_patient_detail.py (new); test_clinical_api.py extended (patient + admin-log + exposure-logged)

## 2026-09-03T07:00:00Z — #579 item-3: live-shape verification + fixes
- analyse_app/app/routes/clinical.py — _bearer() now reads session["sso_token"] (ips rejects service key)
- analyse_app/app/services/patient_directory.py — _name_of handles flat family_name/given_name (ips clinics/patients)
- analyse_app/app/analyse/patient_detail.py — series keyed by plan.pdhc Concept guid (coding[1]); per-clinic spärr via meta.security org_guid (replaces coarse hide); admin break-glass exposes+logs exposed_orgs
- analyse_app/app/templates/patient_detail.html — banner reflects partial hide / exposure / block-present / ips-unavailable
- analyse_app/tests/test_patient_detail.py — rewritten for per-clinic model + concept-guid grouping
- analyse_app/tests/test_clinical_api.py — _obsc carries concept coding + org; exposure test uses a clinic block
- analyse_app/tests/test_patient_directory.py (new) — locks verified ips flat + FHIR name shapes

## 2026-09-03T08:00:00Z — #579 item-3 (2): spärr via /blocks/check (fail-open fix)
- analyse_app/app/services/ips_client.py — check_source_blocked + patient_has_block (relationship-free)
- analyse_app/app/analyse/patient_detail.py — block_check(org) callable; per-producing-org filter; drop /blocks-list use
- analyse_app/app/routes/clinical.py — _source_block_check memoised; list badge via patient_has_block (metadata)
- analyse_app/app/templates/patient_detail.html — drop dead "unavailable" banner branch
- analyse_app/tests/test_patient_detail.py — block_check model; add fail-safe-on-None test
- analyse_app/tests/test_clinical_api.py — exposure test patches check_source_blocked
- analyse_app/tests/test_ips_blocks.py (new) — lock /blocks/check + /blocks/metadata contract

## 2026-09-03T06:43:00Z — #579 item 5: reform DEPLOYED to analyse.pdhc
- analyse_app/app/version.py — 0.1.0-scaffold -> 0.2.0-reform (deploy marker)
- SERVER: new release /usr/local/www/analyse.pdhc/releases/2026-09-03T06-42-49Z
  (rsync of HEAD analyse_app/, .env preserved, docker-compose up -d --build,
  image analyse_pdhc-app rebuilt, /healthz=0.2.0-reform). Predeploy backup in
  ~/backups/predeploy/analyse.pdhc/.

## 2026-09-23 — #644 AN-1: analysis spec
- analyse_app/app/spec/models.py (new) — Pydantic models, platform purpose enum
- analyse_app/app/spec/digest.py (new) — canonicalisation, spec_hash, provenance
- analyse_app/app/spec/schema.py (new) — JSON Schema generated from the models
- analyse_app/app/spec/__init__.py (new)
- analyse_app/app/cli.py — `flask spec-schema` regeneration command
- analyse_app/app/__init__.py — register the spec CLI
- analyse_app/requirements.txt — pydantic>=2.7
- analyse_app/tests/test_spec.py (new, 32)
- docs/analyse/analysis-spec-v1.schema.json (new, generated artefact)

## 2026-09-23 — #645 AN-2: privacy layer
- analyse_app/app/privacy/projection.py (new) — constructive allowlist projection
- analyse_app/app/privacy/pseudonym.py (new) — per-project HMAC pseudonyms, ProjectKey
- analyse_app/app/privacy/coarsen.py (new) — day offsets, age bands, calendar grain
- analyse_app/app/privacy/__init__.py (new)
- analyse_app/tests/test_privacy.py (new, 57)

## 2026-09-23 — #646 AN-3: disclosure control
- analyse_app/app/privacy/disclosure.py (new) — k_min policy, primary+secondary suppression, safe summaries, differencing guard
- analyse_app/app/privacy/__init__.py — export disclosure
- analyse_app/tests/test_disclosure.py (new, 64 incl. 40 property tests)

## 2026-09-23 — #647 AN-4: engine part 1
- analyse_app/app/engine/base.py (new) — Partial/Result, the three-function contract
- analyse_app/app/engine/sketch.py (new) — t-digest + protect() against singleton centroids
- analyse_app/app/engine/describe.py (new)
- analyse_app/app/engine/histogram.py (new)
- analyse_app/app/engine/frequency.py (new)
- analyse_app/app/engine/correlation.py (new)
- analyse_app/app/engine/__init__.py (new) — REGISTRY
- analyse_app/requirements.txt — scipy>=1.14
- analyse_app/tests/test_engine.py (new, 30)
- docs/analyse/decisions/0008-no-dataframe-engine-yet.md (new)

## 2026-09-23 — #648 AN-5: node service
- analyse_app/app/node/policy.py (new) — NodePolicy, owned by the CDR's organisation
- analyse_app/app/node/reader.py (new) — read client, declares purpose, fails closed
- analyse_app/app/node/runner.py (new) — the ordered execution path
- analyse_app/app/node/__init__.py (new)
- analyse_app/requirements.txt — PyYAML
- analyse_app/tests/test_node.py (new, 22)

## 2026-09-23 — #650 AN-7: test harness + identifier gate
- analyse_app/app/testing/scanner.py (new) — identifier scanner
- analyse_app/app/testing/__init__.py (new)
- analyse_app/scripts/gate.sh (new) — runs the suite then scans its output; exit 1 on a hit
- analyse_app/tests/test_harness.py (new, 47)

## 2026-09-23 — #651 AN-8 coordinator, #649 AN-6 CLI
- analyse_app/app/coordinator/signing.py (new) — HMAC over the canonical form
- analyse_app/app/coordinator/merge.py (new) — fan-in, degradation, pooling rules
- analyse_app/app/coordinator/__init__.py (new)
- analyse_app/app/cli_analyse.py (new) — spec-validate / spec-canonical / spec-run / sources-list
- analyse_app/app/__init__.py — register the analyse CLI
- analyse_app/tests/test_coordinator.py (new, 13)
- analyse_app/tests/test_cli_analyse.py (new, 12)

## 2026-09-23 — #652 AN-9: engine part 2
- analyse_app/app/engine/compare_groups.py (new)
- analyse_app/app/engine/over_time.py (new)
- analyse_app/app/engine/completeness.py (new)
- analyse_app/app/engine/__init__.py — registry extended to 7 kinds
- analyse_app/tests/test_engine2.py (new, 20)

## 2026-09-23 — #654 AN-11: audit and node policy files
- analyse_app/app/models/audit.py — spec_hash column
- analyse_app/migrations/versions/0002_audit_spec_hash.py (new)
- analyse_app/app/services/run_audit.py (new) — dual log, suppressed counts
- analyse_app/tests/test_run_audit.py (new, 10)
- docs/analyse/node-policy.md (new) — the operator's reference

## 2026-09-23 — #653 AN-10: synthetic multi-source environment
- analyse_app/app/testing/synth.py (new) — N sources through the real node + coordinator path
- analyse_app/app/testing/__init__.py — export synth
- analyse_app/app/cli_analyse.py — `flask synth`
- analyse_app/tests/test_synth.py (new, 12)

## 2026-09-23 — Phase 3 (#655 AN-12, #656 AN-13, #657 AN-14, #658 AN-15)
- analyse_app/app/ui/palette.py (new) — Okabe-Ito, colour never alone
- analyse_app/app/ui/charts.py (new) — inline SVG, server-rendered
- analyse_app/app/ui/questions.py (new) — question cards, method derived
- analyse_app/app/ui/sentences.py (new) — templated summaries, sv/en
- analyse_app/app/ui/i18n.py (new) — Swedish default
- analyse_app/app/ui/recipes.py (new) — recipes, CSV export, provenance rows
- analyse_app/app/ui/__init__.py (new)
- analyse_app/tests/test_ui.py (new, 35)
- docs/analyse/usability-test.md (new) — the walkthrough, NOT YET RUN
- docs/analyse/decisions/0009-server-rendered-frontend.md (new)

## 2026-09-23 — Phase 4 (#659 AN-16, #660 AN-17, #661 AN-18)
- analyse_app/app/engine/regression.py (new) — linear, Kaplan-Meier, federated exactly
- analyse_app/app/engine/__init__.py — registry
- analyse_app/app/privacy/linkage.py (new) — keyed_hash, gated, counting only
- analyse_app/app/privacy/disclosure.py — DifferencingGuard hardened
- analyse_app/tests/test_phase4.py (new, 21)
- analyse_app/tests/test_disclosure.py — updated for the advisory default
- docs/analyse/decisions/0010-keyed-hash-linkage.md (new)

## AN-12 (#684) — coordinator↔node transport, 2026-09-23
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/transport/__init__.py (new)
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/transport/envelope.py (new)
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/transport/client.py (new)
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/coordinator/dispatch.py (new)
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/coordinator/__init__.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/node/service.py (new)
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/node/cohort_source.py (new)
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/routes/node_api.py (new)
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/__init__.py (role config + role-gated blueprint)
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/auth.py (node path outside the SSO gate; envelope is the auth)
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/cli_analyse.py (spec-run uses the real fan-out; --project)
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/.env.example
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/tests/nodeserver.py (new)
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/tests/test_transport.py (new)
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/tests/test_transport_e2e.py (new)
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/tests/test_node_api.py (new)
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/tests/test_cli_analyse.py (spec-run tests follow the real fan-out)
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/docs/analyse/decisions/0011-sealed-wire-between-coordinator-and-node.md (new)

## AN-13 (#696) — cohort criteria at the node, 2026-09-23
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/node/cohort_criteria.py (new)
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/node/runner.py (step 6b)
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/node/__init__.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/testing/synth.py (rows carry `concept`)
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/tests/test_cohort_criteria.py (new)
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/tests/{test_node,test_cli_analyse,test_node_api,test_transport_e2e}.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/docs/analyse/decisions/0011-sealed-wire-between-coordinator-and-node.md

## #687 — keyed_hash retired, 2026-09-24
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/spec/models.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/privacy/linkage.py (DELETED)
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/tests/test_phase4.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/docs/analyse/analysis-spec-v1.schema.json (regenerated)
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/docs/analyse/decisions/0010-keyed-hash-linkage.md (RETIRED)

## 2026-09-30 — #723 disclosure fix, #724 walkthrough specs
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/privacy/disclosure.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/tests/test_disclosure.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/docs/walkthrough_688/README.md
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/docs/walkthrough_688/01_suppression.json
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/docs/walkthrough_688/02_suppression_total.json

## 2026-10-01 — #727 part 1: narrow monitor.pdhc to /api/v1/stats
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/analyse/callers.py — NEW. Single source for the caller allowlists: PATIENT_DATA_CALLERS (gateway only) vs AGGREGATE_CALLERS (gateway + monitor), plus caller_check(). Records why monitor.pdhc is a test identity and why removal waits while narrowing does not.
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/analyse/canonical.py — allowlist literal replaced by caller_check(blob, PATIENT_DATA_CALLERS).
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/analyse/openehr.py — same, via _auth_ok.
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/analyse/observations_search.py — same.
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/analyse/stats.py — same, but AGGREGATE_CALLERS: monitor.pdhc keeps this one endpoint.
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/tests/test_caller_allowlist.py — NEW, 7 tests. The allowlist had none before.
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/auth.py — KNOWN_SERVICES comment records monitor.pdhc as a non-service test identity and points at callers.py for what it may reach.
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/__init__.py — same note at the config site.
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/.env.example — MONITOR_PDHC_SERVICE_KEY marked as a test identity, leave unset unless a harness needs it.
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/docs/technical.md — new "Caller allowlists" section + diagram annotation; KNOWN_SERVICES bullet now says it decides who authenticates, not what they may read.

## 2026-10-01 — #727 part 2: remove monitor.pdhc from analyse entirely
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/auth.py — monitor.pdhc dropped from KNOWN_SERVICES; comment records why it existed, why it went, and where to put a future monitoring identity (AGGREGATE_CALLERS only).
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/__init__.py — MONITOR_PDHC_SERVICE_KEY no longer read into config; the env var is inert wherever still set.
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/.env.example — variable removed, with a note to unset it on any host that still has it.
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/analyse/callers.py — AGGREGATE_CALLERS is now PATIENT_DATA_CALLERS | frozenset(), making the superset relation structural rather than conventional.
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/tests/test_caller_allowlist.py — rewritten, 8 tests. Asserts the refusal comes from the auth layer, not the route allowlist, and that the config key is absent.
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/docs/technical.md — allowlist table, KNOWN_SERVICES bullet and architecture diagram updated.
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/readme.md — /api/v1/stats no longer lists monitor.pdhc as a caller.
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/analyse/purpose.py — docstring no longer lists monitor.pdhc as a current caller.
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/docs/cutover_runbook.md — step 2 asked the operator to set MONITOR_PDHC_SERVICE_KEY, which would have re-introduced the variable on the next cutover. Now two keys, with an explicit do-not-set.

## 2026-10-01 — #719 item 1: wire IPS_API_KEY from the environment
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/__init__.py — app.config.setdefault("IPS_API_KEY", os.environ.get(...)). It was read from config in two places and never put there.
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/.env.example — IPS_API_KEY documented: how to mint it, that ips reads only Authorization: ApiKey, that scopes are not enforced, that the gate fails closed without it, and that .env lives in the release dir.
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/tests/test_env_is_wired.py — NEW, 2 tests. The targeted regression plus the general rule that every documented-and-read env var reaches config (14 keys). Both verified to fail against a reverted fix.

## 2026-10-02 — #688: researcher landing rebuilt
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/routes/researcher.py — NEW GET /api/inventory: per-CDR counts, unpooled, with unreachable sources named rather than dropped or zeroed.
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/routes/views.py — COHORT_STARTERS defined server-side so the tests can validate each against CohortFilter.from_dict; passed to the template.
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/templates/researcher_workspace.html — rewritten: availability table first, question-shaped starters, documented predicate keys, degraded-sources warning, capability summary.
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/tests/test_inventory.py — NEW, 5 tests.
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/tests/test_ui.py — 5 landing tests.
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/analyse/federation.py — NON_FEDERATED_CDRS: cdr1 named with its reason, marked descriptive not enforcing (#734).
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/analyse/cohort.py — docstring example no longer suggests cdr1.
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/routes/researcher.py — /api/inventory returns `excluded`.
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/templates/researcher_workspace.html — excluded sources rendered greyed with reason.

## 2026-10-06 — #733 concept fanout
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/routes/researcher.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/tests/test_inventory.py

## 2026-10-07 — #758 concept display names
- analyse_app/app/analyse/concept_display.py (new)
- analyse_app/app/__init__.py (PLAN_BASE_URL into config)
- analyse_app/app/routes/researcher.py (fill_displays on the merged list)
- analyse_app/tests/test_concept_display.py (new)
/Users/martiningvar/T7_sidewinder/analyse.pdhc/deploy/smoke_siblings.py
- 2026-10-13 analyse_app/app/__init__.py — #816: SESSION_COOKIE_SECURE/HTTPONLY/SAMESITE
- 2026-10-13 analyse_app/app/templates/researcher_workspace.html — observations column read the legacy health_observations key the API no longer emits (#756 fixed the backend only)
- 2026-10-14 analyse_app/app/services/ips_client.py — #825: search_patients(); _service_headers() so registry AND consent calls authenticate with ApiKey (ips ignores X-Service-Key)
- 2026-10-14 analyse_app/app/routes/researcher.py — #825: the demographic predicate resolves against ips, 503 fail-closed
- 2026-10-14 analyse_app/tests/test_cohort_resolves_against_ips.py (NEW)
- 2026-10-14 analyse_app/tests/conftest.py — the ips fake gained search_patients + an ips_patients fixture

## 2026-10-14 — #825 cohort resolution against ips + the missing spärr check
- analyse_app/app/routes/researcher.py  (#825: Patient predicate -> ips; COHORT_PURPOSE=statistics; NEW _apply_sparr)
- analyse_app/app/services/ips_client.py (#825: search_patients; service-key headers on all three ips calls)
- analyse_app/tests/conftest.py          (fake ips gained search_patients + patient_has_block)
- analyse_app/tests/test_cohort_resolves_against_ips.py (NEW)

## 2026-10-14 — #823 + #824 the node's read path
- analyse_app/app/node/reader.py        (#823: GET /api/v1/fhir/Observation, batching, truncation + allowlist guards, Bundle->row mapping)
- analyse_app/app/node/runner.py        (#824: step 5a coarsen, before projection; over_time note reworded)
- analyse_app/app/node/cohort_source.py (#823: the stale endpoint claim corrected)
- analyse_app/app/privacy/coarsen.py    (#824: index_events + coarsen_rows)
- analyse_app/app/privacy/__init__.py   (exports)
- analyse_app/app/testing/synth.py      (#824: the harness now carries real dates, from a separate RNG stream)
- analyse_app/tests/test_node.py        (repointed the three mocked-verb tests; 3 new classes)
- analyse_app/tests/test_node_coarsen.py (NEW)
- analyse_app/tests/test_analysis_surface.py (#725 notes no longer rely on an undated fixture; + the positive trend test)
- analyse_app/app/node/runner.py        (#806 run findings: the undated note carries no count; an empty result names the gate; excluded["consent"] -> ["not_returned"])
- analyse_app/tests/test_node.py        (the withholding test follows the rename)

## 2026-10-15 — #826 batch the patient allowlist
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/node/reader.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/tests/test_node.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/node/__init__.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/tests/test_node_batch_splitting.py
/Users/martiningvar/T7_sidewinder/analyse.pdhc/.env.example  (#830: created; the file did not exist, Rule 23)

## #807 — node topology deployment plan (2026-10-19)

- /Users/martiningvar/T7_sidewinder/analyse.pdhc/docs/analyse/807_node_topology_plan.md (new)

## #931 — analyse reads plan.pdhc with its own service key (2026-11-16)
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/analyse/concept_display.py — plan_read_headers() (from the environment: lookups run on a thread pool); lookup_display sends it
- .env.example; /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/tests/test_plan_read_key_931.py (NEW)

## 2026-11-18 — cohort preview (deployed)
- analyse_app/app/analyse/measure_counts.py (new)
- analyse_app/app/routes/researcher.py
- analyse_app/app/templates/researcher_workspace.html
- analyse_app/tests/test_cohort_preview.py

## 2026-11-18 — member scoping (deployed)
- analyse_app/app/routes/researcher.py
- analyse_app/tests/test_cohort_member_scoping.py (new)
- analyse_app/tests/test_researcher_flow.py

## 2026-11-21 — #1022 EPS rename phase 3: EPS_* first, IPS_* as fallback
- analyse_app/app/eps_env.py (new) — the one reader of EPS_/IPS_ BASE_URL and API_KEY
- analyse_app/app/__init__.py — IPS_BASE_URL / IPS_API_KEY config keys via eps_env
- analyse_app/app/services/ips_client.py — env fallback via eps_env
- analyse_app/app/routes/researcher.py — Patient predicate source label "eps.pdhc"; 503 texts name eps.pdhc
- analyse_app/app/node/reader.py, analyse_app/app/node/service.py — unset messages name EPS_* first
- deploy/verify_federation.py, deploy/verify_gates.py — via eps_env, still KeyError when neither is set
- .env.example, analyse_app/.env.example — EPS_*; IPS_* marked deprecated fallback
- docs/technical.md, readme.md
- analyse_app/tests/test_eps_env.py (new)

## 2026-11-26 — #1058 disclosures to record.pdhc
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/disclosure.py (new)
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/models/disclosure.py (new)
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/models/__init__.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/routes/researcher.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/app/__init__.py
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/migrations/versions/0003_disclosure_outbox.py (new)
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/tests/test_disclosure_1058.py (new)
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/.env.example
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/analyse_app/.env.example
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/progress.md
- /Users/martiningvar/T7_sidewinder/analyse.pdhc/changed_files.md

- 2026-12-04 #1028 (phase 4 of #1015): EPS_* only - the IPS_* environment fallback is removed; fallback tests flipped to "never read"; .env.example note
- 2026-12-24 cdr1 out of group figures, pseudonymised cdr2 out of named-patient lookups, node cohort asked from the CDR: app/analyse/{federation,stats,canonical,openehr,observations_search}.py, app/node/{cohort_source,reader,service}.py, app/routes/researcher.py, app/__init__.py, .env.example, tests
- 2026-12-24 app/coordinator/merge.py: per-source figures pass the disclosure rules; exposed small sources are left out. tests/test_small_sources.py

- 2026-12-24 time trends count patients, not measurements: `analyse_app/app/engine/over_time.py` (one value per patient and period, `drop_exposed`, `unit`), `analyse_app/app/node/frame.py` (`series` names the patient), `analyse_app/app/coordinator/merge.py`, `analyse_app/app/routes/analysis.py` (the curve is drawn; it asked for a field the engine never produced), tests test_engine2, test_small_sources, test_frame, test_analysis_surface.

- 2026-12-26: analyse_app/app/{__init__,cli_analyse}.py, app/coordinator/{__init__,dispatch}.py, app/routes/analysis.py, app/services/run_audit.py, app/templates/analysis_result.html, .env.example, tests/test_live_page.py (live web page; deployed)

2026-12-27 question form:
- analyse_app/app/node/reader.py
- analyse_app/app/node/runner.py
- analyse_app/app/routes/analysis.py
- analyse_app/app/routes/views.py
- analyse_app/app/services/role_guards.py
- analyse_app/app/services/run_audit.py
- analyse_app/app/spec/digest.py
- analyse_app/app/spec/models.py
- analyse_app/app/templates/analysis_workspace.html
- analyse_app/app/testing/synth.py
- analyse_app/tests/test_live_page.py
- docs/user_manual.md
- progress.md
- analyse_app/app/analyse/choices.py
- analyse_app/app/node/selection.py
- analyse_app/app/templates/_analysis_style.html
- analyse_app/app/templates/analysis_answer.html
- analyse_app/app/templates/analysis_question.html
- analyse_app/tests/test_question_form.py

2026-12-30 T-0022 Clinical Notes never leave analyse.pdhc (NOT deployed):
- analyse_app/app/analyse/clinical_note.py (new)
- analyse_app/app/analyse/observations_search.py
- analyse_app/app/analyse/canonical.py
- analyse_app/app/analyse/openehr.py
- analyse_app/app/analyse/federation.py
- analyse_app/app/analyse/measure_counts.py
- analyse_app/app/node/reader.py
- analyse_app/tests/test_clinical_note_guard_t0022.py (new)
- changed_files.md

2027-01-02 T-0040 concept GUID and k-safe reading counts in the question form (NOT deployed):
- analyse_app/app/analyse/choices.py
- analyse_app/app/templates/analysis_question.html
- analyse_app/tests/test_dropdown_guid_counts_t0040.py (new)
- docs/user_manual.md
- docs/technical.md
- changed_files.md

2027-01-02 T-0042 researcher workspace: Demographics card, all material by default (NOT deployed):
- analyse_app/app/templates/researcher_workspace.html
- analyse_app/app/routes/views.py
- analyse_app/tests/test_researcher_workspace_ux_t0042.py (new)
- analyse_app/tests/test_ui.py
- docs/user_manual.md
- changed_files.md

2027-01-02 T-0043 question form: two roads, only the fields the question needs (NOT deployed):
- analyse_app/app/analyse/choices.py
- analyse_app/app/node/cohort_criteria.py
- analyse_app/app/routes/analysis.py
- analyse_app/app/spec/models.py
- analyse_app/app/templates/_analysis_style.html
- analyse_app/app/templates/analysis_answer.html
- analyse_app/app/templates/analysis_question.html
- analyse_app/tests/test_analysis_two_roads_t0043.py (new)
- analyse_app/tests/test_phase4_ui_and_export.py
- analyse_app/tests/test_phase5_ui_and_export.py
- docs/user_manual.md
- changed_files.md

2027-01-02 T-0044 compare a measurement by answer, sex or age limit (NOT deployed; app and all nodes TOGETHER):
- analyse_app/app/analyse/choices.py
- analyse_app/app/coordinator/merge.py
- analyse_app/app/engine/compare_groups.py
- analyse_app/app/node/runner.py
- analyse_app/app/privacy/disclosure.py
- analyse_app/app/routes/analysis.py
- analyse_app/app/spec/models.py
- analyse_app/app/templates/analysis_question.html
- analyse_app/app/ui/sentences.py
- analyse_app/tests/test_compare_by_choice_t0044.py (new)
- analyse_app/tests/test_analysis_two_roads_t0043.py
- docs/analyse/analysis-spec-v1.schema.json
- docs/technical.md
- docs/user_manual.md
- readme.md
- changed_files.md
