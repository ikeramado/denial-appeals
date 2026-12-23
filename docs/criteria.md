# Criteria: denial-appeals

Goals and non-goals come from `docs/decision-page.md` (D77 rule 3). Each criterion is checked
by the test or command named beside it; the tests are written by the cards that build each
part. The project is greenfield, so there is no "nothing passing today stops passing" yet.

Goals: read a denial; say "appeal", "do not appeal" or "not enough information", with a
probability; draft the appeal with a verbatim, checked source for every claim; ask for a
missing document instead of inventing it; mark nothing ready until a person approves the
exact text; and show, on held-out recent cases with the result hidden, whether the agent
beats the overturn rate of its category in the last year before them.

Non-goals: medical advice, promised outcomes, real patients' data in the repo or the demo,
submitting appeals, accounts, more than one treatment category before the first is measured.

The second step's goal (decision page, "Second step"): a person who never opens a terminal
creates a case, adds documents, sees the recommendation, edits, approves and downloads the
letter, and a client tries the same pages in a demo with invented cases.

The third step's goal (decision page, "Third step"): denials arrive by themselves from
remittance files and scanned letters, the agent prepares each one with the notes of the record
system, and staff work from one queue where they only review and approve.

| # | Criterion | Checked by |
|---|---|---|
| C1 | The text given to any model never contains anything from `Final Result:` on, nor the `Determination` field; a case without the marker is left out and counted. | `tests/facts/test_cut.py` |
| C2 | Every extracted fact is a verbatim span of the cut `Findings` text; a span not found in it is refused. | `tests/facts/test_spans.py` |
| C3 | No extracted fact contains a word or phrase of the reasoning and outcome list; a reasoning sentence planted in a fixture is dropped. | `tests/facts/test_leak_filter.py` |
| C4 | On every case used in evaluation the lexicon gate has zero hits, and the leak probe's report (accuracy on facts beside accuracy on full text, top features) is written for a human to read. | `uv run python -m denial_appeals.eval.leak_probe` |
| C5 | The held-out cases are the most recent ones of the chosen category; their results are not in the repo, sit in a file apart from the cases, and are read only by the scorer, outside the model. | `tests/data/test_split.py` |
| C6 | The agent answers each case with "appeal", "do not appeal" or "not enough information" and a probability between 0 and 1. | `tests/agent/test_answer_shape.py` |
| C7 | The baseline predicts, for each held-out case, the overturn rate of its category in the last year before the held-out ones; the rate over all earlier years is reported beside it. | `tests/eval/test_baseline.py` |
| C8 | The scorer reports the agent's and the baseline's Brier score and accuracy, the coverage, and a paired bootstrap 95% interval of the difference; an abstention counts as the baseline's probability. | `tests/eval/test_scorer.py`; `uv run python -m denial_appeals.eval.score` |
| C9 | When the agent does not beat the baseline (the interval does not exclude zero in its favour), the published results say so in their first line. They always say that the cases are public and may be in the model's training data, and that the held-out overall rate and a few held-out results were seen while planning. | `tests/eval/test_report.py` |
| C10 | Every claim in a draft cites a document it was given, by id and verbatim quote, checked by code; a draft with a claim the code cannot match is refused. | `tests/draft/test_citations.py` |
| C11 | When a claim needs a document the agent was not given, the output names the missing document and the draft is not produced. | `tests/draft/test_missing_document.py` |
| C12 | A draft is "approved and ready" only when a person's approval, recorded outside the model, matches the hash of its exact current text; any change to the text clears the approval. | `tests/approval/test_approval_hash.py` |
| C13 | The approvals and every state change are written to an append-only log that the model cannot write. | `tests/approval/test_log.py` |
| C14 | No draft contains a promise of outcome ("will be approved", "guarantee"); every draft carries the notice that clinical content needs a professional's review. | `tests/draft/test_no_promises.py` |
| C15 | Nothing in the code submits or sends an appeal; the last state is "approved and ready". | `tests/approval/test_states.py` |
| C16 | The tests run with no network and no real case: the data they read is synthetic and committed. | `checks.card` with `network: false` |
| C17 | The Docker image builds from `uv.lock` and runs the scoring on the synthetic cases with recorded answers and no network. | `docker build -t denial-appeals .` then `docker run --rm --network none denial-appeals`, run outside the session |
| C18 | One command starts the web app; it listens on 127.0.0.1 unless told otherwise, and its pages let a person create a case, add documents, see the recommendation, write, edit, approve and download the letter, with no terminal. | `tests/web/test_flow.py` |
| C19 | PDFs, JPEG and PNG images are read into text by the model one document at a time, and text files are read as they are; a file of another type or over its size limit is refused with a message, and each text is shown beside its file. | `tests/docs/test_read.py` |
| C20 | On a case of the app, the model only extracts the facts and a fixed formula, learned from decided cases, works out the probability; the page shows the points of each fact, how many real cases scored alike and how many were won, and that they are California's review cases, not clinic documents. A low chance is left to a person, never advised against, and too few facts give no probability. | `tests/web/test_recommendation.py`; `tests/agent/test_formula.py` |
| C21 | The letter is built only from checked claims, in letter form: date, addressee, the member and claim fields the person typed, a body, a closing, the sender and the review notice. The recommended documents are listed on the page, never in the letter. The page shows each sentence beside the passage it quotes, and names a sentence a person edited, one with no source and a quote that is not in its document. | `tests/draft/test_letter.py`; `tests/web/test_margin.py` |
| C22 | A person approves the exact letter with a button, a typed name and a confirmation; an edit after approval clears it, and the download is offered only for an approved letter and holds exactly the approved text. | `tests/web/test_approve.py` |
| C23 | The API key is set once on a settings page and stored only in a file the user alone can read, outside every case folder; it is never shown in full, never logged, and sent only to the Anthropic API. | `tests/web/test_settings.py` |
| C24 | In demo mode the app needs no key and calls no model: it shows invented cases with recorded answers, refuses uploads and settings, and every page says that the cases are invented. | `tests/web/test_demo.py` |
| C25 | `docker compose up` starts the app for one user on the local computer, the demo image starts the demo, and the README tells a person who does not program how to start it. | `docker compose up`, run outside the session; `tests/test_readme.py` |
| C26 | Before any document is added, the page says that it is sent to the Anthropic API to be read, and that real patient information needs the organization's own agreement with Anthropic; the demo sends nothing. | `tests/web/test_cases.py` |
| C27 | Every denial is one item of a queue kept on disk, in one named state; a state changes only from the state the change expects, and a restart loses no item and repeats no finished step. | `tests/queue/test_db.py` |
| C28 | An 835 file is read into its denied claims with payer, claim numbers, member, amounts and reason codes; only medical necessity and prior authorization denials go to the agent, the others go to staff with the meaning of their code, and a malformed file is refused whole. | `tests/era/` |
| C29 | Clinical notes are used only when exactly one patient of the record system matches the letter; none, several or a conflicting match goes to a person, and the app never writes to the record system or follows a link outside it. | `tests/ehr/test_notes.py` |
| C30 | Each field read from a letter carries a verbatim quote checked by code; the appeal deadline is computed by code from quoted text, and is "not found" when the letter states none. | `tests/letters/test_fields.py` |
| C31 | The cost of every model call is recorded by case, and no new call starts once the day's recorded spend reaches the limit. | `tests/llm/test_meter.py`; `tests/work/test_prepare.py` |
| C32 | With no person acting, a letter in the watched folder ends in review with a drafted letter, with a low chance that a person decides on, or needing a person with the reason in plain words; preparing never replaces a letter that exists and never approves one. | `tests/work/test_prepare.py`; `tests/work/test_arrive.py` |
| C33 | The same file or claim arriving twice makes one item, and a letter joins the 835 denial of the same claim and member. | `tests/work/test_arrive.py` |
| C34 | The queue page lists the items by deadline and then by amount times chance, fifty at a time, with the state, the days left, the amount, the chance and the cost, under the heading of its turn (past, due soon, no deadline, later), and opens no case file of an item it does not show. | `tests/web/test_queue.py` |
| C35 | The demo opens on a queue of invented cases in every state, with the same limits as C24. | `tests/web/test_demo.py` |
| C36 | One command makes an invented clinic (835 files, letters and patient records that agree with each other) of any size, and the README says how to run the app against it. | `tests/invented/test_clinic.py`; `tests/test_readme.py` |
