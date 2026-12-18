"""FastAPI app for the H-1B job verification service.

Runs in two modes, picked by :func:`app.service.get_store`:
* sample mode (DATABASE_URL unset) — bundled SAMPLE CSVs, zero setup.
* postgres mode (DATABASE_URL set) — real ingested data.
"""

from __future__ import annotations

import html as html_lib
import logging
import os
import re
from dataclasses import asdict

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from app.agent_verify import (
    AgentCallError,
    AgentUnavailableError,
    run_agent_verification,
)
from app.service import get_store
from app.verify import Check, Verdict, VerifyInput, score_verification

logger = logging.getLogger(__name__)

# Maximum posting page size fetched from a source_url (2 MB is plenty
# for a job posting and bounds memory/time on hostile URLs).
MAX_FETCH_BYTES = 2_000_000


def _html_to_text(html_text: str) -> str:
    """Crude HTML -> plain text: drop script/style, strip tags, unescape."""
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html_text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = html_lib.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _fetch_posting_text(url: str) -> tuple[str | None, str | None]:
    """Fetch a posting URL and return (text, error).

    Returns (None, reason) when the fetch fails for any reason. Callers
    must handle that gracefully instead of erroring out — many job
    boards block automated fetching, so failure is common, not fatal.
    """
    try:
        # trust_env=False: the sandbox's NO_PROXY holds bracketed IPv6
        # entries (e.g. "[::1]") that httpx's env-proxy parsing chokes
        # on (InvalidURL). An explicit client avoids that entirely.
        with httpx.Client(
            trust_env=False,
            follow_redirects=True,
            timeout=10,
            headers={"User-Agent": "h1b-verify/0.1 (+verification service)"},
        ) as client:
            resp = client.get(url)
        if resp.status_code != 200:
            return None, f"HTTP {resp.status_code}"
        body = resp.content[:MAX_FETCH_BYTES]
        text = _html_to_text(body.decode("utf-8", errors="ignore"))
        if not text:
            return None, "page contained no readable text"
        return text, None
    except (httpx.HTTPError, ValueError) as exc:
        # ValueError covers httpx.InvalidURL, which does NOT inherit
        # from httpx.HTTPError in httpx 0.29 — a malformed URL must
        # degrade to "unknown", never 500 the endpoint.
        return None, f"{type(exc).__name__}: {exc}"

store = get_store()
logger.info("h1b-verify running in %s mode", store.mode)

app = FastAPI(
    title="H-1B Job Verification",
    description=(
        "Scores whether a job posting is a genuinely H-1B-sponsored job "
        "vs a fake/scam post, using USCIS petition history and DOL LCA "
        "disclosure data. Historical evidence only — see README limits."
    ),
    version="0.1.0",
)

# CORS: this service is backend/API only — the user's UI is a separate
# frontend that calls these endpoints from the browser, so cross-origin
# requests must be allowed.
# SCAFFOLD DEFAULT: allow all origins. In production, set
# FRONTEND_ORIGIN to the real frontend origin (e.g.
# https://app.example.com, comma-separated for several) and only that
# origin will be allowed.
FRONTEND_ORIGIN = os.environ.get("FRONTEND_ORIGIN", "")
if FRONTEND_ORIGIN:
    _allow_origins = [
        o.strip() for o in FRONTEND_ORIGIN.split(",") if o.strip()
    ]
    _allow_credentials = True
else:
    _allow_origins = ["*"]
    _allow_credentials = False
app.add_middleware(
    CORSMiddleware,
    allow_origins=_allow_origins,
    allow_credentials=_allow_credentials,
    allow_methods=["*"],
    allow_headers=["*"],
)


class VerifyRequest(BaseModel):
    """The single feature the UI calls.

    Supply the posting EITHER as pasted text (``posting_text``) OR as
    a URL (``source_url``) — if only a URL is given, the backend
    fetches the page and extracts its text. If both are given, the
    pasted text wins and no fetch happens. If neither is given, the
    text-based checks are skipped and the verdict rests on the
    structured fields alone.
    """

    employer: str = Field(..., description="Employer name as in the posting")
    title: str = Field(..., description="Job title as in the posting")
    city: str | None = None
    state: str | None = None
    salary: float | None = None
    salary_unit: str = "year"
    posting_text: str | None = None
    contact_email: str | None = None
    source_url: str | None = None


class CheckResponse(BaseModel):
    name: str
    passed: bool | None
    detail: str
    points: int


class VerifyResponse(BaseModel):
    """The two-answer contract the UI renders.

    ``h1b_eligible``: "eligible" | "not_eligible" | "unknown".
    ``posting_authentic``: "authentic" | "suspicious" | "likely_fake".
    See API_CONTRACT.md for the full shape and an example.
    """

    verdict: str
    score: int
    h1b_eligible: str
    posting_authentic: str
    checks: list[CheckResponse]
    evidence: dict


def _verdict_to_response(verdict: Verdict) -> VerifyResponse:
    return VerifyResponse(
        verdict=verdict.verdict,
        score=verdict.score,
        h1b_eligible=verdict.h1b_eligible,
        posting_authentic=verdict.posting_authentic,
        checks=[CheckResponse(**asdict(c)) for c in verdict.checks],
        evidence=verdict.evidence,
    )


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "mode": store.mode}


