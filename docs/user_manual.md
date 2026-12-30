# analyse.pdhc — user manual

analyse.pdhc answers questions about **groups of patients** across the
regional clinical data repositories (CDRs) of the PDHC platform. You ask in
plain words; you get a sentence, a chart and a table. You never see a single
patient, and nobody can work one out from what you see.

This manual covers the question form at `/analysis`, which needs no
statistical training. The last sections cover the expert JSON workspace and
the researcher cohort engine.

## Who can use it

You need the **analysis phase** on your PDHC account, or SU administration.

| Role | What you can do |
|---|---|
| Doctor, nurse, quality registry reporter, local quality lead | Ask questions about **your own care units** only |
| Researcher, administrator | Ask about **every** care unit, and write questions as code at `/analysis/expert` |
| Other roles | No access; you get "403 Forbidden" |

## Logging in

1. Open `https://analyse.pdhc.se/analysis` in your web browser.
2. You are sent to the PDHC single sign-on page. Sign in as usual.
3. You land on the question form ("Kvalitetsuppföljning").

Your session is re-checked with single sign-on on every action. If you log
out, or an administrator ends your session, access stops at once.

## Asking a question, step by step

The form has five parts. The labels on the page are in Swedish; the English
meaning is given here.

### 1. What do you want to know? (Vad vill du veta?)

Pick one question. You never choose a statistical test: the tool picks the
right method for the question.

| Choice on the page | In English | What you get |
|---|---|---|
| Sammanfattning: medelvärde och spridning | **F1 Summary** | Number of patients, average with its confidence interval, and a histogram |
| Fördelning: hur värdena fördelar sig | **F2 Distribution** | Histogram of the values, with the same figures as a table |
| Andelar per svarsalternativ | **F3 Shares per answer** | Number of patients per category (for example sex, a yes/no answer, or how many times a measurement was recorded) |
| Täckning: hur många som har värden | **F4 Completeness** | How many patients have a value, and the share missing, per measurement |
| Samband mellan två mätvärden, med regressionslinje | **F5 Association** | Correlation, a fitted regression line with a shaded confidence band, and the line's statistics |
| Korstabell: två svar mot varandra | **F6 Cross-table** | A two-way table with row and column totals, chi-square and Cramér's V |
| Jämför åldersgrupper | **F7 Compare groups** | Average per age group with confidence intervals, and the difference between the groups |
| Förlopp över tid | **F9 Course over time** | Average per week, month or quarter since each patient's first measurement, with a confidence band |
| Förändring hos samma patienter: före och efter | **F10 Before and after** | Each patient's first value against their latest: average change, its confidence interval, a paired t-test, effect size and how many improved |

### 2. Measurement (Mätvärde)

Choose the measurement. The question is about **patients who have at least
one value of it** in the chosen period. If a patient has several values, choose
whether to use their average or their latest value.

### 3. Only for some questions (Bara för vissa frågor)

Fill in only the fields your question needs; the others are ignored.

- **Second measurement** — for F5 (association) and F4 (completeness). If you
  pick the same measurement twice, F5 compares each patient's first value with
  their latest.
- **What is counted** and **cross-table columns** — for F3 and F6. Choose two
  different answers for a cross-table.
- **Age limit** — for F7: under the limit against the limit and older.
- **Time step** — for F9: per week (12 weeks), per month (12 months) or per
  quarter (2 years). Day 0 is each patient's own first measurement.
- **Which direction is better?** — for F10. Say whether a lower or a higher
  value is an improvement, and the answer also shows the share of patients who
  improved.

### 4. Which patients (Vilka patienter)

These filters narrow the group. They are applied inside each CDR, before
anything is counted.

- **Clinic** — the patient's own care unit when the measurement was ordered,
  not who performed it. Care staff see only their own units.
- **Period** — whole years, quarters or the last twelve whole months. There are
  no free dates on purpose: two questions a day apart could single out the
  patients measured that day.
- **Lowest and highest age** — age in whole years at the end of the period,
  from birth year and month.
- **Sex** — female, male, other, unknown. Ticking none includes everyone. A
  patient with no recorded sex counts as "unknown".
- **Consent the patient must have given** — quality follow-up or research.
  Only patients whose own consent settings allow it are included.
- **Minimum completeness** — the share (0–100 %) of the question's
  measurements a patient must have a value for.
- **Count patients in several regions once** (cross-region travelling-patient
  deduplication) — see "Patients who appear in more than one region" below.

If a filter leaves out only a few patients (between 1 and k − 1), that CDR
gives **no figure at all** and the answer says so. Otherwise someone could ask
the question with and without the filter and work out the few patients' values
by subtraction. Widen the filter, or remove it, to get an answer.

### 5. Protection and certainty in the answer (Skydd och säkerhet i svaret)

- **Anonymity level (k)** — the smallest group the answer may show:
  - `k = 5` (default) — the platform standard.
  - `k = 10` — stricter; use it for sensitive measurements or reports that are
    shared widely.
  - `k = 20` — strictest; use it for small populations or public reports.

  Each CDR also has its own minimum, set by the organisation that owns the
  data. The tool always uses the **higher** of your choice and that minimum,
  so you can make an answer stricter but never looser.
