"""Unit tests for the pure verification engine (no DB, no web stack)."""

from app.verify import (
    EmployerHistory,
    LcaMatch,
    VerifyInput,
    score_verification,
)


def _google_history() -> EmployerHistory:
    return EmployerHistory(
        in_uscis_hub=True,
        recent_approvals=2150,  # FY2025-2026 initial + continuing
        recent_denials=29,
        approval_rate=2150 / (2150 + 29),
        latest_fiscal_year=2026,
    )


def _google_lca() -> list[LcaMatch]:
    return [
        LcaMatch(
            case_number="I-200-25004-123462",
            job_title="Software Engineer",
            worksite_city="Mountain View",
            worksite_state="CA",
            wage=165000,
            wage_unit="Year",
            case_status="CERTIFIED",
            period_start="2025-10-01",
            fiscal_year=2026,
        )
    ]


def test_verified_known_sponsor_with_lca_match_and_good_salary():
    """Google + certified LCA + salary above median + company email."""
    verdict = score_verification(
        VerifyInput(
            employer="Google LLC",
            title="Software Engineer",
            city="Mountain View",
            state="CA",
            salary=170000,
            salary_unit="year",
            posting_text="We are hiring a Software Engineer in Mountain View.",
            contact_email="recruiting@google.com",
        ),
        _google_history(),
        _google_lca(),
        median_lca_wage=165000,
    )
    # 25 hub + 10 rate + 30 LCA + 10 salary + 5 email = 80
    assert verdict.verdict == "verified"
    assert verdict.score == 80


def test_likely_fake_unknown_employer_fee_language_gmail():
    """No history anywhere + fee language + gmail = likely_fake."""
    verdict = score_verification(
        VerifyInput(
            employer="QuickHire Solutions",
            title="Software Engineer",
            city="Austin",
            state="TX",
            salary=60000,
            salary_unit="year",
            posting_text=(
                "Urgent hiring! Pay for sponsorship and visa processing "
                "fee of $2000 to start. Send a security deposit today."
            ),
            contact_email="quickhire.jobs@gmail.com",
        ),
        EmployerHistory(),  # not in hub
        [],  # no LCAs
        median_lca_wage=95000,
    )
    # 0 + 0 + 0 + 0 - 15 (salary < 80% of median) - 30 (fees) - 10 (gmail)
    # = -55 -> clamped to 0; neither-dataset cap also applies.
    assert verdict.verdict == "likely_fake"
    assert verdict.score == 0
    fee_check = next(
        c for c in verdict.checks if c.name == "fee_charging_language"
    )
    assert fee_check.passed is False
    assert fee_check.points == -30


def test_no_lca_evidence_scores_40_boundary():
    """Known sponsor with no LCA for this role/state scores exactly 40
    (25 hub + 10 rate + 5 company email) — the bottom of likely_legit.
    This documents the boundary honestly: sponsor history alone, with
    no LCA for the role, is weak evidence."""
    verdict = score_verification(
        VerifyInput(
            employer="Google LLC",
            title="Product Manager",
            city="Austin",
            state="TX",
            salary=140000,
            salary_unit="year",
            posting_text="Product Manager opening in Austin.",
            contact_email="recruiting@google.com",
        ),
        _google_history(),
        [],  # Google has no TX LCAs in the sample
        median_lca_wage=None,
    )
    assert verdict.verdict == "likely_legit"
    assert verdict.score == 40


def test_suspicious_known_employer_no_lca_no_email_no_salary():
    """Same as above, but with no email/salary evidence: 25 + 10 = 35."""
    verdict = score_verification(
        VerifyInput(
            employer="Google LLC",
            title="Product Manager",
            city="Austin",
            state="TX",
        ),
        _google_history(),
        [],
        median_lca_wage=None,
    )
    assert verdict.verdict == "suspicious"
    assert verdict.score == 35


def test_wage_below_median_penalty():
    """Salary under 80% of the median LCA wage costs 15 points."""
    verdict = score_verification(
        VerifyInput(
            employer="Google LLC",
            title="Software Engineer",
            city="Mountain View",
            state="CA",
            salary=100000,  # 60% of the 165000 median
            salary_unit="year",
            contact_email="recruiting@google.com",
        ),
        _google_history(),
        _google_lca(),
        median_lca_wage=165000,
    )
    # 25 + 10 + 30 - 15 + 5 = 55
    assert verdict.score == 55
    assert verdict.verdict == "likely_legit"
    wage_check = next(
        c for c in verdict.checks if c.name == "salary_vs_median_lca_wage"
    )
    assert wage_check.points == -15


