"""Ingest USCIS H-1B Employer Data Hub exports into ``uscis_petitions``.

Usage:
    python -m app.ingest_uscis --file H1B_Employer_Data_FY2026.csv

Source: the USCIS H-1B Employer Data Hub
(https://www.uscis.gov/tools/reports-and-studies/h-1b-employer-data-hub)
lets you download annual / query-specific data as Excel or CSV
("Crosstab View" -> "Download to Excel"). There is no live API.

The hub's export column names vary slightly between downloads, so this
ingester accepts a small alias map and fails with a clear message
listing the columns found when nothing matches.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import pandas as pd
from sqlalchemy.orm import Session

from app.db import SessionLocal, engine
from app.models import Base, Employer, UscisPetition
from app.normalize import normalize_employer

logger = logging.getLogger(__name__)

# Accepted column names (matched case-insensitively after stripping).
COLUMN_ALIASES: dict[str, list[str]] = {
    "employer_name": [
        "EMPLOYER_NAME", "Employer", "EMPLOYER", "Employer Name",
        "EMPLOYER NAME",
    ],
    "fiscal_year": [
        "FISCAL_YEAR", "Fiscal Year", "FISCAL YEAR", "FY",
    ],
    "initial_approvals": [
        "INITIAL_APPROVALS", "Initial Approvals", "INITIAL APPROVALS",
        "Initial approvals",
    ],
    "initial_denials": [
        "INITIAL_DENIALS", "Initial Denials", "INITIAL DENIALS",
    ],
    "continuing_approvals": [
        "CONTINUING_APPROVALS", "Continuing Approvals",
        "CONTINUING APPROVALS",
    ],
    "continuing_denials": [
        "CONTINUING_DENIALS", "Continuing Denials", "CONTINUING DENIALS",
    ],
}

COUNT_COLUMNS = [
    "initial_approvals",
    "initial_denials",
    "continuing_approvals",
    "continuing_denials",
]


def _resolve_columns(df: pd.DataFrame) -> dict[str, str]:
    """Map logical field names to actual columns, or raise a clear error."""
    actual = {str(c).strip().upper(): str(c) for c in df.columns}
    resolved: dict[str, str] = {}
    for field, aliases in COLUMN_ALIASES.items():
        for alias in aliases:
            if alias.strip().upper() in actual:
                resolved[field] = actual[alias.strip().upper()]
                break
    missing_required = [
        f for f in ("employer_name", "fiscal_year") if f not in resolved
    ]
    if missing_required:
        raise ValueError(
            "USCIS file is missing required columns: "
            + ", ".join(missing_required)
            + ". Found columns: "
            + ", ".join(str(c) for c in df.columns)
        )
    if not any(f in resolved for f in COUNT_COLUMNS):
        raise ValueError(
            "USCIS file has no approval/denial columns I recognize "
            "(looked for Initial/Continuing Approvals/Denials). Found "
            "columns: " + ", ".join(str(c) for c in df.columns)
        )
    return resolved


def _to_int(value) -> int:
    try:
        return int(float(str(value).replace(",", "").strip()))
    except (TypeError, ValueError):
        return 0


def _upsert_employer(session: Session, raw_name: str) -> None:
    canonical = normalize_employer(raw_name)
    if not canonical:
        return
    existing = (
        session.query(Employer).filter_by(canonical_name=canonical).first()
    )
    if existing is None:
        session.add(Employer(canonical_name=canonical, name_variants=[raw_name]))
    else:
        variants = list(existing.name_variants or [])
        if raw_name not in variants:
            variants.append(raw_name)
            existing.name_variants = variants


def load_uscis_file(path: Path, session: Session) -> int:
    """Load one USCIS Data Hub export into ``uscis_petitions``.

    Returns the number of petition rows upserted (up to 2 per file row:
    initial + continuing). Raises ValueError when no columns match.
    """
    if Path(path).suffix.lower() == ".csv":
        df = pd.read_csv(path, dtype=str, keep_default_na=False)
    else:
        df = pd.read_excel(path, dtype=str, keep_default_na=False)
    cols = _resolve_columns(df)
    count = 0
    for row in df.to_dict("records"):
        employer = (row.get(cols["employer_name"]) or "").strip()
        if not employer:
            continue
        fy = _to_int(row.get(cols["fiscal_year"]))
        if not fy:
            continue
        for petition_type, app_key, den_key in (
            ("initial", "initial_approvals", "initial_denials"),
            ("continuing", "continuing_approvals", "continuing_denials"),
        ):
            if app_key not in cols and den_key not in cols:
                continue
            approved = _to_int(row.get(cols[app_key])) if app_key in cols else 0
            denied = _to_int(row.get(cols[den_key])) if den_key in cols else 0
            existing = (
                session.query(UscisPetition)
                .filter_by(
                    employer_name=employer,
                    fiscal_year=fy,
                    petition_type=petition_type,
                )
                .first()
            )
            if existing is None:
                session.add(
                    UscisPetition(
                        employer_name=employer,
                        fiscal_year=fy,
                        petition_type=petition_type,
                        approved=approved,
                        denied=denied,
                    )
                )
            else:
                existing.approved = approved
                existing.denied = denied
            count += 1
        _upsert_employer(session, employer)
    session.commit()
    return count


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", type=Path, required=True,
                        help="USCIS Data Hub export (.csv or .xlsx)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    Base.metadata.create_all(engine)
    session = SessionLocal()
    try:
        count = load_uscis_file(args.file, session)
    finally:
        session.close()
    logger.info("Upserted %d USCIS petition rows from %s", count, args.file)
    return 0


if __name__ == "__main__":
    sys.exit(main())
