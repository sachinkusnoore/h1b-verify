"""Data-access layer for the verification API.

One interface, two implementations:

* :class:`SampleStore` — loads the bundled ``data/samples/*.csv`` files
  into memory at startup. Used when DATABASE_URL is unset, so the
  service runs immediately with zero setup.
* :class:`PostgresStore` — SQLAlchemy over the ``employers``,
  ``lca_cases`` and ``uscis_petitions`` tables. Used when DATABASE_URL
  is set. SQLAlchemy is imported lazily inside this class so that
  importing this module (and running in sample mode) never requires it.

Both stores normalize employer names on comparison, so "Google LLC" in
the USCIS file matches "GOOGLE INC" in an LCA file.
"""

from __future__ import annotations

import csv
import logging
import os
import statistics
from pathlib import Path

from app.normalize import normalize_employer, normalize_title
from app.verify import EmployerHistory, LcaMatch

logger = logging.getLogger(__name__)

SAMPLE_DIR = Path(__file__).resolve().parent.parent / "data" / "samples"

# Wage units that are already yearly (LCA files use "Year" mostly).
_YEARLY_UNITS = {"year", "yr", "annual", "annually", "per year"}


# ---------------------------------------------------------------------------
# Shared helpers operating on plain row dicts, so both stores reuse them.
# ---------------------------------------------------------------------------

def _history_from_rows(rows: list[dict]) -> EmployerHistory:
    """Build an EmployerHistory from USCIS rows for one employer."""
    if not rows:
        return EmployerHistory()
    latest_fy = max(r["fiscal_year"] for r in rows)
    recent = [r for r in rows if r["fiscal_year"] >= latest_fy - 1]
    approvals = sum(r["approved"] for r in recent)
    denials = sum(r["denied"] for r in recent)
    total = approvals + denials
    return EmployerHistory(
        in_uscis_hub=True,
        recent_approvals=approvals,
        recent_denials=denials,
        approval_rate=(approvals / total) if total else None,
        latest_fiscal_year=latest_fy,
    )


def _filter_lca_rows(
    rows: list[dict],
    employer: str | None,
    title: str | None,
    state: str | None,
) -> list[dict]:
    out = []
    norm_emp = normalize_employer(employer) if employer else ""
    norm_title = normalize_title(title) if title else ""
    want_state = (state or "").strip().upper()
    for r in rows:
        if norm_emp and normalize_employer(r["employer_name"]) != norm_emp:
            continue
        if norm_title and normalize_title(r["job_title"]) != norm_title:
            continue
        if want_state and (r["worksite_state"] or "").strip().upper() != want_state:
            continue
        out.append(r)
    # Certified first, newest fiscal year first, then case number.
    out.sort(
        key=lambda r: (
            0 if (r["case_status"] or "").strip().upper() == "CERTIFIED" else 1,
            -(r["fiscal_year"] or 0),
            r["case_number"] or "",
        )
    )
    return out


def _row_to_lca_match(r: dict) -> LcaMatch:
    return LcaMatch(
        case_number=r["case_number"] or "",
        job_title=r["job_title"] or "",
        worksite_city=r.get("worksite_city"),
        worksite_state=r.get("worksite_state"),
        wage=r.get("wage"),
        wage_unit=r.get("wage_unit"),
        case_status=r.get("case_status"),
        period_start=r.get("period_start"),
        fiscal_year=r.get("fiscal_year"),
    )


def _median_wage_from_rows(
    rows: list[dict], title: str | None, state: str | None
) -> float | None:
    """Median yearly wage of certified LCAs for title+state, else None."""
    norm_title = normalize_title(title) if title else ""
    want_state = (state or "").strip().upper()
    wages = []
    for r in rows:
        if (r["case_status"] or "").strip().upper() != "CERTIFIED":
            continue
        if norm_title and normalize_title(r["job_title"]) != norm_title:
            continue
        if want_state and (r["worksite_state"] or "").strip().upper() != want_state:
            continue
        if (r.get("wage_unit") or "").strip().lower() not in _YEARLY_UNITS:
            continue
        if r.get("wage") is not None:
            wages.append(float(r["wage"]))
    return statistics.median(wages) if wages else None


