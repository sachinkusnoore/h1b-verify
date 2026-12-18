"""Seed the database with the bundled SAMPLE data.

Usage (postgres mode, DATABASE_URL set):
    python -m app.seed

Loads data/samples/lca_sample.csv and data/samples/uscis_sample.csv
through the same load functions the ingest CLIs use — no duplicated
parsing code. The sample files are clearly labeled SAMPLE data.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from app.db import SessionLocal, engine
from app.ingest_lca import load_lca_file
from app.ingest_uscis import load_uscis_file
from app.models import Base

logger = logging.getLogger(__name__)

SAMPLE_DIR = Path(__file__).resolve().parent.parent / "data" / "samples"


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    Base.metadata.create_all(engine)
    session = SessionLocal()
    try:
        n_lca = load_lca_file(SAMPLE_DIR / "lca_sample.csv", session)
        n_uscis = load_uscis_file(SAMPLE_DIR / "uscis_sample.csv", session)
    finally:
        session.close()
    logger.info("Seeded %d LCA rows and %d USCIS rows", n_lca, n_uscis)
    return 0


if __name__ == "__main__":
    sys.exit(main())
