# API Contract — H-1B Job Verification (backend only)

Base URL: `http://localhost:8000` (sample mode) or your deployed host.
All responses are JSON. Interactive docs: `GET /docs` (OpenAPI/Swagger).

The UI needs exactly **one feature** from this backend: given a job
posting, answer two questions. That is `POST /verify`. The other two
endpoints are supporting lookups. There is no frontend in this repo.

## The two answers (`POST /verify` response)

Every `POST /verify` response carries these two top-level fields —
they are the feature the UI renders:

| Field | Values | Meaning |
|---|---|---|
| `h1b_eligible` | `"eligible"` \| `"not_eligible"` \| `"unknown"` | (1) Is this job H-1B eligible? |
| `posting_authentic` | `"authentic"` \| `"suspicious"` \| `"likely_fake"` | (2) Is this posting real or fake? |

Rules:

- `h1b_eligible = "eligible"` — the employer has H-1B history
  (in the USCIS hub with recent approvals) **and** a certified LCA
  matches the role + location.
- `h1b_eligible = "not_eligible"` — no sponsor history **and** no
  certified LCA for this employer at all.
- `h1b_eligible = "unknown"` — everything in between (e.g. sponsor
  history but no LCA for this role, or an LCA but no petition
  history yet — a possible first-time filer).
- `posting_authentic = "authentic"` — real employer + LCA match + no
  scam signals.
- `posting_authentic = "likely_fake"` — scam signals: fee-charging
  language in the posting, or a free-email contact (gmail etc.)
  combined with no government record.
- `posting_authentic = "suspicious"` — everything in between.

**The two answers can disagree on purpose.** A scammer can
impersonate a real sponsor, so a posting can be `h1b_eligible` yet
`likely_fake`. That is exactly why the UI shows both.

Consistency rules the backend guarantees (covered by tests):

- `verdict == "verified"` implies `eligible` + `authentic`.
- `verdict == "likely_fake"` implies `h1b_eligible` is
  `not_eligible`/`unknown` and `posting_authentic` is
  `likely_fake`/`suspicious`.
- `h1b_eligible == "eligible"` or `posting_authentic == "authentic"`
  implies `verdict` is `verified` or `likely_legit`.
- `h1b_eligible == "not_eligible"` implies `verdict` is
  `suspicious` or `likely_fake`.

## `POST /verify` — the single feature endpoint

### Request

`Content-Type: application/json`. `employer` and `title` are required;
everything else is optional.

| Field | Type | Required | Notes |
|---|---|---|---|
| `employer` | string | yes | Employer name as in the posting |
| `title` | string | yes | Job title as in the posting |
| `city` | string \| null | no | Worksite city |
| `state` | string \| null | no | Worksite state, e.g. `"CA"` |
| `salary` | number \| null | no | Posted salary amount |
| `salary_unit` | string | no | `"year"` (default) \| `"month"` \| `"week"` \| `"hour"` |
| `posting_text` | string \| null | no | Pasted posting text |
| `contact_email` | string \| null | no | Hiring contact email from the posting |
| `source_url` | string \| null | no | Posting URL to fetch |

**Supply the posting either way:** pass `posting_text`, or pass
`source_url` and the backend fetches the page and extracts its text.
If both are given, `posting_text` wins and no fetch happens. If
neither is given, the text-based checks are skipped (`passed: null`)
and the verdict rests on the structured fields alone.

### Response

| Field | Type | Notes |
|---|---|---|
| `verdict` | string | `"verified"` \| `"likely_legit"` \| `"suspicious"` \| `"likely_fake"` |
| `score` | integer 0–100 | Weighted evidence score (see scoring below) |
| `h1b_eligible` | string | `"eligible"` \| `"not_eligible"` \| `"unknown"` |
| `posting_authentic` | string | `"authentic"` \| `"suspicious"` \| `"likely_fake"` |
| `checks` | array | One object per check, in stable order (see below) |
| `evidence` | object | `uscis_history`, `lca_matches`, `lca_match_count`, `median_lca_wage`, `note` |

Each `checks[]` entry: `{ "name": string, "passed": true | false |
null, "detail": string, "points": integer }`. `passed: null` means the
check could not be evaluated (missing input). Checks, in order:
`employer_in_uscis_hub`, `employer_approval_rate`,
`certified_lca_exact_match`, `certified_lca_partial_match`,
`salary_vs_median_lca_wage`, `fee_charging_language`,
`contact_email_domain`, `employer_in_any_dataset`, and (only when a
URL fetch failed) `posting_fetch` last.

