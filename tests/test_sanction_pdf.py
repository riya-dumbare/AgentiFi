"""Tests for Sanction Letter PDF generation and authorization enforcement."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.agents.compliance_agent import ComplianceAgent
from src.agents.decision_agent import DecisionAgent
from src.core.agent_contracts import (
    ApplicantInfo,
    CreditRiskResult,
    DocumentVerificationResult,
    FraudInvestigationResult,
    HumanAuthorization,
)
from src.db.models import ApplicantModel, LoanApplicationModel
from src.services.sanction_service import SanctionAuthorizationError, SanctionService


def _approved_case(db_session):
    applicant = ApplicantInfo(
        application_id="APP-SAN-1",
        full_name="Ananya Joshi",
        age=34,
        monthly_income=150000.0,
        existing_debt=10000.0,
        credit_score=800,
        employment_type="Salaried",
        employment_years=7.0,
        loan_amount_requested=600000.0,
        loan_term_months=48,
        loan_purpose="Home Improvement",
    )
    appl_row = ApplicantModel(
        applicant_id="APPL-SAN-1",
        full_name=applicant.full_name,
        age=applicant.age,
        monthly_income=applicant.monthly_income,
        existing_debt=applicant.existing_debt,
        credit_score=applicant.credit_score,
        employment_type=applicant.employment_type,
        employment_years=applicant.employment_years,
        kyc_verified=True,
    )
    db_session.add(appl_row)
    db_session.flush()
    db_session.add(
        LoanApplicationModel(
            application_id=applicant.application_id,
            applicant_pk=appl_row.id,
            loan_amount_requested=applicant.loan_amount_requested,
            loan_term_months=applicant.loan_term_months,
            loan_purpose=applicant.loan_purpose,
            status="SUBMITTED",
        )
    )
    db_session.commit()

    docs = DocumentVerificationResult(
        status="VERIFIED",
        all_mandatory_present=True,
        verified_documents=["identity_proof", "income_proof", "bank_statement"],
    )
    credit = CreditRiskResult(risk_score=15.0, risk_level="LOW", credit_score=800)
    fraud = FraudInvestigationResult(fraud_score=4.0, risk_level="LOW")

    compliance = ComplianceAgent().evaluate(
        applicant=applicant,
        document_verification=docs,
        credit_risk=credit,
        fraud_investigation=fraud,
        db_session=db_session,
    )
    decision_agent = DecisionAgent()
    decision = decision_agent.recommend(
        applicant=applicant,
        compliance=compliance,
        document_verification=docs,
        credit_risk=credit,
        fraud_investigation=fraud,
        db_session=db_session,
    )
    return applicant, compliance, decision_agent, decision


def test_sanction_letter_blocked_without_human_authorization(db_session, tmp_path: Path) -> None:
    applicant, compliance, _, decision = _approved_case(db_session)
    service = SanctionService(db=db_session, output_dir=tmp_path / "sanctions")

    with pytest.raises(SanctionAuthorizationError):
        service.generate_sanction_letter(
            applicant=applicant,
            decision=decision,
            compliance=compliance,
        )


def test_sanction_letter_pdf_generated_after_authorized_approval(db_session, tmp_path: Path) -> None:
    applicant, compliance, decision_agent, decision = _approved_case(db_session)
    authorized = decision_agent.apply_human_authorization(
        decision_result=decision,
        compliance=compliance,
        authorization=HumanAuthorization(
            reviewer_id="UW-42",
            reviewer_name="Vikram Rao",
            reviewer_role="SENIOR_UNDERWRITER",
            decision="APPROVED",
            comments="Verified all docs and approved.",
        ),
        db_session=db_session,
    )

    out_dir = tmp_path / "sanctions"
    service = SanctionService(db=db_session, output_dir=out_dir)
    meta = service.generate_sanction_letter(
        applicant=applicant,
        decision=authorized,
        compliance=compliance,
        trace_id="trace-san-1",
    )

    pdf_file = Path(meta.storage_path)
    assert pdf_file.exists()
    assert pdf_file.parent == out_dir.resolve()
    assert pdf_file.read_bytes().startswith(b"%PDF-")
    assert len(meta.sha256_checksum) == 64
    assert service.get_sanction_file_path("APP-SAN-1") == pdf_file
