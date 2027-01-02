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

The form has five steps and shows **only the fields your question needs**. The
labels on the page are in Swedish; the English meaning is given here.

### 1. Choose the type of data (Välj typ av data)

Pick one of two roads. Each road has its own questions in step 2.

| Road | For | Questions |
|---|---|---|
| **Kontinuerliga mätvärden** (continuous measurements) | Numbers on a scale, such as blood pressure, pulse or PEF | F1, F2, F4, F5, F7, F8, F9, F10, F11, and F12 as linear regression |
| **Envals- och flervalssvar, ja/nej** (single or multiple choice, yes/no) | Coded answers, such as EQ-5D-5L or coded note signals | F3, F6, and F12 as logistic regression |

Changing road selects that road's first question: the summary (F1) or the
shares per answer (F3).

### 2. What do you want to know? (Vad vill du veta?)

Pick one question. You never choose a statistical test: the tool picks the
right method for the question. The survival curve and logistic regression need
a **yes/no answer** (ja/nej-svar): a coded answer stored as 0 or 1, for example
"readmitted" or "smoker". If there is none, the form says so ("Det finns inga
ja/nej-svar") and those two cannot be selected.

| Choice on the page | In English | What you get |
|---|---|---|
| Sammanfattning: medelvärde och spridning | **F1 Summary** | Number of patients, average with its confidence interval, and a histogram |
| Fördelning: hur värdena fördelar sig | **F2 Distribution** | Histogram of the values, with the same figures as a table |
| Andelar per svarsalternativ | **F3 Shares per answer** | Number of patients per category (for example sex, a yes/no answer, or how many times a measurement was recorded) |
| Täckning: hur många som har värden | **F4 Completeness** | How many patients have a value, and the share missing, per measurement |
| Samband mellan två mätvärden, med regressionslinje | **F5 Association** | Correlation, a fitted regression line with a shaded confidence band, and the line's statistics |
| Korstabell: två svar mot varandra | **F6 Cross-table** | A two-way table with row and column totals, chi-square and Cramér's V |
| Jämför grupper | **F7 Compare groups** | Average of the measurement per group, with confidence intervals, and the difference between each pair of groups. The groups are the answers to a question, sex, or two age groups |
| Förlopp över tid | **F9 Course over time** | Average per week, month or quarter since each patient's first measurement, with a confidence band |
| Förändring hos samma patienter: före och efter | **F10 Before and after** | Each patient's first value against their latest: average change, its confidence interval, a paired t-test, effect size and how many improved |
| Skogsdiagram: jämför källor eller kliniker | **F8 Forest plot** | One estimate per source or clinic with its confidence interval, two pooled estimates (fixed effect and random effects) and how much the sites disagree (heterogeneity) |
| Överlevnadskurva: tid till händelse (Kaplan–Meier) | **F11 Survival curve** | The share of patients still free of an event over time, with a confidence band, the median time and, for two or more groups, a log-rank test |
| Linjär regression / Logistisk regression | **F12 Multivariable regression** | How an outcome depends on up to ten explanatory variables at once: linear regression for a measurement, logistic regression (odds ratios) for a yes/no outcome |

### 3. Choose measurement or answer (Välj mätvärde / Välj svar)

On the first road, choose the measurement. The question is about **patients who
have at least one value of it** in the chosen period. Where it matters, also
choose whether a patient with several values counts with their average or their
latest value.

On the second road there is no measurement to choose. The question is about
**patients who have the answer you pick** (in a cross-table: both answers; in a
logistic regression: the outcome). One exception: to count **sex** alone, also
choose a measurement, which says among which patients.

Each row reads **name (unit) · number of readings · GUID**, for example
`bp_systolic (mmHg) · 3 400 mätningar · 64928bff…`. Use the GUID to tell apart
concepts with similar names, and the number to see which one holds the data.
The same GUIDs are shown in the other lists.

- The number covers all clinics and all time, not your filters.
- `minst` (at least) means that a source is not included: it did not answer, or
  fewer than five of its patients have the value.
- `antal visas inte` means that no source could show its number safely.
- Care staff limited to their own clinics see the GUID but no number.

The other fields appear when the question uses them:

| Field on the page | In English | Used by |
|---|---|---|
| Om en patient har flera värden | **If a patient has several values**: average or latest. In logistic regression it applies to the explanatory measurements | F1, F2, F4, F5, F7, F8, F12 |
| Andra mätvärdet | **Second measurement** (optional for F4). The same measurement twice makes F5 compare each patient's first value with their latest | F4, F5 |
| Svar att räkna | **Answer to count** | F3 |
| Korstabellens rader / kolumner | **Cross-table rows / columns**: two different answers | F6 |
| Dela in patienterna efter | **Group the patients by**: the answer to a question or sex (Svar på envals-/flervalsfråga eller kön), or an age limit (Åldersgräns) | F7 |
| Svar som delar in patienterna | **Answer that groups the patients**: one group per answer. A patient's latest answer counts, also for a question where several answers are allowed, so nobody is in two groups. Patients without an answer are in no group | F7 by answer |
| Åldersgräns | **Age limit**: under the limit against the limit and older | F7 by age |
| Tidssteg | **Time step**: per week (12 weeks), per month (12 months) or per quarter (2 years). Day 0 is each patient's own first measurement | F9 |
| Vilken riktning är bättre? | **Which direction is better?** If stated, the answer also shows the share of patients who improved | F10 |
| Varje rad i skogsdiagrammet | **Each row of the forest plot**: per source (Per källa) or per clinic (Per klinik) | F8 |
| Jämför ja mot nej | **Compare yes with no** (optional). Without it each row is the average of the measurement; with it each row is the difference in average, yes minus no | F8 |
| Händelse | **Event**: the yes/no answer the curve is about (1 = it happened, 0 = followed without it). The time is the chosen measurement, the patient's latest value, for example follow-up time in days | F11 |
| Dela upp kurvan efter | **Split the curve by** (optional): sex, a coded answer or a number of measurements; one curve per group, at most 12 | F11 |
| Minsta tidssteg | **Smallest time step**: 7, 14, 30 (default), 60, 90, 180 or 365, in the time's own unit | F11 |
| Ja/nej-utfall | **Yes/no outcome** | F12 logistic |
| Förklarande variabler | **Explanatory variables**: tick 1 to 10. Measurements, yes/no answers, the number of measurements of something, and birth year | F12 |

**Small answer groups in F7.** With two groups, nothing is shown if either is
too small. With three or more answers, the small groups are left out and the
others are still compared; sometimes a larger group is left out as well, so
that the small ones cannot be worked out. The answer says that this happened,
but not which answers it concerns.

The outcome cannot also be an explanatory variable. Explanatory variables
must be numbers or coded 0/1; a category such as sex cannot be used directly.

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
  Only patients whose own consent settings allow it are included. Every
  question from the form is asked for statistics, which counts as quality
  follow-up (statistical process control). Wherever a source checks each
  patient's own consent settings, it therefore requires consent to quality
  follow-up. This choice can add a requirement, never remove one.
- **Minimum completeness** — the share (0–100 %) of the question's
  measurements a patient must have a value for.
- **Count patients in several regions once** (cross-region travelling-patient
  deduplication) — see "Patients who appear in more than one region" below.

If a filter leaves out only a few patients (between 1 and k − 1), that CDR
gives **no figure at all** and the answer says so. Otherwise someone could ask
the question with and without the filter and work out the few patients' values
by subtraction. Widen the filter, or remove it, to get an answer.

### 5. Protection and certainty in the answer (Skydd och säkerhet i svaret)

This step is folded and shows the current levels, normally `k = 5 · 95 % KI`.
Click it to change them.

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

### Forest plot (F8)

Each row of the chart is one site: a source (region or care provider) or a
clinic. The **square** is the site's estimate and the **horizontal line** its
confidence interval; a bigger square means the site weighs more in the pooled
result, because its estimate is more precise. Below them are two
**diamonds**: the pooled estimate with a fixed-effect model and with a
random-effects model (DerSimonian–Laird). The width of a diamond is its
confidence interval. A dashed vertical line marks 0 (no difference) when you
compare yes with no, and the pooled average otherwise.

The table gives each site's number of patients, estimate, standard error
(SE), confidence interval and weight in each model, and a heterogeneity
summary:

- **Cochran's Q**, its degrees of freedom (df) and **p** — whether the sites
  differ more than chance would explain.
- **I²** — the share (0–100 %) of the variation between sites that chance
  does not explain. Around 25 % is low, 50 % moderate, 75 % high.
- **τ²** — the estimated variance between the sites' true values. It is 0
  when the sites agree, and then the two models give the same answer.

When the sites disagree, prefer the random-effects diamond: it is wider
because it allows for real differences between sites. A site with fewer than
k patients (or, when comparing, fewer than k in either the yes or the no
group) is shown as "dold: <k patienter" (hidden). With fewer than two sites
left, nothing is pooled and no heterogeneity is shown.

### Survival curve (F11)

The curve starts at 100 % and steps down each time patients have the event.
It shows the **share still free of the event** over time, with a shaded
confidence band, and a dashed line at 50 %. The **median time** is when the
curve first reaches 50 % or below; "ej nådd" means it never did. With two or
more groups, each has its own colour and line style, and the **log-rank
test** (χ², df, p) says whether the curves differ more than chance would
explain. It compares them over the time all the groups cover.

To protect patients, the curve is coarser than a textbook one:

- Times are shown only as **intervals** (at least the smallest time step, and
  doubled as often as needed). No patient's own event time is shown.
- No interval shows between 1 and k − 1 events.
- **The tail is truncated**: each curve stops where fewer than k patients
  remain under follow-up. A short tick marks the end of each curve, and the
  table's "Kurvan visas till" (curve shown until) gives the time.
- A group with too few patients or events is left out, and the card says so.

The table lists, per interval, the patients at risk (I riskzonen), events
(Händelser), censored patients (Censurerade, followed without the event until
then), S(t) and its confidence interval.

### Multivariable regression (F12)

Each explanatory variable's effect is **adjusted for the others** in the
model. The chart shows one row per variable: the estimate and its confidence
interval, and a dashed line at "no effect".

- **Linear regression** (Linjär): β is how much the outcome changes, on
  average, for one unit of the variable with the others held fixed. The line
  of no effect is at 0. The table gives β, its standard error (SE), the
  confidence interval, t and p, and for the whole model R², adjusted R², the F
  test and the number of patients (n).
- **Logistic regression** (Logistisk): the **odds ratio** (Oddskvot, OR) is
  how the odds of the outcome change for one unit of the variable; 1 means no
  effect, 2 doubles the odds, 0.5 halves them. The chart uses a logarithmic
  scale so that 0.5 and 2 lie equally far from 1. The table gives β, OR, the
  OR's confidence interval, z and p, and for the model McFadden's pseudo-R²,
  the log-likelihood, n, the number with the outcome, whether the fit
  converged, and the number of iterations.

No coefficients are shown when there are too few patients for the number of
variables, a yes/no variable has fewer than k patients in one group, the
outcome has fewer than k patients with or without it (logistic), the
variables are too closely related ("hänger för tätt ihop"), or the fit did
not converge. Only patients with a value for every variable are included. A
regression describes how values move together; it does not show that one
causes another.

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
  written inside the image. This includes the forest plot, the survival curve
  and the regression chart.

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

## Researcher workspace (cohorts)

The researcher workspace (`/researcher`) starts with all material: every
source, every age and every gender. Narrow it in the **Demographics** card:

- **Lower age** and **Upper age** are inclusive. Leave one blank for no limit.
- **Gender**: Male and Female are both ticked by default, which applies no
  gender filter at all, so patients with another or no recorded gender are
  also included. Untick one to keep only the other. At least one must be
  ticked.

The controls and the JSON predicate follow each other. **Reset** returns to
all material.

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