def test_neither_dataset_cap():
    """An employer in neither dataset can never score above suspicious,
    even with a good salary and a company-domain email."""
    verdict = score_verification(
        VerifyInput(
            employer="BrandNew Startup Inc",
            title="Software Engineer",
            city="Seattle",
            state="WA",
            salary=160000,
            salary_unit="year",
            contact_email="jobs@brandnewstartup.io",
        ),
        EmployerHistory(),
        [],
        median_lca_wage=145000,  # median exists from OTHER employers
    )
    # Raw points: 0 + 0 + 0 + 0 + 10 (salary) + 5 (email) = 15,
    # and the cap check must record that the employer is in no dataset.
    cap_check = next(
        c for c in verdict.checks if c.name == "employer_in_any_dataset"
    )
    assert cap_check.passed is False
    assert verdict.verdict == "suspicious"
    assert verdict.score == 15


def test_partial_lca_match_same_state_different_title():
    """Same employer + same state, different title: +10 partial credit."""
    verdict = score_verification(
        VerifyInput(
            employer="Google LLC",
            title="Product Manager",
            city="Mountain View",
            state="CA",
            contact_email="recruiting@google.com",
        ),
        _google_history(),
        _google_lca(),  # certified SE LCA in CA, different title
        median_lca_wage=None,
    )
    # 25 hub + 10 rate + 10 partial + 5 email = 50
    assert verdict.score == 50
    assert verdict.verdict == "likely_legit"
    partial = next(
        c for c in verdict.checks if c.name == "certified_lca_partial_match"
    )
    assert partial.passed is True
    assert partial.points == 10


def test_approval_rate_none_when_too_few_decisions():
    """Fewer than 5 recent decisions -> approval-rate check is None."""
    verdict = score_verification(
        VerifyInput(employer="Tiny Corp", title="Software Engineer", state="TX"),
        EmployerHistory(
            in_uscis_hub=True,
            recent_approvals=2,
            recent_denials=0,
            approval_rate=1.0,
            latest_fiscal_year=2026,
        ),
        [],
        median_lca_wage=None,
    )
    rate_check = next(
        c for c in verdict.checks if c.name == "employer_approval_rate"
    )
    assert rate_check.passed is None
    assert rate_check.points == 0


def test_fee_language_drags_down_otherwise_verified_case():
    """Same verified case, but with fee language: exactly 30 points less."""
    clean = score_verification(
        VerifyInput(
            employer="Google LLC",
            title="Software Engineer",
            state="CA",
            salary=170000,
            contact_email="recruiting@google.com",
            posting_text="Software Engineer opening.",
        ),
        _google_history(),
        _google_lca(),
        median_lca_wage=165000,
    )
    scammy = score_verification(
        VerifyInput(
            employer="Google LLC",
            title="Software Engineer",
            state="CA",
            salary=170000,
            contact_email="recruiting@google.com",
            posting_text=(
                "Software Engineer opening. Pay $500 visa fee to apply."
            ),
        ),
        _google_history(),
        _google_lca(),
        median_lca_wage=165000,
    )
    assert clean.score - scammy.score == 30
    assert scammy.verdict == "likely_legit"  # 80 - 30 = 50


# ---------------------------------------------------------------------------
# The two headline answers the UI shows: h1b_eligible + posting_authentic
# ---------------------------------------------------------------------------

def test_verified_case_is_eligible_and_authentic():
    verdict = score_verification(
        VerifyInput(
            employer="Google LLC",
            title="Software Engineer",
            state="CA",
            salary=170000,
            posting_text="Software Engineer opening in Mountain View.",
            contact_email="recruiting@google.com",
        ),
        _google_history(),
        _google_lca(),
        median_lca_wage=165000,
    )
    assert verdict.verdict == "verified"
    assert verdict.h1b_eligible == "eligible"
    assert verdict.posting_authentic == "authentic"


def test_scam_case_is_not_eligible_and_likely_fake():
    verdict = score_verification(
        VerifyInput(
            employer="QuickHire Solutions",
            title="Software Engineer",
            state="TX",
            salary=60000,
            posting_text=(
                "Urgent hiring! Pay for sponsorship and visa processing "
                "fee of $2000 to start. Send a security deposit today."
            ),
            contact_email="quickhire.jobs@gmail.com",
        ),
        EmployerHistory(),
        [],
        median_lca_wage=95000,
    )
    assert verdict.verdict == "likely_fake"
    assert verdict.h1b_eligible == "not_eligible"
    assert verdict.posting_authentic == "likely_fake"


def test_history_without_lca_match_is_unknown():
    """Sponsor history exists, but no LCA for this role: unknown."""
    verdict = score_verification(
        VerifyInput(
            employer="Google LLC",
            title="Product Manager",
            state="TX",
            contact_email="recruiting@google.com",
        ),
        _google_history(),
        [],  # no Google LCAs in TX
        median_lca_wage=None,
    )
    assert verdict.h1b_eligible == "unknown"
    assert verdict.posting_authentic == "suspicious"


