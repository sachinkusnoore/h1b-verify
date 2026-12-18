"""SQLAlchemy models for the H-1B verification service."""

from __future__ import annotations

from datetime import date

from sqlalchemy import JSON, Date, Integer, Numeric, String, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Employer(Base):
    """Canonical employer record, built from USCIS + LCA ingestion.

    ``canonical_name`` is the normalized employer name (see
    app.normalize.normalize_employer); ``name_variants`` keeps the raw
    spellings seen in the source files.
    """

    __tablename__ = "employers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    canonical_name: Mapped[str] = mapped_column(
        String(255), unique=True, index=True
    )
    name_variants: Mapped[list] = mapped_column(JSON, default=list)
    tax_id_last4: Mapped[str | None] = mapped_column(String(4))
    city: Mapped[str | None] = mapped_column(String(128))
    state: Mapped[str | None] = mapped_column(String(2))


class LcaCase(Base):
    """One Labor Condition Application row from DOL disclosure files."""

    __tablename__ = "lca_cases"

    case_number: Mapped[str] = mapped_column(String(32), primary_key=True)
    employer_name: Mapped[str] = mapped_column(String(255), index=True)
    job_title: Mapped[str] = mapped_column(String(255), index=True)
    soc_code: Mapped[str | None] = mapped_column(String(16))
    wage: Mapped[float | None] = mapped_column(Numeric(12, 2))
    wage_unit: Mapped[str | None] = mapped_column(String(16))
    worksite_city: Mapped[str | None] = mapped_column(String(128))
    worksite_state: Mapped[str | None] = mapped_column(
        String(2), index=True
    )
    case_status: Mapped[str | None] = mapped_column(String(32))
    period_start: Mapped[date | None] = mapped_column(Date)
    period_end: Mapped[date | None] = mapped_column(Date)
    fiscal_year: Mapped[int | None] = mapped_column(Integer)


class UscisPetition(Base):
    """One USCIS Data Hub row: approvals/denials for an employer, year
    and petition type (initial / continuing)."""

    __tablename__ = "uscis_petitions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employer_name: Mapped[str] = mapped_column(String(255), index=True)
    fiscal_year: Mapped[int] = mapped_column(Integer)
    petition_type: Mapped[str] = mapped_column(String(16))  # initial|continuing
    approved: Mapped[int] = mapped_column(Integer, default=0)
    denied: Mapped[int] = mapped_column(Integer, default=0)

    __table_args__ = (
        UniqueConstraint(
            "employer_name", "fiscal_year", "petition_type",
            name="uq_uscis_employer_year_type",
        ),
    )
