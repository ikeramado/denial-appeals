# Decision page: denial-appeals

One page (D77 piece 2). The facts behind it are in `docs/discovery.md`.

## Problem

US clinics and medical billing companies lose money on health plan denials they never appeal,
or appeal badly, because reading the denial, judging whether an appeal is worth it and
drafting it with its sources takes staff time they do not have.

denial-appeals is an agent that reads a denial, says whether an appeal is worth it, drafts the
appeal with a source for every claim, and treats nothing as done until a person approves the
exact text. If the text changes, it is approved again. It ends at "approved and ready"; it
does not submit.

This project is also a public sample for Upwork, so it must show the method working on real
public data, and say so plainly where it does not.

## Evidence

- California's IMR data has 42,749 decided cases, and 22,445 of them overturned the plan's
  denial; the other 20,304 upheld it (checked through the API on 2026-12-21).
  That is about 52%: a large share of denials that reach external review do not hold.
- Some groups overturn far more often than others (Pain Management / Medical Necessity 74%,
  Orthopedic Proc / Medical Necessity 35%), so "is it worth appealing" has an answer that
  depends on the case.
- In the chosen category the overturn rate rises with time: 59% over 2001-2024 and
  75% in 2024 alone.
- A guess, not measured (D15): that clinics leave appealable denials on the table for lack of
  time. The project does not test this; it tests whether the agent judges cases better than
  the historical rate.
- A limit: IMR cases are a selected population, the ones a patient took to external review.
  A result on IMR is a result on IMR, not on a clinic's first-level denials.

## Appetite

First step: a small sample, the smallest thing that shows the method: one treatment category,
one public dataset, a command-line run with no web interface, packaged as a Docker image built from the
locked dependencies so a reviewer runs it with one command. The ceiling of time and cost is the
human's to set; ride's log measures what was spent (D77 rule 6).

Second step: the same agent behind web pages a person uses without a terminal, and a demo of
them; no new model, no new category, no accounts (see "Second step" below).

## Rabbit holes

- **The result leaks through `Findings`.** The field mixes the case's facts with the
  reviewer's reasoning and the result. An agent that reads it whole is cheating. The way out,
  decided here:
  1. Cut everything from `Final Result:` on, by code, before any model sees the text. A case
     without the marker cannot be cut, so it is left out and counted.
  2. An extractor fills a fixed schema of facts only: the requested service, the diagnosis,
     the history, the treatments tried before, the plan's stated reason for denial when the
     text gives one, and the age range. Every field is a verbatim span of the cut text,
     checked by code, so the extractor cannot invent a fact. The extractor never receives
     `Determination`.
  3. A filter in code refuses any span with a reasoning or outcome marker ("medically
     necessary", "appropriate", "warranted", "therefore", "the reviewer determined",
     "overturn", "uphold" and the rest of a fixed list kept with the tests).
  4. The proof that nothing leaks: a planted-leak test (a reasoning sentence inserted into a
     fixture must be dropped); the lexicon gate at zero hits on every case used in
     evaluation; and a leak probe, a simple bag-of-words classifier trained to guess the
     result from facts alone, whose accuracy is reported next to the same classifier on the
     full text, with its top features listed for a human to read. A human reads the flagged
     cases and the features before any result is published.
  A residual risk stays and the page says it: the facts themselves were written by the
  reviewer after the decision, so their framing can lean toward the result.
- **The outcome reaches the agent another way.** The held-out labels are written to a file of
  their own under the git-ignored `data/`, which only the scorer reads; no model is sent them.
  The source is public, so this separates the results from the model and does not make them
  secret.
- **The model may have seen the cases.** IMR decisions are public and may be in a model's
  training data. The project cannot rule it out, so the published results say it.
- **The baseline can be too easy or hard to beat.** The rate drifts upward, so an agent could
  beat the average of all earlier years only by knowing that recent years overturn more. The
  baseline to beat is the rate of the last year before the held-out ones (2024, 75%); the
  all-years rate is reported beside it. The agent is given the same 2024 rate, so the
  comparison measures what reading the case adds. It is made on calibrated probabilities
  (Brier score), not only on accuracy, and the page publishes the result whichever way it goes.
- **Answering "not enough information" to dodge hard cases.** An abstention is scored as the
  baseline's probability, and coverage is reported beside the score.
- **Sources.** "Every claim has a source" means a source the agent was given, quoted
  verbatim and checked by code. Only the case's own documents count (below), so a draft cannot
  cite a clinical guideline.

## No-gos

- No medical advice and no promised outcome; clinical content is marked for a professional to
  review.
