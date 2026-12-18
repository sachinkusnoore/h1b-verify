"""Ingest DOL LCA disclosure files into the ``lca_cases`` table.

Usage:
    python -m app.ingest_lca --file LCA_Disclosure_Data_FY2026_Q1.xlsx
    python -m app.ingest_lca --file lca_sample.csv --fiscal-year 2026
    python -m app.ingest_lca --url https://.../LCA_Disclosure_Data_FY2026_Q1.xlsx

Source: quarterly disclosure files published by the DOL Office of
Foreign Labor Certification at
https://www.dol.gov/agencies/eta/foreign-labor/performance
There is no live API — ingestion is bulk-file based by design.
"""

from __future__ import annotations

import argparse
import logging
import sys
import tempfile
from pathlib import Path

import httpx
import pandas as pd
from sqlalchemy.orm import Session

from app.db import SessionLocal, engine
from app.models import Base, Employer, LcaCase
from app.normalize import normalize_employer

logger = logging.getLogger(__name__)

# Columns kept from the disclosure file (Form ETA-9035).
EXPECTED_COLUMNS = [
    "CASE_NUMBER",
    "CASE_STATUS",
    "EMPLOYER_NAME",
    "JOB_TITLE",
    "SOC_CODE",
    "WAGE_RATE_OF_PAY_FROM",
    "WAGE_UNIT_OF_PAY",
    "WORKSITE_CITY",
    "WORKSITE_STATE",
    "EMPLOYMENT_START_DATE",
    "EMPLOYMENT_END_DATE",
]


def _read_table(path: Path) -> pd.DataFrame:
    """Read an .xlsx or .csv disclosure file as all-string columns."""
    if path.suffix.lower() == ".csv":
        return pd.read_csv(path, dtype=str, keep_default_na=False)
    if path.suffix.lower() in (".xlsx", ".xls"):
        return pd.read_excel(path, dtype=str, keep_default_na=False)
    raise ValueError(f"Unsupported file type: {path.suffix} (use .xlsx or .csv)")


def _to_float(value: str) -> float | None:
    value = (value or "").strip().replace(",", "")
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _to_date(value: str):
    value = (value or "").strip()
    if not value:
        return None
    parsed = pd.to_datetime(value, errors="coerce")
    return parsed.date() if pd.notna(parsed) else None


def _upsert_employer(session: Session, raw_name: str, city, state) -> None:
    """Ensure an Employer row exists for this raw employer name."""
    canonical = normalize_employer(raw_name)
    if not canonical:
        return
    existing = (
        session.query(Employer)
        .filter_by(canonical_name=canonical)
        .first()
    )
    if existing is None:
        session.add(
            Employer(
                canonical_name=canonical,
                name_variants=[raw_name],
                city=city or None,
                state=state or None,
            )
        )
    else:
        variants = list(existing.name_variants or [])
        if raw_name not in variants:
            variants.append(raw_name)
            existing.name_variants = variants


def load_lca_file(path: Path, session: Session, fiscal_year: int | None = None) -> int:
    """Load one LCA disclosure file into ``lca_cases``.

    Returns the number of rows upserted. Raises ValueError with a clear
    message when expected columns are missing.
    """
    df = _read_table(Path(path))
    df.columns = [str(c).strip().upper() for c in df.columns]
    missing = [c for c in EXPECTED_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(
            "LCA file is missing expected columns: "
            + ", ".join(missing)
            + ". Found columns: "
            + ", ".join(df.columns)
        )
    count = 0
    for row in df.to_dict("records"):
        case_number = (row.get("CASE_NUMBER") or "").strip()
        employer = (row.get("EMPLOYER_NAME") or "").strip()
        if not case_number or not employer:
            continue  # skip rows with no case number or employer
        start = _to_date(row.get("EMPLOYMENT_START_DATE", ""))
        fy = fiscal_year
        if fy is None and start is not None:
            # Approximation: fiscal year from the employment start year.
            # Prefer passing --fiscal-year explicitly.
            fy = start.year
        session.merge(
            LcaCase(
                case_number=case_number,
                employer_name=employer,
                job_title=(row.get("JOB_TITLE") or "").strip(),
                soc_code=(row.get("SOC_CODE") or "").strip() or None,
                wage=_to_float(row.get("WAGE_RATE_OF_PAY_FROM", "")),
                wage_unit=(row.get("WAGE_UNIT_OF_PAY") or "").strip() or None,
                worksite_city=(row.get("WORKSITE_CITY") or "").strip() or None,
                worksite_state=(row.get("WORKSITE_STATE") or "").strip() or None,
                case_status=(row.get("CASE_STATUS") or "").strip() or None,
                period_start=start,
                period_end=_to_date(row.get("EMPLOYMENT_END_DATE", "")),
                fiscal_year=fy,
            )
        )
        _upsert_employer(
            session,
            employer,
            (row.get("WORKSITE_CITY") or "").strip() or None,
            (row.get("WORKSITE_STATE") or "").strip() or None,
        )
        count += 1
    session.commit()
    return count


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", type=Path, help="Local .xlsx/.csv file")
    parser.add_argument("--url", help="Download the file from this URL first")
    parser.add_argument("--fiscal-year", type=int, default=None,
                        help="Fiscal year to tag rows with")
    args = parser.parse_args(argv)
    if not args.file and not args.url:
        parser.error("provide --file or --url")
    logging.basicConfig(level=logging.INFO)

    path = args.file
    if args.url:
        logger.info("Downloading %s", args.url)
        resp = httpx.get(args.url, follow_redirects=True, timeout=300)
        resp.raise_for_status()
        suffix = Path(args.url.split("?")[0]).suffix or ".xlsx"
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
        tmp.write(resp.content)
        tmp.close()
        path = Path(tmp.name)

    Base.metadata.create_all(engine)
    session = SessionLocal()
    try:
        count = load_lca_file(path, session, fiscal_year=args.fiscal_year)
    finally:
        session.close()
    logger.info("Upserted %d LCA rows from %s", count, path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
