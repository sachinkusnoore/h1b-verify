"""Database engine/session setup.

Only used in postgres mode (DATABASE_URL set). Importing this module
requires SQLAlchemy; sample mode never imports it (see app.service).
"""

from __future__ import annotations

import os

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

DATABASE_URL = os.environ.get("DATABASE_URL", "")

engine = create_engine(DATABASE_URL) if DATABASE_URL else None
SessionLocal = (
    sessionmaker(bind=engine, autoflush=False, autocommit=False)
    if engine is not None
    else None
)


def get_session() -> Session:
    """Return a new SQLAlchemy session (postgres mode only)."""
    if SessionLocal is None:
        raise RuntimeError(
            "DATABASE_URL is not set; postgres mode is unavailable."
        )
    return SessionLocal()


def get_db():
    """FastAPI dependency yielding a session per request."""
    session = get_session()
    try:
        yield session
    finally:
        session.close()
