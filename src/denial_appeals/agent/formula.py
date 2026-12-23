"""The chance of winning, worked out by a logistic regression and not by a language model.

Each fact of the case adds or takes points, the points were learned from decided cases
(`agent/fit.py`), and one fixed formula turns their sum into a probability:

    probability = 1 / (1 + e^-(start + points))

The same facts always give the same number, and every point can be traced to the fact it came
from. The language model only reads the documents and extracts the facts.

The formula never advises against an appeal. Of the decided cases it scored below one half,
almost half were won, so a low score sends the case to a person (PERSON_DECIDES).
"""

import json
import math
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from denial_appeals.agent.judge import APPEAL, NOT_ENOUGH
from denial_appeals.facts.schema import Facts

MODEL_FILE = Path(__file__).with_name("formula.json")
PERSON_DECIDES = "person_decides"
MIN_KNOWN_WORDS = 3  # fewer words of the case than this were seen in decided cases: no answer
WORD = re.compile(r"[a-z][a-z\-]+[a-z]")
# Words that say how a sentence is built and nothing about the case. "no", "not" and "without"
# are kept: they change what a fact says.
EMPTY = frozenset(
    re.findall(
        r"\S+",
        """
        the and for with was were are been being has have had having does did done doing
        that this these those from which who whom whose what when where while than then
        there their they them his her hers him she its our your you but per also due after
        before during into onto over under about above below between through until since
        because although however therefore very most more much many some such other
        another each both either any all only own same just can could may might must shall
        should will would now again further once here how why patient patients member
        enrollee case including include includes included reported report noted documented
        documentation recent recently most currently current previous previously history
        medical
        """,
    )
)


CAPITALS = re.compile(r"\b[A-Z]{2,6}\b")
# Short forms the decided cases of 2024 and 2025 spell out, so "MS" and "multiple sclerosis" give
# the same points. A short form that means different things in different cases is left out (PAH).
SHORT = {
    "ADHD": "attention deficit hyperactivity disorder",
    "ALS": "amyotrophic lateral sclerosis",
    "BMI": "body mass index",
    "BSA": "body surface area",
    "CAD": "coronary artery disease",
    "CGRP": "calcitonin gene related peptide",
    "CIDP": "chronic inflammatory demyelinating polyneuropathy",
    "CPAP": "continuous positive airway pressure",
    "DM": "diabetes mellitus",
    "GH": "growth hormone",
    "GHD": "growth hormone deficiency",
    "HIV": "human immunodeficiency virus",
    "HS": "hidradenitis suppurativa",
    "ISS": "idiopathic short stature",
    "LDL": "low density lipoprotein",
    "NAFLD": "non alcoholic fatty liver disease",
    "NSAID": "non steroidal anti inflammatory drugs",
    "OSA": "obstructive sleep apnea",
    "RA": "rheumatoid arthritis",
    "RRMS": "relapsing remitting multiple sclerosis",
    "SIBO": "small intestinal bacterial overgrowth",
    "SLE": "systemic lupus erythematosus",
    "TSH": "thyroid stimulating hormone",
    "UC": "ulcerative colitis",
    "MS": "multiple sclerosis",
}


@dataclass(frozen=True)
class Points:
    fact: str  # the name of the field the fact is in
    text: str
    points: float


@dataclass(frozen=True)
class Result:
    answer: str
    probability: float
    start: float
    points: list[Points]


def words(text: str | None) -> list[str]:
    full = CAPITALS.sub(lambda m: SHORT.get(m[0], m[0]), text or "")
    return [w for w in WORD.findall(full.lower()) if w not in EMPTY]


def features(facts: Facts) -> list[tuple[str, str, list[str]]]:
    """(field, text, names of the features it brings); a feature counts once, where it is first."""
    seen: set[str] = set()

    def new(names) -> list[str]:
        found = [n for n in dict.fromkeys(names) if n not in seen]
        seen.update(found)
        return found

    out = []
    if facts.requested_service:
        names = new("service:" + w for w in words(facts.requested_service))
        out.append(("requested_service", facts.requested_service, names))
    if facts.diagnosis:
        out.append(("diagnosis", facts.diagnosis, new(words(facts.diagnosis))))
    for field, limit in (("prior_treatments", 3), ("history", 3)):
        for i, text in enumerate(getattr(facts, field), 1):
            count = [f"{field}>={i}"] if i <= limit else []
            out.append((field, text, new(count + words(text))))
    if facts.age_range:
        out.append(("age_range", facts.age_range, new([f"age:{facts.age_range}"])))
    return out


@cache
def model() -> dict:
    return json.loads(MODEL_FILE.read_text(encoding="utf-8"))


def probability(score: float) -> float:
    if score >= 0:
        return 1 / (1 + math.exp(-score))
    return math.exp(score) / (1 + math.exp(score))


def judge(facts: Facts, using: dict | None = None) -> Result:
    using = using or model()
    weights = using["points"]
    found = features(facts)
    points = [Points(f, t, sum(weights.get(n, 0.0) for n in names)) for f, t, names in found]
    p = probability(math.fsum([using["start"], *(x.points for x in points)]))
    known = sum(n in weights for x, _, names in found if x != "age_range" for n in names)
    if not facts.requested_service or not facts.diagnosis or known < MIN_KNOWN_WORDS:
        answer = NOT_ENOUGH
    else:
        answer = APPEAL if p >= 0.5 else PERSON_DECIDES
    return Result(answer, p, using["start"], points)


def band(p: float, using: dict | None = None) -> dict | None:
    """The decided cases the formula scored nearest to this one: how many, and how many were won."""
    for b in (using or model())["bands"]:
        if b["from"] <= p < b["to"]:
            return b
    return None
