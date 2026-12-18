# H-1B Job Verification

A backend service that scores whether a job posting is a genuinely
H-1B-sponsored job or a fake/scam post, using two public U.S.
government datasets. Its single feature endpoint, `POST /verify`,
answers two questions per posting — **is this job H-1B eligible?**
(`h1b_eligible`) and **is this posting real or fake?**
(`posting_authentic`) — plus a score, per-check evidence, and a
verdict (`verified` / `likely_legit` / `suspicious` / `likely_fake`).

The UI calls `POST /verify` with either pasted posting text or a
posting URL (the backend fetches the URL; if the fetch fails it
returns `h1b_eligible: "unknown"` with a note instead of erroring).
`GET /employers` and `GET /lca` are supporting lookups. Full
request/response contract: [API_CONTRACT.md](API_CONTRACT.md).

## What "verified" actually means

There is **no official "H-1B verified job" stamp**. This service
combines two separate, checkable facts:

1. **Is the employer a real H-1B sponsor?** — petition history in the
   USCIS H-1B Employer Data Hub.
2. **Is there a certified Labor Condition Application (LCA) for this
   role, location, and wage?** — DOL LCA disclosure files. An employer
   must get an LCA certified *before* filing any H-1B petition, so
   the LCA is the job-level record.

A high score means the employer's history and filings support the
posting. It does **not** prove a specific live posting is genuine —
see [Limits](#limits).

## Data sources

| Source | What it gives | Access |
|---|---|---|
| USCIS H-1B Employer Data Hub (uscis.gov) | Petition approvals/denials by employer, fiscal year, initial vs continuing. FY2009–FY2026. Employers identified by last 4 of tax ID. | Downloadable Excel/CSV ("Crosstab View" → "Download to Excel") |
| DOL LCA disclosure files (dol.gov/agencies/eta/foreign-labor/performance) | Every LCA (Form ETA-9035): employer, job title, SOC code, worksite city/state, offered wage, case status (Certified/Denied/Withdrawn), employment dates | Quarterly Excel files, bulk download |

**There is no live government API for either source.** Ingestion is
bulk-file based by design. A Hugging Face mirror of the DOL data
(`Nason/dol-visas-database`) exposes the same rows as queryable
DuckDB if you want to skip the big downloads while prototyping.

## How verification works

`POST /verify` runs these checks (weights in `app/verify.py`):

| Check | Points |
|---|---|
| Employer in USCIS hub with recent approvals | +25 |
| Recent approval rate ≥ 80% (on ≥ 5 decisions) | +10 |
| Certified LCA, same employer + title + state, last 2 fiscal years | +30 |
| Certified LCA, same employer + state, different title (partial) | +10 |
| Posted salary ≥ median certified LCA wage for title + state | +10 |
| Posted salary < 80% of that median | −15 |
| Fee-charging language in posting ("pay for sponsorship", "visa fee", "security deposit", …) | −30 |
| Contact email on a free provider (gmail, yahoo, …) | −10 |
| Contact email on a company domain | +5 |
| Employer in **neither** dataset | verdict capped at `suspicious` |

Verdict thresholds on the 0–100 score: **≥ 70 verified**,
**40–69 likely_legit**, **10–39 suspicious**, **< 10 likely_fake**.

Red flags that matter most: any request for the applicant to pay
sponsorship/visa fees (H-1B filing fees are the employer's cost by
law), a Gmail contact for a "company" posting, and an employer with
no trace in either dataset.

## Quick start — sample mode (no database)

```bash
cd h1b-verify
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --port 8000
```

With `DATABASE_URL` unset the API runs in **sample mode** against the
bundled `data/samples/*.csv` files (clearly labeled SAMPLE data:
well-known large employers with plausible aggregate numbers, plus
fictional Acme Staffing LLC and XYZ Consulting Inc). Open
http://localhost:8000/docs for the interactive API docs.

```bash
# health
curl localhost:8000/health
# {"status": "ok", "mode": "sample"}

# a known sponsor with a matching certified LCA -> verified
curl -X POST localhost:8000/verify -H 'Content-Type: application/json' -d '{
  "employer": "Google LLC", "title": "Software Engineer",
  "city": "Mountain View", "state": "CA",
  "salary": 170000, "posting_text": "Software Engineer opening in Mountain View.",
  "contact_email": "recruiting@google.com"
}'

# an unknown employer asking for fees via gmail -> likely_fake
curl -X POST localhost:8000/verify -H 'Content-Type: application/json' -d '{
  "employer": "QuickHire Solutions", "title": "Software Engineer",
  "city": "Austin", "state": "TX",
  "salary": 60000,
  "posting_text": "Urgent hiring! Pay for sponsorship and visa processing fee of $2000.",
  "contact_email": "quickhire.jobs@gmail.com"
}'

# sponsor history and LCA lookup
curl "localhost:8000/employers?name=google"
curl "localhost:8000/lca?employer=Google%20LLC&state=CA"
```

## Run with Postgres (docker)

```bash
docker compose up --build
# seed the DB with the bundled sample data:
docker compose exec api python -m app.seed
# API on http://localhost:8000, Postgres on localhost:5432
# (user/password/db: h1bverify)
```

## Ingesting real data

```bash
# LCA quarterly file (download from the DOL performance-data page first)
python -m app.ingest_lca --file LCA_Disclosure_Data_FY2026_Q1.xlsx --fiscal-year 2026
python -m app.ingest_lca --url https://.../LCA_Disclosure_Data_FY2026_Q1.xlsx

# USCIS Data Hub export (download via Crosstab View -> Download to Excel)
python -m app.ingest_uscis --file H1B_Employer_Data_FY2026.csv
```

Both ingest CLIs upsert into Postgres (set `DATABASE_URL` first) and
fail with a clear message listing expected vs found columns when the
file layout doesn't match. Re-running them is safe: rows are upserted
by case number / employer+year+type.

## API reference

- `GET /health` → `{"status": "ok", "mode": "sample"|"postgres"}`
- `GET /` → service description and endpoint list
- `POST /verify` → body: `employer*`, `title*`, `city`, `state`,
  `salary`, `salary_unit` (`year`|`month`|`week`|`hour`, default
  `year`), `posting_text`, `contact_email`, `source_url`.
  Supply the posting as `posting_text` OR `source_url` (fetched by
  the backend; a failed fetch returns `h1b_eligible: "unknown"` with
  a note, never an error). Returns `verdict`, `score`,
  `h1b_eligible` (`eligible` | `not_eligible` | `unknown`),
  `posting_authentic` (`authentic` | `suspicious` | `likely_fake`),
  `checks[]` (`name`, `passed`, `detail`, `points`), and `evidence`
  (USCIS history, LCA matches, median LCA wage, and a note on what
  was *not* confirmed). See [API_CONTRACT.md](API_CONTRACT.md) for
  the exact shapes and full examples.
- `POST /verify/agent` → optional agent-based verification: same
  request/response shape as `POST /verify`, but the verdict comes
  from an LLM running the agent factory's `h1b-verifier` blueprint
  (loaded from `~/workspace/agent-factory/` at call time; set
  `AGENT_FACTORY_DIR` if it lives elsewhere), grounded with the same
  USCIS/LCA lookups. Off by default: needs `ANTHROPIC_API_KEY` or
  `OPENAI_API_KEY`; without a key it returns HTTP 503 with a plain
  message and never fabricates a verdict.
- `GET /employers?name=` → sponsor history list (approval rate,
  recent approvals, certified LCA count)
- `GET /lca?employer=&title=&state=` → matching LCAs (limit 50)

## Tests

```bash
python -m pytest tests/ -q
```

The pure engine (`app/verify.py`) and normalizers
(`app/normalize.py`) have no web/DB dependencies, so the unit tests
run without installing the full stack.

## Project layout

```
h1b-verify/
├── app/
│   ├── main.py          # FastAPI app + endpoints (+ CORS, URL fetch)
│   ├── service.py       # VerificationStore: SampleStore / PostgresStore
│   ├── verify.py        # pure scoring engine (no DB, unit-tested)
│   ├── agent_verify.py  # optional LLM path: factory h1b-verifier blueprint
│   ├── normalize.py     # employer/title normalization
│   ├── models.py        # SQLAlchemy models
│   ├── db.py            # engine/session (postgres mode only)
│   ├── ingest_lca.py    # CLI: DOL LCA .xlsx/.csv -> lca_cases
│   ├── ingest_uscis.py  # CLI: USCIS hub export -> uscis_petitions
│   └── seed.py          # CLI: load bundled samples into the DB
├── data/samples/        # SAMPLE CSVs (labeled, not real filings)
├── tests/               # pytest: engine + normalization
├── API_CONTRACT.md      # exact request/response JSON for the UI
├── schema.sql           # plain-SQL DDL reference
├── docker-compose.yml   # postgres:16 + api
├── Dockerfile
└── requirements.txt
```

## Limits — read before trusting a verdict

- **Historical data only.** Neither dataset lists live jobs, so a
  posting can be fake even from a real sponsor. Always cross-check
  the posting on the employer's own careers page.
- **Quarterly lag.** USCIS updates roughly quarterly; DOL files are
  quarterly. Recent filings take months to appear.
- **Pending petitions are not in the USCIS hub** (first decisions
  only).
- **LCA certification ≠ petition approval.** They are separate
  actions by separate agencies (DOL vs USCIS).
- **Employer name variations.** "Amazon.com Services LLC" vs
  "Amazon Web Services, Inc." are different legal entities; the
  normalizer handles common suffix/punctuation variants but cannot
  resolve every DBA/parent/subsidiary.
- **Sample mode is demo data.** Verdicts in sample mode prove the
  engine works; they are not real verification. Ingest the real
  government files for production use.

This is general information, not legal advice. Immigration rules
change often; confirm any employer's sponsorship policy directly.
