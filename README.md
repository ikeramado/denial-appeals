# denial-appeals

**When a claim is refused, someone has to gather the proof, decide whether to fight it, and write
an answer before the deadline. This app does the gathering and the writing, and a person approves.**

**[See the story of one claim](https://ikeramado.github.io/denial-appeals/)**, in a minute and without installing anything.

![The work queue, grouped by how soon each appeal is due](docs/images/queue.png)

This is a working sample of a system built to order, not a product. It was built for one of the
harder cases: medical claims that a health plan
refuses to pay. The patients, amounts and costs in the pictures are invented. It is not in use at a
clinic.

## The problem

Money is refused with a deadline attached. The proof is spread over several systems, not every case
is worth the work, and the answer has to be right, because someone will check it. When nobody has
the time, no answer is sent and the money is gone.

In the medical case, answering often works: of the 42,749 cases decided by California's Independent
Medical Review, 22,445 went against the plan, a little over half.

## How it is solved

1. **Denials arrive by themselves.** The app reads the payer's payment files (X12 835) and the
   denial letters, scanned or not, from a folder.
2. **It finds the notes.** It asks the clinic's record system for that patient's notes (FHIR R4).
3. **It works out the chance of winning.** A fixed formula does it, not a guess by the AI, and the
   page shows what each fact added or took away. When the chance is low, a person decides.
4. **It drafts the letter.** Every statement has the sentence of the record that supports it
   beside it. A quote that is not in the documents is refused.
5. **A person approves the exact text.** If one word changes, it has to be approved again. The app
   never sends anything.

![A letter, with the sentence that supports each statement beside it](docs/images/letter.png)

## Where else this fits

The same steps fit other refused or disputed money. None of these is built here:

- **Online stores:** card chargebacks, answered with the order, the delivery and the messages.
- **Suppliers of large retailers:** shortages and fines taken off their invoices.
- **Shippers and freight brokers:** loss and damage claims that a carrier refused.
- **Roofing and restoration contractors:** work the insurer left out or underpaid.

The queue by deadline, the proof beside each statement, the approval and the spending limit stay
the same. What changes is where the documents come from, the rules of whoever refuses, and the
formula, which has to learn from past cases of that kind.

## What was measured, and what was not

- On 626 real decisions of 2023, kept apart and measured once, the formula was right in 78%.
  Saying "won" every time is right in 75%. Its high scores hold up better: of the cases it gave
  90% or more, 96% were won.
- Those are cases that reached California's external review. It has not been measured on a clinic's
  own documents.
- Preparing one case cost about 4 US cents of Claude API use, with short invented documents.
- `start.bat` has not yet been run from start to finish on a Windows computer with Docker.
- It gives no medical advice and promises no outcome.

## How it is built

Python 3.12, FastAPI pages with no JavaScript, SQLite, the Claude API, Docker. More than 1,000
automated tests. The rest of this page is for whoever runs it:

- [See the demo](#demo), with no key and no cost
- [Install it, for clinic staff](#for-clinic-staff)
- [Try the whole flow with an invented clinic](#try-it-with-an-invented-clinic)
- [Repeat the measurement](#run-the-measurement)
- Why, and what is out: `docs/decision-page.md`. What it must do, and the test of each:
  `docs/criteria.md`. The data: `docs/discovery.md`

## Demo

The demo shows the pages with invented cases and recorded answers. It needs no key, and it holds
only invented cases.

```sh
docker build -t denial-appeals .
docker run --rm -p 8000:8000 denial-appeals python -m denial_appeals.web --demo --host 0.0.0.0
```

Then open http://127.0.0.1:8000.

## For clinic staff

You do not need to program. You need a computer and an Anthropic API key from the person who
manages your account.

1. Install Docker Desktop from https://www.docker.com/products/docker-desktop/ and open it.
   Wait until it says it is running.
2. Download this folder and unzip it.
3. On Windows, double-click `start.bat`. On Mac or Linux, open a terminal in the folder and
   run `sh start.sh`.
4. The first start takes a few minutes. The app then opens in your browser at
   http://127.0.0.1:8000. If it does not open, the window says what to check. If another program
   uses port 8000, choose another one: `APP_PORT=8010 sh start.sh` on Mac or Linux, or
   `set APP_PORT=8010` and then `start.bat` in a Windows command window.
5. Open Settings in the app and paste the API key.

Your data is kept in the folder `denial-appeals-data`, beside `start.bat`. Keep that folder to
keep your cases. To stop the app, quit Docker Desktop or run `docker compose down`.

Two folders inside it take the files that arrive. Put the payer's remittance files (835) in
`denial-appeals-data/inbox/835`, and the denial letters (.txt, .pdf, .jpg or .png) in
`denial-appeals-data/inbox/letters`. A file is taken once it has stopped changing, and then
moves to `inbox/done`; one that cannot be read moves to `inbox/refused`, with a note that says
why.

The worker starts with the app and prepares the items: it reads each letter, joins it to its
claim, asks your record system for the patient's notes, works out the chance of winning and
drafts the letter; when the chance is low, a person decides first. A person still reads and approves every letter. The daily limit in Settings
is the most the worker spends on the Claude API in one day. When it is reached, preparing waits
until the next day and nothing is lost.

If Anthropic refuses the API key, or the account runs out of credit, preparing stops, the queue
page says why, and every item keeps its place. It goes on by itself once that is fixed.

Warning: documents you add are sent to the Anthropic API to be read. Do not add real patient
information unless your organization has its own agreement with Anthropic that covers it (a
business associate agreement). A person must confirm with Anthropic what that agreement covers
before any real patient information is added.

## Try it with an invented clinic

Everything in this section is invented: the names, the drugs, the plans, the clinics, the
member ids, the letters and the notes. Use it to see the whole path with no real patient. Never
load a real patient into the test record system.

The first command makes the clinic: 60 claims as 835 files, denial letters and patient records
that agree with each other. The same `--seed` gives the same files, and `--day YYYY-MM-DD` sets
the day the clinic is on (use today's date to see deadlines that are not past). It refuses a
folder that already holds files.

```sh
uv run python -m denial_appeals.invented --claims 60 --out invented-clinic --seed 1
mkdir -m 700 -p denial-appeals-data
export APP_UID=$(id -u) APP_GID=$(id -g)
docker compose -f compose.yaml -f compose.clinic.yaml up -d --build
uv run python -m denial_appeals.invented --load invented-clinic/fhir --to http://127.0.0.1:8080/fhir
mkdir -p denial-appeals-data/inbox/835 denial-appeals-data/inbox/letters
cp invented-clinic/835/* denial-appeals-data/inbox/835/
cp invented-clinic/letters/* denial-appeals-data/inbox/letters/
```

The test record system takes a minute or two to start; `--load` waits for it, at most five
minutes, and sends nothing if it never answers. `--load` sends only to `127.0.0.1`, `localhost`
or the host `ehr`, and says how many bundles it loaded. Then open http://127.0.0.1:8000, and in
Settings paste the API key, fill in the sender and set the record system address to
`http://ehr:8080/fhir`.

Preparing calls the Claude API and costs money, for every item the worker prepares. Set a low
daily limit in Settings first. `invented-clinic/kinds.csv` lists what each claim is, so you can
check what the queue shows. To stop, run `docker compose -f compose.yaml -f compose.clinic.yaml down`.

## Run the measurement

Run the commands in this order. Each one reads the files the one before wrote.

```sh
uv run python -m denial_appeals.data.download
uv run python -m denial_appeals.data.split
mkdir -p data/facts
uv run python -m denial_appeals.facts.extract \
  --cases data/split/cases/dev.jsonl --out data/facts/dev.jsonl
uv run python -m denial_appeals.facts.extract \
  --cases data/split/cases/holdout.jsonl --out data/facts/holdout.jsonl
uv run python -m denial_appeals.eval.leak_probe \
  --dev-facts data/facts/dev.jsonl --dev-cases data/split/cases/dev.jsonl \
  --dev-labels data/split/labels/dev.jsonl --holdout-facts data/facts/holdout.jsonl \
  --out data/leak_probe.md
uv run python -m denial_appeals.agent.judge --facts data/facts/holdout.jsonl \
  --history data/split/history.jsonl --out data/answers.jsonl
uv run python -m denial_appeals.eval.score --answers data/answers.jsonl \
  --labels data/split/labels/holdout.jsonl --history data/split/history.jsonl --out data/score
```

Extract runs twice, once for the 2024 cases and once for the held-out cases, so each has its
own facts file. Judge runs on the held-out facts file only.

- Extract and judge call the Claude API and cost money.
- Read the leak probe's report before any result is published. A lexicon hit makes the
  command exit non-zero; fix the filter and extract again.
- Prompts are tuned on 2024 only, and the held-out cases are run once.
- `data/` is never committed.

### The chance of winning

The app does not ask a model for a probability. The model extracts the facts, and a logistic
regression turns them into the chance of winning: each fact adds or takes points, and the case's
page shows them. The points are in `src/denial_appeals/agent/formula.json`. This makes them again
from the extracted facts, with no call to the API:

```sh
uv run python -m denial_appeals.agent.fit --facts data/facts/dev.jsonl data/facts/holdout.jsonl \
  --labels data/split/labels/dev.jsonl data/split/labels/holdout.jsonl --through 2025 \
  --out src/denial_appeals/agent/formula.json
```

It learned from 2,286 cases of 2024 and 2025. It was then fixed and measured once on the 2023
cases, which nobody had looked at while it was made: 626 cases, 469 of them won.

| On the 626 cases of 2023 | Right | Brier score (lower is better) |
|---|---|---|
| The formula | 78% | 0.145 |
| Saying "won" every time, with the rate of 2024 | 75% | 0.188 |

So it is right only a little more often than saying "won" every time. What it adds is a
probability that is better in Brier score. The command below prints the bands of its probability
with how many cases of each were won; a low chance is never a "no": a person decides.

On the 223 cases of 2026 it is right in 87%, but those were looked at more than once while the
formula was chosen, so the number to trust is the one of 2023. Three limits remain. The 2023 cases
are older than the ones it learned from. Their facts were extracted by the same model and prompt
through Claude Code, not through the API. And the facts come from what the reviewers wrote after
deciding, so on a clinic's own documents the formula has not been measured.

```sh
uv run python -m denial_appeals.agent.measure --facts data/y2023/facts.jsonl \
  --labels data/y2023/labels.jsonl --base 0.7471
```

The 2023 cases come from the same public file as the others. No command in this repository
writes `data/y2023/facts.jsonl` and `data/y2023/labels.jsonl`: they were made by hand, once. The
2023 rows of the public file were taken out of the split, their facts were extracted with the
same model and prompt as the other years, by a Claude Code session and not through the API, and
the labels are the file's own outcomes. The files are not in the repository, so the figures above
cannot be repeated from it; the command shows how they were measured.

## Draft and approve an appeal

A draft is written from a folder of one case's documents. This step calls the model, so it needs
a key and network, and it refuses to overwrite an existing output.

```sh
uv run python -m denial_appeals.draft.write --case CASE_FOLDER --out DRAFT_FOLDER
```

A person reads the exact text, then approves it. The approval is recorded in a log with the
approver's name:

```sh
uv run python -m denial_appeals.approval.cli approve DRAFT --log LOG --by NAME
uv run python -m denial_appeals.approval.cli status DRAFT --log LOG
```

Nothing is submitted: the agent ends at "approved and ready". A changed text must be approved
again. Use no real patient's documents; use only invented or public cases.

## Docker

The image runs the scoring on invented cases. It needs no network and no key.

```sh
docker build -t denial-appeals .
docker run --rm --network none denial-appeals
```

It prints `report.md`. The cases in `examples/synthetic/` are invented, with invented answers, so the report is not a result of the agent.

## Development

```sh
uv sync
uv run ruff check .
uv run pytest
```

## License

[PolyForm Noncommercial 1.0.0](LICENSE.md): read it, try it and change it for any noncommercial
purpose. Using it in a business needs a separate agreement with the author. The fonts keep their own
license, the SIL Open Font License, in the files beside them. The page's 3D library, three.js, keeps its MIT license, in
`docs/three-LICENSE`.