`evidence.uscis_history`: `{ "in_uscis_hub": bool,
"recent_approvals": int, "recent_denials": int, "approval_rate":
number | null, "latest_fiscal_year": int | null }`.
`evidence.lca_matches[]`: `{ "case_number", "job_title",
"worksite_city", "worksite_state", "wage", "wage_unit",
"case_status", "period_start", "fiscal_year" }` (up to 10 shown;
`lca_match_count` is the total). `evidence.note` states what was
*not* confirmed. On a URL fetch failure, `evidence.fetch_note`
explains the downgrade (see below).

Scoring (weights): USCIS hub presence +25; approval rate ≥ 80%
(on ≥ 5 decisions) +10; certified LCA exact match +30; certified LCA
partial match (same employer + state, other title) +10; salary ≥
median certified LCA wage +10; salary < 80% of median −15;
fee-charging language −30; free-email contact −10; company-domain
email +5. Verdict thresholds: ≥ 70 `verified`, 40–69 `likely_legit`,
10–39 `suspicious`, < 10 `likely_fake`. An employer in neither
dataset is capped at `suspicious`.

### Example request (verified posting)

```http
POST /verify
Content-Type: application/json

{
  "employer": "Google LLC",
  "title": "Software Engineer",
  "city": "Mountain View",
  "state": "CA",
  "salary": 170000,
  "posting_text": "Software Engineer opening in Mountain View.",
  "contact_email": "recruiting@google.com"
}
```

### Example response (verified posting — real output, sample mode)

```json
{
    "verdict": "verified",
    "score": 80,
    "h1b_eligible": "eligible",
    "posting_authentic": "authentic",
    "checks": [
        {
            "name": "employer_in_uscis_hub",
            "passed": true,
            "detail": "Employer found in the USCIS H-1B Data Hub with 4220 recent approvals. This confirms past petitions only, not that this job is sponsored.",
            "points": 25
        },
        {
            "name": "employer_approval_rate",
            "passed": true,
            "detail": "Recent approval rate 99% on 4268 decisions.",
            "points": 10
        },
        {
            "name": "certified_lca_exact_match",
            "passed": true,
            "detail": "Certified LCA I-200-25004-123462 from this employer for 'Software Engineer' in CA (FY2026). An LCA is a required step before any H-1B petition, but certification is not the same as a petition approval.",
            "points": 30
        },
        {
            "name": "certified_lca_partial_match",
            "passed": null,
            "detail": "Exact title match already counted above.",
            "points": 0
        },
        {
            "name": "salary_vs_median_lca_wage",
            "passed": true,
            "detail": "Posted salary $170,000/yr is at or above the median certified LCA wage $165,000/yr for 'Software Engineer' in CA.",
            "points": 10
        },
        {
            "name": "fee_charging_language",
            "passed": true,
            "detail": "No fee-charging language found in posting text.",
            "points": 0
        },
        {
            "name": "contact_email_domain",
            "passed": true,
            "detail": "Contact email uses non-free domain google.com. Domain ownership was not confirmed.",
            "points": 5
        },
        {
            "name": "employer_in_any_dataset",
            "passed": true,
            "detail": "Employer appears in at least one government dataset.",
            "points": 0
        }
    ],
    "evidence": {
        "uscis_history": {
            "in_uscis_hub": true,
            "recent_approvals": 4220,
            "recent_denials": 48,
            "approval_rate": 0.9887535145267105,
            "latest_fiscal_year": 2026
        },
        "lca_matches": [
            {
                "case_number": "I-200-25004-123462",
                "job_title": "Software Engineer",
                "worksite_city": "Mountain View",
                "worksite_state": "CA",
                "wage": 165000.0,
                "wage_unit": "Year",
                "case_status": "CERTIFIED",
                "period_start": "2025-10-01",
                "fiscal_year": 2026
            },
            {
                "case_number": "I-200-24004-123463",
                "job_title": "Data Analyst",
                "worksite_city": "New York",
                "worksite_state": "NY",
                "wage": 125000.0,
                "wage_unit": "Year",
                "case_status": "CERTIFIED",
                "period_start": "2024-10-01",
                "fiscal_year": 2025
            }
        ],
        "lca_match_count": 2,
        "median_lca_wage": 165000.0,
        "note": "Government sources hold historical filings only; no live job data exists. A high score means the employer's H-1B history and filings support the posting — it does not prove this specific posting is genuine. Always cross-check the posting on the employer's own careers page."
    }
}
```

