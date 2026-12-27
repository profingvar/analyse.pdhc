# analyse.pdhc — progress

## Status: SCAFFOLD + PORT COMPLETE (local), NOT deployed. #538 + #539.

Built 2026-08-07. Greenfield containerised service scaffolded from the
cd-assist.pdhc/cd_assist_app template; group/population engine ported from
dashboard.pdhc. Local tests green; server deploy + cutover tickets (#540/#541/
#543) are separate and operator-handled.

## 1.a Scaffold (#538) — DONE
- Containerised shape copied from `cd-assist.pdhc/cd_assist_app`: Dockerfile,
  docker-compose.yml (`analyse_pdhc_app`/`analyse_pdhc_db`, 127.0.0.1:9110/9111,
  volume `analyse_pdhc_pgdata`, project pin `analyse_pdhc`), entrypoint.sh
  (`flask db upgrade` → gunicorn on 0.0.0.0:9110 published loopback-only),
  wsgi.py, requirements.txt, .env.example, .dockerignore/.gitignore,
  migrations/ scaffold, `start.sh` (CLAUDE.md §6/§8 contract, own-ports-only).
- `app/extensions.py` (db/migrate + dialect-aware JSONB), `app/version.py`.
- Health at BOTH `/healthz` and `/api/v1/health` — canonical §10 shape
  (status/database/service/version, HTTP 503 on degraded, CORS to www.pdhc.se).

## 1.b Auth gate (analysis-phase) — DONE
- `app/auth.py` mirrors dashboard.pdhc/app/auth.py but is **analysis-phase
  only** (no care-delivery split): `has_analysis_access(blob)` = SU admin OR
  (professional AND 'analysis' in session_phases, dual-read effective_phases).
- Global `install_request_loader` before_request: service-key → dev-SU (off) →
  SSO bearer re-validation (Rule 11, no blob cache) → `has_analysis_access`.
- Service-key bypass (`KNOWN_SERVICES`): gateway.pdhc + monitor.pdhc, each
  presenting its own key. analyse's OWN outbound identity to CDR2–6 is
  `ANALYSE_PDHC_SERVICE_KEY` (federation fanout: `X-Source-Service: analyse.pdhc`).
- `role_guards.py` (researcher_required/admin_required) ported verbatim.
- SSO web login: **ported dashboard.pdhc/app/routes/auth.py** (`/auth/login|
  callback|logout|logged-out`), already analysis-gated (`has_analysis_access`),
  session token consumed + re-validated by the global loader. `/` researcher
  workspace shell (`routes/views.py` + templates/researcher_workspace.html).
  - DECISION: used dashboard's before_request + routes/auth.py flow (not the
    greenfield cd-assist `api/sso_web.py` decorator flow). Reason: the federated
    service-key endpoints REQUIRE the global before_request to populate
    `g.access_blob.service_source`; a decorator-per-route model would not. This
    is the flow researcher.py was actually written against, so the port is
    faithful. Callback path is `/auth/callback` (set SSO_CALLBACK_URL to match).
- `AUTH_MODE=off` dev-SU blob carries `session_phases:["analysis"]` (Rule 23).

## 1.c Port group/population engine (#539) — DONE
- `app/routes/researcher.py` — cohort engine UI+JSON, ported verbatim except
  `DashboardAudit`→`AnalyseAudit`. Includes `register_export_audit_cli`
  (`flask migrate-export-audit-log`).