def _search_from_rows(
    uscis_rows: list[dict], lca_rows: list[dict], query: str, limit: int
) -> list[dict]:
    """Employer summaries matching a (normalized) substring query."""
    norm_q = normalize_employer(query)
    by_name: dict[str, dict] = {}
    for r in uscis_rows:
        key = normalize_employer(r["employer_name"])
        by_name.setdefault(key, {"display": r["employer_name"], "rows": []})
        by_name[key]["rows"].append(r)
    lca_counts: dict[str, int] = {}
    for r in lca_rows:
        key = normalize_employer(r["employer_name"])
        if (r["case_status"] or "").strip().upper() == "CERTIFIED":
            lca_counts[key] = lca_counts.get(key, 0) + 1
        by_name.setdefault(key, {"display": r["employer_name"], "rows": []})
    out = []
    for key, info in by_name.items():
        if norm_q and norm_q not in key:
            continue
        hist = _history_from_rows(info["rows"])
        total_app = sum(r["approved"] for r in info["rows"])
        total_den = sum(r["denied"] for r in info["rows"])
        total = total_app + total_den
        out.append(
            {
                "employer": info["display"],
                "canonical_name": key,
                "in_uscis_hub": hist.in_uscis_hub,
                "latest_fiscal_year": hist.latest_fiscal_year,
                "total_approvals": total_app,
                "total_denials": total_den,
                "approval_rate": (total_app / total) if total else None,
                "certified_lcas": lca_counts.get(key, 0),
            }
        )
    out.sort(key=lambda d: (-d["total_approvals"], d["employer"]))
    return out[:limit]


# ---------------------------------------------------------------------------
# Interface
# ---------------------------------------------------------------------------

class VerificationStore:
    """Interface both stores implement."""

    mode: str = "base"

    def get_employer_history(self, name: str) -> EmployerHistory:
        raise NotImplementedError

    def find_lca_matches(
        self,
        employer: str | None = None,
        title: str | None = None,
        state: str | None = None,
        limit: int = 50,
    ) -> list[LcaMatch]:
        raise NotImplementedError

    def median_lca_wage(
        self, title: str | None, state: str | None
    ) -> float | None:
        raise NotImplementedError

    def search_employers(self, query: str, limit: int = 20) -> list[dict]:
        raise NotImplementedError


# ---------------------------------------------------------------------------
# Sample store (no database needed)
# ---------------------------------------------------------------------------

