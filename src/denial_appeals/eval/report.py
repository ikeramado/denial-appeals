"""The Markdown report of a score."""

BEAT = "The agent beat the baseline: the interval of the Brier difference is below zero."
NOT_BEAT = (
    "The agent did not beat the baseline: "
    "the interval of the Brier difference does not lie below zero."
)


def render(s: dict) -> str:
    first = BEAT if s["diff_high"] < 0 else NOT_BEAT
    lines = [
        first,
        "",
        "## Results",
        "",
        "| | Brier score | Accuracy |",
        "|---|---|---|",
        f"| Agent | {s['agent_brier']:.4f} | {s['agent_accuracy']:.4f} |",
        (
            f"| Last year's rate ({s['last_year_rate']:.4f})"
            f" | {s['last_year_brier']:.4f} | {s['last_year_accuracy']:.4f} |"
        ),
        (
            f"| All years' rate ({s['all_years_rate']:.4f})"
            f" | {s['all_years_brier']:.4f} | {s['all_years_accuracy']:.4f} |"
        ),
        "",
        (
            "Difference of the Brier score (agent minus last year's rate): "
            f"mean {s['diff_mean']:.4f}, 95% interval {s['diff_low']:.4f} to "
            f"{s['diff_high']:.4f} (paired bootstrap)."
        ),
        "",
        "## Counts",
        "",
        f"- Cases scored: {s['n']}",
        f"- Coverage: {s['coverage']:.4f}",
        f"- Excluded: {s['excluded']}",
        f"- Failed: {s['failed']}",
        f"- Abstained: {s['abstained']}",
        f"- Label conflicts: {s['label_conflicts']}",
        "",
        "## Limits",
        "",
        "- The cases are public and may be in the model's training data.",
        "- The held-out overall rate and a few held-out results were seen while planning.",
        "- They are cases that reached external review, so they are not every denial.",
        (
            "- `label_conflict` means the sources of the case disagree on whether the denial"
            " was overturned."
        ),
        "",
    ]
    return "\n".join(lines)
