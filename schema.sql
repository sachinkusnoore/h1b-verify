-- H-1B Job Verification — Postgres schema.
-- Tables are also created by SQLAlchemy (Base.metadata.create_all);
-- this file is the plain-SQL reference for DBAs / manual setup.

CREATE TABLE IF NOT EXISTS employers (
    id             INTEGER PRIMARY KEY GENERATED ALWAYS AS IDENTITY,
    canonical_name VARCHAR(255) NOT NULL UNIQUE,
    name_variants  JSONB NOT NULL DEFAULT '[]'::jsonb,
    tax_id_last4   VARCHAR(4),
    city           VARCHAR(128),
    state          VARCHAR(2)
);
CREATE INDEX IF NOT EXISTS ix_employers_canonical_name
    ON employers (canonical_name);

CREATE TABLE IF NOT EXISTS lca_cases (
    case_number    VARCHAR(32) PRIMARY KEY,
    employer_name  VARCHAR(255) NOT NULL,
    job_title      VARCHAR(255) NOT NULL,
    soc_code       VARCHAR(16),
    wage           NUMERIC(12, 2),
    wage_unit      VARCHAR(16),
    worksite_city  VARCHAR(128),
    worksite_state VARCHAR(2),
    case_status    VARCHAR(32),
    period_start   DATE,
    period_end     DATE,
    fiscal_year    INTEGER
);
CREATE INDEX IF NOT EXISTS ix_lca_cases_employer_name
    ON lca_cases (employer_name);
CREATE INDEX IF NOT EXISTS ix_lca_cases_job_title
    ON lca_cases (job_title);
CREATE INDEX IF NOT EXISTS ix_lca_cases_worksite_state
    ON lca_cases (worksite_state);

CREATE TABLE IF NOT EXISTS uscis_petitions (
    id            INTEGER PRIMARY KEY GENERATED ALWAYS AS IDENTITY,
    employer_name VARCHAR(255) NOT NULL,
    fiscal_year   INTEGER NOT NULL,
    petition_type VARCHAR(16) NOT NULL,  -- 'initial' | 'continuing'
    approved      INTEGER NOT NULL DEFAULT 0,
    denied        INTEGER NOT NULL DEFAULT 0,
    CONSTRAINT uq_uscis_employer_year_type UNIQUE
        (employer_name, fiscal_year, petition_type)
);
CREATE INDEX IF NOT EXISTS ix_uscis_petitions_employer_name
    ON uscis_petitions (employer_name);
