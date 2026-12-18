"""Employer and job-title normalization.

Pure functions used everywhere an employer or title from one source is
compared with the same value from another source (USCIS hub vs DOL LCA
files vs a user-submitted posting). Government datasets spell the same
employer many ways ("Google LLC", "GOOGLE INC", "Google Inc."), so every
comparison goes through these normalizers first.
"""

from __future__ import annotations

import re

# Legal-form suffixes stripped from employer names. Matched as whole
# tokens only, so "Co" inside a word (e.g. "Coco") is never removed.
EMPLOYER_SUFFIXES = {
    "llc",
    "llp",
    "lp",
    "inc",
    "corp",
    "corporation",
    "company",
    "co",
    "ltd",
    "plc",
    "gmbh",
}

_PUNCT_RE = re.compile(r"[^a-z0-9]+")
_WS_RE = re.compile(r"\s+")


def normalize_employer(name: str | None) -> str:
    """Canonical form of an employer name, for comparison.

    Lowercases, turns punctuation into spaces, drops legal-form suffix
    tokens, collapses whitespace. Returns "" for empty/None input.

    Examples:
        "Google LLC" -> "google"
        "Amazon.com Services LLC" -> "amazon com services"
        "TATA CONSULTANCY SERVICES" -> "tata consultancy services"
    """
    if not name:
        return ""
    tokens = _PUNCT_RE.sub(" ", name.lower()).split()
    tokens = [t for t in tokens if t not in EMPLOYER_SUFFIXES]
    return " ".join(tokens)


def normalize_title(title: str | None) -> str:
    """Canonical form of a job title, for comparison.

    Lowercase, punctuation to spaces, collapse whitespace. Deliberately
    does NOT strip seniority words ("senior", "sr", "junior"): a Senior
    Software Engineer LCA is not the same role as a Software Engineer
    LCA, and collapsing them would over-match.
    """
    if not title:
        return ""
    return _WS_RE.sub(" ", _PUNCT_RE.sub(" ", title.lower())).strip()
