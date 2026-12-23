from pathlib import Path

DOCS = Path(__file__).resolve().parents[2] / "docs"


def test_archivo_license_names_its_real_copyright_holder():
    first = (DOCS / "fonts" / "archivo-LICENSE").read_text().splitlines()[0]
    assert first.startswith("Copyright")
    assert "The Archivo Project Authors" in first
    assert "Google" not in first


def test_courier_prime_license_names_its_real_copyright_holder():
    first = (DOCS / "fonts" / "courier-prime-LICENSE").read_text().splitlines()[0]
    assert first.startswith("Copyright")
    assert "The Courier Prime Project Authors" in first
    assert "Google" not in first


def test_page_dates_the_case_count_to_the_data_not_to_a_publication():
    page = " ".join((DOCS / "index.html").read_text().split())
    assert "42,749" in page
    assert "as of the June 2026 data, checked in December 2026: 42,749" in page
    assert "published by the state in December 2026" not in page