@app.get("/")
def root() -> dict:
    return {
        "service": "H-1B Job Verification",
        "mode": store.mode,
        "docs": "/docs",
        "endpoints": {
            "POST /verify": "verify a job posting",
            "POST /verify/agent": "optional agent-based verification "
            "(needs ANTHROPIC_API_KEY or OPENAI_API_KEY)",
            "GET /employers?name=": "sponsor history by employer",
            "GET /lca?employer=&title=&state=": "matching certified LCAs",
            "GET /health": "health check",
        },
    }


@app.post("/verify", response_model=VerifyResponse)
def verify(req: VerifyRequest) -> VerifyResponse:
    # Posting content: pasted text wins; otherwise fetch the URL.
    posting_text = req.posting_text
    fetch_error: str | None = None
    if posting_text is None and req.source_url:
        posting_text, fetch_error = _fetch_posting_text(req.source_url)

    history = store.get_employer_history(req.employer)
    # All of the employer's LCAs (no state filter here): the engine
    # applies the state filter itself, and needs the full set to tell
    # "no LCA anywhere" apart from "LCAs, but not in this state".
    matches = store.find_lca_matches(employer=req.employer)
    median = store.median_lca_wage(req.title, req.state)
    verdict = score_verification(
        VerifyInput(
            employer=req.employer,
            title=req.title,
            city=req.city,
            state=req.state,
            salary=req.salary,
            salary_unit=req.salary_unit,
            posting_text=posting_text,
            contact_email=req.contact_email,
            source_url=req.source_url,
        ),
        history,
        matches,
        median,
    )

    if fetch_error is not None:
        # The posting itself could not be read, so the headline
        # answers cannot be confirmed from it. Downgrade them and say
        # why — instead of erroring out. The score still reflects the
        # structured-field evidence (employer/title/state/salary).
        verdict.h1b_eligible = "unknown"
        if verdict.posting_authentic == "authentic":
            verdict.posting_authentic = "suspicious"
        if verdict.verdict in ("verified", "likely_legit"):
            verdict.verdict = "suspicious"
        verdict.checks.append(
            Check(
                name="posting_fetch",
                passed=False,
                detail=(
                    f"Could not fetch the posting at {req.source_url}: "
                    f"{fetch_error}. The posting text could not be "
                    f"checked, so eligibility is 'unknown' and the "
                    f"verdict is capped at 'suspicious'. Try pasting "
                    f"the posting text instead."
                ),
                points=0,
            )
        )
        verdict.evidence["fetch_note"] = (
            f"Posting URL could not be fetched ({fetch_error}); "
            f"headline answers downgraded. Score still reflects the "
            f"structured fields (employer, title, state, salary)."
        )

    return _verdict_to_response(verdict)


@app.post("/verify/agent", response_model=VerifyResponse)
def verify_agent(req: VerifyRequest) -> VerifyResponse:
    """Optional agent-based verification (agent factory h1b-verifier).

    Same request/response shape as POST /verify, but the verdict comes
    from an LLM running the factory blueprint, grounded with the same
    USCIS/LCA lookups the deterministic engine uses. Returns 503 when
    no ANTHROPIC_API_KEY / OPENAI_API_KEY is configured — it never
    fabricates a verdict. POST /verify is unchanged.
    """
    posting_text = req.posting_text
    fetch_error: str | None = None
    if posting_text is None and req.source_url:
        posting_text, fetch_error = _fetch_posting_text(req.source_url)

    history = store.get_employer_history(req.employer)
    matches = store.find_lca_matches(employer=req.employer)
    median = store.median_lca_wage(req.title, req.state)
    fields = {
        "employer": req.employer,
        "title": req.title,
        "city": req.city,
        "state": req.state,
        "salary": req.salary,
        "salary_unit": req.salary_unit,
        "posting_text": posting_text,
        "contact_email": req.contact_email,
        "source_url": req.source_url,
        "fetch_error": fetch_error,
        "employer_evidence": {
            "uscis_history": asdict(history),
            "lca_matches": [asdict(m) for m in matches[:10]],
            "lca_match_count": len(matches),
            "median_lca_wage": median,
        },
    }
    try:
        result = run_agent_verification(fields)
    except AgentUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except AgentCallError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    if fetch_error is not None:
        # Mirror POST /verify: unread posting -> downgraded answers.
        result["h1b_eligible"] = "unknown"
        if result["posting_authentic"] == "authentic":
            result["posting_authentic"] = "suspicious"
        if result["verdict"] in ("verified", "likely_legit"):
            result["verdict"] = "suspicious"
        result["evidence"]["fetch_note"] = (
            f"Posting URL could not be fetched ({fetch_error}); "
            "headline answers downgraded."
        )
    return VerifyResponse(**result)


@app.get("/employers")
def employers(name: str = Query("", description="Substring of employer name")):
    return store.search_employers(name)


@app.get("/lca")
def lca(
    employer: str | None = None,
    title: str | None = None,
    state: str | None = None,
    limit: int = Query(50, le=200),
):
    return [asdict(m) for m in store.find_lca_matches(employer, title, state, limit)]