- No real patients and no clinic's data in the repo, the tests, the image or the demo; only
  public and invented data. The second step's app runs on the user's computer, and a person
  who adds a real document there decides it, warned first (point 10).
- No submission of appeals to a plan or a regulator; the end state is "approved and ready".
- No approval, limit or log inside the model: the model proposes; code outside it holds the
  approval, the limits and the record.
- No accounts. The web interface runs on the user's own computer, and its demo holds invented
  cases. The third step reads remittance files and a test record system; it writes to neither,
  and it is tried only with invented data.
- No more than one treatment category until the first one is measured.

## Decision

Go. The human answered on 2026-12-21:

1. **The first treatment category**: Pharmacy / Medical Necessity (10,653 cases). The held-out
   cases are those of 2025 and 2026 (1,402); prompts are tuned on 2024 only.
2. **The model**: `claude-sonnet-5-6` for the extractor and `claude-opus-5-6` for the agent.
3. **What counts as a valid source**: only the documents of the case.
4. **The terms of use** of the CHHS data: not read yet. Until a human reads them, no real case
   enters the repo or the Docker image: tests use synthetic cases, and a command downloads the
   real ones to the git-ignored `data/`.

Still open:

5. **Where the Docker image is deployed.** Assumed until the human says otherwise: built and run
   locally only. The session cannot reach the Docker daemon, so the image is built and checked
   outside it.

## Second step: a tool a person can use

Measured on 2026-12-22, once, on the 1,398 held-out cases (the 1,402 rows of 2025 and 2026,
with repeated case ids merged by the split). The figures come from the report the scorer wrote
to `data/holdout/score/report.md`, which stays outside the repo because results are not
committed (C5): the agent's Brier score was 0.1215
against 0.1506 for the 2024 rate (difference -0.029, 95% interval -0.035 to -0.024), with the
limits the report states. That measure is of the facts of California's review texts; on a
clinic's own documents the agent is not measured.

The human decided on 2026-12-22 that a person who never opens a terminal must be able to use it:

6. **What is built**: the tool a clinic would receive, which runs on the user's own computer and
   opens in the browser, and a demo of it with invented cases and recorded answers, which needs
   no key and calls no model, so a client can try it from a link.
7. **The language** of the pages and of the letter: English.
8. **The documents** a person adds: PDF, photos (JPEG, PNG) and text files. The model reads
   them into text, and the person sees that text beside each file.

Still open:

9. **Where the demo is hosted.** Assumed until the human says otherwise: the demo image is built
   and run locally, and the human chooses a host. No real case and no key is ever in the demo.

10. **Patient information**, assumed until the human says otherwise: documents added to the
   app are sent to the Anthropic API to be read. Before any upload the page says so, and says
   that real patient information needs the organization's own agreement with Anthropic (a
   business associate agreement); the sample promises no such agreement. The demo sends
   nothing.

## Third step: a queue that fills by itself

A clinic does not receive denials as files to upload, and it can receive hundreds a day. The
human decided on 2026-12-22 that denials arrive by themselves, the agent prepares each one, and
staff only review and approve.

11. **Where denials come from**: two folders the app watches. One takes 835 remittance files from
    the clearinghouse, which carry reason codes and amounts but no letter. The other takes the
    letters a fax or mail service saves as files. Uploading by hand stays as a fallback.
12. **What the agent takes**: denials for medical necessity or missing prior authorization. Every
    other denial of an 835 is listed for staff with what its code means, and costs no model call.
13. **Where the clinical notes come from**: the clinic's record system over FHIR R4, read only.
    The app uses a patient's record only when exactly one patient matches; otherwise a person
    decides. The notes of the wrong patient in a letter are the worst failure of this step.
14. **The order**: near deadlines first, then the amount times the chance of winning. A deadline
    that no document states is shown as not found, never guessed.
15. **The cost**: the cost of each case is recorded and shown, and a daily limit held by code
    stops new model calls.
16. **No Batch API for patient data.** A web search on 2026-12-22 found Anthropic's help pages
    saying that the Batch API is not covered by its business associate agreement and is closed to
    organizations set up for HIPAA; the pages themselves could not be opened from the session, so
    a human confirms it before any real use. The queue makes direct calls, several at once.

Limits this step keeps and says:

- The judge was measured on California's review texts, not on a clinic's letters. The fact filter
  also drops a reason such as "not medically necessary", the commonest one in a clinic's letters,
  so the judge may not see it. Changing the filter changes the measured agent, so it waits for a
  new measure. The letter is drafted from the full documents and is not affected.
- Left out: reading an email inbox directly, payer portals, the FHIR prior authorization API that
  payers must offer from 2027, writing to the billing or record system, and accounts.
