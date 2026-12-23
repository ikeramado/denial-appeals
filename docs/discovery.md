# Discovery: denial-appeals

Step 0, piece 1. It describes what exists; it changes nothing.

## The repo

Greenfield. The only commit is `inicio` (9ff88eb), with no files. There is no build, no tests,
no CI and no conventions yet. Baseline: nothing passes, because nothing exists.

The proposed profile assumes Python 3.12 with `uv`, `pytest` and `ruff`. Python 3.12.3 and
uv 0.11.29 are installed on this machine; pytest and ruff are dev dependencies that `uv sync`
installs from `uv.lock`, which pins pytest 9.2.0 and ruff 0.17.8.

## The data

California DMHC Independent Medical Review (IMR) determinations, on the CHHS open data portal
(CKAN). Checked on 2026-12-21 through the keyless API.

- Dataset: "Independent Medical Review (IMR) Determinations, Trend", package
  `b79b3447-4c10-4ae6-84e2-1076f83bb24e`, published by the Department of Managed Health Care.
- Resource: `3340c5d7-4054-4d03-90e0-5f44290ed095`, datastore active, last modified
  2026-06-01. A data dictionary is a separate resource (`2c5c2144-138f-4feb-b2af-a1176995e1b1`).
- Endpoints: `https://data.chhs.ca.gov/api/3/action/datastore_search?resource_id=...` and
  `datastore_search_sql`. The proxy returned intermittent 502s; `curl --retry` got through.
- Rows: 42,749 (the API's `total`).
- Fields: `_id`, `ReferenceID`, `ReportYear`, `DiagnosisCategory`, `DiagnosisSubCategory`,
  `TreatmentCategory`, `TreatmentSubCategory`, `Determination`, `Type`, `AgeRange`,
  `PatientGender`, `IMRType`, `DaysToReview`, `DaysToAdopt`, `Findings`.
- License: the package's `license_id` and `license_title` are empty. The portal's terms pages
  answer 403 to automated clients, so the terms of use are not yet read.

### Shape of `Findings`

One free-text field, written by the reviewer after the decision. An invented example with the
same shape:

> Findings: The physician reviewer found that a patient has requested authorization and
> coverage for Drug A. The patient has a history of condition B [...] confirming the diagnosis
> of B. [...] continued therapy is appropriate [...]. Therefore, the requested Drug A is
> medically necessary [...].Final Result: The reviewer determined that the medication is
> medically necessary [...]

It holds three things in one string: the case's facts, the reviewer's reasoning, and the
result. The result is marked by `Final Result:`; the reasoning is not marked and sits in the
same sentences as the facts ("confirming the diagnosis", "is appropriate").

### Size by treatment and type

Largest groups, from `datastore_search_sql` on 2026-12-21. "Overturned" counts a
`Determination` starting with `Overturned`; "since 2024" counts `ReportYear` >= 2024.

| TreatmentCategory | Type | Cases | Overturned | Rate | Since 2024 |
|---|---|---|---|---|---|
| Pharmacy (results to 2024 only) | Medical Necessity | 10,653 | 5,423 of 9,251 | 59% | 2,533 |
| Mental Health | Medical Necessity | 4,726 | 2,824 | 60% | 550 |
| Diag Imag & Screen | Experimental/Investigational | 3,727 | 1,961 | 53% | 191 |
| Diag Imag & Screen | Medical Necessity | 2,252 | 940 | 42% | 334 |
| DME | Medical Necessity | 1,976 | 882 | 45% | 243 |
| Pain Management | Medical Necessity | 1,419 | 1,056 | 74% | 280 |
| Orthopedic Proc | Medical Necessity | 876 | 307 | 35% | 130 |

These cases are the ones that reached external review, not every first denial: the rates
describe IMR, not a clinic's denials.

### Pharmacy / Medical Necessity, the chosen category

From a full download of its 10,653 rows on 2026-12-21.

- **The overturn rate drifts upward.** It is 59% over 2001-2024 (9,251 cases) and 75% in 2024
  alone (1,131 cases). The 1,402 cases of 2025-2026 are held out, so no figure about their
  results is kept here.
- **Planning already saw some held-out results.** On 2026-12-21, before any prompt existed, the
  planning session computed the overall overturn rate of 2025-2026, used it when it chose the
  baseline, counted the labels that contradict their text, and read a few held-out cases with
  their results. None of it went to a model under test. The published results must say it.
- **`Final Result:` appears only from 2015 on.** No case before 2015 has it. It is missing in 20
  of the 1,131 cases of 2024 and in none of 2025-2026.
- **Reasoning is almost everywhere.** 2,503 of the 2,513 cases since 2024 that have the marker
  hold a word such as "medically necessary", "appropriate" or "therefore" before it.
- **Some labels contradict their text.** In 20 cases of 2016-2024 `Determination` says one result
  and the text after `Final Result:` says the other.
- **Some ids repeat.** 7 `ReferenceID` values appear twice, 4 of them in 2026.
