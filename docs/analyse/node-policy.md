# Node policy — the operator's reference

Ticket #654 · One file per node, owned by **the organisation behind that CDR**.

A node runs beside one CDR. The organisation responsible for those rows
decides what may be asked of them, and **the coordinator cannot override any
of it**. A policy a coordinator could relax would be a suggestion.

## The file

```yaml
node_id: cdr_uppsala                       # required
cdr_base_url: http://127.0.0.1:9046        # required

# The organisation whose data this CDR holds, as sso.pdhc knows it (#717).
# REQUIRED IN PRACTICE: spärr is a question about a SOURCE — ips answers
# "is data from source X readable for patient P" — so without this no
# verdict can be obtained and the node refuses to run rather than
# computing over patients whose block status is unknown.
source_clinic_id: 7a69ab02-...             # required before the node can run

# Purposes this organisation permits. From the PLATFORM's closed enum:
#   research | statistics | quality_registry
# An EMPTY or absent list means this node answers NOTHING.
permitted_purposes:
  - statistics
  - quality_registry

# Analysis types permitted. Absent means all of:
#   describe, histogram, frequency, correlation,
#   compare_groups, over_time, completeness, crosstab, paired_change,
#   forest, kaplan_meier, multivariable   (the last three: Phase 5a)
permitted_analyses:
  - describe
  - frequency
  - completeness

# This organisation's minimum cell size. A coordinator may ask for STRICTER
# and get it; asking for looser silently yields this value.
k_min: 5

# May this node's figures be combined into a pooled total, or may they only
# be shown attributed to this source?
may_pool: true

# May rows AUTHORED by another organisation, but stored in this CDR, be used?
# Answerable at all only since cdr #665 added author_org_guid.
may_use_other_orgs_rows: false

# synthetic | live. Live also requires an explicit allow_live at run time.
data_mode: synthetic

# Phase 3: read each patient's own consent_flags block (Common Pseudonymised
# CDR Format v1.0) on every run and enforce it at this node, fail-closed.
# Needed where the CDR has no eps link (cdrnorrland). Default false.
local_consent_flags: false
```

When this node reads `consent_flags`, the purpose decides which flag must be
true (`app/node/selection.py::PURPOSE_CONSENT_FLAGS`): `statistics` →
`quality_followup` (confirmed by Martin, 2026-12-30: statistical process
control is part of quality follow-up), `quality_registry` →
`quality_followup` and `research` → `research`. `sparr_active` and
`opt_out_secondary_use` must be false for every purpose.

## Why the defaults lean the way they do

**No stated purposes means the node answers nothing.** A policy someone
created and forgot to fill in should refuse, not permit. Every other default
here is permissive-looking because it is safe; this one is not, so it fails
closed.

**An unknown key fails the load.** `k_minimum: 5` does not quietly become
nothing — it raises. A misspelled key is a control the organisation believes
it has and does not, which is worse than having no control at all.

**`may_use_other_orgs_rows` defaults to `false`.** A CDR may physically hold
rows authored elsewhere. Using them is a decision for the authoring
organisation, not the storing one, so the storing organisation cannot grant it
by inaction.

**`data_mode` defaults to `synthetic`.** It must not be possible to point this
tool at real patients by forgetting a flag.

## What the node does with it

Checked **before anything is read**:

1. the spec's `purpose` is in `permitted_purposes`, else refuse
2. every analysis type is in `permitted_analyses`, else refuse
3. `data_mode` is synthetic, or `allow_live` was passed deliberately

Then, per run: the node applies `effective_k = max(spec k_min, coordinator
request, this policy's k_min)` (Phase 3) — a caller can make a figure
stricter, never looser — and stamps it on its answer. It is applied at the node, and again at the coordinator
under the **strictest** contributing policy. `may_pool: false` keeps this
node's figures out of the pooled total; they are reported for this source
alone, and the result says so in words.

## The audit trail

Every run writes **two** rows: one to the platform log, and one locally on the
node. The local one is the point — an organisation whose rows sit in another
organisation's CDR can still see that its data was used.

Counts in the audit are written **suppressed**. An audit log is read by more
people than a result is, and a per-source count of 3 discloses as much sitting
in an audit row as it would in a table.
