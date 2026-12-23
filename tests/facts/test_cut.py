import pytest

from denial_appeals.facts import cut

BEFORE = "Findings: The patient has a history of condition B. Drug C was tried."
AFTER = " The decision was upheld and nothing here may survive."


def test_cut_returns_text_before_marker():
    out = cut.cut(BEFORE + " Final Result:" + AFTER)
    assert out == BEFORE
    assert "Final" not in out
    assert "upheld" not in out


@pytest.mark.parametrize("space", ["", " ", "\n"])
@pytest.mark.parametrize(
    "marker",
    ["Final Result:", "FINAL RESULT:", "final result :", "final  result  :", "fInAl rEsUlT:"],
)
def test_cut_marker_variants(space, marker):
    out = cut.cut(BEFORE + space + marker + AFTER)
    assert out == BEFORE
    assert "result" not in out.lower()
    assert "upheld" not in out


def test_cut_first_marker_wins():
    out = cut.cut("a Final Result: b Final Result: c")
    assert out == "a"


def test_cut_missing_marker_raises():
    with pytest.raises(cut.MissingMarker):
        cut.cut("no result here, final result without colon")
