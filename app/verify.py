"""Pure H-1B verification engine.

No database access, no I/O: :func:`score_verification` takes plain data
structures and returns a verdict. This keeps the scoring rules unit
testable without a database or the web stack.

What "verified" means here
---------------------------
There is no official "H-1B verified job" stamp. The engine scores
*evidence* from two public government datasets:

* the USCIS H-1B Employer Data Hub (past petition approvals/denials),
* DOL Labor Condition Application (LCA) disclosure files (certified
  LCAs with job title, worksite and offered wage).

A high score means the employer's H-1B history and filings support the
posting. It does **not** prove this specific live posting is genuine:
government sources hold historical filings only and list no live jobs.
Detail strings say what was and was not confirmed.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Optional

from app.normalize import normalize_employer, normalize_title

# ---------------------------------------------------------------------------
# Scoring weights. Max positive score: 25 + 10 + 30 + 10 (salary) + 5 = 80
# (the +10 partial-LCA check is mutually exclusive with the +30 exact
# check). Penalties can pull the score below zero; the final score is
# clamped to 0-100.
# ---------------------------------------------------------------------------

W_HUB_PRESENT = 25          # employer in USCIS hub with recent approvals
W_APPROVAL_RATE = 10        # approval rate >= 80% on >= 5 decisions
W_LCA_EXACT = 30            # certified LCA, same employer + title + state
W_LCA_PARTIAL = 10          # certified LCA, same employer + state only
W_SALARY_OK = 10            # posted salary >= median certified LCA wage
P_SALARY_LOW = -15          # posted salary < 80% of median LCA wage
P_FEE_LANGUAGE = -30        # posting asks the applicant to pay fees
P_FREE_EMAIL = -10          # contact email is a free provider
W_COMPANY_EMAIL = 5         # contact email is a non-free (company) domain

# Verdict thresholds on the clamped 0-100 score.
THRESHOLD_VERIFIED = 70
THRESHOLD_LIKELY_LEGIT = 40
THRESHOLD_SUSPICIOUS = 10

# Reference fiscal year when no history year is available (e.g. empty DB).
DEFAULT_REFERENCE_FY = 2026

# Free-mail domains. A legitimate employer's hiring contact should not
# live on one of these; a scammer usually does.
FREE_EMAIL_DOMAINS = {
    "gmail.com",
    "yahoo.com",
    "outlook.com",
    "hotmail.com",
    "protonmail.com",
    "proton.me",
    "aol.com",
    "icloud.com",
    "mail.com",
    "yandex.com",
    "gmx.com",
}

# Fee-charging phrases. By law, H-1B filing fees are the employer's
# cost, so any posting asking the applicant to pay is a scam signal.
# Matching is case-insensitive substring matching; this list is a
# starting point, not an exhaustive scam dictionary. "pay $" is
# deliberately broad and can false-positive on legitimate posts that
# mention pay — treat it as one signal among many, never as proof alone.
FEE_KEYWORDS = [
    "pay for sponsorship",
    "processing fee",
    "visa fee",
    "sponsorship fee",
    "pay $",
    "security deposit",
]


@dataclass
class EmployerHistory:
    """An employer's past H-1B petition record, from the USCIS hub."""

    in_uscis_hub: bool = False
    recent_approvals: int = 0
    recent_denials: int = 0
    approval_rate: Optional[float] = None  # recent approvals / decisions
    latest_fiscal_year: Optional[int] = None


@dataclass
class LcaMatch:
    """One LCA row relevant to the posting being checked."""

    case_number: str
    job_title: str
    worksite_city: Optional[str] = None
    worksite_state: Optional[str] = None
    wage: Optional[float] = None
    wage_unit: Optional[str] = None
    case_status: Optional[str] = None
    period_start: Optional[str] = None  # ISO date string
    fiscal_year: Optional[int] = None


@dataclass
class VerifyInput:
    """The posting to verify, as submitted by the caller."""

    employer: str
    title: str
    city: Optional[str] = None
    state: Optional[str] = None
    salary: Optional[float] = None
    salary_unit: Optional[str] = "year"
    posting_text: Optional[str] = None
    contact_email: Optional[str] = None
    source_url: Optional[str] = None


@dataclass
class Check:
    """One scored check, in stable display order."""

    name: str
    passed: Optional[bool]  # None = could not be evaluated
    detail: str
    points: int = 0