### Example request + response (likely-fake posting — real output)

Request:

```json
{
  "employer": "QuickHire Solutions",
  "title": "Software Engineer",
  "city": "Austin",
  "state": "TX",
  "salary": 60000,
  "posting_text": "Urgent hiring! Pay for sponsorship and visa processing fee of $2000.",
  "contact_email": "quickhire.jobs@gmail.com"
}
```

Response (headline fields; `checks`/`evidence` follow the same shape
as above):

```json
{
    "verdict": "likely_fake",
    "score": 0,
    "h1b_eligible": "not_eligible",
    "posting_authentic": "likely_fake",
    "checks": [
        {
            "name": "fee_charging_language",
            "passed": false,
            "detail": "RED FLAG: posting asks the applicant to pay ('pay for sponsorship', 'processing fee'). H-1B filing fees are the employer's cost by law.",
            "points": -30
        },
        {
            "name": "contact_email_domain",
            "passed": false,
            "detail": "Contact email uses free provider gmail.com; legitimate hiring contacts normally use a company domain.",
            "points": -10
        },
        {
            "name": "salary_vs_median_lca_wage",
            "passed": false,
            "detail": "Posted salary $60,000/yr is below 80% of the median certified LCA wage $93,500/yr for 'Software Engineer' in TX — real H-1B jobs must pay at least the prevailing wage.",
            "points": -15
        },
        {
            "name": "employer_in_any_dataset",
            "passed": false,
            "detail": "Employer appears in NEITHER the USCIS hub nor LCA data, so the verdict is capped at 'suspicious' no matter what the other checks say.",
            "points": 0
        }
    ],
    "evidence": {
        "uscis_history": {
            "in_uscis_hub": false,
            "recent_approvals": 0,
            "recent_denials": 0,
            "approval_rate": null,
            "latest_fiscal_year": null
        },
        "lca_matches": [],
        "lca_match_count": 0,
        "median_lca_wage": 93500.0,
        "note": "Government sources hold historical filings only; no live job data exists. A high score means the employer's H-1B history and filings support the posting — it does not prove this specific posting is genuine. Always cross-check the posting on the employer's own careers page."
    }
}
```

### URL input and fetch failure (no error, downgraded answers)

If only `source_url` is given, the backend fetches the page (10 s
timeout, redirects followed, 2 MB cap) and runs the text checks on
the extracted text. Many job boards block automated fetching, so a
failed fetch is a normal outcome, not an error: the endpoint still
returns HTTP 200 with the structured-field evidence, but the
headline answers are downgraded:

- `h1b_eligible` becomes `"unknown"`,
- `posting_authentic` drops from `"authentic"` to `"suspicious"` if
  it was `authentic`,
- `verdict` is capped at `"suspicious"`,
- `score` is unchanged (it still reflects the structured fields),
- a `posting_fetch` check (last in `checks[]`, `passed: false`) and
  `evidence.fetch_note` explain why.

Example request:

```json
{
  "employer": "Google LLC",
  "title": "Software Engineer",
  "state": "CA",
  "salary": 170000,
  "source_url": "http://127.0.0.1:9/posting"
}
```

Example response (headline + the added check; real output):

```json
{
    "verdict": "suspicious",
    "score": 75,
    "h1b_eligible": "unknown",
    "posting_authentic": "suspicious",
    "checks": [
        {
            "name": "posting_fetch",
            "passed": false,
            "detail": "Could not fetch the posting at http://127.0.0.1:9/posting: ConnectError: [Errno 111] Connection refused. The posting text could not be checked, so eligibility is 'unknown' and the verdict is capped at 'suspicious'. Try pasting the posting text instead.",
            "points": 0
        }
    ],
    "evidence": {
        "fetch_note": "Posting URL could not be fetched (ConnectError: [Errno 111] Connection refused); headline answers downgraded. Score still reflects the structured fields (employer, title, state, salary)."
    }
}
```

A malformed URL (e.g. `"source_url": "not a url at all"`) behaves the
same way — `unknown` + note, never an HTTP 500.

### Errors

- Missing `employer` or `title` → HTTP 422 with FastAPI's standard
  validation body (`{"detail": [...]}`).
- The service never returns 500 for a bad/unreachable `source_url`.

