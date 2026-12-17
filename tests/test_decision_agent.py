"""Tests for the Decision Agent and human authorization validation."""

from __future__ import annotations

import pytest

from src.agents.compliance_agent import ComplianceAgent
from src.agents.decision_agent import DecisionAgent, HumanAuthorizationError
from src.core.agent_contracts import (
    ApplicantInfo,
    CreditRiskResult,
    DocumentVerificationResult,
    FraudInvestigationResult,
    HumanAuthorization,
)


def _base_applicant() -> ApplicantInfo:
    return ApplicantInfo(
        application_id="APP-DEC-1",
        full_name="Kabir Deshmukh",
        age=33,
        monthly_income=120000.0,
        existing_debt=10000.0,
        credit_score=790,
        employment_type="Salaried",
        employment_years=6.0,
        loan_amount_requested=400000.0,
        loan_term_months=36,
        loan_purpose="Education",
    )


def _verified_docs() -> DocumentVerificationResult:
    return DocumentVerificationResult(
        status="VERIFIED",
        all_mandatory_present=True,
        verified_documents=["identity_proof", "income_proof", "bank_statement"],
    )


def test_decision_approved_recommendation_is_never_binding_without_human(db_session) -> None:
    applicant = _base_applicant()
    docs = _verified_docs()
    credit = CreditRiskResult(risk_score=18.0, risk_level="LOW", credit_score=790)
    fraud = FraudInvestigationResult(fraud_score=5.0, risk_level="LOW")

    compliance = ComplianceAgent().evaluate(
        applicant=applicant,
        document_verification=docs,
        credit_risk=credit,
        fraud_investigation=fraud,
        db_session=db_session,
    )
    decision = DecisionAgent().recommend(
        applicant=applicant,
        compliance=compliance,
        document_verification=docs,
        credit_risk=credit,
        fraud_investigation=fraud,
        db_session=db_session,
    )

    assert decision.ai_recommendation == "APPROVED"
    assert decision.is_binding is False
    assert decision.final_decision is None
    assert decision.human_authorization is None


def test_decision_pending_documents_scenario() -> None:
    applicant = _base_applicant()
    docs = DocumentVerificationResult(
        status="INCOMPLETE",
        all_mandatory_present=False,
        verified_documents=["identity_proof"],
        missing_documents=["bank_statement"],
    )
    credit = CreditRiskResult(risk_score=20.0, risk_level="LOW", credit_score=780)
    fraud = FraudInvestigationResult(fraud_score=5.0, risk_level="LOW")

    compliance = ComplianceAgent().evaluate(
        applicant=applicant,
        document_verification=docs,
        credit_risk=credit,
        fraud_investigation=fraud,
    )
    decision = DecisionAgent().recommend(
        applicant=applicant,
        compliance=compliance,
        document_verification=docs,
        credit_risk=credit,
        fraud_investigation=fraud,
    )

    assert decision.ai_recommendation == "PENDING_DOCUMENTS"
    assert "MISSING_MANDATORY_DOCUMENTS" in decision.policy_triggers


def test_decision_high_fraud_risk_triggers_manual_review_and_critical_rejects() -> None:
    applicant = _base_applicant()
    docs = _verified_docs()
    credit = CreditRiskResult(risk_score=20.0, risk_level="LOW", credit_score=780)

    high_fraud = FraudInvestigationResult(
        fraud_score=60.0,
        risk_level="HIGH",
        is_suspicious=True,
        flags=["Device fingerprint velocity anomaly"],
    )
    comp_high = ComplianceAgent().evaluate(
        applicant=applicant,
        document_verification=docs,
        credit_risk=credit,
        fraud_investigation=high_fraud,
    )
    dec_high = DecisionAgent().recommend(
        applicant=applicant,
        compliance=comp_high,
        document_verification=docs,
        credit_risk=credit,
        fraud_investigation=high_fraud,
    )
    assert dec_high.ai_recommendation == "MANUAL_REVIEW"

    critical_fraud = FraudInvestigationResult(
        fraud_score=88.0,
        risk_level="CRITICAL",
        is_suspicious=True,
        flags=["Synthetic identity signal"],
    )
    comp_crit = ComplianceAgent().evaluate(
        applicant=applicant,
        document_verification=docs,
        credit_risk=credit,
        fraud_investigation=critical_fraud,
    )
    dec_crit = DecisionAgent().recommend(
        applicant=applicant,
        compliance=comp_crit,
        document_verification=docs,
        credit_risk=credit,
        fraud_investigation=critical_fraud,
    )
    assert dec_crit.ai_recommendation == "REJECTED"


def test_decision_high_credit_risk_and_manual_review_scenario() -> None:
    applicant = _base_applicant().model_copy(update={"credit_score": 650})
    docs = _verified_docs()
    credit = CreditRiskResult(risk_score=64.0, risk_level="HIGH", credit_score=650)
    fraud = FraudInvestigationResult(fraud_score=10.0, risk_level="LOW")

    compliance = ComplianceAgent().evaluate(
        applicant=applicant,
        document_verification=docs,
        credit_risk=credit,
        fraud_investigation=fraud,
    )
    decision = DecisionAgent().recommend(
        applicant=applicant,
        compliance=compliance,
        document_verification=docs,
        credit_risk=credit,
        fraud_investigation=fraud,
    )
    assert decision.ai_recommendation == "MANUAL_REVIEW"


def test_human_authorization_validation_blocks_unauthorized_and_compliance_override(db_session) -> None:
    applicant = _base_applicant().model_copy(update={"age": 19})
    docs = _verified_docs()
    credit = CreditRiskResult(risk_score=15.0, risk_level="LOW", credit_score=810)
    fraud = FraudInvestigationResult(fraud_score=5.0, risk_level="LOW")

    compliance = ComplianceAgent().evaluate(
        applicant=applicant,
        document_verification=docs,
        credit_risk=credit,
        fraud_investigation=fraud,
    )
    decision_agent = DecisionAgent()
    decision = decision_agent.recommend(
        applicant=applicant,
        compliance=compliance,
        document_verification=docs,
        credit_risk=credit,
        fraud_investigation=fraud,
    )
    assert decision.ai_recommendation == "REJECTED"

    # Unauthorized role rejected
    with pytest.raises(HumanAuthorizationError):
        decision_agent.apply_human_authorization(
            decision_result=decision,
            compliance=compliance,
            authorization=HumanAuthorization(
                reviewer_id="EXT-1",
                reviewer_name="External Agent",
                reviewer_role="MARKETING_INTERN",
                decision="REJECTED",
                comments="Trying to act as reviewer",
            ),
        )

    # Authorized role cannot override mandatory compliance failure to APPROVED
    with pytest.raises(HumanAuthorizationError):
        decision_agent.apply_human_authorization(
            decision_result=decision,
            compliance=compliance,
            authorization=HumanAuthorization(
                reviewer_id="UW-10",
                reviewer_name="Neha Kulkarni",
                reviewer_role="SENIOR_UNDERWRITER",
                decision="APPROVED",
                comments="Override attempt",
            ),
        )

    # Authorized confirmation of REJECTED succeeds and becomes binding
    finalized = decision_agent.apply_human_authorization(
        decision_result=decision,
        compliance=compliance,
        authorization=HumanAuthorization(
            reviewer_id="UW-10",
            reviewer_name="Neha Kulkarni",
            reviewer_role="SENIOR_UNDERWRITER",
            decision="REJECTED",
            comments="Confirmed underage policy rejection.",
        ),
        db_session=db_session,
    )
    assert finalized.is_binding is True
    assert finalized.final_decision == "REJECTED"