@dataclass
class Verdict:
    """Result of :func:`score_verification`.

    The two headline answers the UI shows:
    * ``h1b_eligible`` — "eligible" | "not_eligible" | "unknown".
      "eligible" means the employer has H-1B history AND a certified
      LCA matches the role/location. "not_eligible" means no sponsor
      history and no LCA match at all. "unknown" is everything in
      between (e.g. sponsor history but no LCA for this role).
    * ``posting_authentic`` — "authentic" | "suspicious" | "likely_fake".
      "authentic" means a real employer + LCA match + no scam signals.
      "likely_fake" means scam signals (fee-charging language, or a
      free-email contact with no government record). The two answers
      can disagree on purpose: a scammer can impersonate a real
      sponsor, so a posting can be h1b_eligible yet likely_fake.
    """

    verdict: str  # verified | likely_legit | suspicious | likely_fake
    score: int  # clamped to 0-100
    h1b_eligible: str
    posting_authentic: str
    checks: list[Check] = field(default_factory=list)
    evidence: dict = field(default_factory=dict)


def _to_yearly(amount: float, unit: Optional[str]) -> float:
    """Convert a salary amount to its yearly equivalent."""
    unit = (unit or "year").strip().lower()
    if unit in ("year", "yr", "annual", "annually", "per year"):
        return amount
    if unit in ("hour", "hr", "hourly"):
        return amount * 2080
    if unit in ("month", "monthly"):
        return amount * 12
    if unit in ("week", "weekly"):
        return amount * 52
    if unit in ("bi-weekly", "biweekly", "bi weekly"):
        return amount * 26
    return amount


def _verdict_for_score(score: int) -> str:
    if score >= THRESHOLD_VERIFIED:
        return "verified"
    if score >= THRESHOLD_LIKELY_LEGIT:
        return "likely_legit"
    if score >= THRESHOLD_SUSPICIOUS:
        return "suspicious"
    return "likely_fake"


