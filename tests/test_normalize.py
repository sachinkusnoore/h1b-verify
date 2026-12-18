"""Unit tests for employer/title normalization."""

from app.normalize import normalize_employer, normalize_title


def test_employer_suffixes_stripped():
    assert normalize_employer("Google LLC") == "google"
    assert normalize_employer("Microsoft Corporation") == "microsoft"
    assert normalize_employer("Infosys Ltd") == "infosys"
    assert normalize_employer("Amazon.com Services LLC") == "amazon com services"
    assert normalize_employer("XYZ Consulting Inc") == "xyz consulting"


def test_employer_case_and_punctuation():
    assert normalize_employer("TATA CONSULTANCY SERVICES") == (
        "tata consultancy services"
    )
    assert normalize_employer("Infosys, Ltd.") == "infosys"
    assert normalize_employer("  Google   LLC  ") == "google"


def test_employer_suffix_only_as_whole_token():
    # "Co" inside a word must not be stripped.
    assert normalize_employer("Coco Corp") == "coco"
    assert normalize_employer("Acme Staffing LLC") == "acme staffing"


def test_employer_empty():
    assert normalize_employer("") == ""
    assert normalize_employer(None) == ""


def test_title_normalization():
    assert normalize_title("Software Engineer") == "software engineer"
    assert normalize_title("Data Analyst!!") == "data analyst"
    assert normalize_title("  Systems   Analyst ") == "systems analyst"


def test_title_keeps_seniority_words():
    # Seniority is part of the role; it must NOT be collapsed away.
    assert normalize_title("Senior Software Engineer") == (
        "senior software engineer"
    )
    assert normalize_title("Sr. Software Engineer") == "sr software engineer"