def _read_sample_csv(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _to_float(value: str | None) -> float | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        return float(str(value).replace(",", "").strip())
    except ValueError:
        return None


def _to_int(value: str | None) -> int:
    try:
        return int(float(str(value).replace(",", "").strip()))
    except (TypeError, ValueError):
        return 0


class SampleStore(VerificationStore):
    """In-memory store backed by data/samples/*.csv (SAMPLE data)."""

    mode = "sample"

    def __init__(self, sample_dir: Path = SAMPLE_DIR):
        lca_path = sample_dir / "lca_sample.csv"
        uscis_path = sample_dir / "uscis_sample.csv"
        self._lca_rows: list[dict] = []
        for r in _read_sample_csv(lca_path):
            self._lca_rows.append(
                {
                    "case_number": r.get("CASE_NUMBER", ""),
                    "employer_name": r.get("EMPLOYER_NAME", ""),
                    "job_title": r.get("JOB_TITLE", ""),
                    "soc_code": r.get("SOC_CODE"),
                    "wage": _to_float(r.get("WAGE_RATE_OF_PAY_FROM")),
                    "wage_unit": r.get("WAGE_UNIT_OF_PAY"),
                    "worksite_city": r.get("WORKSITE_CITY"),
                    "worksite_state": r.get("WORKSITE_STATE"),
                    "case_status": r.get("CASE_STATUS"),
                    "period_start": r.get("EMPLOYMENT_START_DATE"),
                    "fiscal_year": _to_int(r.get("FISCAL_YEAR")) or None,
                }
            )
        self._uscis_rows: list[dict] = []
        for r in _read_sample_csv(uscis_path):
            fy = _to_int(r.get("FISCAL_YEAR"))
            name = r.get("EMPLOYER_NAME", "")
            self._uscis_rows.append(
                {
                    "employer_name": name,
                    "fiscal_year": fy,
                    "petition_type": "initial",
                    "approved": _to_int(r.get("INITIAL_APPROVALS")),
                    "denied": _to_int(r.get("INITIAL_DENIALS")),
                }
            )
            self._uscis_rows.append(
                {
                    "employer_name": name,
                    "fiscal_year": fy,
                    "petition_type": "continuing",
                    "approved": _to_int(r.get("CONTINUING_APPROVALS")),
                    "denied": _to_int(r.get("CONTINUING_DENIALS")),
                }
            )
        logger.info(
            "SampleStore loaded %d LCA rows and %d USCIS rows from %s",
            len(self._lca_rows),
            len(self._uscis_rows),
            sample_dir,
        )

    def get_employer_history(self, name: str) -> EmployerHistory:
        norm = normalize_employer(name)
        rows = [
            r
            for r in self._uscis_rows
            if normalize_employer(r["employer_name"]) == norm
        ]
        return _history_from_rows(rows)

    def find_lca_matches(
        self,
        employer: str | None = None,
        title: str | None = None,
        state: str | None = None,
        limit: int = 50,
    ) -> list[LcaMatch]:
        rows = _filter_lca_rows(self._lca_rows, employer, title, state)
        return [_row_to_lca_match(r) for r in rows[:limit]]

    def median_lca_wage(
        self, title: str | None, state: str | None
    ) -> float | None:
        return _median_wage_from_rows(self._lca_rows, title, state)

    def search_employers(self, query: str, limit: int = 20) -> list[dict]:
        return _search_from_rows(
            self._uscis_rows, self._lca_rows, query, limit
        )


# ---------------------------------------------------------------------------
# Postgres store
# ---------------------------------------------------------------------------

class PostgresStore(VerificationStore):
    """SQLAlchemy store over the postgres tables (see schema.sql).

    NOTE (scaffold simplification): rows are loaded and filtered by
    normalized employer name in Python. At production scale, add a
    ``canonical_name`` column to lca_cases / uscis_petitions and filter
    in SQL instead.
    """

    mode = "postgres"

    def __init__(self):
        # Lazy imports: sample mode must work without SQLAlchemy installed.
        from app.db import SessionLocal
        from app.models import LcaCase, UscisPetition

        if SessionLocal is None:
            raise RuntimeError("DATABASE_URL is not set.")
        self._SessionLocal = SessionLocal
        self._LcaCase = LcaCase
        self._UscisPetition = UscisPetition

    def _load_rows(self):
        session = self._SessionLocal()
        try:
            uscis = [
                {
                    "employer_name": p.employer_name,
                    "fiscal_year": p.fiscal_year,
                    "petition_type": p.petition_type,
                    "approved": p.approved or 0,
                    "denied": p.denied or 0,
                }
                for p in session.query(self._UscisPetition).all()
            ]
            lca = [
                {
                    "case_number": c.case_number,
                    "employer_name": c.employer_name,
                    "job_title": c.job_title,
                    "soc_code": c.soc_code,
                    "wage": float(c.wage) if c.wage is not None else None,
                    "wage_unit": c.wage_unit,
                    "worksite_city": c.worksite_city,
                    "worksite_state": c.worksite_state,
                    "case_status": c.case_status,
                    "period_start": (
                        c.period_start.isoformat() if c.period_start else None
                    ),
                    "fiscal_year": c.fiscal_year,
                }
                for c in session.query(self._LcaCase).all()
            ]
            return uscis, lca
        finally:
            session.close()

    def get_employer_history(self, name: str) -> EmployerHistory:
        uscis, _ = self._load_rows()
        norm = normalize_employer(name)
        rows = [
            r for r in uscis if normalize_employer(r["employer_name"]) == norm
        ]
        return _history_from_rows(rows)

    def find_lca_matches(
        self,
        employer: str | None = None,
        title: str | None = None,
        state: str | None = None,
        limit: int = 50,
    ) -> list[LcaMatch]:
        _, lca = self._load_rows()
        rows = _filter_lca_rows(lca, employer, title, state)
        return [_row_to_lca_match(r) for r in rows[:limit]]

    def median_lca_wage(
        self, title: str | None, state: str | None
    ) -> float | None:
        _, lca = self._load_rows()
        return _median_wage_from_rows(lca, title, state)

    def search_employers(self, query: str, limit: int = 20) -> list[dict]:
        uscis, lca = self._load_rows()
        return _search_from_rows(uscis, lca, query, limit)


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

def get_store() -> VerificationStore:
    """Pick the store from the environment.

    DATABASE_URL set -> PostgresStore; unset -> SampleStore (sample mode).
    """
    if os.environ.get("DATABASE_URL"):
        store = PostgresStore()
        logger.info("h1b-verify running in postgres mode")
        return store
    store = SampleStore()
    logger.info("h1b-verify running in SAMPLE mode (no DATABASE_URL set)")
    return store