def score_verification(
    inp: VerifyInput,
    history: EmployerHistory,
    lca_matches: list[LcaMatch],
    median_lca_wage: Optional[float],
) -> Verdict:
    """Score a posting against an employer's government filing history.

    ``lca_matches`` should contain the employer's LCAs for the posting's
    state (any title); the engine separates exact-title from partial
    matches itself. ``median_lca_wage`` is the median *yearly* wage of
    certified LCAs for the same normalized title + state, or None.
    """
    checks: list[Check] = []
    score = 0
    norm_title = normalize_title(inp.title)
    state = (inp.state or "").strip().upper()

    # Reference fiscal year for the "recent LCA" window: the latest year
    # we have USCIS history for, else the latest LCA year, else a default.
    lca_years = [m.fiscal_year for m in lca_matches if m.fiscal_year]
    reference_fy = (
        history.latest_fiscal_year
        or (max(lca_years) if lca_years else None)
        or DEFAULT_REFERENCE_FY
    )

    # -- Check 1: employer in the USCIS H-1B Data Hub ----------------------
    if history.in_uscis_hub and history.recent_approvals > 0:
        score += W_HUB_PRESENT
        checks.append(
            Check(
                name="employer_in_uscis_hub",
                passed=True,
                detail=(
                    f"Employer found in the USCIS H-1B Data Hub with "
                    f"{history.recent_approvals} recent approvals. This "
                    f"confirms past petitions only, not that this job is "
                    f"sponsored."
                ),
                points=W_HUB_PRESENT,
            )
        )
    elif history.in_uscis_hub:
        checks.append(
            Check(
                name="employer_in_uscis_hub",
                passed=False,
                detail=(
                    "Employer appears in the USCIS H-1B Data Hub but has "
                    "no recent approvals on record."
                ),
                points=0,
            )
        )
    else:
        checks.append(
            Check(
                name="employer_in_uscis_hub",
                passed=False,
                detail=(
                    "Employer not found in the USCIS H-1B Data Hub "
                    "(FY2009-FY2026). Absence may mean a first-time filer, "
                    "a name variant, or no H-1B history."
                ),
                points=0,
            )
        )

    # -- Check 2: approval rate --------------------------------------------
    total_decisions = history.recent_approvals + history.recent_denials
    if total_decisions >= 5 and history.approval_rate is not None:
        if history.approval_rate >= 0.8:
            score += W_APPROVAL_RATE
            checks.append(
                Check(
                    name="employer_approval_rate",
                    passed=True,
                    detail=(
                        f"Recent approval rate "
                        f"{history.approval_rate:.0%} on "
                        f"{total_decisions} decisions."
                    ),
                    points=W_APPROVAL_RATE,
                )
            )
        else:
            checks.append(
                Check(
                    name="employer_approval_rate",
                    passed=False,
                    detail=(
                        f"Recent approval rate only "
                        f"{history.approval_rate:.0%} on "
                        f"{total_decisions} decisions — well below the "
                        f"80% bar for established sponsors."
                    ),
                    points=0,
                )
            )
    else:
        checks.append(
            Check(
                name="employer_approval_rate",
                passed=None,
                detail=(
                    f"Too few recent decisions ({total_decisions}) to "
                    f"judge an approval rate; at least 5 are needed."
                ),
                points=0,
            )
        )

    # -- Checks 3 & 4: certified LCA matches -------------------------------
    # certified_all: any certified LCA for this employer (any state/title).
    # certified: the same, restricted to the posting's state.
    certified_all = [
        m
        for m in lca_matches
        if (m.case_status or "").strip().upper() == "CERTIFIED"
    ]
    certified = [
        m
        for m in certified_all
        if (not state or (m.worksite_state or "").strip().upper() == state)
    ]
    exact = [
        m
        for m in certified
        if normalize_title(m.job_title) == norm_title
        and (m.fiscal_year is None or m.fiscal_year >= reference_fy - 1)
    ]
    if exact:
        score += W_LCA_EXACT
        best = exact[0]
        checks.append(
            Check(
                name="certified_lca_exact_match",
                passed=True,
                detail=(
                    f"Certified LCA {best.case_number} from this employer "
                    f"for '{best.job_title}' in {state or 'any state'} "
                    f"(FY{best.fiscal_year}). An LCA is a required step "
                    f"before any H-1B petition, but certification is not "
                    f"the same as a petition approval."
                ),
                points=W_LCA_EXACT,
            )
        )
        checks.append(
            Check(
                name="certified_lca_partial_match",
                passed=None,
                detail="Exact title match already counted above.",
                points=0,
            )
        )
    else:
        checks.append(
            Check(
                name="certified_lca_exact_match",
                passed=False,
                detail=(
                    f"No certified LCA from this employer for "
                    f"'{inp.title}' in {state or 'any state'} within the "
                    f"last two fiscal years."
                ),
                points=0,
            )
        )
        partial = [
            m for m in certified if normalize_title(m.job_title) != norm_title
        ]
        if partial:
            score += W_LCA_PARTIAL
            checks.append(
                Check(
                    name="certified_lca_partial_match",
                    passed=True,
                    detail=(
                        f"Employer has {len(partial)} certified LCA(s) in "
                        f"{state or 'any state'} for other titles "
                        f"(e.g. '{partial[0].job_title}'), so it does file "
                        f"LCAs — but none for this exact role."
                    ),
                    points=W_LCA_PARTIAL,
                )
            )
        else:
            checks.append(
                Check(
                    name="certified_lca_partial_match",
                    passed=False,
                    detail=(
                        f"No certified LCA from this employer in "
                        f"{state or 'any state'} at all."
                    ),
                    points=0,
                )
            )

    # -- Check 5: posted salary vs median certified LCA wage ---------------
    if inp.salary is not None and median_lca_wage is not None:
        yearly = _to_yearly(inp.salary, inp.salary_unit)
        if yearly >= median_lca_wage:
            score += W_SALARY_OK
            checks.append(
                Check(
                    name="salary_vs_median_lca_wage",
                    passed=True,
                    detail=(
                        f"Posted salary ${yearly:,.0f}/yr is at or above "
                        f"the median certified LCA wage "
                        f"${median_lca_wage:,.0f}/yr for '{inp.title}' in "
                        f"{state}."
                    ),
                    points=W_SALARY_OK,
                )
            )
        elif yearly < 0.8 * median_lca_wage:
            score += P_SALARY_LOW
            checks.append(
                Check(
                    name="salary_vs_median_lca_wage",
                    passed=False,
                    detail=(
                        f"Posted salary ${yearly:,.0f}/yr is below 80% of "
                        f"the median certified LCA wage "
                        f"${median_lca_wage:,.0f}/yr for '{inp.title}' in "
                        f"{state} — real H-1B jobs must pay at least the "
                        f"prevailing wage."
                    ),
                    points=P_SALARY_LOW,
                )
            )
        else:
            checks.append(
                Check(
                    name="salary_vs_median_lca_wage",
                    passed=False,
                    detail=(
                        f"Posted salary ${yearly:,.0f}/yr is below the "
                        f"median certified LCA wage "
                        f"${median_lca_wage:,.0f}/yr but within 80% of it."
                    ),
                    points=0,
                )
            )
    else:
        checks.append(
            Check(
                name="salary_vs_median_lca_wage",
                passed=None,
                detail=(
                    "Salary comparison skipped: need both a posted salary "
                    "and a median certified LCA wage for this title/state."
                ),
                points=0,
            )
        )

    # -- Check 6: fee-charging language ------------------------------------
    text = (inp.posting_text or "").lower()
    fee_found = False
    if text:
        found = [kw for kw in FEE_KEYWORDS if kw in text]
        if found:
            fee_found = True
            score += P_FEE_LANGUAGE
            checks.append(
                Check(
                    name="fee_charging_language",
                    passed=False,
                    detail=(
                        "RED FLAG: posting asks the applicant to pay "
                        f"({', '.join(repr(k) for k in found)}). H-1B "
                        f"filing fees are the employer's cost by law."
                    ),
                    points=P_FEE_LANGUAGE,
                )
            )
        else:
            checks.append(
                Check(
                    name="fee_charging_language",
                    passed=True,
                    detail="No fee-charging language found in posting text.",
                    points=0,
                )
            )
    else:
        checks.append(
            Check(
                name="fee_charging_language",
                passed=None,
                detail="No posting text supplied; fee-language check skipped.",
                points=0,
            )
        )

    # -- Check 7: contact email domain --------------------------------------
    free_email = False
    if inp.contact_email and "@" in inp.contact_email:
        domain = inp.contact_email.rsplit("@", 1)[-1].strip().lower()
        if domain in FREE_EMAIL_DOMAINS:
            free_email = True
            score += P_FREE_EMAIL
            checks.append(
                Check(
                    name="contact_email_domain",
                    passed=False,
                    detail=(
                        f"Contact email uses free provider {domain}; "
                        f"legitimate hiring contacts normally use a "
                        f"company domain."
                    ),
                    points=P_FREE_EMAIL,
                )
            )
        else:
            score += W_COMPANY_EMAIL
            checks.append(
                Check(
                    name="contact_email_domain",
                    passed=True,
                    detail=(
                        f"Contact email uses non-free domain {domain}. "
                        f"Domain ownership was not confirmed."
                    ),
                    points=W_COMPANY_EMAIL,
                )
            )
    else:
        checks.append(
            Check(
                name="contact_email_domain",
                passed=None,
                detail="No contact email supplied; domain check skipped.",
                points=0,
            )
        )

    # -- Check 8: neither-dataset cap ---------------------------------------
    in_any_dataset = history.in_uscis_hub or len(lca_matches) > 0
    checks.append(
        Check(
            name="employer_in_any_dataset",
            passed=in_any_dataset,
            detail=(
                "Employer appears in at least one government dataset."
                if in_any_dataset
                else "Employer appears in NEITHER the USCIS hub nor LCA "
                "data, so the verdict is capped at 'suspicious' no matter "
                "what the other checks say."
            ),
            points=0,
        )
    )

    clamped = max(0, min(100, score))
    verdict = _verdict_for_score(clamped)
    if not in_any_dataset and verdict in ("verified", "likely_legit"):
        verdict = "suspicious"

    # -- Headline answer 1: is this job H-1B eligible? ----------------------
    has_history = history.in_uscis_hub and history.recent_approvals > 0
    has_exact_lca = len(exact) > 0
    has_any_certified_lca = len(certified_all) > 0
    if has_history and has_exact_lca:
        h1b_eligible = "eligible"
    elif (not has_history) and (not has_any_certified_lca):
        h1b_eligible = "not_eligible"
    else:
        # e.g. sponsor history but no LCA for this role, or an LCA but
        # no petition history yet: not enough evidence either way.
        h1b_eligible = "unknown"

    # -- Headline answer 2: is this posting real or fake? -------------------
    # Note the two answers can disagree on purpose: a scammer can
    # impersonate a real sponsor, so a posting can be h1b_eligible yet
    # likely_fake. That is exactly why the UI shows both answers.
    if fee_found or (free_email and not in_any_dataset):
        posting_authentic = "likely_fake"
    elif (
        has_history
        and has_exact_lca
        and not fee_found
        and not free_email
    ):
        posting_authentic = "authentic"
    else:
        posting_authentic = "suspicious"

    evidence = {
        "uscis_history": {
            "in_uscis_hub": history.in_uscis_hub,
            "recent_approvals": history.recent_approvals,
            "recent_denials": history.recent_denials,
            "approval_rate": history.approval_rate,
            "latest_fiscal_year": history.latest_fiscal_year,
        },
        "lca_matches": [asdict(m) for m in lca_matches[:10]],
        "lca_match_count": len(lca_matches),
        "median_lca_wage": median_lca_wage,
        "note": (
            "Government sources hold historical filings only; no live job "
            "data exists. A high score means the employer's H-1B history "
            "and filings support the posting — it does not prove this "
            "specific posting is genuine. Always cross-check the posting "
            "on the employer's own careers page."
        ),
    }
    return Verdict(
        verdict=verdict,
        score=clamped,
        h1b_eligible=h1b_eligible,
        posting_authentic=posting_authentic,
        checks=checks,
        evidence=evidence,
    )
