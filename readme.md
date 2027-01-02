# analyse.pdhc

Federated, privacy-preserving group analysis for the PDHC platform.

analyse.pdhc answers questions about **groups of patients** across several
pseudonymised clinical data repositories (CDRs) without any patient row
leaving the CDR that holds it. Each CDR has an **analysis node** beside it
that computes the answer locally and returns only k-anonymised aggregates,
signed for the coordinator. The **coordinator** merges them, applies
disclosure control again and shows the result.

It is the group / population half of the old dashboard, gated on the
**analysis phase** of a PDHC account. Single-patient views belong to the
clinical dashboard and are not here.

- User guide: [docs/user_manual.md](docs/user_manual.md)
- Technical documentation: [docs/technical.md](docs/technical.md)
- Engine details (Phase 3): [docs/analyse/phase3-engine.md](docs/analyse/phase3-engine.md)
- Forest plot, Kaplan–Meier and multivariable engine (Phase 5): [docs/analyse/phase5-engine.md](docs/analyse/phase5-engine.md)
- Node policy reference: [docs/analyse/node-policy.md](docs/analyse/node-policy.md)
- Architecture decisions: [docs/analyse/decisions/](docs/analyse/decisions/)

## What it can answer

From the plain-language question form at `/analysis`:

| | Question | Engine analysis |
|---|---|---|
| F1 | Summary: average and spread | `describe` |
| F2 | Distribution (histogram) | `histogram` |
| F3 | Shares per answer category | `frequency` |
| F4 | Completeness: who has values | `completeness` |
| F5 | Association of two measurements, with regression line and confidence band | `correlation` (exact federated OLS) |
| F6 | Cross-table of two answers, with chi-square and Cramér's V | `crosstab` |
| F7 | Compare groups: a measurement by answer, sex or age limit | `compare_groups` |
| F9 | Course over time | `over_time` |
| F10 | Before-and-after change in the same patients | `paired_change` |
| F8 | Forest plot: one estimate per source or clinic, pooled by fixed-effect and random-effects (DerSimonian–Laird) meta-analysis, with heterogeneity (Q, I², τ²) | `forest` |
| F11 | Survival curve (Kaplan–Meier) with confidence band, median time and log-rank test | `kaplan_meier` |
| F12 | Multivariable regression: linear (exact, one round) or logistic (federated Newton–Raphson, odds ratios) | `multivariable` |
| F13 | Export: aggregate CSV, JSON analysis receipt, SVG chart | export routes |

Every answer carries its **anonymity threshold** (`k = 5`, `10` or `20`,
never below a node's own floor) and its **confidence level** (90, 95 or 99 %).
Cohorts can be narrowed by clinic, period, age, sex, the patient's own consent
and data completeness, and patients who appear in several regions can be
estimated once (travelling-patient deduplication).

Researchers and administrators can also write a question as a JSON analysis
specification at `/analysis/expert`.

## Privacy in one paragraph

No patient-level data leaves a node. Groups smaller than `k` are shown as
`<k`; a second cell is hidden when the first could otherwise be worked out
from a total; a question that differs from a wider one by only a few patients
is refused at the node (the difference-attack guard). Scatter plots are never
drawn, and a survival curve shows times only as intervals and stops before
fewer than `k` patients remain at risk. Exports contain the same k-safe aggregates as the page and nothing
else. Every run and every export is logged. Questions from the form use the
`statistics` purpose; where a node checks a patient's own consent flags,
`statistics` needs the quality follow-up flag (statistical process control is
part of quality follow-up). See
[docs/technical.md](docs/technical.md#disclosure-control).

## Identity and ports

| Thing | Value |
|---|---|
| App port | 9110 (loopback only; public traffic arrives through the reverse proxy) |
| Database port | 9111 (loopback only) |
| Compose project | `analyse_pdhc` |
| Containers | `analyse_pdhc_app`, `analyse_pdhc_db` |
| Health | `/healthz` and `/api/v1/health` (503 when degraded) |
| Service name | `analyse.pdhc` |
| Outbound CDR read key (name only) | `ANALYSE_PDHC_SERVICE_KEY` |
| Inbound service caller | `gateway.pdhc` |

Secrets are never kept in this repository. The `.env` file holds them on the
host; `analyse_app/.env.example` lists the variable names.

## Running it locally

On a development machine, in a terminal, in the repository folder:

1. Copy `analyse_app/.env.example` to `analyse_app/.env` and fill in the
   secret values. Keep `AUTH_MODE=off` for local development.
2. Run `./start.sh`. It builds and starts only the `analyse_pdhc` compose
   project, runs the database migrations (`flask db upgrade`) and probes
   `/healthz`.
3. Open `http://127.0.0.1:9110/analysis`. With no nodes configured the page
   answers from a synthetic federation and says so on every answer.

## Tests

On a development machine, in a terminal, in the `analyse_app` folder:

```sh
uv venv --python 3.12 /tmp/analyse-venv
VIRTUAL_ENV=/tmp/analyse-venv uv pip install -r requirements.txt pytest
/tmp/analyse-venv/bin/python -m pytest -q
rm -rf /tmp/analyse-venv
```

The suite is offline and hermetic (SQLite in memory, `AUTH_MODE=off`, every
network call patched). On 2026-12-30 it gave 1160 passed, 20 skipped.

## Deployment

Deployment to the server is an operator task and is not described here. The
container entrypoint runs `flask db upgrade` before starting gunicorn, so a
new release applies migration `0004_analysis_run` (Phase 4 exports)
automatically. Node policies are configured per node by the organisation that
owns the CDR; see [docs/analyse/node-policy.md](docs/analyse/node-policy.md).

## Also in this service

- The researcher cohort engine (`/api/cohort…`), analysis phase and
  researcher role, audited.
- Federated endpoints for `gateway.pdhc`: `/api/v1/observations`,
  `/api/v1/stats`, `/api/v1/canonical/<table>`, `/api/v1/openehr/*`. The two
  that return a named patient's rows require a declared `X-Access-Purpose`.
  Who may call what lives in `app/analyse/callers.py`.
- SSO web login (`/auth/login`, `/auth/callback`, `/auth/logout`).

## Not in this service

Nurse single-patient views, `/charts`, CDR1 care-delivery reads, the patient
picker, saved designs and per-patient spärr lifting. They belong to the
clinical dashboard.