## `POST /verify/agent` — optional agent-based verification

Same request body and same response shape as `POST /verify`, but the
verdict comes from an LLM running the agent factory's `h1b-verifier`
blueprint (`~/workspace/agent-factory/blueprints/h1b-verifier.json`,
with its inherited `base` standards — role, instructions, guardrails
including "informational only, not legal advice", and the output
contract). The prompt is loaded from the blueprint at call time, not
copied into this repo, so editing the blueprint changes this endpoint.
The backend grounds the agent with the same USCIS/LCA lookups
`POST /verify` uses (passed as employer evidence), and normalizes the
model's reply into the contract above: the blueprint's one-sentence
verdict lands in `evidence.agent_summary`, the top-level `verdict`
stays in the `verified`/`likely_legit`/`suspicious`/`likely_fake`
enum, `checks[]` entries keep `{name, passed, detail, points}`, and
`evidence.disclaimer` carries the not-legal-advice note. Malformed
model output returns HTTP 200 with `h1b_eligible: "unknown"`,
`posting_authentic: "suspicious"` and an `agent_output_parse` check —
never a 500, never a fabricated verdict.

**Opt-in, off by default.** It only runs when a provider key is set:

- `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` — enables the endpoint
  (the blueprint's provider, Anthropic, is preferred; the other key
  is used as fallback).
- `AGENT_FACTORY_DIR` — optional; where the agent factory lives.
  Defaults to the `agent-factory` directory next to this repo.

With no key (or no factory found) it returns **HTTP 503** with
`{"detail": "Agent verification is not configured: set
ANTHROPIC_API_KEY or OPENAI_API_KEY ..."}`. A provider API failure
returns **HTTP 502**. `POST /verify` is unchanged and needs no key.

## `GET /employers` — supporting lookup

Sponsor history by employer name (substring, case-insensitive,
normalized). Use it for an employer search/autocomplete box.

### Example request

```http
GET /employers?name=google
```

### Example response (real output, sample mode)

```json
[
    {
        "employer": "Google LLC",
        "canonical_name": "google",
        "in_uscis_hub": true,
        "latest_fiscal_year": 2026,
        "total_approvals": 6220,
        "total_denials": 68,
        "approval_rate": 0.9891857506361323,
        "certified_lcas": 2
    }
]
```

Fields: `employer` (display name as in the data), `canonical_name`
(normalized), `in_uscis_hub`, `latest_fiscal_year`,
`total_approvals` / `total_denials` (all years in the data),
`approval_rate` (null when there are no decisions),
`certified_lcas` (count). Results are sorted by total approvals
descending, max 20. An empty `name` returns all employers.

## `GET /lca` — supporting lookup

Matching LCAs. All query parameters are optional; combine them to
narrow down. Use it to show the evidence behind a verdict.

### Example request

```http
GET /lca?employer=Google%20LLC&state=CA
```

### Example response (real output, sample mode)

```json
[
    {
        "case_number": "I-200-25004-123462",
        "job_title": "Software Engineer",
        "worksite_city": "Mountain View",
        "worksite_state": "CA",
        "wage": 165000.0,
        "wage_unit": "Year",
        "case_status": "CERTIFIED",
        "period_start": "2025-10-01",
        "fiscal_year": 2026
    }
]
```

Fields: `case_number` (DOL LCA number), `job_title`,
`worksite_city`, `worksite_state`, `wage` (number, in `wage_unit`),
`wage_unit` (`"Year"` etc.), `case_status` (`CERTIFIED` / `DENIED` /
`WITHDRAWN` / …), `period_start` (ISO date), `fiscal_year`.
Certified LCAs sort first, then newest fiscal year. Limit 50
(`?limit=` up to 200).

## `GET /health` — health check

### Example request

```http
GET /health
```

### Example response

```json
{"status": "ok", "mode": "sample"}
```

`mode` is `"sample"` when `DATABASE_URL` is unset (bundled SAMPLE
CSVs) and `"postgres"` when the API is backed by ingested real data.

## CORS

The frontend is a separate app calling this API from the browser, so
CORS is enabled. The scaffold allows all origins (`*`). In
production set `FRONTEND_ORIGIN` to the real frontend origin
(e.g. `FRONTEND_ORIGIN=https://app.example.com`, comma-separated for
several) and only that origin will be allowed. Preflight (`OPTIONS`)
requests are answered by the CORS middleware.