- `app/analyse/cohort.py` — cohort predicate builder (verbatim).
- `app/analyse/observations_search.py` (#291), `stats.py`/`canonical.py`/
  `openehr.py` (#292) — federated aux endpoints, service-key gated (verbatim).
- `app/analyse/federation.py` + `aggregations.py` — read core, taken from
  dashboard (source of truth, D5). Only edit: fanout outbound identity
  `DASHBOARD_PDHC_SERVICE_KEY`/`dashboard.pdhc` → `ANALYSE_PDHC_SERVICE_KEY`/
  `analyse.pdhc`.
- `app/services/{audit,ips_client,session_headers}.py` — ported. audit.py →
  `AnalyseAudit` (table `analyse_audit`); ips_client outbound key →
  `ANALYSE_PDHC_SERVICE_KEY`.
- `cdr1_client.py` deliberately NOT ported (care-delivery CDR1 path = cd-assist).

## DB — DONE
- Own Postgres. Tables: `users` (SU bootstrap), `cohort` (ported column-for-
  column from dashboard), `analyse_audit` (ported from `dashboard_audit`,
  renamed). Flask-Migrate wired via `extensions.migrate`.
- Single alembic head: **`0001_initial`** (`flask db heads` → `0001_initial (head)`).
- Migration is Postgres-only (postgresql.JSONB/UUID, server_default NOW()) —
  same proven pattern as dashboard/cd-assist; tests use dialect-aware
  `create_all()` on SQLite.

## Tests — 38 passed (offline)
`cd analyse_app && PYTHONPATH=. .venv/bin/python -m pytest -q` → **38 passed in ~1s**.
- test_health.py (3) — §10 shape at both paths, no-auth.
- test_researcher_flow.py (5) — define/list/histogram-merge/export/scatter,
  `requests.request` patched; consent allow-all (conftest autouse).
- test_analyse_aux.py (12) — stats/canonical/openehr/observations service-key
  gate + merge, `fanout` patched.
- test_auth_gate.py (10) — has_analysis_access unit, service-key 401/403, SSO
  no-bearer redirect, stale-token revalidation redirect, valid-but-no-analysis 403.
- test_sso_web.py (8) — login/callback/logout, gate re-validation, landing shell.
- `py_compile` clean across all modules. venv is Python 3.14.3 (host);
  container is python:3.12-slim.

## Known gaps / assumptions
- NOT deployed to the macmini; NOT git-initialised/committed (operator verifies
  then commits). No other service touched (gateway/CDRs untouched — #540/#541).
- SSO client creds, the three service keys, and CDR2–6 URLs are `.env` blanks
  the operator fills on the server (`.env.example` documents each).
- `top_rules.md` intentionally NOT created (frozen-file rule; none existed).
- The `flask migrate-export-audit-log` CLI is carried over from dashboard for
  parity; there is no analyse-side legacy file log to migrate (harmless no-op).

## newtask.txt = next focus
Deploy (1.c/1.d in readme) + #540 gateway ANALYSE_BASE_URL repoint + #541 CDR
identity flip.

## LIVE CUTOVER — 2026-08-08 (analyse.pdhc deployed + wired)
- SSO: client analyse-pdhc registered in sso .env; callback+origin added to
  ALLOWED_CALLBACK_URLS/ALLOWED_ORIGINS. analyse SSO login works.
- vhost: analyse.pdhc.se (letsencrypt, /healthz 200), nginx sites-available/enabled.
- deploy: /usr/local/www/analyse.pdhc/current, docker-compose analyse_pdhc,
  app 9110 / db 9111, alembic head 0001_initial, /healthz 200 local+public.
- #541: cdr2-5 trust analyse.pdhc (surgical in-place patch — prod behind local
  git, see memory infra_cdr_prod_behind_local_git). analyse federates cdr2-5
  (registry=4). cdr6 (sim-only codebase) deferred + dropped from CDR_ENDPOINTS.
- #540: gateway ANALYSE_BASE_URL=http://host.docker.internal:9110; gateway->analyse
  reachable (200), gateway health 200, cdr1 forwarder intact.
- REMAINING: #543 remove dashboard group-half + dashboard CDR read-identity;
  #547 rebrand dashboard->cd-assist + www cards; deploy #546 nurse fold; #544
  cleanup + commit. dashboard prod likely behind local git too — patch carefully.

## 2026-09-03 — #579 Stage 2 (per-patient dashboard + full spärr + admin log)
Continuation of #578. Built locally, NOT deployed (analyse cutover is
operator-blocked). 54 tests pass.

Delivered:
- **Item 1 — per-patient Dashboard view.** `GET /api/patient/<guid>?cdr_ids=`
  (`app/analyse/patient_detail.py`) fans out one patient-filtered
  `/api/v1/fhir/Observation` per selected CDR, groups into per-concept series
  (code from `code.coding[0]`, value from `valueQuantity`, unit, points sorted
  by date, latest). Page shell `/patient/<guid>` → `patient_detail.html`
  (demographics, CDR picker, per-series inline-SVG sparklines). The list rows
  already linked here.
- **Item 2 — full spärr enforcement + logging.** Non-admin + active block →
  data HIDDEN (empty series, `fanout_mode:"hidden"`, banner), the CDR read is
  short-circuited (no fetch). Admin + active block → break-glass EXPOSURE:
  data returned and an `AnalyseAudit` row is written with
  `event_type=sparr_lift_exposure` + `payload_snapshot.block_guids`. Non-admin
  fail-closed when ips is unreachable. Admin oversight view
  `/admin/sparr-log` (+ `GET /api/admin/sparr-log`, admin_required) surfaces
  sparr_lift_exposure/sparr_hidden/admin_override rows. audit_read is the OUTER
  decorator on the patient route so 403 denials are logged too.
- **Item 4 — admin-list scope DECISION.** Admin list stays data-scoped
  (patients with CDR data in the selected CDRs), NOT "all ips patients". Reason:
  the "choose patient" list is a working entry point; a zero-data patient has
  nothing to open, and an unbounded cross-org roster is a privacy-broad default.
  A specific no-data patient is reachable by direct guid, not by browse.

Remaining in #579 (operator-blocked, cannot close):
- **Item 3 — live-shape verification.** patient_detail/patient_list parse
  tolerantly, but the exact ips `/clinics/<g>/patients` and CDR
  `/fhir/Observation` JSON must be confirmed against the running services once
  analyse is deployed (esp. org_guid location on the FHIR Observation for a
  finer-grained per-clinic spärr filter than today's coarse patient-level hide).
- **Item 5 — deploy/cutover.** SSO client reg, service keys, CDR2–6 URLs,
  vhost analyse.pdhc.se + DNS/TLS. HIGH blast — operator-coordinated.

Note (SQLite test artifact): the `analyse_audit.patient_guid` UUID column takes
NUMERIC affinity under SQLite, so an all-digit guid is coerced to a float on
write. Prod Postgres has a real `uuid` column and is unaffected; tests use
uuid4-shaped guids (hex letters) to keep TEXT affinity.

## 2026-09-03 — #579 item-3 DONE (live-shape verification against cdr2–5 + ips)
Verified against the running platform (analyse deployed but on the old
0.1.0-scaffold image; reform code still local). Probed cdr2 (9146) as
analyse.pdhc service key, and read ips.pdhc source for exact response shapes.

VERIFIED SHAPES:
- CDR Observation: `code.coding[0]` = LOINC/termbank standard code,
  `coding[1]` = plan.pdhc Concept guid (system `.../Concept`, always present).
  Owning clinic = `meta.security[code=="org_guid"].display`. Value in
  `valueQuantity.value`+`unit`(+`code`). `subject.reference` = `Patient/<guid>`.
  `?patient=<guid>` filter works.
- ips `/api/v1/clinics/<g>/patients` = FLAT ARRAY of PatientIndex.to_dict():
  `{guid, family_name, given_name, birth_date, is_active, ...}` (NOT `name`).
- ips auth: REJECTS analyse's service key (401). ips calls must carry the
  user's SSO token — which lives in `session["sso_token"]`, not a header.

FOUR BUGS the verification surfaced, all fixed:
  A. clinical._bearer() read the Authorization header → None for browser
     (cookie-auth) calls → every ips call 401 → non-admin list would show ALL
     patients spärrade + per-patient always failed. Now reads session token.
  B. patient_directory._name_of only handled `name`/FHIR HumanName → clinic
     patient names were blank. Added the flat family_name/given_name branch.
  C. patient_detail grouped series on coding[0] (LOINC, absent for unmapped
     concepts). Now keys on the plan.pdhc Concept guid, labels by LOINC.
  D. Coarse patient-level hide replaced by PER-CLINIC spärr: drop observations
     whose meta.security org_guid ∈ blocked clinics (non-admin); admin
     break-glass exposes them and logs `sparr_lift_exposure` with exposed_orgs.
     Block fetch fails OPEN with banner (platform legal model); a hard ips
     outage (ips_unavailable) fails closed for a non-admin.

59 tests pass. Residual (needs a real user login, deferred to cutover smoke):
capture a live `/clinics/<g>/patients` body with a user token to reconfirm B
end-to-end (source-confirmed, not yet round-tripped live).

Item 5 (deploy/cutover) remains the only open #579 item — operator-blocked.

### 2026-11-20 — "cd-assist" removed; the care-delivery service is called dashboard
- readme, docs/technical.md, docs/user_manual.md and code comments/docstrings (auth, extensions, __init__, analyse/__init__, federation NON_FEDERATED_CDRS note, models/audit) say dashboard. Historical design records (docs/470_scoping.md, docs/cutover_runbook.md) are left as written.
- Comment/text only. Suite 693 passed. No deploy needed (the federation note is not shown to users).

### 2026-11-20 — coordinator merges per analysis, not per analysis type
- Found on the demographics run: a spec with two `describe`s (sleep, birth year) returned ONE describe, n=102, mean 994 — both variables pooled. `combine` grouped partials by `kind`.
- Nodes now tag each partial with `analysis_index` (its position in `spec.analyses`); the coordinator groups by it, keeps spec order and adds `analysis_index` + `vars` to each result.
- Mixed versions: an untagged partial is placed only when its type occurs once in the spec; otherwise it is left out with a note, never guessed.
- tests/test_merge_per_analysis.py (4; mutation-checked). Suite 693 passed. Deployed 2026-11-20 07:54Z to coordinator (merge.py, base.py) and node_cdr1/2/3 (+runner.py); rollback tag :pre_merge. Rerun: three results, sleep n=51, sex 28/23, birth year n=51.

### #579 item-3 — one OPEN spärr question (must verify at cutover)
The per-clinic filter needs un-redacted `source_scope_id` from ips `/blocks`.
Per memory infra_ips_auth_header_scheme, ips REDACTS `source_scope_id → None`
for callers it deems unrelated to the patient (and 403s service accounts). If
analyse's analysis-phase professional token is treated as "unrelated", the
block list comes back with `source_scope_id=None` → blocked_clinic_ids is empty
→ the filter silently FAILS OPEN (spärrad data shown). Resolve at cutover by
either: (i) confirming the professional token is "related" enough for the
un-redacted list; (ii) registering an analyse service ApiKey in ips and
fetching the list server-to-server; or (iii) switching the checker to per-org
`GET /blocks/check?source_clinic_id=<org>` (relationship-free, un-redacted).
Code currently does (path i) — safe only if the assumption holds.

### #579 item-3 — spärr endpoint FIXED (fail-open risk closed)
Read ips.pdhc blocks_routes.py: the `/blocks` LIST is @require_auth +
_can_act_on_patient (403s an unrelated caller) AND redacts source_scope_id→None
except the caller's own clinics — so the earlier per-clinic filter that fetched
the list would fail OPEN for a cross-clinic analysis caller. Switched to the two
RELATIONSHIP-FREE, un-redacted predicates:
  - `GET /blocks/check?source_clinic_id=<org>` → {is_blocked, blocking_scopes}
    — per-patient view checks each observation's meta.security org_guid; memoised
    one call per distinct producing-org. None (ips error) → fail SAFE (hide for
    a care caller; admin still sees, un-logged).
  - `GET /blocks/metadata` → {blocked_source_count} — the list's coarse badge.
IpsClient.check_source_blocked / patient_has_block added + unit-tested
(test_ips_blocks.py). patient_detail now takes a block_check(org)->bool|None
callable instead of a pre-fetched block list. 62 tests pass.

Residual for cutover smoke (needs a real analysis-phase login): round-trip a
real blocked patient end-to-end (confirm /blocks/check accepts the professional
token as expected) + confirm a live /clinics/<g>/patients body (names). Both are
source-confirmed; only the live token round-trip is unverified.

## 2026-09-03 — #579 item 5 DEPLOYED (reform live on analyse.pdhc)
Discovery: analyse was ALREADY deployed (container analyse_pdhc_app :9110,
vhost analyse.pdhc.se live since 2026-08-08) running the OLD 0.1.0-scaffold
image — so item-5's "operator-blocked" infra (SSO client, service keys, CDR
URLs, vhost, DNS/TLS) was already satisfied. Deploying the reform was therefore
a routine redeploy of our own service (within envelope), not the high-blast
cutover the ticket assumed.

Deploy (2026-09-03T06-42-49Z release):
- Verified deployed snapshot == commit 0f47896 byte-for-byte (no server-only
  source edits; only .env is server-state).
- Safety: tar of old release + pg_dump of analyse_pdhc_db →
  ~/backups/predeploy/analyse.pdhc/ (2026-09-03T06:42Z).
- rsync HEAD analyse_app/ → new release; preserved .env (mode 600);
  COMPOSE_PROJECT_NAME=analyse_pdhc pinned in .env → volume analyse_pdhc_pgdata
  reused (no data loss); flip current symlink; `docker-compose up -d --build`.
- Verified: /healthz local+public = 200 database:connected version 0.2.0-reform
  (marker bumped to prove new image); flask db upgrade clean (no new migration);
  gunicorn 2 workers no errors; / → 302 /auth/login; all 8 reform routes exist
  (302, not 404). Old release 2026-08-08 retained as rollback.

REMAINING = user live-smoke (SSO-gated, needs the operator to log in at
analyse.pdhc.se): confirm choose-patient list shows org patients + names +
datapoints; a patient dashboard renders series/sparklines; spärr hides/badges
if any blocked patient exists; admin sees /admin/sparr-log. That smoke also
resolves the last item-3 residual (ips token round-trip + /clinics/patients
names live). After it passes, #579 can be closed.

---

## 2026-09-23 — #644 (AN-1): the analysis spec

75 tests pass (43 after the #663 removal, +32 here). Phase 1's first ticket.

**What it is.** `app/spec/` — the declarative, versioned document that is the
only thing a node will execute. The UI and the CLI both produce specs; neither
sends a free-form query to a node.

**Two deliberate departures from the brief**, both from AN-0 discovery:

1. **`purpose` uses the PLATFORM's closed enum**, not the brief's vocabulary.
   The brief's example says `quality_followup`, which is not a real value
   anywhere in PDHC. ips.pdhc owns the enum and cdr enforces it (#664);
   inventing a parallel vocabulary would mean translating at the boundary and
   getting it wrong once. (Gap G6.)
2. **Only SECONDARY-use purposes are accepted** — research, statistics,
   quality_registry. Analysis reads for secondary use by definition, and
   `administration` is *never blocked* by ips, so accepting it would make
   `purpose` a way around consent rather than a way of declaring it. This
   mirrors the guard shipped in cdr #664.

**The reproducibility contract.** Every result carries the spec hash, the
coordinator and node versions, and per-source snapshot times. For that to mean
anything the hash must be a property of the spec's MEANING, not of how it was
written:
- sorted keys, no incidental whitespace, UTF-8
- defaults are INCLUDED, so relying on a default and stating it hash the same
  — otherwise changing a default later would silently re-hash every stored
  spec and old results could no longer be traced
- nulls are NOT dropped, so omitted and explicitly-null agree
- hash is prefixed `sha256:` so it stays verifiable if the algorithm changes
- **snapshots are per source, not global** — federated sources are read at
  different moments and one timestamp would be a fiction

There is a test that hashes the same spec in three subprocesses under
different `PYTHONHASHSEED` values, because a hash that depended on dict
iteration order would be reproducible only within a single run.

**Validation worth knowing about.** Unknown keys are an error, not ignored —
a silently dropped field is a figure computed from something other than what
the analyst wrote. Cross-references resolve at parse time (an analysis or a
group naming an undeclared variable fails here rather than at the node, after
the read). `window_days` and `over_time` require an `index_event`, since day
offsets have no zero point without one. A series variable must say how it
collapses; a `demographics.*` / `meta.*` variable must not. Overlapping groups
are opt-in.

`meta.author_org` — the field cdr #665 added — is a usable variable source,
and takes no agg.

**Schema is GENERATED**, never hand-written, and committed as
`docs/analyse/analysis-spec-v1.schema.json`. `flask spec-schema` regenerates
it. A hand-maintained schema drifts from the models it claims to describe, and
the drift is invisible until a spec validates here and fails at the node.

**New dependency:** pydantic>=2.7. Verified to have a Python 3.14 wheel, the
check ADR-0004 asks for (2.13.5 installs clean).

---

## 2026-09-23 — #645 (AN-2): privacy layer

132 tests pass (+57). The boundary that decides what can physically leave a
node.

**Projection is CONSTRUCTIVE, not a filter.** The output record is built field
by field from the allowlist; the input is never copied and then cleaned. A
blocklist fails open — the day the CDR grows a column nobody anticipated, a
filter passes it through and a projection does not. There is a test for
exactly that: a record with a `newly_added_column` full of PII, asserted
absent. This is the whole reason the brief says allowlist and never blocklist.

The allowlist is **derived from the spec**, not configured: a field is
projectable because a declared variable reads it, or because the engine
structurally needs it. `NEVER_PROJECTABLE` exists so that an attempt to allow
one fails loudly here rather than succeeding quietly downstream — including
`patient_guid` itself, which is pseudonymised before anything else runs.

**Pseudonyms are per project.** `HMAC-SHA256(project_key, patient_guid)`
truncated to 16 hex chars (64 bits; the birthday bound puts a collision around
2^32 patients, far past any cohort here). HMAC rather than a plain hash
because a GUID is drawn from a small enumerable space and an unkeyed digest of
one is reversible by brute force in seconds. Per-project keys are what stop a
pseudonym being a lifelong identifier joinable across every analysis anyone
ever ran.

`ProjectKey` refuses to render itself — `__repr__` and `__str__` return
`<ProjectKey … redacted>`, and `__hash__` uses the project id only. Keys reach
logs by the dullest possible route: someone formats a config object, or an
exception carries locals. This is a floor under that, not a substitute for
keeping keys out of logs. Keys load from the secret store via env, never from
the spec — the spec is signed and travels between services, so anything in it
is visible to every node it reaches.

**There is no inverse function and none should be added.**

**Coarsening is on by default** and every function narrows; a caller must pass
an explicit granularity to widen, and none can be turned off. Dates become day
offsets from the index event — a calendar date plus a diagnosis often
identifies someone, while "day 14 after injury" is what the analysis actually
needed. Calendar time has month and year granularity and deliberately no DAY.
Age becomes a band with an **open-ended 90+** top, because the bands thin out
fast up there and an exact 97 in one region is close to an identifier on its
own. `birth_date()` exists purely to raise — so that reaching for it fails
loudly instead of someone calling `calendar(dob, year)` and getting a
plausible-looking answer.

**Discovery simplified this ticket.** The brief's "if a CDR keys patients by
personnummer, map to the GUID locally" branch was not built: AN-0 established
the platform is GUID-keyed throughout and holds no personnummer in the CDR
observation tables (gap G9).

Test fixtures use obvious sentinels (`FORBIDDEN-PNR`, not a realistic
personnummer) so that if one ever leaks, AN-7's scanner sees something
unmistakable rather than something that merely looks like test data.

---

## 2026-09-23 — #646 (AN-3): disclosure control

196 tests pass (+64). Runs twice by design: at the node before anything
leaves, and at the coordinator after merging — a merge of two individually
safe partials can be unsafe, and a node cannot see what the other nodes sent.

**Secondary suppression is the ticket.** Blanking cells below `k_min` is the
obvious half and the useless half: if a table publishes margins, one
suppressed cell in a row is `total - sum(the rest)`, so suppressing it merely
tells the reader where to look. Every row and column that has any suppression
must carry at least two.

**The bug I wrote first, and the fix.** The naive complement rule — suppress
the smallest remaining cell — cascades. Suppressing a complement in a row can
leave its column with exactly one, which the next sweep fixes, which leaves
another line with one, until the whole table is blank. On the worked example
it suppressed 6 cells of 6.

The fix is to rank candidates by whether their CROSS line already holds a
suppressed cell: such a complement satisfies the row and the column at once
and terminates the cascade. Smallest-count is only the tie-break. Same
example now suppresses 4 of 6 and keeps two real values. Over-suppression is a
genuine cost, not a safe default — a table that blanks itself tells the
analyst nothing and pushes them toward coarser questions.

**Tested as an attack, not as output shape.** `_recover()` in the test file
implements the subtraction attack and iterates to exhaustion, since solving
one cell can expose another. It is run against 40 randomly generated tables;
a single recovery is a real disclosure. There is also a test that the attack
SUCCEEDS against naive primary-only suppression — otherwise the property test
would be proving nothing.

**Other decisions:**
- `k_min` may be raised by a node, never lowered below its floor. A
  coordinator must not be able to talk a node into disclosing more than the
  organisation owning the data allows.
- Merging policies takes the STRICTER of each, never an average and never the
  coordinator's own: the merged result must satisfy every contributing node.
- A true zero is not suppressed. It discloses nothing about an individual and
  "nobody in this group" is often the finding.
- Small histogram bins MERGE rather than drop — a dropped bin changes the
  shape of the distribution silently; a merged one keeps every patient at
  coarser resolution. Trailing bins merge backwards so no patient is lost at
  either end.
- True min and max are never published: each is one identifiable patient at
  the edge of the distribution. A p5–p95 range replaces them.
- A group comparison is released only when EVERY group passes — releasing the
  ones that pass would disclose the one that did not, by difference.
- The differencing guard records REFUSED probes too, or an attacker could
  retry variations indefinitely, each compared only against those that
  happened to be allowed. An identical rerun is allowed: difference zero
  discloses nobody, and re-running a saved recipe must not look like an
  attack. AN-18 hardens the rest.

---

## 2026-09-23 — #647 (AN-4): engine part 1

226 tests pass (+30). describe, histogram, frequency, correlation, each as
`local` / `merge` / `finalize`.

**A real privacy bug, found by my own test.** The first version shipped
t-digest centroids of weight 1 in the partial — and a centroid of weight 1 is
one patient's exact value crossing the wire. t-digest deliberately keeps tail
centroids small, because that is what makes tail quantiles accurate; the
consequence is that the most extreme patients, the ones disclosure control
works hardest to protect, were precisely the ones sitting alone in a centroid.

`TDigest.protect(k_min)` now merges centroids until none describes fewer than
`k_min` patients, and `describe.local` applies it **before** the partial
leaves the node. The cost is tail resolution, which is aligned with the rest
of the design rather than a loss — AN-3 already refuses to publish true minima
and maxima and reports a p5–p95 range instead. There is a regression test
asserting no centroid falls below the floor, and one asserting three
distinctive values never appear in a serialised partial.

**Exactness is a property of the federation, not of the maths.** Mean, SD, CI,
cell counts, chi-square and Pearson are exact when merged, because they are
functions of sums. Median, IQR and cross-node Spearman are not, and say so on
the result rather than in a comment — a reader cannot tell by looking. Single
node Spearman is exact; two-node Spearman is a weighted average of per-node
coefficients and is labelled as such.

Verified against SciPy to 1e-9: mean, SD, the t-based CI, chi-square, and
Pearson across 1, 2 and 4 nodes.

**Other decisions:**
- Histogram bin edges are fixed by the COORDINATOR. If nodes chose their own
  from their own data the counts would not be addable and the merged
  histogram would be a picture of nothing. Mismatched edges raise rather than
  silently produce a plausible chart.
- `propose_edges` uses inner quantiles, not min/max: a range stretched to an
  outlier gives a histogram of empty bins and one spike, and the extremes are
  single patients.
- Correlation is pairwise-complete, so a patient missing one variable still
  contributes to the pairs they do have.
- Missing is carried explicitly at every stage. A mean over 40 of 200 patients
  and a mean over 200 of 200 are different claims.
- Result notes are plain language and never say "effect" or "causes"; there
  are tests asserting the absence of both words.

**ADR-0008: no Polars, no DuckDB.** All three candidates have Python 3.14
wheels, so this is not an availability decision. A node computes sufficient
statistics — one linear pass, no joins, no columnar scans — and the read
dominates it. SciPy is used only for distribution functions, not computation
over data. The ADR records what would change the decision, with numbers
required.

---

## 2026-09-23 — #648 (AN-5): the node

248 tests pass (+22). Unblocked by cdr #664 and #665, both landed today.

**The order of operations is the security argument**, so `runner.py` writes it
out rather than implying it: policy → data_mode → spärr → read → project →
coarsen → compute → suppress → audit. Every step before `compute` can only
reduce what is computed over.

The one that matters: **spärr runs BEFORE the read, not as a filter after**.
An aggregate computed over a blocked patient has already used their data, even
if the number is discarded afterwards. There is a test asserting blocked
patients never appear in what the node asks the CDR for.

**The node declares its purpose** (`X-Access-Purpose`, plus
`X-Research-Project-Guids` for research) — the header cdr #664 added this
afternoon. Without it the CDR passes machine callers through unfiltered, which
for an analysis node means reading data a patient objected to.

**Everything fails closed.** A 503 from the CDR (its own consent filter down)
propagates. Spärr unreachable means *every* patient is treated as blocked, not
none — and that catch is deliberately broad, so a caller handling
`ConsentUnavailable` does not also need a bare `except` to stay safe.

**Policy is owned by the organisation behind the CDR and the coordinator
cannot override it.** A coordinator asking for a lower `k_min` silently gets
the node's; asking for stricter gets what it asked. A policy with no stated
purposes answers *nothing* — the correct posture for a file someone forgot to
fill in. An unknown key fails the load rather than being ignored, because a
typo is a control the organisation believes it has and does not.

`may_use_other_orgs_rows` is implementable at all only because cdr #665 added
`author_org_guid` this afternoon. It defaults to **no**.

**`data_mode` defaults to synthetic** and live requires an explicit
`allow_live`. It must not be possible to point this at real patients by
forgetting a flag.

---

## 2026-09-23 — #650 (AN-7): test harness and the identifier gate

295 tests pass (+47). Built before AN-6 deliberately: a scanner written late
is written against code that already leaks.

**Federated equals pooled, proven.** Data split at random across 1–5 nodes,
three seeds each, for describe (mean, SD vs SciPy's `tstd`), Pearson (vs
`pearsonr`), histogram counts and frequency counts — all to a relative
tolerance of 1e-9.

**Approximate is not the same as unbounded.** The sketch's median is asserted
within 2% of the true median over six seeds, so a regression that quietly
degrades it is caught rather than excused by the `approximate` flag.

**The gate is a gate.** `scripts/gate.sh` runs the suite, scans everything it
printed, and **exits 1** on a hit. Verified both directions: a deliberately
planted guid produces exit 1, and removing it produces exit 0. A gate that
prints FAIL and exits 0 is a report.

It scans OUTPUT, not source — test files legitimately contain concept guids
and `FORBIDDEN-*` sentinels; what must never appear is one of them in
something the code produced.

**Scanner design.** Deliberately crude and noisy: one tuned to avoid false
positives is one that misses the real leak, and a false positive costs a
minute where a missed identifier costs a patient. Personnummer are matched on
**shape, not checksum** — a near-miss in an output is still someone trying to
put one there. Dictionary **keys** are scanned as well as values, because a
dict keyed by patient guid discloses exactly as much as one that stores it.
Pseudonyms (16 hex, no dashes) deliberately do not match, or the gate would
block every real output.

One test asserts the scanner fires on a **real engine result** carrying
guid-shaped values, not only on crafted strings — otherwise it would prove
nothing about the pipeline.

---

## 2026-09-23 — #651 (AN-8) coordinator, #649 (AN-6) CLI

320 tests pass. Built in this order because the CLI's `run` goes through the
coordinator; building the CLI first would have meant writing a throwaway path.

**Signing is over the CANONICAL form** from AN-1, so it commits to the spec's
*meaning* rather than to one serialisation — a node that re-serialises before
verifying still gets the same bytes. Tested with a key-reordered spec.
Constant-time comparison, so a node does not leak how close a forgery was.
HMAC rather than public-key deliberately: coordinator and nodes are one
deployment with a shared secret store and mTLS already establishes who is
talking. A signature answers *is this the spec the coordinator approved*, not
*who sent it*.

**Three merge rules, each tested:**
- An offline node **degrades that source**, it does not fail the run. Losing
  Uppsala must not lose the Östergötland figures. Every source appears in the
  result with its status, so a reader never sees a pooled number without
  knowing what is in it.
- A node whose policy forbids pooling is **excluded from the pooled figure**
  and reported alone. Its organisation permitted a figure attributable to
  them, not a contribution to someone else's total. Tested with an outlying
  no-pool source that must not drag the pooled mean.
- Disclosure runs **again** after merging, under the **strictest**
  contributing policy — a merge of individually safe partials can be unsafe,
  and no single node could have seen that.

**The CLI refuses to print a result the scanner flags** (exit 3) rather than
emitting something the gate would have caught later, in a file somebody had
already sent on.

`--dry-run` reads nothing at all and says so, returning suppressed counts per
source. It exists so an analyst can size a cohort without running an analysis
over it.

---

## 2026-09-23 — #652 (AN-9): engine part 2

340 tests pass (+20). The registry now covers all seven analysis kinds.

**compare_groups** — the node returns the describe partial per group, so
Welch's t, the mean difference with CI and the standardised mean difference
are all exact across sources. Verified against `scipy.ttest_ind(equal_var=
False)` to 1e-9 over 1, 2 and 3 nodes.

Effect size is reported **before** the p-value, and the SMD is what AN-13's
Table 1 will show non-experts in preference to p-values. A p-value answers
"would this difference be surprising if there were none", which is not the
question a clinician asked.

A small group suppresses the **whole** comparison — releasing the groups that
pass would disclose the one that did not, by difference.

**over_time** — bins are days since each patient's own index event, never
calendar dates. AN-2 has already coarsened the calendar away, and a curve
indexed on wall-clock time would leak the thing the offset exists to remove.
Mismatched bins raise rather than silently producing a plausible curve.

**completeness** — the least glamorous analysis and often the most useful.
Per-patient observation counts leave the node as a **distribution**, not as
per-patient numbers: sending the latter would be sending a per-patient
dataset. `rows_by_author_org` works only because cdr #665 added
`author_org_guid` this afternoon — before that, "who contributed this data"
could only be answered as "who submitted it", a different question. Rows
predating the column are reported as "(not recorded)" with an explanation
rather than being silently folded in.

Heavy missingness is called out in words: if more than half a variable's
values are absent, the result says that any summary of it describes the
patients who happened to be measured.

---

## 2026-09-23 — #654 (AN-11): audit and node policy files

350 tests pass (+10). Gate clean.

**A group run has no single patient**, so `patient_guid` stays NULL and the
run is identified by `spec_hash` — a new indexed column, because "which runs
used this spec" is the question an auditor actually asks. The rest of the run
detail goes in the existing `payload_snapshot` JSONB, which was designed for
exactly this, rather than in five new columns.

Migration `0002_audit_spec`, additive and nullable. Rows before today carry a
`patient_guid` and no `spec_hash`; rows after carry the reverse. **A reader of
this table must not assume either column is always present** — the same
warning ADR-0007 gives.

**Two logs, deliberately.** The platform log, so the run is visible where every
other read is; and a **local log on each node**, so an organisation whose rows
sit in someone else's CDR can still see that its data was used. The second is
the one that is easy to skip and the one that matters most to the
organisations the brief says must remain responsible for their own rows.

**Counts are written suppressed.** An audit log is read by more people than a
result is, and a per-source patient count of 3 discloses as much sitting in an
audit row as it would in a table.

A refused run is still logged — a refusal is a fact about who tried to read
what.

`docs/analyse/node-policy.md` is the operator's reference, and a test loads the
example from it, so the documentation cannot drift into fiction.

---

## 2026-09-23 — #653 (AN-10): synthetic multi-source environment

362 tests pass (+12). Gate clean.

`flask synth --nodes 3 --patients 2000 [--spec …]` builds N sources and drives
the **real** node path on each — policy check, spärr, read, pseudonymise,
project, coarsen, compute, suppress — then merges with the **real**
coordinator. Only the transport is substituted.

This is the first test of the *whole* loop rather than of a layer.
`TestFederatedEqualsPooledOnSyntheticData` re-proves AN-7's property through
node and coordinator rather than on the engine alone, which is a stronger
claim: it would catch a projection or suppression step that silently changed
a number.

**Synthetic ids are deliberately unmistakable.** Patients are `TEST-P…`, a
shape the AN-7 scanner flags on sight, so synthetic data reaching a real
output is caught rather than blending in. Tested that the generator produces
no names, addresses or personnummer-shaped values — the generator must not be
the thing that puts a realistic identifier into a fixture.

**What this does NOT do, stated rather than implied: it does not stand up
containerised CDRs.** A real multi-CDR stack additionally needs one cdr.pdhc
container plus Postgres per source, plan.pdhc reachable for concepts and
units, ips.pdhc reachable for spärr and the consent verdict (both fail closed,
so with ips absent a real node reads nothing at all and the stack is
all-or-nothing), a registered service key per CDR, and seeding — for which
sim.pdhc already generates synthetic longitudinal data from real
PlanDefinitions.

That is most of the platform, which is why it is deployment work rather than a
fixture. The scope is written into `app/testing/synth.py` so it is costed, not
hand-waved. **The harness exercises the code path; a real stack exercises the
wiring, and those are different risks.** AN-0's gap G6 asked for the latter to
be confirmed and it still has not been.

---

## 2026-09-23 — Phase 3: the frontend (#655–#658)

397 tests pass (+35). Gate clean. **ADR-0009: server-rendered, no JavaScript
build chain** (operator decision).

**That choice suits the brief rather than fighting it.** Charts are inline SVG
built on the server, which means: the brief's ban on raw scatters is easy to
hold because binning already happens server-side; suppressed cells render as
`<5` because the renderer knows what was suppressed; WCAG 2.1 AA is simpler
when a chart is markup with real text in it; and nothing can leak client-side
because the client never receives the data, only the picture.

**The method is derived, never chosen.** A user who has to pick between
Pearson and Spearman has already been asked a statistics question, whatever
the button says. Cards are phrased as questions and only *answerable* cards
are offered — offering one that cannot run and failing afterwards is worse
than not offering it, because the user has already committed to the question.

**Sentences come from templates, and that is not a style preference.** A
free-form sentence about a clinical result is a claim nobody reviewed,
produced by something that does not know what it is allowed to say. A template
is read once, argued about once, then trusted. Tests assert that no sentence
in either language contains "effekt", "orsakar", "effect", "causes" or "leads
to", and that effect size precedes any p-value.

**Colour never carries meaning alone** — each series has a distinct dash as
well as a hue, because roughly one man in twelve cannot separate the first two
Okabe-Ito colours and print is often greyscale. A subcohort keeps its colour
across every chart, which is only possible because the server assigns by group
index.

**A share link carries an id and nothing else.** A cohort definition is
potentially identifying — "at this clinic, over 85, with this diagnosis" can
describe one person — and a URL is pasted into chat, logged by proxies and
kept in history. Suppressed cells export as `<k` in CSV too: exporting the
real number "because it is only a CSV" is how a suppressed figure reaches a
spreadsheet and then a slide.

**Phase 3 is NOT accepted.** `docs/analyse/usability-test.md` defines the
five-task walkthrough the brief requires and it **has not been run**. Unit
tests can show a sentence never contains the word "causes"; they cannot show
that a reader does not infer causation anyway. Five participants who match the
target and have not seen the tool being built are what closes this phase.

---

## 2026-09-23 — Phase 4: extensions (#659–#661)

423 tests pass. Gate clean.

**#659 regression and Kaplan-Meier.** Both exactly federatable, which is why
they are here rather than in an approximate bucket: linear returns XᵀX, Xᵀy,
yᵀy and n, which add; Kaplan-Meier returns events and at-risk per interval,
which add. A Hessian is a matrix of sums, not a dataset. Federated equals
pooled to 1e-9. A singular system is **refused rather than guessed** — a
plausible-looking answer from collinear predictors is worse than no answer.

**#660 keyed_hash, gated and limited to counting.** ADR-0010. The line is one
set operation wide: `deduplicated_count` returns a **number** and deliberately
not the union, the overlap or which tokens matched, because a coordinator
holding the overlap could go back to a node and ask about those specific
patients. `join_across_nodes()` exists purely to raise, so the attempt fails
loudly rather than someone assembling the join from a set intersection and
concluding it was permitted because nothing stopped them.

The key is held by the nodes, **never the coordinator** — a coordinator with
it could compute tokens for any identity it guessed and test them against what
the nodes returned, turning a deduplication token into an identity oracle.

**And the honest part: this mode is unusable today.** Gap G9 — the CDR holds
no personnummer. The token would have to come from ips.pdhc, and that path
does not exist. Shipped as a tested mechanism and a documented boundary, not
as a working feature. The legal basis is also not established, and the flag is
where that assertion becomes deliberate.

**#661 differencing hardening.** Three changes, and one is a **behaviour
change**: the default is now **advisory**, not hard-block. A false positive
here blocks legitimate work — two cohorts can differ by four patients for
entirely innocent reasons — and a recorded warning is still evidence if a
pattern emerges. `HARD` is available for an organisation that wants it.

History is keyed by **user and persists across sessions**; keying it by
session would make logging out and back in the whole attack. A cohort
submitted under the **same recipe_id is a rerun, not a probe** — a saved
recipe run monthly will legitimately differ by a patient or two, and treating
that as an attack would make recipes unusable, which is the brief's own
feature. Near misses land in an admin view that carries **no cohort
membership**: a screen about disclosure risk must not itself be a place where
cohorts can be read.

---

## 2026-09-23 — AN-12 (#684): the coordinator↔node wire

459 tests pass (+36). Gate clean. **ADR-0011.**

**What was missing.** Phases 1–4 built a node that computes partials and a
coordinator that merges them, and nothing that carried a partial between two
processes. `app/coordinator/` held `merge.py` and `signing.py` and no client;
there was no node HTTP surface and no transport abstraction. Every test drove
both halves in one process, so "federated" was true of the mathematics and not
of the deployment. `spec-run` reported every source as *"no node configured in
this build"* — the hole was at least honest about itself.

**The acceptance question was parity**, and it is now a test: two nodes served
by real werkzeug servers on real ports, driven over real sockets, produce
`wire.results == local.results` against the in-process harness. If the
transport changed the answer it would be the one thing it must never do.

**The MAC covers the transmitted octets.** The obvious implementation — parse,
re-serialise canonically, compare — makes the signature a property of what the
receiver's parser produced rather than of what the sender sent. The spec
signature may canonicalise, because AN-1 guarantees a spec has exactly one
canonical form; partials carry floats and sketch centroids, which is precisely
where re-serialisation moves bytes. `kind` and `issued_at` are inside the MAC,
so a response cannot be replayed into a request endpoint and a captured
envelope cannot be re-dated.

**Two signatures, two questions.** The envelope says *the other half of this
deployment sent these bytes*; the spec signature says *the coordinator
approved this analysis*. Writing the e2e test surfaced the ambiguity: the node
demanded a spec signature while the coordinator only sent one when given a
separate signing key, so every request 401'd. Resolved by making the signature
**mandatory** and defaulting its secret to the transport secret — a node that
ran unsigned specs whenever the field was absent would be one an attacker
could use by omitting it.

**No patient identifier crosses the boundary.** The coordinator sends a
question; each node resolves which of its own patients it is about. A
coordinator holding guids for every source is the arrangement the design
exists to avoid, and the AN-7 scanner asserts it in `to_json()` output.

**A source that did not answer is named as one** — timeout, refusal,
unreachable, bad envelope, and an unexpected client exception all land in
`failures` and become a degraded `SourceStatus` plus a note. The deliberate
exception: when *no* node answered, `run_distributed` raises rather than
returning a zero-source result, because that result renders as a page of
suppressed cells and reads as a very small cohort rather than as nothing
having run.

### Found while building, not fixed here

- **A node cannot derive a cohort from `spec.cohort`.** `run_spec()` never
  reads the spec's inclusion criteria at all, and the CDR exposes no
  criterion-search or patient-listing endpoint a node could use — its read
  client needs the patient guids it would be meant to produce. Both predate
  this ticket. `ConfiguredCohortSource` (operator pins the cohort per node) is
  what a deployment gets today; the seam is real and the gap is written down
  rather than closed with an invented endpoint. Ticketed.

### Still open

Gap G6 is untouched: this is verified against synthetic CDRs over real
sockets, which exercises the wiring between coordinator and node but not the
wiring to plan.pdhc, ips.pdhc or a deployed CDR.

---

## 2026-09-23 — AN-13 (#696): the cohort criteria are applied

476 tests pass (+17). Gate clean.

**`spec.cohort.include` was read by nothing on the node path.** `run_spec()`
took a list of patient guids and computed over all of them, so a spec saying
"TBSA >= 5" was, at the node, a spec that said nothing — and the figure came
back labelled with a criterion that had never been applied. Not an error: a
*wider population* than the analyst asked about, reported under their
question.

`app/node/cohort_criteria.py` now decides membership, applied in `run_spec`
between coarsening and compute. The candidate list a node starts from is
explicitly candidates; the cohort is derived from it, and the number dropped
is reported as `excluded["cohort"]`.

### Semantics, which are choices

- **A criterion is satisfied if ANY of the patient's observations of that
  concept satisfies it.** "Ever had TBSA >= 5" is how an inclusion criterion
  reads clinically. Testing the *aggregated* value instead would make cohort
  membership depend on the aggregation chosen for an unrelated variable, so
  editing one part of a spec would silently change who is in the study.
- **Criteria are ANDed** — the field is `include`.
- **An unevaluable criterion is an error, never a pass.** An `age_band`
  criterion is refused, because age is not projected into the rows a node
  reads and ignoring it would compute over every age.

### Two bugs found by building it

1. **My own guard was ineffective.** It tested `"concept" in row`, but
   `project()` fills every allowlisted field, so the key is present even when
   the source supplied nothing. The cohort came back *empty* instead of
   raising — which reads as "nobody qualifies" rather than "this node cannot
   tell". Now tests the value.
2. **The synthetic harness had no `concept` field at all.** That is part of
   why nothing noticed `spec.cohort` was unused: there was nothing for a
   criterion to match against. `synth.build()` now emits it.

Also fixed a flaky assertion I wrote in the CLI tests — it asserted source
order from a *concurrent* fan-out. The gate caught it.

### Still open, and now an efficiency question rather than a correctness one

A node reads its candidates' observations and decides membership afterwards.
Narrowing the read itself needs the CDR to answer "which of your patients
match this"; its FHIR search supports `code` and `date` but **no
`value-quantity`**, so a value predicate cannot be pushed down. Specified for
cdr.pdhc separately. `ConfiguredCohortSource` still supplies candidates.

---

## 2026-09-24 — AN-14 (#701) is blocked on a judgement, not on code

Investigated before starting the push-down and stopped. Recording the finding
so the next person does not re-derive it.

**The push-down cannot honour "spärr before read" as things stand.**

`run_spec`'s ordering — spärr excludes blocked patients *before* any read — is
the security argument, not a detail: an aggregate computed over a blocked
patient has used their data even if the number is discarded. A
candidate-narrowing query is itself a read.

Three facts establish the problem:

1. **cdr's FHIR search applies consent but NOT spärr.** `fhir_read.search()`
   runs `_consent_filter` (#422) and `check_patient_allowed`; nothing on that
   path consults ips blocks. Spärr lives on the node
   (`reader.excluded_by_spärr`).
2. So a candidate query returns **blocked patients' rows to the node**, before
   the node has excluded them.
3. The obvious workaround — send an allow-list of already-spärr-filtered
   patients — does not work either: `search()` reads `patient` with
   `request.args.get`, singular, so one patient per query.

### The fork, which is not mine to pick

- **(a)** Teach cdr's search path to apply spärr. A cdr change, and it would
  need ips reachable on every search — which changes that endpoint's failure
  mode platform-wide.
- **(b)** Accept that a candidate query reads blocked patients and discards
  them. That is precisely what the codebase refuses to do for aggregates, so
  it is a DPO-level judgement, not an engineering preference.
- **(c)** Support a repeated `patient=` (or a `_has`-style patient filter) so
  the node can pass a spärr-filtered allow-list. Smallest cdr change; keeps
  the ordering intact.
- **(d)** Leave it. `ConfiguredCohortSource` stays, the node reads its
  candidates and filters locally, and #698's `value-quantity` serves other
  FHIR clients rather than the node.

**(c) looks right to me** — it preserves the ordering rather than arguing
about it, and it is a small, well-understood change. But it is still a cdr
change plus a consent/ordering call, so it is being raised rather than taken.

Nothing about #696 changes either way: cohort criteria are applied at the
node today and the result is correct, just not cheap.

---

## 2026-09-24 — #687: keyed_hash linkage retired

467 tests pass (−9, the keyed_hash tests went with the mode). Gate clean.

Operator decision: **retire the mode, keep ADR-0010 as the record.**

`keyed_hash` is removed from the `Linkage` enum, `app/privacy/linkage.py` and
its tests are deleted, and the committed JSON schema is regenerated — the
schema now offers `shared_guid` and `none` only, so a spec naming
`keyed_hash` fails validation rather than being accepted and then refused.

**Why, restated because the code no longer says it.** It shipped as a tested
mechanism that could not be used: the CDR holds no personnummer, the ips
token path was never specified, and the legal basis was never established.
Keeping it behind a flag meant a control that *looked* like a feature, and
"shipped but unusable" is how something gets switched on by someone who never
read the ADR. That was the argument for removing it rather than leaving it
dormant.

**ADR-0010 is not deleted — it is marked RETIRED and carries the design
forward**, in particular the one thing a reviver must not lose: the key is
held by the nodes and **never** the coordinator. A coordinator holding it
could compute tokens for any identity it guessed and test them against what
the nodes returned, turning a deduplication token into an identity oracle.
Reviving it needs all three of an ips-side token path, a documented legal
basis, and that design honoured.

Nothing in the application imported the module — only the tests did — so
removal touched no live path.

---

## 2026-09-24 — #700: decided — leave it, revisit after #685

Operator decision. The federated endpoints (#291 gateway proxy, #292 monitor)
keep today's behaviour: they neither join consent locally nor declare a
purpose, so the CDRs pass them through.

**Deliberate, and the reasoning is worth keeping.** The reconstruction is not
deployed, and its node reader — which *does* declare a purpose — is the
intended consumer of the gates built in #664 and #699. Settling the policy
before that path is live would be deciding about traffic that is about to
change shape.

**What this leaves open, stated plainly so it is not mistaken for closed:**
on the currently-live federated path neither side applies the analysis
consent join. Spärr is unaffected — blocking is applied unconditionally on
every CDR. What passes unfiltered is the analysis opt-out and per-project
research consent.

**#700 stays OPEN** as the reminder, and #685 should not be considered done
until it is revisited.

## #685 — reconstruction DEPLOYED (2026-09-29)

Release `2026-09-29T19-00-32Z`. Verified in the container: SQLAlchemy 2.0.54,
`flask db current` = `0002_audit_spec (head)`, `ANALYSE_ROLE=coordinator`,
5 CDR_ENDPOINTS intact, 11 engine modules present, **0 `/api/v1/node/*` routes**,
`analyse.pdhc.se/healthz` 200.

### The divergence survey found the opposite of what was feared

The ticket warned a wholesale deploy would drop the deployed-only #540/#541
wiring. It would not have: I pulled the prod tree and asked git whether it had
ever seen each file's contents — **44 of 45 known, the sole exception `.env`**,
which is gitignored by design. 40 of 44 files were byte-identical to HEAD; the
4 that differed were simply older git states. **No on-server-only code edits
existed.** The wiring lives entirely in `.env` — which does live in the release
directory, not `shared/`, so carrying it forward was the one step that mattered.

### The deploy was one line of config, not six containers

I initially proposed standing up six node containers. That was wrong, and the
operator pushed back. The live analysis path uses `CdrRegistry` + `fanout` via
`CDR_ENDPOINTS` (already wired to cdr2–6 since #541); the AN-12
coordinator↔node transport is reached only from `cli_analyse.py` and no web
route dispatches to it. Nodes are for when the data exists — now #712.

`ANALYSE_ROLE=coordinator` mattered for a second reason: unset defaults to
`"both"`, which registers the node surface on the public instance. The code
says why — *"a coordinator that also served /api/v1/node/run would be a
second, quieter way into the data, reachable by anyone holding the transport
secret."*

### It crash-looped first, and the cause is platform-wide (#711)

```
ModuleNotFoundError: No module named 'psycopg'
```

**SQLAlchemy 2.1 changed the default driver for a bare `postgresql://` from
psycopg2 to psycopg v3.** `requirements.txt` said `SQLAlchemy>=2.0`, so the
2026-09-23 image resolved 2.0.51 and a fresh build resolved 2.1.1.

Rolled back within ~90 seconds (symlink flip + rebuild), service restored on
0.2.0-reform, then diagnosed. Fixed with two independent guards: the pin
**and** an explicit `postgresql+psycopg2://` in compose.

**467 tests passed throughout**, because the local venv still holds 2.0.51.
Only a from-scratch image build can see it. And the rollback worked only
because its unchanged `requirements.txt` hit the Docker layer cache — the
cache is the sole thing hiding this across the platform.

**14 of 21 running services still use a bare URL**, sso.pdhc among them. Filed
as **#711**. sso was rebuilt earlier the same day and survived only on a cache
hit; a rebuild after any requirements edit would have taken down platform
authentication.

### Still outstanding

`#688` — the SSO-gated usability walkthrough was #685's acceptance and needs a
human with a real professional token. It has not been done.

## #709 — the dead-end triage, after the deploy (2026-09-30)

#704 item 5 was blocked until #685 landed, because prod was 0.2.0-reform while
local was the rebuild and something might have been reachable in one and not
the other. Prod is now HEAD, so that ambiguity is gone.

Re-ran the detector: **53 candidates**. Classified every one by where it is
actually referenced (app code, tests, templates) rather than by name alone:

| | |
|---|---|
| 17 | **live** — referenced in app code; detector false positives |
| 26 | **tests only** |
| 10 | **no reference anywhere** |

The value was not in the deletions. It was in what the "tests only" group
turned out to be.

### Two capabilities built, tested, and wired to nothing

**#713 — 5 of 9 analysis types can never produce a result.** `REGISTRY` holds
nine kinds; `node/runner.py::_dispatch` has an if-chain handling four.
`compare_groups`, `completeness`, `kaplan_meier`, `linear_regression` and
`over_time` fall through to `return None`, and line 141 skips a `None` partial
**without appending a note**. A researcher asking for a comparison gets a run
with no partial for it and no explanation. `regression.py` is the clearest
case: its triple is named per model precisely so one module can serve two
kinds — and the branch that would call it was never written, while all six of
its functions carry 4–8 test references each.

**#714 — `app/ui/` is a complete presentation layer with no surface.** Six
modules, covered by `tests/test_ui.py`, imported by nothing outside the
package. The sentence builders look like exactly the plain-language rendering
the brief asks for.

Both are the #704 class-A pattern, and neither is dead code.

### Deleted — genuine #663 residue

`#663` removed individual-patient analysis (it moved to dashboard.pdhc) and
left the services behind:

- `app/services/patient_directory.py` — 129 lines, imported by nothing, no
  tests.
- `auth.load_user` — a no-op whose docstring said it was "kept for back-compat
  with existing route imports", where no such import exists.
- `role_guards.admin_required` and `.clinical_required` — unused;
  `researcher_required` and `nurse_required` stay.

467 tests still pass. Detector down from 53 to 48.

### Deliberately NOT deleted

`ips_client`'s block helpers — `filter_blocked_rows`, `filter_blocked_points`,
`has_any_active_block`, `check_source_blocked`, `patient_has_block`,
`get_active_blocks` — are the pre-#663 spärr path and now have no caller.

**Spärr is still enforced, by a different route**: `node/reader.excluded_by_spärr`
calls ips `/api/v1/blocks/check-bulk` from `node/runner.py:85`, excludes blocked
patients *before* any computation, and **fails closed** — if ips cannot answer,
every patient counts as blocked. Verified, not assumed.

Removing superseded safety code is a deliberate act for whoever owns the spärr
model, not a tidy-up. A note now sits in `ips_client.py`'s module docstring
saying so, so the next sweep reads the reasoning instead of re-raising them.

## #715 — the node dispatch never selected rows by variable (2026-09-30)

Found while implementing #713, which I had filed with the wrong diagnosis.

Rows arrive **long** — one per observation, `concept` naming the variable —
because `projection.py` is explicit that "the concept selects which rows, it
is not a field of its own". Every engine expects **wide** per-patient records:
`completeness` reads `r.get(variable_name)`, `correlation` takes
`columns: dict[name, values]`, `compare_groups` takes `groups: dict[name,
values]`. **Nothing bridged the two.**

Measured before the fix, on a dataset where variable `a` had 10 rows (0–9) and
`b` had 10 (0–18):

| analysis | was | should be |
|---|---|---|
| `describe(vars=["a"])` | **n = 20**, sum 135 | n = 10, sum 45 |
| `frequency(vars=["a"])` | counts ran past 9 into b's range | ten counts of 1 |
| `histogram(var="a")` | 20 rows binned | 10 |
| `correlation(["a","b"])` | **n = 0**, all sums 0.0 | n = 10 |
| compare_groups / completeness / over_time | `None`, silently | a partial |

`correlation` was the worst: a well-formed Partial over nothing, which the
coordinator merges and finalizes into something a researcher reads as real.

### The fix — a pivot, not new semantics

`app/node/frame.py` builds one wide record per patient. **The collapse rules
were already specified and are not invented here:** `Agg`'s own docstring is
"how repeated observations collapse to one value per patient", `agg` is
mandatory for an observation series and forbidden for `demographics.*` /
`meta.*`, and `completeness` defines a patient with no qualifying observation
as *present with a null* — the only way absence can be measured at all.

Four choices the spec left open, all decided toward "absence is None", which
composes with what `completeness` already counts:

- `count` of nothing is **0** — a count of nothing really is zero.
- `slope` with fewer than two points is **None** — undefined.
- `time_to_first_event` with no event is **None**. Treating it as day 0 would
  put every never-affected patient at the far left of a survival curve.
- `window_days` is **inclusive at both ends** — "days 0–30" is how a clinician
  writes it.

`over_time` is the one engine that keeps the long rows: it plots observations
against time, so collapsing per patient first would destroy the thing drawn.

### No more silent skips

Every path that yields no partial now appends a note: an unimplemented type, a
`DispatchError` with its reason, or a bare `None`. A missing number with no
explanation is worse than an error — the researcher cannot tell a suppressed
result from one that was never computed.

Group membership treats a record missing the predicate's variable as **not a
member**. Absence is not a failed comparison; the other reading would move
every incompletely-recorded patient into the opposite group silently.

### 482 tests (was 467)

`tests/test_frame.py` asserts the defect in the exact shape it took, plus the
invariant: **every type the spec can express either produces a partial or an
explanation.** Verified to have teeth — removing one dispatch branch makes it
fail.

Worth noting all 467 tests passed before *and* after the fix. None of them
exercised the dispatch with more than one concept, which is precisely why this
survived.

### Still open

`linear_regression` and `kaplan_meier` are in the engine REGISTRY but **not in
the spec's `Analysis` union**, so no spec can request them. Ahead of the spec
rather than broken; exposing them is a separate decision.

## linear_regression / kaplan_meier marked NOT FULLY DEPLOYED (2026-09-30)

Operator asked for these to be recorded rather than built, so they are not
forgotten. Markers are in `app/engine/__init__.py` beside the REGISTRY entries
and at the top of `app/engine/regression.py`, plus `newtask.txt`.

They are implemented, tested and registered, and **unreachable**: the spec's
`Analysis` union has no member of either type, so no spec can ask for one.
Ahead of the spec, not broken. Exposing them needs decisions nobody has taken —
what a linear regression declares as predictors vs outcome, how a survival spec
expresses its event and censoring — and #712 should not stand up nodes first.

Recorded in the code rather than only in a ticket because the ticket API's
`/respond` auto-closes and there is no reopen, so #712 cannot be appended to
without closing it.

### A gotcha that cost twenty minutes

Verifying the #715 invariant test "has teeth" meant temporarily disabling one
dispatch branch: `"completeness"` → `"__disabled__"`. The test duly failed, the
file was restored, and the suite then failed for real — with source that was
demonstrably correct and a REGISTRY containing every key.

**Python was serving stale bytecode.** A `.pyc` is validated against the
source's *size and mtime*. `"completeness"` and `"__disabled__"` are the same
length, and both writes landed inside the same second, so the cache looked
valid and kept the disabled version. `inspect.getsource` reads the *file*, so
it showed the correct code while the wrong code ran — which is what made it
confusing.

Clearing `__pycache__` restored 482 passing. If a same-length edit is ever used
to prove a test fails, delete the caches afterwards.

## #708 — the first sibling smoke, and what it found on its first run

`deploy/smoke_siblings.py`, run inside the container because that is the only
place the real service keys and network names exist:

```
docker exec analyse_pdhc_app python deploy/smoke_siblings.py
```

Read-only, so it is safe against production at any time, including straight
after a deploy. `--json` for machine output; exit code 0 only if everything
passed.

**It drives the app's own clients** — `CdrRegistry`, `fanout`, `NodeReader` —
rather than hand-written `curl`. That is the whole design point. Every
cross-service defect in the 2026-09-29/30 sweep was a mismatch between what a
client sent and what the sibling accepted (#710 a bearer the caller could not
hold, #712 a response shape that crashed the parser, #713 a key named
`organisation_guid` where the client read `guid`). A smoke built from my idea
of the contract would have passed through all of them.

It also uses **production's own `CDR_FANOUT_TIMEOUT`**, not a value chosen to
make it pass. If a fanout cannot finish inside what the live path allows, that
is the finding.

### Two real findings on the first run

**#717 — the node spärr gate calls an ips endpoint that does not exist.**
`excluded_by_spärr` POSTs to `/api/v1/blocks/check-bulk`; ips has no such
route, and no bulk endpoint at all. The real one is
`GET /api/v1/patients/<guid>/blocks/check`, per patient. It 404s, the gate
fails **closed** — correct, and exactly what its docstring promises — so no
data leaks, but a node excludes *every* patient every time. #715 fixed the
dispatch so analyses compute over the right rows; this means no rows would
ever reach them. The platform memory already had the answer: "use
/blocks/check for cross-service spärr". The bulk variant was assumed.

**#718 — cdr2–5 take ~7.5s to answer `_count=1` on `/api/v1/fhir/Observation`**
while `/api/v1/stats` answers in ~100ms and cdr6 answers in 6ms. Five parallel
queries exceed the live 15s fanout timeout, so `observations_search` — a live
analyse surface — is degraded against cdr2–5 today.

### Two of my own mistakes, worth recording

Both were caught by running it, which is the argument for the whole exercise:

- I wrote `path="fhir/Observation"`; the live code uses
  `/api/v1/fhir/Observation`. A smoke that invents the path tests nothing.
- `FanoutResponse.failed` is a list of id **strings**, and `NodeReader` takes
  `base_url`/`service_key`, not `cdr_base_url`. I guessed both signatures.

The script also needed `sys.path` derived from `__file__` rather than the
working directory — the same trap as the hash-stability test fixed the same
morning.

## #717 — the spärr gate called an endpoint that never existed (2026-09-30)

`excluded_by_spärr` POSTed to `{ips}/api/v1/blocks/check-bulk`. ips has **no
bulk endpoint at all**. Every call 404'd, the gate failed closed on every run,
and a node could never return a single row — #715 had just fixed the dispatch
so analyses compute over the right rows, and none would ever have reached them.

### Two mistakes, and request.pdhc had made both before

Its `ips_client` docstring records them: the wrong endpoint, and a header ips
ignores — `require_auth` reads **only** `Authorization`, so `X-API-Key` is
silently dropped. request.pdhc's version therefore failed **OPEN**: no
ServiceRequest was ever hidden. analyse's failed **CLOSED**. Opposite
directions, same root cause, and for analysis closed is right — an aggregate
computed over a blocked patient has already used their data even if the number
is thrown away.

The real predicate, mirrored from the working caller rather than guessed:

```
GET /api/v1/patients/<guid>/blocks/check?source_clinic_id=<org>
Authorization: ApiKey <key>
```

### Spärr is per SOURCE, which the node could not express

ips answers "is data from source X readable for patient P". `NodePolicy` had
no organisation identity at all, so the question was unaskable. Added
`source_clinic_id` — and the policy file is exactly where it belongs, since
ADR-0005 says that file is owned by the organisation behind the CDR.

`404` means the patient is unknown to ips and therefore genuinely unblocked,
not an outage — the same reading request.pdhc takes. Anything else fails
closed. All three of `IPS_BASE_URL`, `source_clinic_id` and `IPS_API_KEY`
refuse with a message naming what is missing, rather than returning "no blocks
found" — a gate that silently stops gating is the failure being guarded
against.

Patients are checked in parallel, bounded at 8 workers: ips answers one at a
time and a cohort is many, but an unbounded pool against a sibling is a denial
of service with extra steps.

493 tests (was 482). `tests/test_sparr_gate.py` asserts the contract — URL,
params, `Authorization: ApiKey`, and that `X-API-Key` is *not* sent.

### OPERATOR STEP — this is not finished without it

**analyse has no `IPS_API_KEY`.** request.pdhc has one; analyse was never
issued one. Until an ips ApiKey is minted for analyse and added to its `.env`,
the gate keeps failing closed — safely, and now with a message that says
exactly which of the three things is missing instead of a bare 404.

The same applies to `source_clinic_id`: every node policy file needs one
before that node can run.

## Ticket #714 — app/ui/ has no route, and that blocks #688 (2026-09-30)

#714 asked whether the six-module `app/ui/` package should be wired in or
recorded as held back. Investigating produced a third answer.

### It is neither orphaned nor superseded

`app/ui/` renders **engine output**: the sentence builders take
`Result.pooled`, `exactness` and the disclosure `k_min`; `make_recipe` takes an
`AnalysisSpec`; `aggregates_csv` and `provenance_rows` take a result dict.
Those shapes come from `app/coordinator/`, and **the coordinator has no web
route** — it is reached only from `cli_analyse.py`.

`app/routes/researcher.py` is a *different* surface with different inputs: its
`cohort_histogram` / `boxplot` / `scatter` / `trend` endpoints read rows fanned
out through `CdrRegistry`. The two are not interchangeable. Wiring this package
into that route would hand it a shape it does not accept — so "just import it
somewhere" was never available.

### The consequence nobody had noticed

**#688 is the Phase 3 usability acceptance for these exact modules**
(#655–#658). It says it follows the deploy ticket, and #685 is now done — so
the next person to pick up #688 would have found there is nothing to walk a
user through. Its four claims (cards as questions, method derived not chosen,
suppressed cells reading as protected, SVG verified with a screen reader) all
require a rendered page.

Filed as **#722**, and #688 is blocked on it.

### Recorded where it will be read

The reasoning now lives in `app/ui/__init__.py`, not only in a ticket, so the
next dead-code sweep reads it instead of re-reporting fifteen functions — the
same treatment as `require_organisation` in sso (#707) and the superseded
spärr helpers in `ips_client` (#709).

493 tests unchanged; this is documentation, not behaviour.

## Ticket #722 — the coordinator now has a web surface (2026-09-30)

`app/ui/` (Phase 3, #655–#658) was built, tested and reachable by nothing,
because it renders engine output and the coordinator had only a CLI. #714
found that; this is the page.

`GET /analysis` and `POST /analysis/run`, plus an aggregates-only CSV export,
all behind `researcher_required` like the cohort routes.

### Two paths, and the page always says which

- **Configured nodes** — when `ANALYSE_NODES` *and* `ANALYSE_TRANSPORT_SECRET`
  are both set, the spec is fanned out for real.
- **Synthetic** — otherwise. `app/testing/synth` drives the **real** node and
  coordinator code over generated data; it is not a mock of the engine, it is
  the engine over data nobody's health depends on.

Synthetic is the honest default rather than an error page: the brief makes
`data_mode: synthetic` the default everywhere, and #688's questions — are the
cards answerable, is the method derived not chosen, does `<5` read as
protected — need a rendered page, not real patients.

**Both conditions are required for "live".** Nodes alone do not count, because
the transport secret has no default by design: one that fell back to a
development constant would ship working and attest nothing.

### The property that mattered most, and a real gap it exposed

A synthetic run must never be mistaken for a real one. The page carries a
banner — but a banner can be screenshotted away from its numbers, so the mode
belongs in the **provenance**, which travels into the CSV and any report.

`provenance_rows()` mapped known keys to labels and **silently dropped
unknown ones**, so `data_mode` never reached the reader. Fixed in
`app/ui/recipes.py`: "Data" is now the *first* provenance row and spells the
value out — "SYNTHETIC — generated data, no real patients" — rather than
passing a codeword through.

### One thing that would have made a poor first impression

The example spec on the page originally used `systolic`; the synthetic
generator writes `concept: "x"`. It validated, ran, and returned **nothing** —
a page whose own example produces no answer teaches the reader that the tool
does not work. The example now uses the synthetic vocabulary, with a comment
saying why.

### Rendering failures do not lose the numbers

A sentence template that raises is caught per block, so correct figures are
not discarded for a cosmetic reason. Asserted by a test that makes
`describe_sentence` throw.

503 tests (was 493). **#688 is now performable** — it was not before.

## 2026-09-30 — #688 walkthrough: suppression specs, and two defects behind them

Asked for a spec that forces suppression, since every shipped example returns
comfortable numbers and nothing on the page ever crossed `k_min`. Two specs are
now in `docs/walkthrough_688/`, verified against the synthetic population.

Building them found two things.

**#723 — histogram bins below `k_min` could reach the page. FIXED AND DEPLOYED.**
A `width=2` histogram published a first bin of 2 patients against `k_min=5`.
`merge_small_bins` folded a small bin into `out[-1]` only, so the first bin —
appended while `out` was empty — went out at its raw count whenever the bin
after it was large enough not to merge. A property test over 500 random bin
sets then found a second case: a zero bin is exempt from merging (publishing
"no patients" discloses nobody) but was still eligible to be merged *into*, and
folding 2 into 0 leaves 2 on the page. Replaced with a converging sweep; a lone
bin below `k_min` now becomes `SUPPRESSED` rather than a number. 510 tests pass.
The docstring had promised "no patient is lost at either end" — one end was
implemented.

The two existing tests covered a middle bin and a trailing bin. Neither end
case was covered, which is exactly why neither was caught; the new test asserts
the guarantee over random input rather than adding a third example.

**#724 — the page renders 2 of 7 analysis kinds.** `_render_result` handles
`describe` and `histogram`. `frequency` — the kind that demonstrates
suppression — renders as a card with its heading, no counts, and the single
line "Siffrorna är exakta även när flera källor kombineras". On the card where
a category was withheld, the only sentence tells the reader the figures are
exact and shows none. `sentences.suppression_sentence(k_min, lang)` exists,
tested, with no call site outside `app/ui/`. So do `comparison_sentence`,
`linkage_sentence`, `charts.data_table`, `heatmap` and `curve`.

This is #714 one layer in: #714 found `app/ui` had no route, #722 gave it one
and wired two kinds. #688's usability question cannot be answered until #724 is
done — the walkthrough would be assessing a page that does not show its most
important output.

**#723 deployed 2026-09-30 18:50 UTC.** Release `2026-09-30T07-50-25Z`,
image `f86b4b7175ae` (rollback `b9cfa766`), predeploy backup
`~/backups/predeploy/analyse.pdhc/20260930T185002Z/`. The container's
`disclosure.py` hashed identically to the local pre-change file beforehand, so
there was no server-side divergence to preserve. Verified in the running
container: the three failing shapes now behave, 2000 random bin sets publish
nothing below `k_min` and lose no patients, `/healthz` 200 `database:
connected`, no errors in the log. pytest is deliberately absent from the prod
image, so the guarantee was checked directly rather than via the suite.

**Still open:** #724. The engine now suppresses correctly on a page that does
not display suppression, which is the more consequential half.

## 2026-09-30 — #724 / #725 / #726: the page now shows what the engine knows

Wiring the suppression renderer surfaced two defects behind it. All three are
the same shape: the system computed the right thing and then discarded it
before anyone could read it.

**#724 — /analysis rendered 2 of 7 analysis kinds.** `frequency` — the kind
that demonstrates suppression — rendered as a heading plus "Siffrorna är
exakta även när flera källor kombineras", with no figures beneath it. All
seven kinds now render. A histogram gets the data table its own docstring
describes as "always rendered with the chart". Exactness is attached only to a
card that shows something. `SUPPRESSED` is the literal `"<k"` and the
suppression sentence promises `<5`, so the sentinel is now substituted at the
edge — the page explained a notation it did not use.

**#725 — the coordinator discarded every node note.** `combine()` read
`node_id`, `n_patients`, `may_pool` and `partials` from each node run and never
`notes`. A node that explained why it returned less than was asked was never
heard; the run came back empty with nothing anywhere to say why. Notes are now
collected, deduplicated (one problem at three sources is one line, not three)
and attributed. Audited first: every note the node can emit is structural, and
the only number among them counts groups the analyst declared, so none can
carry a patient count past the disclosure pass.

**#726 — `Group.where` used a different operator vocabulary than cohort
criteria.** `Op` is symbols (`>=`, `<`), `_GROUP_OPS` is names (`gte`, `lt`),
and `Group.where` validated neither. A group written with the symbol — the
spelling the rest of the spec language uses — passed validation, was rejected
at every node, and took `compare_groups` out of the results with it. HTTP 200,
zero results, no error the user could see. Both spellings normalise now and an
unknown one is refused before any patient data is read.

Also live for the first time: `linkage_sentence`, the double-counting warning
the brief requires, which was written, tested, and never called.

521 tests pass (was 510). `over_time` still cannot be exercised on synthetic
data — `synth.build` writes `effective_at: None` — and the page now says so
instead of silently omitting the analysis.

**#724 / #725 / #726 deployed 2026-09-30 19:10 UTC.** Release
`2026-09-30T07-50-25Z`, rebuilt image (rollback `f86b4b7175ae`, the #723
image), predeploy backup `~/backups/predeploy/analyse.pdhc/20260930T190637Z/`.
All five changed files hashed identically to the local pre-change versions in
the container beforehand, so there was no server-side divergence.

Verified in the running container against synthetic data, not on disk: `<` and
`lt` both normalise to `lt` and both now return a `compare_groups` result
(`<` returned none before); an unknown operator is refused with the list of
valid ones; the linkage warning and the node's `over_time` explanation both
reach the page; the frequency table reads `male 6 / female <5` with the
suppression sentence beside it and no `<k` sentinel. `/healthz` 200
`database: connected`, no errors in the log.

Note for whoever deploys analyse next: the first rebuild attempt was refused
by the deploy gate after the files had already been copied into the release
directory, so for about four minutes the release dir and the running image
disagreed. That state is harmless — the container runs from its image — but it
is invisible unless you compare the two, and a rebuild for an unrelated reason
would have picked up unreviewed code. Copy and rebuild in one authorised step.

## 2026-09-30 — #700: the federated patient endpoints now fail closed on purpose

Both CDR consent gates (#664 on cdr1-5, #699 on cdr_6) are opt-in by design,
and deliberately so — a gate that started refusing existing readers would have
taken the platform down. The consequence is that a gate only fires when a
caller declares a purpose, and on analyse's federated endpoints nothing did.
`/api/v1/canonical/<table>` and `/api/v1/openehr/*` fanned a named patient's
rows out of every CDR with analyse's service key, applied no `analysis_filter`
locally, and sent no purpose. Neither side filtered.

**Investigation changed the question the ticket asked.** It posed a binary —
operator passthrough, or secondary-use read — and the endpoints do not divide
that way:

* `/api/v1/stats` returns row counts per table and no patient rows at all, so
  there is nothing for a consent join to filter. Exempt, and a test now says so
  deliberately.
* `canonical` and `openehr` both require a patient identifier and return that
  one patient's rows. Single-patient lookups, not cohort reads.
* gateway's `/api/v1/observations` proxy is contract-scoped delivery — gateway
  computes the ServiceRequest scope, applies spärr and audits. Declaring a
  research purpose there would apply an EHDS opt-out to a care-delivery read
  and remove rows the caller is entitled to. The ticket's reading of "operator
  passthrough" is right and now has a reason written down.
* **None of the three has a caller** in any repo, though all are documented
  surface kept for `gateway.pdhc` and `monitor.pdhc`.

That last point is why the fix is to fail closed rather than to declare a
purpose on the caller's behalf: the correct basis is a property of the caller,
there is no caller, and the wrong guess is not neutral. Operator chose this
over the three alternatives.

Only the secondary-use values are declarable, mirroring cdr's
`DECLARABLE_SERVICE_PURPOSES`, whose reasoning is worth keeping: letting a
service declare `care` "would turn this from a gate into a bypass". A
care-delivery read is cdr's clinical read, not this endpoint.

`research` additionally requires `X-Research-Project-Guids` — consent is per
project, not to research in general — caught in analyse so the error names
analyse's endpoint rather than surfacing as five identical per-CDR failures.

539 tests pass (was 521). Two existing tests in `test_analyse_aux.py` failed
correctly on the new 400 and now declare `statistics`; the gate itself is
covered in `test_purpose_gate.py`, including one test that asserts the header
actually reaches the fan-out — validating it and then not forwarding it would
look enforced and filter nothing.

**NOT DEPLOYED.** This changes the contract of two documented production
endpoints. A caller I could not see would start getting 400s.

## 2026-10-01 — #727 (part 1 of 2): monitor.pdhc narrowed to the aggregate endpoint

`monitor.pdhc` is **not a service**. It is a synthetic service-key identity
created 2026-04-28 so the Playwright (F2), perf, stats (F3) and chaos (F4)
suites could bypass SSO — documented only in `plans/*_2026-04-28.md`, with no
repo, no container and no port. Its key material
(`~/.secrets/monitor_pdhc_service_key`, created 28 Apr) has never been rotated,
and `MONITOR_PDHC_SERVICE_KEY` is **set in the production analyse container**.

It was allowlisted on all four federated endpoints — three of which fan a named
patient's rows out of every CDR. Not by decision: the allowlist was the literal
`{"gateway.pdhc", "monitor.pdhc"}`, written once and hand-copied into
`canonical.py`, `openehr.py`, `observations_search.py` and `stats.py`. The same
shape #726 found in the operator vocabulary, except the thing being duplicated
here is an authorisation list. **It had no test of any kind** — nothing
asserted either name was on it, or that anything else was off it.

Single-sourced into `app/analyse/callers.py`, split by what the endpoint
returns rather than by how much the caller is trusted:

- `PATIENT_DATA_CALLERS = {gateway.pdhc}` — canonical, openehr, observations.
- `AGGREGATE_CALLERS = {gateway.pdhc, monitor.pdhc}` — stats.

A monitoring identity needs to know the CDRs are answering and roughly how much
they hold; it has never needed a named patient's observations.

### Why only part 1

The remaining half of #727 — dropping it from `KNOWN_SERVICES`, unsetting
`MONITOR_PDHC_SERVICE_KEY` on the hosts, rotating — **can break an unknown
caller**, and the open question (does anything outside these repos still use
that key — a CI runner, an ops script?) is unanswered. Nothing in the tree
consumes it; the only remaining Playwright harness is `dashboard.pdhc/e2e/`,
and dashboard.pdhc is what #462 supersedes. Narrowing is correct under *either*
answer, so it does not wait for one. Removal does.

### Relationship to #700

Neither resolves the other, and they should deploy together. #700 constrains
*what a caller may declare*; #727 constrains *who may call at all*. Deploying
#700 alone leaves this identity reading patient rows platform-wide, merely
consent-filtered. A caller must now pass both gates.

546 tests pass (was 539). `tests/test_caller_allowlist.py` is new: the
narrowing on all four endpoints, that gateway is untouched, that the 403 body
names neither caller, that a missing key is 401 rather than an allowlist miss,
and one test that fails if a route ever spells the literal out again.

**NOT DEPLOYED** — held with #700 per the standing instruction, and because the
pair belongs in one authorised step.

## 2026-10-01 — #727 (part 2): monitor.pdhc removed from analyse entirely

Operator decision, after the evidence on the only remaining consumer: it is
`dashboard.pdhc`'s Playwright suite, which targets `dashboard.pdhc.se` — not
analyse — has one commit touching it (2026-04-29, the day after it was
written), has never produced a `playwright-report` anywhere in that repo, and
belongs to the service #462 supersedes.

So `monitor.pdhc` is gone from `KNOWN_SERVICES`, not just from the endpoint
allowlists. It now fails at the `before_request` loader with
`{"error": "Invalid service credentials"}`, 403, before reaching any route.
`MONITOR_PDHC_SERVICE_KEY` is no longer read into config at all, so it is inert
wherever it is still set in an environment.

`AGGREGATE_CALLERS` is now defined as `PATIENT_DATA_CALLERS | frozenset()` —
both hold `gateway.pdhc` and nothing else. The two sets stay, because the
distinction is the point: the next monitoring or CI identity belongs in the
aggregate set alone, and having somewhere correct to put it is what stops it
being pasted into all four endpoints the way the last one was. Defining it as a
superset also makes the invariant structural — the counts-only endpoint can
never refuse a caller the patient-data ones admit.

### Still operator-only
Unsetting `MONITOR_PDHC_SERVICE_KEY` in the analyse and dashboard containers,
and rotating or destroying `~/.secrets/monitor_pdhc_service_key`. Neither is
mine to do, and neither is now urgent for analyse — the key opens nothing here.
`dashboard.pdhc` keeps its own `KNOWN_SERVICES` entry; that repo is not mine to
edit.

### A correction worth keeping
The blast-radius check that preceded this was initially wrong. `grep` in this
environment is ugrep and honours `.gitignore`, and the workspace-root
`.gitignore` is a whitelist that ignores every service directory — so a
tree-wide `grep -r … .` from `~/T7_sidewinder` searches **none of the ~20
service repos** and returns a confident empty result. It reported no consumers;
there were nine files in `dashboard.pdhc`. Use `--no-ignore`, or name the
directories.

547 tests pass (was 546). `tests/test_caller_allowlist.py` rewritten: the
refusal is now asserted to come from the auth layer rather than the route
allowlist, because a 403 from the route would mean the identity still
authenticates and only the endpoint list is holding it back.

**NOT DEPLOYED** — held with #700.

## 2026-10-01 — #700 + #727 DEPLOYED (release 2026-09-30T07-50-25Z, rebuilt)

Deployed as one authorised step, because the two fixes are not separable: both
land in `canonical.py` and `openehr.py`, and `COPY . /app` ships the whole
directory anyway. Eight app files: `__init__.py`, `auth.py`, and in
`app/analyse/` `callers.py` (new), `purpose.py` (new), `canonical.py`,
`observations_search.py`, `openehr.py`, `stats.py`.

**Divergence check passed cleanly** — a three-way match before touching
anything: local `c7e7d7f` (the last deployed commit) == release dir ==
running image, on all six pre-existing files. No on-server-only edits to
preserve. `callers.py` and `purpose.py` confirmed absent.

Predeploy backup `~/backups/predeploy/analyse.pdhc/2026-10-01T10-43-10Z/`
(`app_predeploy.tar.gz`, plus `release_dir.txt` and `image_sha.txt` recording
the rollback target `sha256:4f3a66ad…`).

scp → `py_compile` (OK) → post-copy hashes re-verified against local byte for
byte → `docker-compose up -d --build` as **one** step, not two. Built
`888e2c2ad463`.

### Verified inside the running container, not the release dir
```
KNOWN_SERVICES:       {'gateway.pdhc': 'GATEWAY_PDHC_SERVICE_KEY'}
PATIENT_DATA_CALLERS: ['gateway.pdhc']
AGGREGATE_CALLERS:    ['gateway.pdhc']
DECLARABLE:           ['quality_registry','research','statistics']  X-Access-Purpose
```

### Verified behaviourally against 127.0.0.1:9110
- `/healthz` → 200, `database: connected`.
- `gateway.pdhc` → `/api/v1/stats` → **200**, 5/5 CDRs responding, 11 736
  patients. The one real caller is unaffected.
- `monitor.pdhc` (any key) → **403 `Invalid service credentials`**, refused at
  the `before_request` loader before reaching a route. #727 live.
- `gateway.pdhc` → `/api/v1/canonical/health_observations` with no
  `X-Access-Purpose` → **400 `purpose_required`**, message naming the three
  valid values. #700 live.

### Still outstanding on #727 (operator)
1. `MONITOR_PDHC_SERVICE_KEY` is **still in analyse's container env** (count 1).
   It is inert — nothing reads it since this deploy — so it is tidiness, and
   folding it into the next deploy avoids a container recreate for an unread
   variable.
2. **dashboard.pdhc still has the identity in its own `KNOWN_SERVICES`**, so the
   key still opens dashboard's APIs. That repo is not mine to edit.
3. Rotate or destroy `~/.secrets/monitor_pdhc_service_key`.

#727 stays OPEN until 2 and 3 are done. #700 is complete.

## 2026-10-01 — #727 CLOSED: the identity no longer exists anywhere

The three remaining items are done.

1. **dashboard.pdhc** dropped `monitor.pdhc` from its own `KNOWN_SERVICES`
   (commit `d226835` in that repo, deployed and verified:
   `KNOWN_SERVICES == {'gateway.pdhc': …}` inside `dashboard_pdhc_app`,
   `/healthz` 200). Done under explicit operator instruction, which overrode the
   standing "do not touch other services" rule for that one change. Its
   divergence check also passed three ways beforehand.
2. **The key is destroyed.** `~/.secrets/monitor_pdhc_service_key` — on the Mac,
   not on miserver, which is why the #727 ticket's path was wrong: the April
   suites were run locally. 44 bytes, created 28 Apr 19:10,
   `sha256[:24]=2b65d1d86b1c88eaf9c77d71`. Hash-compared against the value in
   dashboard's `.env` first: same key, one identity, one secret. Removed with
   `rm -P`. The other three files in `~/.secrets/` are untouched and unrelated
   (`sim_pdhc_service_key` is live).
3. **`MONITOR_PDHC_SERVICE_KEY` unset** in both `.env` files and confirmed absent
   from both container environments. analyse took a config-only
   `docker-compose up -d` (no rebuild needed — the image was already current).

Post-change verification, from inside the box:
`analyse /healthz` 200 · `gateway → /api/v1/stats` 200 · `monitor → 403` ·
`dashboard /healthz` 200.

### Hygiene note
The `.env` backups I took during the deploy contained the retired key in clear.
Both were redacted to `<REDACTED 2026-10-01 #727: identity destroyed>`, and
`~/backups/predeploy/` was swept for any remaining live value (none). Worth
remembering generally: a predeploy `.env` copy is a secret store, and these
backups are mirrored to the T9 drive.

### Spun out, not fixed
**#729** — dashboard's loader returns from the service-key branch *before*
`_dashboard_access_allowed`, so a service-key caller skips the care-delivery /
analysis-phase gate and can address the clinical paths. Removing `monitor.pdhc`
removed one of the two identities that could do it; `gateway.pdhc` remains. The
service blob has no orgs so scoping *should* empty every read — that "should" is
the thing to verify, given ips's block filter failed open once (e7e81a1). #729
also asks whether the sibling loaders that copied this pattern share it.

## 2026-10-01 — #686/#712 readiness audit: one operator action is the whole blocker

Ran the diagnostic #719 points at, inside the running container
(`docker exec analyse_pdhc_app python deploy/smoke_siblings.py`). **Eight checks
green, one red:**

```
✓ CDR_ENDPOINTS populated                      5 endpoint(s)
✓ ANALYSE_PDHC_SERVICE_KEY set
✓ IPS_BASE_URL set                             https://ips.pdhc.se
✓ every CDR endpoint answers /healthz           cdr2, cdr3, cdr4, cdr5, cdr6
✓ an authenticated FHIR read succeeds on every endpoint   mode=complete, 5/5
✗ ips: the spärr predicate answers              IPS_API_KEY is not configured
✓ SSO_BASE_URL reachable                       /api/health 200
✓ the service credential pair is configured
```

So the federation wiring that #686 doubted is **already proven live** on the
coordinator path: five CDRs reachable and authenticated, reads returning
`mode=complete`. What is missing is one credential.

### The blocker, precisely
`IPS_API_KEY` is unset in the analyse container. ips validates an ApiKey against
its own `api_keys` table and reads only `Authorization: ApiKey <key>`; there is
**no mint CLI** in ips (only `sweep-blocks`), so issuing one is an authenticated
admin action on ips.pdhc — operator-only, and not something to improvise, since
it is a credential.

Until it exists the spärr gate fails **closed**: every patient is treated as
blocked, so a node would compute over nobody. That is the designed behaviour and
is already covered by tests (`test_sparr_gate.py`, `test_node.py` both assert
`ConsentUnavailable` with "treated as blocked" / "fails closed"), which is why
#686's remaining value is specifically the *real* stack, not more fixtures.

### #712 preconditions re-verified today
- Ports **9112–9119 all free** on miserver; nothing docker-published in that range.
- `ANALYSE_ROLE=coordinator`, and the node surface is genuinely absent from the
  public instance — `app.url_map` has **no `/node/` routes**. #712's warning about
  never setting `ANALYSE_ROLE=both` on the public instance is being honoured.
- `ANALYSE_TRANSPORT_SECRET` and `ANALYSE_NODES` are **unset**, as expected —
  nothing node-related is configured yet.

### Why I stopped here rather than preparing policy files
ADR-0005 puts each node's policy file in the hands of **the organisation behind
that CDR**, and `source_clinic_id` is the sso.pdhc organisation guid whose data
that CDR holds (#719 item 2). I can discover which org's rows sit in a CDR;
I cannot decide which organisation *stands behind* it. Writing six policy files
myself would pre-empt the ownership the ADR deliberately assigns elsewhere.

### Operator action list, in order
1. Mint an ips ApiKey for analyse; put it in analyse's `.env` as `IPS_API_KEY`.
   Note `.env` lives in the **release directory**, so it must be carried across a
   release swap. Re-run the smoke; the ips check should go green. (#719 item 1)
2. Decide the `source_clinic_id` per CDR — six sso organisation guids. (#719 item 2)
3. Then #712 becomes mechanical: six node containers on 9112–9117, one shared
   `ANALYSE_TRANSPORT_SECRET` (≥32 bytes, no default by design), `ANALYSE_NODES`
   on the coordinator, six policy files with `data_mode: synthetic`, and
   `ANALYSE_ALLOW_LIVE_DATA` left unset.
4. Then #686 is runnable, and its "done when" is testable.

No code changed. No tickets closed — all three stay open.

## 2026-10-01 — #719 item 1: the operator instruction could not have worked

The operator minted an ips ApiKey and put it in analyse's `.env` as
`IPS_API_KEY`, correctly. The container had it (`printenv IPS_API_KEY` → set).
The smoke still said **"IPS_API_KEY is not configured"**.

Both were true. `IPS_API_KEY` was **read** from config —
`app/node/service.py:78` and `app/node/reader.py:134` — and nothing ever **put**
it there from the environment. `IPS_BASE_URL` two lines away in
`app/__init__.py` was wired; its sibling never was. So #719's instruction was a
correct *specification* that the code had never implemented, and the failure
pointed the operator back at the `.env` they had just edited correctly.

A second gap behind it: **`IPS_API_KEY` was not in `.env.example` at all**, so
the committed template (Rule 23) never told anyone the variable existed. Both
fixed.

### The test is for the class, not the instance
`tests/test_env_is_wired.py`:
- the targeted regression — `IPS_API_KEY` in `os.environ` must reach
  `create_app().config`;
- the general rule — **every key that `.env.example` documents AND that the code
  reads from config must be present in a freshly built config.** 14 keys
  currently qualify; an operator who sets any of them is now guaranteed to be
  heard.

Both were verified to fail against a reverted fix. Worth noting *why* the
general one initially passed while broken: `IPS_API_KEY` was absent from
`.env.example`, so it fell outside the intersection. Documenting the variable is
what gave the test its teeth — the two gaps were hiding each other.

This class fails silently in the one direction nothing tests: a unit test
supplies config directly and never goes through `os.environ`.

549 tests pass (was 547).

## 2026-10-01 — #719 item 2: what org guids each CDR actually holds

Read-only survey of every `%org_guid%` column in all six CDRs, with the guids
resolved against `sso.organisations` (note: British spelling — there is no
`organizations` table).

### cdr1 — real data, SIX organisations
| org guid | sso name | observations |
|---|---|---|
| `077d02be-4caf-4cc7-9652-a65cb3e4cb81` | cgm_provider | 7 045 |
| `a5d6ebcf-6285-4dee-a396-4f5379c8f787` | CambioCaregiver | 328 |
| `7a69ab02-dfce-43ae-ade7-fabf6b858d84` | MeditunerAB | 14 |
| `1c9fb86e-ef70-4db3-8205-45f28a4b27c5` | Provider1 | 13 |
| `14b25a1f-63b4-4369-810b-15388d22947b` | 1177 | 10 |
| `e0153481-76a3-4f66-a8a6-1d3055c356ca` | **not in sso** | 6 |

Plus four non-GUID strings in a GUID column: `smoke-408x2-o`, `smoke-299-o`,
`smoke-org-296`, `smoke3-o` (Rule 18 says GUID-only; these are test residue).
`clinical_context.author_org_guid` and `requesting_org_guid` are null on all
7 421 rows — only `provider_org_guid` is populated.

### cdr2–cdr5 — the nil UUID and nothing else
All four: `00000000-0000-0000-0000-000000000000`, 2 629 300 observations,
100 patients. No org attribution of any kind.

### cdr_6 — synthetic author patterns
`ffffffff-eeee-dddd-cccc-bbbbbbbbbbbb` (1 273 359),
`aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee` (9 091),
`11111111-2222-3333-4444-555555555555` (2 600), and
`2cc4e9e1-68a7-4215-b107-efe252ae7e89` (246) which looks real but is **not in
sso** either. `provider_org_guid` and `requesting_org_guid` null throughout.

### Three consequences for #712

**1. The data cannot answer the question for cdr2–5.** They hold synthetic rows
stamped with the nil org, so `source_clinic_id` for those nodes is a deliberate
*assignment* — which organisation the synthetic stack should pretend stands
behind each node — not a discovery. sso currently holds ten: 1177, Abbott,
CambioCaregiver, KS, MeditunerAB, Provider1, Region Uppsala, Test Clinic, UAS,
cgm_provider. Whatever is chosen is the org ips will be asked about, so the
spärr verdicts a node gets back are verdicts about *that* org.

**2. cdr1 breaks the one-org-per-node model, and breaks it quietly.** #712 plans
a node on 9112 for cdr1, and `source_clinic_id` is a single value — but cdr1
holds six organisations. A node given one value will run happily and ask ips the
wrong spärr question for ~7 400 of its 7 421 rows. Two defensible resolutions:
give cdr1 no node (consistent with it being deliberately absent from
`CDR_ENDPOINTS` because gateway feeds it), or extend the policy to more than one
source per node. **Settle this before standing nodes up** — the failure is
silent, which is the one kind this gate exists to prevent.

**3. Two org guids in CDR data do not exist in sso** — `e0153481-…` (cdr1) and
`2cc4e9e1-…` (cdr_6). A spärr question about either has no organisation behind
it, and `may_use_other_orgs_rows` cannot be reasoned about for rows whose org is
unresolvable.

### One thing that is reassuring
Fingerprinted cdr2–5 in case the four were clones: identical *shape* (100
patients, 2 629 300 observations each) but **distinct guids** — four different
`patient_guid` md5s and four different observation samples. Four independent
seedings of the same generator with disjoint patient sets.

That is what #686's "done when" needs. It asks that a merged federated result
match the pooled figure; identical data across nodes would have double-counted
and made the comparison meaningless. It will not.

Read-only throughout. No code changed, no tickets closed.

## 2026-10-02 — #688: the landing page stops being a blank JSON box

Operator feedback on the live `/researcher` page: "a very raw entry to analyse".
It was correct. The page opened on an empty textarea containing a JSON skeleton,
with no indication of what data existed to write a predicate *against*. That is
the #688 complaint in its purest form.

### Available data, first
New `GET /api/inventory` (`routes/researcher.py`): the same fan-out as
`/api/v1/stats`, **unpooled**. The federated stats endpoint sums every CDR into
one total, which is the right answer for a monitor and the wrong one for a
researcher — a cohort resolves *across* sources, so "which source holds what" is
the first thing you need.

The case that drove the design is the **unreachable** one. A source that does
not answer is reported by name with `reachable: false` and counts of `None` —
not dropped, not zeroed. Dropping it would make a cohort look smaller than the
data warrants for a reason nothing on the page could show; zeroing it would be a
confident lie. The page says so out loud: *"3 of 5 sources answered — a cohort
defined now will be incomplete."*

### Start from a question
Five starting points, phrased as questions, each filling the editor with a valid
predicate. **Defined server-side** in `views.COHORT_STARTERS`, not as a
JavaScript literal — because every one must be a predicate the resolver actually
accepts, and that is only checkable if the tests can import them. The test runs
each through `CohortFilter.from_dict`, the same parser the route uses.

That was the second attempt. The first defined them in the template and had the
test regex-scrape the rendered HTML; it broke on the first nested brace. A test
that can only inspect its subject through a regex is testing the regex.

### Also on the page
The accepted predicate keys, spelled out rather than left to be guessed. A
"what this workspace can do" section naming the seven analyses — and **not**
naming `linear_regression` or `kaplan_meier`, which are in the engine REGISTRY
but absent from the spec's `Analysis` union, so no spec can request them. There
is a test that fails if the page starts advertising them.

### Not built: a variable inventory
"What *variables* can I ask about in each CDR" needs distinct `code_canonical`
per source, and **no CDR endpoint exposes that** — `/api/v1/stats` is counts
only. Adding one is a change to cdr.pdhc, so it is a separate ticket rather than
something to reach across and do. Counts are what could be delivered honestly
today.

559 tests pass (was 549). `tests/test_inventory.py` is new (5), plus 5 in
`test_ui.py` covering ordering, the starters, the wiring, and the
don't-advertise-what-you-cannot-run rule.

### 2026-10-02 — #688 follow-up: an absent CDR is no longer a silent absence

Operator, reviewing the new landing: *"Why is cdr1 not listed?"* Fair, and the
page handled it badly.

cdr1 is not in `CDR_ENDPOINTS` — #712 records that as deliberate (it is fed by
gateway; cdr2-6 are the analysis estate). But the table listed five sources and
said nothing about a sixth, so a reader could not tell *"that CDR does not
exist"* from *"that CDR is out of scope on purpose"* — and the omitted one is
the one holding real multi-organisation data. A panel built to fix blindness
had a blind spot in it.

- `federation.NON_FEDERATED_CDRS` names cdr1 **with its reason**, as data.
- `/api/inventory` returns an `excluded` list; the page renders those rows
  greyed, with the reason, below the totals.
- The lead sentence no longer implies the table is everything.
- `cohort.py`'s docstring example said `"cdr_ids": ["cdr1", "cdr3"]` — the
  code's own documentation pointing a reader at the source the coordinator does
  not serve. Now `["cdr2", "cdr3"]`, with a pointer to `NON_FEDERATED_CDRS`, and
  a test that fails if an example ever names a non-federated CDR again.

`NON_FEDERATED_CDRS` is marked **DESCRIPTIVE, NOT ENFORCING**, deliberately, so
it is not mistaken for a guard.

### The sharper thing underneath — #734
**Nothing in code enforces the split.** It is one CDR's absence from an
environment variable. Adding `cdr1=…:9046` to `CDR_ENDPOINTS` would federate
care-delivery data into research analyses immediately — no refusal, no warning,
nothing in an audit trail saying the estate changed.

Whether that should be refused in code depends on a question only the operator
can answer: **is the care-delivery / analysis split a legal boundary, or just
current wiring?** If it is a boundary, an env var is not adequate protection and
`CdrRegistry.from_config` should refuse by name — the same fail-closed reasoning
as #719's `source_clinic_id` and #700's purpose gate. Filed as #734 rather than
guessed at, because enforcing a boundary that is not one would block legitimate
future use.

562 tests pass (was 559).

## 2026-10-06 — #733 `/api/inventory` now says WHAT, not only how much

The counts half shipped under #688. This adds the concept half: a fan-out to
each CDR's new `/api/v1/concept-inventory`, merged as a UNION keyed on
`code_canonical`.

- **A concept held by three sources reads as held by three** (`held_by`), never
  summed into one blob — the same reasoning as the unpooled counts.
- **Patient counts are deliberately NOT summed.** They arrive already k-floored
  per CDR, and adding floored values gives a number that is neither the truth
  nor a floor. The merged entry has no `patients` key at all; a test asserts it.
- **`binding` survives the merge.** cdr1/cdr6 hold Path-B concept GUIDs, cdr2/cdr3
  hold termbank LOINC URIs. A merged list that dropped the distinction would show
  two vocabularies as one and leave the researcher unable to tell which a
  predicate is written against.
- **Two units for one concept sets `unit_disagreement`** — the defect the platform
  could not previously see at all. It fired on first contact with real data
  (cdr1's "Reliever (SABA) puffs in last 24h": `doser` on 16 rows, `/d` on 1).
- **A CDR without the endpoint does not break the page** — the counts half still
  renders. There is a test for exactly that, and it was the live state for the
  twenty minutes between deploying analyse and deploying the CDRs.

Tests: 567 pass (was 562). LIVE, `mode: complete`, 35 merged concepts across
cdr2/cdr3/cdr6 (14 external_code + 21 plan_concept); cdr1 correctly reported as
`excluded` since this coordinator does not federate it (#712).

### Known gaps, filed not fixed
- **cdr_6's 21 concepts come through with `display: None`**, so a researcher sees
  bare GUIDs. cdr_6 holds no plan.pdhc client and cdr1 — which does — is not
  federated, so no display ever reaches the merge for them. Resolving in analyse
  is the right place (it is the presentation layer and already fans out) but
  analyse has NO plan-related variable in its `.env`, so this needs an operator
  config decision, not just code.
- **The page costs ~13.6s** (cdr3 alone is ~10s cold over 2.6M rows). It needs a
  short-TTL cache; the inventory changes when data is ingested, not per request.

## 2026-10-07 — #758 the merged inventory shows names, not GUIDs

cdr_6's 21 concepts rendered as bare GUIDs: cdr1 resolves its own displays but is
not federated here (#712), and cdr_6 holds no plan client. A GUID is not an
answer to "what can I ask about".

Operator added `PLAN_BASE_URL=http://host.docker.internal:9030` to analyse's
`.env` — the same address cdr1 and cdr2 use, verified reachable from the
container (200) before it was written. It also had to be declared in
`app.config`: a variable present in `.env` and absent from config reads as
unset, which is exactly how `IPS_API_KEY` sat unused (#719).

`app/analyse/concept_display.py` resolves via plan's
`CodeSystem/$lookup`, matching cdr1's `PlanClient.lookup_display`:

- **cosmetic, therefore fail-open** — plan being down keeps the GUIDs; a missing
  name is a smaller loss than a missing source
- **a transient failure is not cached**, a clean "no display" is. Caching a
  reachability blip would blank every name for an hour
- **bounded** at 200 lookups in a 6-worker pool — 21 today, but a reseed could
  make it hundreds, and an unbounded fan-out at a sibling is a denial of service
  with extra steps (same reasoning as `node/reader.py`)
- only `plan_concept` entries are looked up: an `external_code` already names
  itself, an `unbound` code resolves nowhere by definition

Live:

    387,530  Systolic blood pressure
    387,530  Diastolic blood pressure
    329,522  Fasting plasma glucose
    121,729  Hemoglobin A1c (IFCC)
     55,518  Creatinine

579 tests pass, 10 new.

### Correcting the ticket's own expectation
#758 said the #748 baseline would need updating for the new analyse→plan edge.
It does not: the baseline tracks **identities, authenticates and allowlists** —
the authorisation surface — not call edges. `build_platform_graph.py` does record
`analyse.pdhc → plan.pdhc calls via PLAN_BASE_URL`, so the dependency is visible
in the graph; it simply is not something the gate blocks on, and a call edge
grants nobody access to anything. Whether the gate SHOULD track coupling growth
is a separate design question, not a defect.

## 2026-10-07 — #719 CLOSED: item 1 done, item 2 superseded

**Item 1 (ips ApiKey) verified done.** `IPS_API_KEY` set in
`analyse_pdhc_app` (length 64), `IPS_BASE_URL=https://ips.pdhc.se`, and
`deploy/smoke_siblings.py` reports **all 8 checks passed**, including
`ips: the spärr predicate answers, and the gate fails CLOSED`.

**Item 2 (one `source_clinic_id` per node) is superseded, not pending.** The
note above said I stopped because ADR-0005 assigns the policy file to the
organisation behind each CDR and I could not decide that on their behalf. That
reasoning was sound but the question was the wrong one: **the value does not
exist at node granularity.**

ips documents the field as "the clinic that **authored** the data"
(`ips.pdhc/gateway/app/api/blocks_routes.py:408`). Spärr asks about the unit
whose data is being read — an *inre spärr* hides that unit's own records — so
the answer is a property of each row's performer, not of the repository.

cdr1 held **six distinct performer organisations** across 7,415 observations
before the #769 flush (cgm_provider 7,045; CambioCaregiver 328; Provider1 14;
MeditunerAB 13; 1177 10; and one unknown to sso, 5). A single per-node constant
would stand in for all six: choosing `cgm_provider` is right for 95% and
silently wrong for 370 rows; any other choice is wrong for 7,045.

Replacement is per row, from `provider_org_guid` / `author_org_guid` — tracked
in **#782**. Note #782 also had to correct #768, which proposed taking it from
`patient_org_guid`: where the patient belongs is irrelevant to whether a given
clinic's data is blocked. Three organisations, three jobs.

**Stale numbers corrected while closing:** "six sso organisation guids" and "six
node containers on 9112–9117" predate the destruction of cdr4/cdr5 on
2026-10-05. It is three CDRs — `CDR_ENDPOINTS=cdr2,cdr3,cdr6`, and the smoke
confirms `3 endpoint(s)`.

**#712 is now blocked only on data.** The ApiKey is in place and the policy
field it waited for should not be filled in at all; but all four CDRs measured 0
observations during #780, so a node topology would compute over nothing.

---

## G6 / #806 — the federated stack, run against two REAL CDRs (2026-10-14)

The blocker #806 recorded was DATA. That is now cleared (cdr2 19,490 / cdr3
19,509 observations for ips-known patients, seeded 2026-10-13), and running the
stack found that the blocker was never only data: `NodeReader` was calling an
endpoint no CDR serves (#823) and the pipeline's coarsen step was documented
and absent (#824). Both are fixed; the run below is what proved it.

Repeatable: `deploy/verify_federation.py` and `deploy/verify_gates.py`. Both
run inside `analyse_pdhc_app` (that is where the keys are) and both are
read-only.

### What ran

Two sources, `cdr2` and `cdr3`, each with a real `NodePolicy`, a real
`NodeReader` over HTTP, the real spärr call to live ips, the real consent join
inside each CDR, real projection + coarsening + disclosure, merged by the real
coordinator. 8 patients per source, `describe` + `completeness`.

    cdr2   n_patients=8   excluded={}   partials=[describe, completeness]
    cdr3   n_patients=8   excluded={}   partials=[describe, completeness]
    merged n=16  mean=0.7949362895286889
    pooled n=16  mean=0.794936            <- computed with NO node at all

The merged figure equals the figure the same rows produce pooled, which is
#806's central "done when".

### The gates, shown BITING rather than merely absent

A gate that excludes nobody is indistinguishable from a gate that is not wired
up — the #729 failure that hid for five months. So each of these changes one
input:

| probe | result |
|---|---|
| baseline, `statistics` | 8 of 8 read |
| `research`, no project guids | cdr **400s**: "X-Access-Purpose: research requires X-Research-Project-Guids" |
| `research`, a project the patients have not consented to | `excluded={'not_returned': 8}`, zero patients, nothing computed |
| ips unreachable | `ConsentUnavailable` — fails CLOSED |
| policy with no `source_clinic_id` | `ConsentUnavailable` — refuses rather than computing over unknown block status |
| purpose outside `permitted_purposes` | `PolicyError: node 'cdr2' does not permit purpose 'research'` |
| ips asked directly for three real patients | `200 False` each — it answered, rather than being failed-closed over |

### What is still NOT done, and why #806 stays open

The coordinator↔node **HTTP hop** is substituted: `run_spec` is called in
process. #806's own body records that transport as working and not the
blocker, and standing up node processes behind `ANALYSE_NODES` is **#807** —
which needs `.env` work only the operator can do:

- `ANALYSE_TRANSPORT_SECRET` (≥32 bytes, no default — an unset secret refuses
  to talk rather than signing with a development constant)
- the per-project key, THE SAME on every node in a project. A pseudonym
  computed under a different key is a different patient to the merge, and the
  failure is silent: the counts simply come out too high.
- `ANALYSE_NODES` on the coordinator, `ANALYSE_NODE_POLICY` +
  `ANALYSE_NODE_COHORT` per node
- a service key per CDR (already present for `analyse.pdhc`)

Ports 9112–9115 are inside analyse's own block, so Rule 16 is satisfied by
three node processes there; nothing outside this service needs to move.

Also still outstanding, and deliberately not faked: a **registered** spärr
being honoured. Every refusal above is demonstrated by changing an input, not
by writing a block into production ips. That write is the operator's call.

### Two caveats worth carrying forward

- `source_clinic_id` is taken as ONE value, from the first observation's
  performer. Correct for the currently seeded CDRs, where every row shares one
  performer org, and wrong in general — see the #712 note above, and **#782**.
- `completeness` reports `rows_by_author_org: {"(not recorded)": 16}`. cdr
  #665's attested `author_org_guid` lives on `clinical_context` and is not in
  the Observation resource, so the FHIR search cannot carry it; the reader maps
  the DECLARED `performer` instead, and the projection allowlist drops even
  that unless a spec variable names `meta.author_org`.

---

## #826 — the node stops fanning out one request per patient (2026-10-15)

`PATIENTS_PER_REQUEST` 1 -> **100**. A 60-patient cohort over three concepts is
3 requests per CDR instead of 180.

It was 1 because `patient=<a>,<b>` returned ZERO ROWS on every deployed CDR.
#826 deployed `_requested_patients` to **all four endpoints this client can
reach** — cdr1, cdr2, cdr3 and cdr_6 — each verified against production by
reading the returned SUBJECTS back. cdr_6 needed its own patch; it is a
different codebase, and patching three while leaving it single-valued would
have put the defect on exactly one federation member, which is worse than all
three because the pooled figure would still look reasonable.

### 100, not the 500 the CDRs advertise — and that is measured
All four CDRs run gunicorn at the default `limit_request_line = 4094`; a guid
plus its separator is 37 bytes. Bisected against cdr1:

    n=105 -> 200
    n=110 -> 400  "Request Line is too large"   (gunicorn, HTML body)

So `MAX_PATIENT_ALLOWLIST = 500` is unreachable and the CDRs' own "batch a
larger cohort" message is dead code — filed as **#831**. 100 guids is ~3.8 KB,
which also fits nginx's default 8 KB header buffer: **#830** will repoint these
reads from `host.docker.internal` onto the public subdomains, putting the
reverse proxy's limit in the path too.

The test asserts the REQUEST LINE LENGTH, not the constant, because the
constant is only a proxy for the thing that actually breaks.

### The second-order defect this introduced, and the fix
Batching moved cdr's page ceiling from per-patient to per-batch. Measured on
cdr2: ~650 rows per patient with no concept filter, so a **46-patient batch
reaches `MAX_COUNT = 30000`** and `_search` refuses — correctly, since cdr has
no offset parameter and `Bundle.total` reports the page size.

So the batch size alone would have turned a working cohort read into a hard
failure at around 46 patients, and only on the larger cohorts. Measured against
the unsplit code: a 40-patient batch raises `ReadError`; with the split it
returns all 40000 rows for all 40 patients.

`TruncatedRead` is now a `ReadError` subclass and `_read_batch` recovers by
subdividing — half the cohort is half the rows, and the two halves together are
the same answer. A subclass rather than a flag because of what the caller can DO
about it. Splitting rather than a smaller fixed batch because row density is a
property of the DATA, not of the client. A batch that fits is not split at all.

A SINGLE patient filling the page still raises: nothing left to subdivide, and a
statistic over an unknown fraction of one patient's rows reads exactly like a
real one. A cohort in which one patient is too large refuses the WHOLE read,
deliberately — the alternative is silently dropping that patient, which changes
the cohort without saying so.

### Verified on production
The real `NodeReader`, not a mock — which is the point, since #823's broken
client passed 579 mocked tests:

    cdr2  30 patients in ONE batch -> 19490 rows, 30 distinct, nothing outside
    cdr3  30 patients in ONE batch -> 19509 rows, 30 distinct, nothing outside
    cdr6  0 observations (purged 2026-10-09) — unit tests + structural probes

cdr2 holds exactly 30 patients / 19490 rows, under the 30000 ceiling, so a real
split cannot be triggered on live data; the 7 splitting tests and the direct
before/after measurement cover it.

### Deploy
The release dir was from 2026-09-30 and the container was AHEAD of it — last
session's #823/#824/#825 work was `docker cp`'d in. A `--build` would have
reverted all of it with a green health check. All 81 tracked `app/` files were
hashed first: the container differed from git in `reader.py` comments only, the
release dir in exactly 6 files, and nothing on the server was unique. Then sync
-> rebuild. Dependencies are 11/11 pinned, so the rebuild did not move them.

Rollback: image `analyse_pdhc-app:pre826`, source
`miserver:~/backups/predeploy/analyse.pdhc/pre826_20261015T115250Z.tgz`.

### Tests
654 pass (was 646). `tests/test_node_batch_splitting.py` is new (7), and two
existing tests that pinned the one-per-request shape now pin the batching —
including that batching drops nobody and asks about nobody twice, because a
cohort quietly shorter than the spec named produces a figure that looks
entirely reasonable.

## #806 — the DATA blocker has cleared (measured 2026-10-19)

#806's body says "BLOCKED ON DATA, not transport" and lists, measured
2026-10-09:

```
cdr1   health_observations   0 rows
cdr2   observation_history   0 rows
cdr3   observation_history   0 rows
cdr_6  cdr_6_observations    1,285,296 rows / 11,336 patients
```

**That is no longer the state.** Re-measured read-only on 2026-10-19:

| CDR | `observation` | distinct patients | ips-known | clinic-assigned |
|---|---|---|---|---|
| cdr1 | 1,942 | 3 | — | — |
| cdr2 | **19,490** | **30** | **30 / 30** | **30 / 30** |
| cdr3 | **19,509** | **30** | 30 | 30 |
| cdr_6 | 0 | 0 | — | — |

The data landed **2026-10-13**, four days after #806 was filed, with
`ingest_raw.source_service = sim.pdhc`. So the ticket's measurement was correct
when written and the blocker cleared afterwards — and by exactly the route
#806 itself recommended as cheapest: point sim at the ips cohort and split the
output across two CDRs.

Three things make this a real unblocking rather than a technicality:

- **All 30 are known to ips** — 30/30 match `patient_index.guid`, and 30/30
  have a `patient_clinic_assignments` row. That was the explicit requirement
  ("for patients ips knows about"); cdr_6's 11,336 orphans failing it is what
  made the gates undemonstrable before.
- **cdr2's and cdr3's cohorts are DIFFERENT.** A fan-out across two nodes
  holding distinct patients exercises the merge; identical cohorts would only
  have tested deduplication.
- **analyse can already read both**, verified read-only: `GET
  /api/v1/fhir/Observation?_count=1` returns 200 with an entry from each, using
  its 64-char service key, and `READ_ONLY_SERVICE_SOURCES` is present on both
  CDRs so the grant is narrowed (#760).

### A note on #806's evidence, not its conclusion

It measured `observation_history`, which is **0 on every CDR today despite the
data**, because history fills on UPDATE and every row here is a first write
(`version_id > 1` count is 0). So that column could not have distinguished "no
data" from "data, never updated". The conclusion was right — `observation` was
genuinely empty on 2026-10-09 — but the evidence chosen could not have shown
it. Measure the live table.

### Prerequisite checklist, as #806 states it

| # | prerequisite | state |
|---|---|---|
| 1 | data in >=2 CDRs for ips-known patients | **CLEARED** |
| 2 | a node per source | **NOT DONE — #807** |
| 3 | plan.pdhc reachable | OK (200 from analyse) |
| 4 | ips.pdhc reachable | OK (200 from analyse) |
| 5 | a registered service key per CDR | OK (reads 200; all 13 sso pairs verified by digest, #832) |
| 6 | one shared `ANALYSE_TRANSPORT_SECRET` | **UNSET** |
| 7 | the same project key on every node | **UNSET** |

Four of seven satisfied. **#806 is now blocked only on #807**, and #807's
remainder is operator work: `ANALYSE_NODES`, `ANALYSE_NODE_POLICY`,
`ANALYSE_NODE_COHORT`, `ANALYSE_TRANSPORT_SECRET` (>=32 bytes, no default) and
`ANALYSE_PROJECT_KEY` are all unset. `ANALYSE_ROLE=coordinator` is set.

### One caveat for #806's "done when"

Its acceptance requires the consent and spärr gates **observably** applied —
"a patient excluded at one node can be shown to be excluded, not merely
absent". All 30 patients sit in **one** organisation (`count(distinct
clinic_guid) = 1`), which is the same single-org population that holds #818.
Org-based exclusion therefore cannot be demonstrated on this cohort;
per-patient consent exclusion still can. Worth deciding which gate the
acceptance run will actually show before standing the nodes up, so the run is
not declared green on the half that happens to be demonstrable.

Not closing #806 and not recreating it: its body is wrong only in its headline,
the chain #806 <-> #807 references itself by number, and the board has no edit —
a delete-and-recreate would dangle both. This entry is the record.

## #806 / #807 — the federated stack runs against real CDRs (2026-10-19)

Two nodes deployed (9113 cdr2, 9114 cdr3), one image, role by configuration
per ADR-0005. A `spec-run` fans out to both and merges:

```
cdr2 ok n_patients=30 / cdr3 ok n_patients=30 / POOLED 60  (k_min_applied=5)
```

**60 was predicted before deployment** from the two cohort digests (30 + 30,
zero overlap). That is what makes it evidence rather than a green light: a
mismatched project key inflates the count above the union, silently.

### #806's acceptance, clause by clause

| clause | evidence |
|---|---|
| fans out to >1 real CDR-backed node | cdr2 and cdr3, both `ok=True` |
| merged result matches pooled | 60 = 30 + 30, as predicted |
| an unavailable source is not absorbed silently | pooled fell to 30 and the report said "1 of 2 sources did not answer" |
| **a patient excluded at one node can be SHOWN excluded** | see below |

The last clause, demonstrated on patient `019b9f94-d180-4e47-9f83-2de22dfb620b`
by flipping one boolean (`patient_index.ehds_opt_out`) and reverting:

```
baseline   pooled=60 cdr2=30 cdr3=30   ips: allowed=[019b9f94...] excluded=[]
opted out  ips: excluded=[{patient_guid: 019b9f94..., reason: 'ehds_opt_out'}]
re-run     pooled=59 cdr2=29 cdr3=30
reverted   pooled=60 cdr2=30 cdr3=30
```

Named patient, named reason, and **the drop is at cdr2 only** — so this shows
per-node enforcement, not a global filter. `statistics` is in
`EHDS_SECONDARY_PURPOSES`, which is why `ehds_opt_out` is the flag that bites.
The write was one row, one boolean, with the revert in a `trap` so it ran
regardless of outcome.

### Two gates still NOT demonstrated, recorded rather than claimed

- **Org-based spärr exclusion.** All 60 patients are assigned to UAS
  (`02b83b6b-2e31-4613-b80c-fc26ed984723`), so the organisation dimension
  cannot be exercised — the same single-org population that holds #818. Both
  nodes also carry UAS as their `source_clinic_id`, so the two-organisation
  trust boundary ADR-0005 models is not tested either: these are two stores of
  one organisation.
- **Fail-closed on an unreachable ips.** Attempted with a throwaway node
  pointed at a dead `IPS_BASE_URL`; the container failed to start because no
  `DATABASE_URL` was passed, so it demonstrated unreachability handling rather
  than fail-closed reading. Worth redoing.

What *was* observed, unplanned and more convincing than the test I intended:
with `source_clinic_id` absent from a node policy, the node refused with
"every patient is treated as blocked" and contributed zero rows. The spärr
gate fails closed on missing configuration.

### Deferred

Nodes for cdr1 (3 patients, gateway-fed) and cdr_6 (0 rows) are not deployed;
ports 9112 and 9115 stay reserved for them. #806's own rule: do not stand nodes
over empty databases to make this go green.

Six corrections the plan needed are in
`docs/analyse/807_node_topology_plan.md` §9 — the Colima bind-mount trap, the
required `source_clinic_id`, the per-project key naming, mandatory `--project`,
the bare-guid spec form, and per-process policy caching.

## #931 — analyse reads plan with a key (2026-11-16)
concept_display sends analyse's read_only plan key, read from the environment because fill_displays runs on a thread pool. pytest: 656 passed.

## #942 (2026-11-16): the canonical URI format is owned by termbank.pdhc (app/canonical_uri.py + conformance/canonical_uri_cases.json); the concept URN by plan.pdhc (planp/app/concept_urn.py + conformance/concept_urn_cases.json). Consumers keep byte-identical corpus copies in their tests; tools/check_canonical_uri_conformance.py in the workspace fails on drift or on a literal that breaks the grammar.

## 2026-11-18 — Cohort preview, CDR picker, minimum-measures slider deployed (8f4f04b)
Overlay deploy to analyse_pdhc-app, health 200, hashes match git. Live check (admin):
295 candidates; cdr1/2/3 counted_by_cdr, cdr6 counted_from_rows, none truncated;
cdr2-only restricts the counts; min_measures=20 keeps 156 of 295.
Rollback: image tag `:pre_preview`, files `*.pre_preview` in the release dir.
Known, not fixed: histogram/boxplot/export do not filter by cohort members.

## 2026-11-18 — Histogram, scatter, export scoped to cohort members (084e948), deployed
All three now count only cohort members (boxplot/trend already did). Tests
`tests/test_cohort_member_scoping.py` (3, fail on old code); two flow tests given
real members. Suite 680 pass. Deployed researcher.py 690a87fe82be → 387eaefd98cd,
health 200. Live: empty cohort → histogram n=0 (before: everyone readable).
Rollback: image `:pre_members`, file `researcher.py.pre_members`.

## 2026-11-20 — #842: cdr1 node deployed (port 9112)
Operator chose cdr1 as a federation source. cdr1 now holds 8 759 observations / 58 patients, all known to ips: 51 Hackathon_klin1, 6 Sim_vårdgivare, 1 KS.
- Policy `/Users/miserver/analyse_node_config/node_policy_cdr1.yaml` (copy of cdr2's): `cdr_base_url https://cdr1.pdhc.se`, `source_clinic_id` Hackathon_klin1 (66481e2f), synthetic, k_min 5. Validated with NodePolicy.load.
- `shared/node_cdr1.env` (no secrets): role=node, policy, cohort = the 51 Hackathon_klin1 patients. The 7 others are left out because spärr is asked about ONE source clinic.
- Server compose (`current/docker-compose.yml`, not in git) gained `node_cdr1`; only that service was built and started. Backup in `~/backups/predeploy/analyse.pdhc/pre842_20261120T062047Z/`.
- Verified: healthz 200; role=node; app/node + transport code identical to node_cdr2; unsigned node/run 401; coordinator node/run still 404.
- Federated run (ANALYSE_NODES given to that one command only, project 807-acceptance, sleep 9bbc1c9e): cdr1 ok n=51, cdr2/cdr3 ok n=0 (no sleep data there). Pooled describe n=51, mean 12.0 h. demographics.sex was "(missing)" for all 51.
- Before and after, identical: smokes cdr1 18, gateway 9, rosetta 10, analyse 9, dashboard 13, request 8, ips 10. cdr1 itself was not touched.
- Pending (operator, `.env`): `bash /tmp/add_cdr1_node.sh` adds cdr1 to ANALYSE_NODES in shared/.env and recreates only the coordinator, with auto-rollback.
- 2026-11-20 07:3xZ operator ran add_cdr1_node.sh: ANALYSE_NODES=cdr1,cdr2,cdr3 (service names), coordinator recreated, role=coordinator, node/run 404, health 200. spec-run WITHOUT any override: cdr1 ok n=51, cdr2/cdr3 ok n=0, pooled 51. Smokes analyse 9, dashboard 13, cdr1 18. Operator script deleted from /tmp.

## 2026-11-20 — Node reads demographics from its own CDR
- `NodeReader.read_demographics`: `GET /api/v1/fhir/Patient?patient=…`, same purpose headers, 503 fails closed, unasked patient raises; returns only sex and birth_year.
- `run_spec` reads them only when the spec uses `demographics.*` and attaches them after coarsening to patients with observation rows. Before this nothing filled demographics.* on a real node (cdr1: sex missing for 51/51).
- Needs cdr's Patient search fix deployed. Tests: tests/test_node_demographics.py (9, runner part mutation-checked). Suite 689 passed.

## 2026-11-22 — #1022 eps rename code DEPLOYED

- Overlay image on the running one, baseline-hashed first; rollback tag `:pre_eps`, replaced release files kept as `*.pre_eps.<ts>`.
- Health 200 and file hashes verified in the container; sibling smoke green before (pre-rename smoke) and after.
- No behaviour change until `EPS_*` is set in .env: operator script `/tmp/epsdep/eps_env.sh <group>` (refuses until https://eps.pdhc.se answers as eps.pdhc).
- Deployed analyse was BEHIND git (`__init__.py` on all four, `node/reader.py` on the app, `routes/researcher.py` on node_cdr2/3, which also lack `analyse/measure_counts.py`). So only the #1022 diff was laid on the DEPLOYED files (patch applied cleanly, py_compile ok); the pending commits were NOT shipped. Converging analyse onto git is still open.

## 2026-11-26 — #1058: research CSV exports report disclosures to record.pdhc (local, NOT deployed)

Every patient in a research CSV export now gets one FHIR R5 AuditEvent
(IHE BALP Privacy Disclosure, Source side) sent to
`POST {RECORD_BASE_URL}/api/v1/disclosures`.

What counts as a disclosure here (classified by what leaves analyse):

| export / surface | per-patient identifiable? | disclosure? | why |
|---|---|---|---|
| `GET /api/cohort/<id>/export` (CSV) | yes — eps patient GUID + value + time per row | **YES** | a file the researcher keeps; receipt = `analyse_audit` route `research_export` |
| `POST /analysis/export.csv` | no — k-suppressed aggregates | no | nothing in it names a patient |
| histogram / boxplot / trend, `/api/v1/stats` | no — aggregates / counts | no | |
| `POST /api/v1/node/run` | no — pseudonymised, disclosure-controlled partials | no | |
| cohort preview, scatter | yes, but on screen inside the tool | no (logged as READ by `@audit_read`) | not handed over; operator may decide otherwise |
| `/api/v1/observations`, `/canonical`, `/openehr` | yes, to `gateway.pdhc` only | no (here) | PDHC-internal; if gateway hands it on, that is gateway's disclosure |

- `app/disclosure.py` — one `BALP` constant (profile canonical, category DCM
  110106 Export, code iso-21089-lifecycle `disclose`, agent types 110153/110152,
  object-role 1/4), purpose `HRESCH`, builder, sender, backfill, CLI.
- Outbox `disclosure_outbox` (migration `0003_disclosure_outbox`), written in
  the SAME commit as the `research_export` receipt; one row per patient with ≥1
  row in the file; `source_event_id` = `<export_id>:<patient_guid>`
  (identifier system `https://analyse.pdhc.se/disclosure`). Entities carry
  version-specific `Observation/<id>/_history/<v>` references, a row count and
  the sha256 of the streamed file. The receipt's payload_snapshot gained
  `n_patients`, `sha256`, `complete`.
- The receipt is now written in a `finally`: a client disconnect or a CDR
  failure mid-stream still records what already left (`complete: false`).
  Before, a broken stream left no receipt at all.
- Send after commit in a daemon thread (`DISCLOSURE_SEND_MODE=thread`), never
  raising; stops after the first transport error. 201/200 → sent with record's
  id; else pending with a NAMED error (`http_403`, `transport_error: …`,
  `record_not_configured: RECORD_BASE_URL unset`). No URL fallback.
- `flask send-disclosures [--limit N] [--dry-run]` retries pending (exit 1 on a
  failure). `--backfill` (dry run) / `--backfill --apply` builds rows from old
  receipts: those never recorded which patients were in the file, so the
  cohort's members are used (upper bound, marked `backfilled`, no per-patient
  count); receipts with 0 rows and receipts whose cohort is gone are counted
  and skipped.
- Env (operator): `RECORD_BASE_URL=https://record.pdhc.se`,
  `RECORD_DISCLOSURE_KEY` (= record's `RECORD_DISCLOSURE_KEY_ANALYSE`).
- Tests: `tests/test_disclosure_1058.py` (18). Rollback and disconnect tests
  mutation-checked (fail when the outbox commits separately / without the
  `finally`); two controls show the never-blocks checks discriminate. Suite
  706 → 724 passed.
- Aligned the same day with record.pdhc's validator: the source event id
  travels in BOTH `identifier` and the extension
  `https://record.pdhc.se/fhir/StructureDefinition/source-event-id`; a 400 is
  terminal (`status='rejected'`, not re-sent), 401/403/5xx/network stay
  pending; >4999 references fall back to the summary entity; backfilled
  events carry `count=0` + `count_known=false`. A test re-implements record's
  rules independently (`record_validator_errors`, with a control). Suite 727.
- Deploy: record.pdhc's endpoint must be live first; `flask db upgrade`; then
  `send-disclosures --backfill` (read the counts) before `--apply`. Backfill
  numbers not measured — no local data. Known gap left as-is: if the receipt
  commit itself fails, the export is served without receipt or disclosure
  (pre-existing; logged as a warning).

## 2026-12-24 — time trends count patients
Deployed (app, node_cdr2, node_cdr3; rollback tag `:pretrend`). Each patient counts once per period. The curve
is drawn now (it never was). Suite 754. Checked live: describe/completeness across cdr2+cdr3. NOT checked live:
a trend, since no node's policy permits over_time. Open: the web page cannot start a live run
(`project=` should be `project_id=`, routes/analysis.py); see mirror.pdhc/newtask.txt 4.

## 2026-12-26 — the web page can run a live joint analysis (LIVE, rollback tag :prelive)
Operator approved opening cdr2 results to the page. Fixed: `project_id=`; page and command line share `run_configured`
(names sources without a node, refuses identifier-like output); every live run is written to analyse_audit and is not
shown if that fails (`record_run` had no caller); live example on systolic blood pressure. `ANALYSE_PROJECT_ID=807-acceptance` is set in shared/.env (not a secret). Suite 762.
Checked in production: cdr3 50 patients; cdr2 withheld, too few. The check left one run in the log (user `...-deploy-check`).
Not checked: a person using the page in a browser.

## 2026-12-27 — question form: measurement, clinic, period (NOT deployed)
`/analysis` is a form; the code page moved to `/analysis/expert` (researchers, admins). The spec has `clinics` and
`period` (whole months), applied at the node (`app/node/selection.py`), which withholds a source when the choice leaves
out 1 to 4 patients. Not covered: two narrow periods compared with each other. Care roles with the analysis phase get in,
for their own units only. Needs cdr.pdhc's `_pdhc_patient_org=1` and `clinics` in the concept inventory: deploy the CDRs
first, then app and nodes TOGETHER (an old node refuses the new spec fields). Suite 802, deliberate faults 15/15 caught.
Check at deploy: tzdata in the image; that rows in cdr2/cdr3 carry patient_org_guid and its names resolve in SSO.
