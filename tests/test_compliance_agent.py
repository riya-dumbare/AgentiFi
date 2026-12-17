"""Tests for the rule-based Compliance Agent."""

from __future__ import annotations

from src.agents.compliance_agent import (
    ComplianceAgent,
    calculate_foir,
    calculate_monthly_emi,
)
from src.core.agent_contracts import (
    ApplicantInfo,
    CreditRiskResult,
    DocumentVerificationResult,
    FraudInvestigationResult,
)


def _healthy_applicant() -> ApplicantInfo:
    return ApplicantInfo(
        application_id="APP-COMP-1",
        full_name="Meera Iyer",
        age=30,
        dependents=1,
        monthly_income=100000.0,
        existing_debt=5000.0,
        credit_score=780,
        employment_type="Salaried",
        employment_years=5.0,
        loan_amount_requested=300000.0,
        loan_term_months=36,
        loan_purpose="Personal",
    )


def _verified_docs() -> DocumentVerificationResult:
    return DocumentVerificationResult(
        status="VERIFIED",
        all_mandatory_present=True,
        verified_documents=["identity_proof", "income_proof", "bank_statement"],
        missing_documents=[],
        discrepancies=[],
        confidence=0.98,
    )


def test_compliance_pass_scenario(db_session) -> None:
    agent = ComplianceAgent()
    result = agent.evaluate(
        applicant=_healthy_applicant(),
        document_verification=_verified_docs(),
        credit_risk=CreditRiskResult(risk_score=20.0, risk_level="LOW", credit_score=780),
        fraud_investigation=FraudInvestigationResult(fraud_score=8.0, risk_level="LOW"),
        db_session=db_session,
        trace_id="trace-comp-pass",
    )

    assert result.compliance_status == "PASS"
    assert result.mandatory_failure is False
    assert len(result.failed_rules) == 0
    assert result.proposed_emi is not None and result.proposed_emi > 0
    assert result.foir_percentage is not None and result.foir_percentage < 50.0


def test_compliance_fail_scenario_underage_cannot_be_overridden_by_credit_score() -> None:
    applicant = _healthy_applicant().model_copy(update={"age": 19, "credit_score": 860})
    agent = ComplianceAgent()
    result = agent.evaluate(
        applicant=applicant,
        document_verification=_verified_docs(),
        credit_risk=CreditRiskResult(risk_score=5.0, risk_level="LOW", credit_score=860),
        fraud_investigation=FraudInvestigationResult(fraud_score=2.0, risk_level="LOW"),
    )

    assert result.compliance_status == "FAIL"
    assert result.mandatory_failure is True
    assert any(r.rule_id == "MIN_AGE" for r in result.failed_rules)


def test_compliance_fail_on_excessive_foir_and_low_income() -> None:
    applicant = _healthy_applicant().model_copy(
        update={
            "monthly_income": 20000.0,
            "existing_debt": 8000.0,
            "loan_amount_requested": 400000.0,
            "loan_term_months": 24,
        }
    )
    agent = ComplianceAgent()
    result = agent.evaluate(
        applicant=applicant,
        document_verification=_verified_docs(),
        credit_risk=CreditRiskResult(risk_score=25.0, risk_level="LOW", credit_score=760),
        fraud_investigation=FraudInvestigationResult(fraud_score=5.0, risk_level="LOW"),
    )

    assert result.compliance_status == "FAIL"
    failed_ids = {r.rule_id for r in result.failed_rules}
    assert "MIN_MONTHLY_INCOME" in failed_ids
    assert "FOIR_LIMIT" in failed_ids


def test_compliance_missing_mandatory_info_fails() -> None:
    applicant = ApplicantInfo(
        application_id="APP-MISSING",
        full_name="Test User",
        age=31,
        monthly_income=None,
        loan_amount_requested=200000.0,
        loan_term_months=24,
        credit_score=720,
    )
    agent = ComplianceAgent()
    result = agent.evaluate(
        applicant=applicant,
        document_verification=_verified_docs(),
    )

    assert result.compliance_status == "FAIL"
    assert result.mandatory_failure is True
    assert "monthly_income" in result.missing_mandatory_fields
    assert "employment_type" in result.missing_mandatory_fields


def test_compliance_needs_review_on_missing_documents_and_fraud_warning() -> None:
    agent = ComplianceAgent()
    result = agent.evaluate(
        applicant=_healthy_applicant(),
        document_verification=DocumentVerificationResult(
            status="INCOMPLETE",
            all_mandatory_present=False,
            verified_documents=["identity_proof"],
            missing_documents=["income_proof", "bank_statement"],
        ),
        credit_risk=CreditRiskResult(risk_score=30.0, risk_level="LOW", credit_score=750),
        fraud_investigation=FraudInvestigationResult(
            fraud_score=55.0,
            risk_level="HIGH",
            is_suspicious=True,
            flags=["Address mismatch"],
        ),
    )

    assert result.compliance_status == "NEEDS_REVIEW"
    assert result.mandatory_failure is False
    warning_ids = {w.rule_id for w in result.warnings}
    assert "DOCUMENT_VERIFICATION" in warning_ids
    assert "FRAUD_RISK" in warning_ids


def test_foir_formula_calculation() -> None:
    emi = calculate_monthly_emi(principal=300000.0, tenure_months=36, annual_interest_rate_percent=12.0)
    foir = calculate_foir(existing_emi=5000.0, proposed_emi=emi, monthly_income=100000.0)
    assert round((5000.0 + emi) / 100000.0 * 100.0, 2) == foir
