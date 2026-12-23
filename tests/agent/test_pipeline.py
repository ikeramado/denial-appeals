import json
from pathlib import Path
from types import SimpleNamespace as NS

from denial_appeals.agent import judge
from denial_appeals.data import split
from denial_appeals.eval import score
from denial_appeals.facts import extract

FIXTURE = Path(__file__).parent.parent / "fixtures" / "imr_synthetic.jsonl"


def reply(custom_id, data):
    message = NS(
        stop_reason="end_turn",
        content=[NS(type="text", text=json.dumps(data))],
        usage=NS(input_tokens=10, output_tokens=5),
    )
    return NS(custom_id=custom_id, result=NS(type="succeeded", message=message))


class FakeClient:
    """One fake for both steps: it answers by the model each request names."""

    def __init__(self):
        self.created = []
        self.messages = NS(batches=self)

    def create(self, requests):
        self.created.append(requests)
        return NS(id=f"b{len(self.created)}")

    def retrieve(self, batch_id):
        return NS(processing_status="ended")

    def results(self, batch_id):
        out = []
        for i, req in enumerate(self.created[int(batch_id[1:]) - 1]):
            cid = req["custom_id"]
            if req["params"]["model"] == extract.MODEL:
                out.append(
                    reply(
                        cid,
                        {
                            "requested_service": None,
                            "diagnosis": None,
                            "history": [],
                            "prior_treatments": [],
                            "plan_denial_reason": None,
                        },
                    )
                )
            elif i % 3 == 0:
                out.append(reply(cid, {"answer": "appeal", "probability": 0.7}))
            elif i % 3 == 1:
                out.append(reply(cid, {"answer": "do_not_appeal", "probability": 0.3}))
            else:
                out.append(reply(cid, {"answer": "not_enough_information", "probability": 0.5}))
        return iter(out)


def test_split_extract_judge_and_score_in_order(tmp_path):
    client = FakeClient()
    data = tmp_path / "split"
    summary = split.split(FIXTURE, data)
    assert summary["holdout"] > 0

    facts = tmp_path / "facts.jsonl"
    assert (
        extract.main(
            ["--cases", str(data / "cases" / "holdout.jsonl"), "--out", str(facts)], client=client
        )
        == 0
    )
    assert len(client.created) == 1

    answers = tmp_path / "answers.jsonl"
    assert (
        judge.main(
            [
                "--facts",
                str(facts),
                "--history",
                str(data / "history.jsonl"),
                "--out",
                str(answers),
            ],
            client=client,
        )
        == 0
    )
    assert len(client.created) == 2
    assert all(r["params"]["model"] == judge.MODEL for r in client.created[1])

    report = tmp_path / "report"
    assert (
        score.main(
            [
                "--answers",
                str(answers),
                "--labels",
                str(data / "labels" / "holdout.jsonl"),
                "--history",
                str(data / "history.jsonl"),
                "--out",
                str(report),
            ]
        )
        == 0
    )
    assert (report / "report.md").is_file()

    held = [json.loads(x)["case_id"] for x in (data / "labels" / "holdout.jsonl").open()]
    got = [json.loads(x)["case_id"] for x in answers.read_text().splitlines()]
    assert len(held) == summary["holdout"]
    assert sorted(got) == sorted(held)
    assert len(set(got)) == len(got)
    statuses = {json.loads(x)["status"] for x in answers.read_text().splitlines()}
    assert "answered" in statuses
