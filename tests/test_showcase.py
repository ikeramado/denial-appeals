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