- **Confidence level** — 90 %, 95 % (default) or 99 %. A higher level gives a
  wider interval that is more likely to contain the true value. Use 95 % unless
  you have a reason not to; use the same level when you compare two answers.

Press **Visa svaret** (show the answer).

## Reading the answer

Every result card ends with a line like:

> Anonymity threshold: k ≥ 10 · Secondary suppression active · CI level 95%

It tells you the smallest group that could be shown and the confidence level
of every interval on the card. The same line is in every export.

### `<k`: a hidden figure

A count shown as `<5` (or `<10`, `<20`) means **between 1 and k − 1 patients**.
It never means zero. In a cross-table, a second cell is sometimes hidden as
well ("secondary suppression"), so the first hidden cell cannot be worked out
from the row or column total. When any cell of a cross-table is hidden, the
chi-square test is not shown either ("withheld due to cell suppression"),
because it could be used to work out the hidden cells.

"Too few patients to show…" means the whole group was below k.

### The regression line (F5)

The chart shows the **fitted line** and a **shaded confidence band** at your
chosen level. It does **not** show a dot per patient: each dot would be a real
person. The line is drawn over a rounded range covering the middle 90 % of the
first measurement, never its true lowest or highest value. The table gives:

- **Slope** — how much the second measurement changes, on average, for one
  unit of the first, with its confidence interval.
- **Intercept** — where the line crosses zero on the first measurement.
- **r** and **R²** — the strength of the association (0 = none, 1 = perfect).
- **p** — how surprising the slope would be if there were no association.

An association between two measurements says nothing about why they move
together.

### Before and after (F10)

The average change is the latest value minus the first value, per patient,
averaged. A confidence interval that does not include 0 suggests a real
change. The counts of patients who went up, down or stayed the same are hidden
together if any one of them is below k. A change over time does not by itself
say why it happened.

### Patients who appear in more than one region

A patient treated in two regions has a record in each region's CDR. Without
deduplication they are counted twice. With the checkbox ticked, each CDR sends
an anonymous **sketch** (a HyperLogLog) of a study-scoped token for its
patients; no token and no patient leaves the CDR. The answer then shows a blue
box with:

- the **sum over the sources** (counts a travelling patient once per region),
- the **estimated number of unique patients** and the estimated overlap
  (typical error about 1–2 %),
- the estimated overlap between each pair of sources.

If fewer than k patients appear in more than one source, the overlap is shown
as `<k` and the unique count is hidden, because such a small group of
travellers could be identified. The figures on the result cards are still per
source summed; the box tells you how much they overlap.

## Exporting a result (F13)

Open **Exportera resultatet …** under the answer. It reminds you that an
export contains **only aggregate, k-anonymised statistics**, then offers:

- **Tabeller (CSV)** — the result tables. The first lines start with `#` and
  give the anonymity threshold, `effective_k`, the confidence level, the spec
  hash, the run id, whether the data were synthetic, and the time. Hidden
  values are exported as `<k`.
- **Analyskvitto (JSON)** — the analysis receipt: the exact question
  (specification) and its hash, the threshold, the confidence level, which
  sources took part, the time, the aggregate results and the deduplication
  summary. Someone with the right access can rerun the same question from it.
- **Diagram (SVG)** — each chart as an image file, with the anonymity line
  written inside the image.

Only you can export your own runs, for 24 hours after you ran them. Every
export is logged.

## Synthetic data

When no real CDR nodes are connected, the form answers from **synthetic**
(generated) patients and says so in a yellow box and in every export
("SYNTHETIC — generated data, no real patients"). The numbers then describe
nobody.

## Expert workspace (researchers and administrators)

`/analysis/expert` accepts a question written as a JSON analysis
specification. The specification is checked before anything runs, and an
error message says what is wrong. The fields are described in
`docs/analyse/phase3-engine.md` and `docs/analyse/analysis-spec-v1.schema.json`.
Results show the same cards, stamps and export panel as the question form.

## Researcher cohort engine (JSON API)

Researchers can also define a persisted **cohort** by a JSON filter and read
aggregate views of it through the `/api/cohort…` JSON endpoints. These endpoints are for research
projects with consent per project; members are consent-filtered on every read
and the request fails closed (503) if the consent service cannot be reached.

## Privacy and audit

Every question, every run at each CDR and every export is recorded in the
analyse audit log: who, when, which question (by its hash) and which sources.
Patient counts in the log are suppressed the same way as on the page. The log
satisfies the Patient Data Act's requirements for access control records.
Treat even aggregate results as sensitive, and export only what you need.

## Getting help

- "Analysen kunde inte köras just nu" — the analysis could not run (a source
  or the consent service did not answer). Nothing is shown; try again shortly.
- A source listed as "färre än k patienter" or "ingår inte" — that source had
  too few patients for your choices. Try a longer period or more clinics.
- For access problems, contact your PDHC administrator.