def test_lca_without_hub_history_is_unknown():
    """Certified LCA exists but the employer has no USCIS petition
    history (e.g. first-time filer): unknown, not eligible."""
    verdict = score_verification(
        VerifyInput(
            employer="Acme Staffing LLC",
            title="Software Engineer",
            state="TX",
            contact_email="jobs@acmestaffing.com",
        ),
        EmployerHistory(),  # not in the USCIS hub
        [
            LcaMatch(
                case_number="I-200-25007-123467",
                job_title="Software Engineer",
                worksite_state="TX",
                wage=65000,
                wage_unit="Year",
                case_status="CERTIFIED",
                fiscal_year=2026,
            )
        ],
        median_lca_wage=95000,
    )
    assert verdict.h1b_eligible == "unknown"
    assert verdict.posting_authentic == "suspicious"


def test_impersonation_case_eligible_but_likely_fake():
    """A scammer can impersonate a real sponsor: the JOB is H-1B
    eligible (real sponsor + matching LCA) while THIS posting is
    likely fake (fee language). The two answers disagree on purpose —
    that is exactly why the UI shows both."""
    verdict = score_verification(
        VerifyInput(
            employer="Google LLC",
            title="Software Engineer",
            state="CA",
            salary=170000,
            contact_email="recruiting@google.com",
            posting_text="Software Engineer opening. Pay $500 visa fee.",
        ),
        _google_history(),
        _google_lca(),
        median_lca_wage=165000,
    )
    assert verdict.h1b_eligible == "eligible"
    assert verdict.posting_authentic == "likely_fake"
    assert verdict.verdict == "likely_legit"


def test_two_answer_invariants():
    """Consistency rules between the headline answers and the verdict,
    checked across a matrix of scenarios."""
    scenarios = [
        # (input, history, lcas, median)
        (
            VerifyInput(
                employer="Google LLC", title="Software Engineer",
                state="CA", salary=170000,
                posting_text="Software Engineer opening.",
                contact_email="recruiting@google.com",
            ),
            _google_history(), _google_lca(), 165000,
        ),
        (
            VerifyInput(
                employer="QuickHire Solutions", title="Software Engineer",
                state="TX", salary=60000,
                posting_text="Pay for sponsorship, $2000 visa fee.",
                contact_email="quickhire.jobs@gmail.com",
            ),
            EmployerHistory(), [], 95000,
        ),
        (
            VerifyInput(
                employer="Google LLC", title="Product Manager",
                state="TX", contact_email="recruiting@google.com",
            ),
            _google_history(), [], None,
        ),
        (
            VerifyInput(
                employer="BrandNew Startup Inc", title="Software Engineer",
                state="WA", salary=160000,
                contact_email="jobs@brandnewstartup.io",
            ),
            EmployerHistory(), [], 145000,
        ),
        (
            VerifyInput(
                employer="Google LLC", title="Software Engineer",
                state="CA", salary=100000,
                contact_email="recruiting@google.com",
            ),
            _google_history(), _google_lca(), 165000,
        ),
        (
            VerifyInput(
                employer="Google LLC", title="Software Engineer",
                state="CA", salary=170000,
                posting_text="Pay $500 visa fee to apply.",
                contact_email="recruiting@google.com",
            ),
            _google_history(), _google_lca(), 165000,
        ),
        (
            VerifyInput(employer="Tiny Corp", title="Software Engineer",
                        state="TX"),
            EmployerHistory(
                in_uscis_hub=True, recent_approvals=2, recent_denials=0,
                approval_rate=1.0, latest_fiscal_year=2026,
            ),
            [], None,
        ),
        (
            VerifyInput(
                employer="Nobody LLC", title="Software Engineer",
                state="TX", contact_email="nobody@gmail.com",
            ),
            EmployerHistory(), [], None,
        ),
    ]
    for inp, hist, lcas, median in scenarios:
        v = score_verification(inp, hist, lcas, median)
        # Both headline fields are always present.
        assert v.h1b_eligible in ("eligible", "not_eligible", "unknown")
        assert v.posting_authentic in ("authentic", "suspicious", "likely_fake")
        # Verified means both answers agree at the top.
        if v.verdict == "verified":
            assert v.h1b_eligible == "eligible"
            assert v.posting_authentic == "authentic"
        # A likely_fake verdict never claims eligibility or authenticity.
        if v.verdict == "likely_fake":
            assert v.h1b_eligible in ("not_eligible", "unknown")
            assert v.posting_authentic in ("likely_fake", "suspicious")
        # Eligible / authentic each need strong evidence, so the
        # verdict must be in the top two bands.
        if v.h1b_eligible == "eligible":
            assert v.verdict in ("verified", "likely_legit")
        if v.posting_authentic == "authentic":
            assert v.verdict in ("verified", "likely_legit")
        # No evidence at all caps the verdict at the bottom two bands.
        if v.h1b_eligible == "not_eligible":
            assert v.verdict in ("suspicious", "likely_fake")
