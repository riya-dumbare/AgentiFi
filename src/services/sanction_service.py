"""Sanction Letter orchestration and authorization-gate service."""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.agents.compliance_agent import calculate_monthly_emi
from src.core.agent_contracts import (
    ApplicantInfo,
    ComplianceResult,
    DecisionResult,
    SanctionLetterMetadata,
)
from src.db.models import SanctionLetterModel
from src.services.audit_service import AuditService
from src.services.pdf_generator import generate_sanction_letter_pdf


class SanctionAuthorizationError(PermissionError):
    """Raised when attempting to issue a sanction letter without authorized approval."""


class SanctionService:
    """Enforces authorized approval before generating and storing sanction PDFs."""

    def __init__(
        self,
        *,
        db: Optional[Session] = None,
        output_dir: Optional[str | Path] = None,
    ) -> None:
        self.db = db
        self.output_dir = Path(
            output_dir or os.getenv("SANCTION_OUTPUT_DIR") or "data/sanctions"
        ).resolve()

    def generate_sanction_letter(
        self,
        *,
        applicant: ApplicantInfo,
        decision: DecisionResult,
        compliance: Optional[ComplianceResult] = None,
        trace_id: Optional[str] = None,
        audit_service: Optional[AuditService] = None,
    ) -> SanctionLetterMetadata:
        """Generate a sanction PDF strictly after authorized human approval."""
        if compliance is not None and compliance.mandatory_failure:
            raise SanctionAuthorizationError(
                "Sanction letter blocked: mandatory compliance failure present."
            )
        if not decision.is_binding or decision.final_decision != "APPROVED":
            raise SanctionAuthorizationError(
                "Sanction letter can only be generated after binding APPROVED human authorization."
            )
        if decision.human_authorization is None:
            raise SanctionAuthorizationError(
                "Authorized human reviewer details are required to generate a sanction letter."
            )

        loan_amount = decision.recommended_loan_amount or applicant.loan_amount_requested
        interest_rate = decision.recommended_interest_rate or applicant.annual_interest_rate or 12.0
        tenure_months = decision.recommended_tenure_months or applicant.loan_term_months
        if not loan_amount or not tenure_months:
            raise ValueError("Loan amount and tenure are required for sanction letter generation.")

        monthly_emi = decision.proposed_emi or calculate_monthly_emi(
            principal=loan_amount,
            tenure_months=tenure_months,
            annual_interest_rate_percent=interest_rate,
        )
        approval_date = decision.human_authorization.authorized_at or datetime.now(timezone.utc)
        sanction_id = f"SAN-{uuid.uuid4().hex[:12].upper()}"

        pdf_path, sha256_hash = generate_sanction_letter_pdf(
            output_dir=self.output_dir,
            sanction_id=sanction_id,
            application_id=applicant.application_id,
            applicant_name=applicant.full_name or "Valued Applicant",
            loan_amount=float(loan_amount),
            interest_rate=float(interest_rate),
            loan_tenure_months=int(tenure_months),
            monthly_emi=float(monthly_emi),
            approval_date=approval_date,
            authorized_reviewer_name=decision.human_authorization.reviewer_name,
            authorized_reviewer_role=decision.human_authorization.reviewer_role,
            authorized_reviewer_id=decision.human_authorization.reviewer_id,
            loan_purpose=applicant.loan_purpose,
        )

        metadata = SanctionLetterMetadata(
            sanction_id=sanction_id,
            application_id=applicant.application_id,
            applicant_name=applicant.full_name or "Valued Applicant",
            loan_amount=float(loan_amount),
            interest_rate=float(interest_rate),
            loan_tenure_months=int(tenure_months),
            monthly_emi=float(monthly_emi),
            approval_date=approval_date,
            authorized_reviewer_name=decision.human_authorization.reviewer_name,
            authorized_reviewer_role=decision.human_authorization.reviewer_role,
            authorized_reviewer_id=decision.human_authorization.reviewer_id,
            filename=pdf_path.name,
            storage_path=str(pdf_path),
            sha256_checksum=sha256_hash,
        )

        if self.db is not None:
            record = SanctionLetterModel(
                sanction_id=sanction_id,
                application_id=applicant.application_id,
                loan_amount=float(loan_amount),
                interest_rate=float(interest_rate),
                loan_tenure_months=int(tenure_months),
                monthly_emi=float(monthly_emi),
                approval_date=approval_date,
                authorized_reviewer_id=decision.human_authorization.reviewer_id,
                authorized_reviewer_name=decision.human_authorization.reviewer_name,
                authorized_reviewer_role=decision.human_authorization.reviewer_role,
                filename=pdf_path.name,
                storage_path=str(pdf_path),
                sha256_checksum=sha256_hash,
            )
            self.db.add(record)
            self.db.commit()

        auditor = audit_service or (AuditService(self.db) if self.db else None)
        if auditor is not None:
            auditor.log_event(
                application_id=applicant.application_id,
                agent_name="SanctionService",
                event_type="SANCTION_LETTER_GENERATED",
                execution_status="SUCCESS",
                explanation=(
                    f"Generated sanction letter {sanction_id} authorized by "
                    f"{decision.human_authorization.reviewer_name}."
                ),
                input_summary={
                    "loan_amount": loan_amount,
                    "interest_rate": interest_rate,
                    "loan_tenure_months": tenure_months,
                    "authorized_reviewer_id": decision.human_authorization.reviewer_id,
                },
                output_summary={
                    "sanction_id": sanction_id,
                    "filename": pdf_path.name,
                    "sha256_checksum": sha256_hash,
                },
                trace_id=trace_id,
            )

        return metadata

    def get_sanction_file_path(self, application_id: str) -> Optional[Path]:
        """Retrieve a verified private file path for an application's latest sanction letter."""
        if self.db is None:
            return None
        record = self.db.execute(
            select(SanctionLetterModel)
            .where(SanctionLetterModel.application_id == application_id)
            .order_by(SanctionLetterModel.created_at.desc(), SanctionLetterModel.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        if record is None:
            return None
        candidate = Path(record.storage_path).resolve()
        if candidate.parent != self.output_dir or not candidate.exists():
            return None
        return candidate
