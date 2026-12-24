"""The README and the showcase page point only at files that exist, and carry no contact details."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAGE = ROOT / "docs" / "index.html"


def test_every_photo_and_font_exists():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    page = PAGE.read_text(encoding="utf-8")
    shown = [ROOT / p for p in re.findall(r"!\[[^]]*\]\(([^)]+)\)", readme)]
    used = [
        PAGE.parent / p
        for p in re.findall(r'(?:src|href)="([^"]+)"|url\("([^"]+)"\)', page)
        for p in p
        if p
    ]
    assert len(shown) == 2 and len(used) == 6
    assert [p for p in shown + used if not p.is_file()] == []


def test_the_page_loads_nothing_from_outside_and_gives_no_address():
    page = PAGE.read_text(encoding="utf-8")
    assert "http" not in page
    assert re.findall(r"@(?!font-face|media|keyframes)", page) == []


def test_the_story_scripts_are_in_the_page_folder_with_their_license():
    page = PAGE.read_text(encoding="utf-8")
    story = (PAGE.parent / "paper.js").read_text(encoding="utf-8")
    loaded = re.findall(r'import\("\./([^"]+)"\)', page) + re.findall(r'from "\./([^"]+)"', story)
    assert sorted(set(loaded)) == ["paper.js", "three.js"]
    assert (PAGE.parent / "three.js").is_file()
    assert "http" not in story
    assert "The MIT License" in (PAGE.parent / "three-LICENSE").read_text(encoding="utf-8")


def test_the_pile_holds_every_case_the_page_counts():
    page = PAGE.read_text(encoding="utf-8")
    story = (PAGE.parent / "paper.js").read_text(encoding="utf-8")
    bins = re.findall(r"\[(\d+), (\d+)\]", re.search(r"const BINS = (.+);", story)[1])
    won, lost = (sum(int(b[i]) for b in bins) for i in (0, 1))
    assert (won + lost, won) == (626, 469)
    assert "626 sheets, one for each real case" in page
    top_won, top_lost = map(int, bins[-1])
    assert f"{top_won} of {top_won + top_lost} won" in page
