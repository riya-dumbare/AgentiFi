"""Reusable workflow adapter bridging Person 4 services with FastAPI & LangGraph."""

from __future__ import annotations

import uuid
from typing import Any, Dict, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.agents.compliance_agent import ComplianceAgent
from src.agents.decision_agent import DecisionAgent
from src.core.agent_contracts import (
    ApplicantInfo,
    ComplianceResult,
    CreditRiskResult,
    DecisionResult,
    DocumentVerificationResult,
    FraudInvestigationResult,
    HumanAuthorization,
    SanctionLetterMetadata,
)
from src.db.models import (
    AgentResultModel,
    ApplicantModel,
    ComplianceResultModel,
    LoanApplicationModel,
    LoanDecisionModel,
)
from src.observability.langsmith_config import generate_trace_id, trace_agent_execution
from src.services.audit_service import AuditAccessContext, AuditService
from src.services.sanction_service import SanctionService


class LoanWorkflowAdapter:
    """Orchestrates Person 4 persistence, compliance, decision, audit, and sanctioning."""

    def __init__(self, db: Session, sanction_output_dir: Optional[str] = None) -> None:
        self.db = db
        self.audit = AuditService(db)
        self.compliance_agent = ComplianceAgent()
        self.decision_agent = DecisionAgent()
        self.sanction_service = SanctionService(db=db, output_dir=sanction_output_dir)

    def process_application(
        self,
        *,
        applicant_payload: Dict[str, Any],
        document_verification: Optional[DocumentVerificationResult | Dict[str, Any]] = None,
        credit_risk: Optional[CreditRiskResult | Dict[str, Any]] = None,
        fraud_investigation: Optional[FraudInvestigationResult | Dict[str, Any]] = None,
        trace_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Persist application + agent results, run Compliance & Decision, and log trace."""
        resolved_trace = trace_id or generate_trace_id()
        app_id = str(
            applicant_payload.get("application_id")
            or f"APP-{uuid.uuid4().hex[:8].upper()}"
        )
        applicant = ApplicantInfo.from_payload(applicant_payload, application_id=app_id)

        app_row = self._upsert_application(applicant, resolved_trace)

        doc_model = (
            document_verification
            if isinstance(document_verification, DocumentVerificationResult)
            else DocumentVerificationResult(**(document_verification or {"status": "PENDING"}))
        )
        credit_model = (
            credit_risk
            if isinstance(credit_risk, CreditRiskResult)
            else CreditRiskResult(**(credit_risk or {"credit_score": applicant.credit_score}))
        )
        fraud_model = (
            fraud_investigation
            if isinstance(fraud_investigation, FraudInvestigationResult)
            else FraudInvestigationResult(**(fraud_investigation or {}))
        )

        self._persist_upstream_agent_result(
            app_id, "DocumentVerificationAgent", doc_model.status, doc_model.model_dump(mode="json"), resolved_trace
        )
        self._persist_upstream_agent_result(
            app_id, "CreditRiskAgent", credit_model.risk_level, credit_model.model_dump(mode="json"), resolved_trace
        )
        self._persist_upstream_agent_result(
            app_id, "FraudInvestigationAgent", fraud_model.risk_level, fraud_model.model_dump(mode="json"), resolved_trace
        )

        with trace_agent_execution(
            application_id=app_id,
            agent_name="ComplianceAgent",
            trace_id=resolved_trace,
            audit_service=self.audit,
            input_summary={"application_id": app_id},
        ):
            compliance = self.compliance_agent.evaluate(
                applicant=applicant,
                document_verification=doc_model,
                credit_risk=credit_model,
                fraud_investigation=fraud_model,
                audit_service=self.audit,
                trace_id=resolved_trace,
            )

        self.db.add(
            ComplianceResultModel(
                application_id=app_id,
                compliance_status=compliance.compliance_status,
                recommendation=compliance.recommendation,
                mandatory_failure=compliance.mandatory_failure,
                foir_percentage=compliance.foir_percentage,
                proposed_emi=compliance.proposed_emi,
                passed_rules=[r.model_dump(mode="json") for r in compliance.passed_rules],
                failed_rules=[r.model_dump(mode="json") for r in compliance.failed_rules],
                warnings=[w.model_dump(mode="json") for w in compliance.warnings],
                explanation=compliance.explanation,
                trace_id=resolved_trace,
            )
        )

        with trace_agent_execution(
            application_id=app_id,
            agent_name="DecisionAgent",
            trace_id=resolved_trace,
            audit_service=self.audit,
            input_summary={"compliance_status": compliance.compliance_status},
        ):
            decision = self.decision_agent.recommend(
                applicant=applicant,
                compliance=compliance,
                document_verification=doc_model,
                credit_risk=credit_model,
                fraud_investigation=fraud_model,
                audit_service=self.audit,
                trace_id=resolved_trace,
            )

        self.db.add(
            LoanDecisionModel(
                application_id=app_id,
                ai_recommendation=decision.ai_recommendation,
                final_decision=decision.final_decision,
                is_binding=decision.is_binding,
                requires_human_authorization=decision.requires_human_authorization,
                reasons=decision.reasons,
                policy_triggers=decision.policy_triggers,
                explanation=decision.explanation,
                recommended_loan_amount=decision.recommended_loan_amount,
                recommended_interest_rate=decision.recommended_interest_rate,
                recommended_tenure_months=decision.recommended_tenure_months,
                proposed_emi=decision.proposed_emi,
                trace_id=resolved_trace,
            )
        )
        app_row.status = decision.ai_recommendation
        self.db.commit()

        return {
            "application_id": app_id,
            "trace_id": resolved_trace,
            "compliance": compliance.model_dump(mode="json"),
            "decision": decision.model_dump(mode="json"),
        }

    def authorize_and_optionally_sanction(
        self,
        *,
        application_id: str,
        authorization: HumanAuthorization,
        generate_pdf: bool = True,
        trace_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Apply human authorization to latest decision and generate PDF if approved."""
        resolved_trace = trace_id or generate_trace_id()
        app_row = self.db.execute(
            select(LoanApplicationModel).where(
                LoanApplicationModel.application_id == application_id
            )
        ).scalar_one_or_none()
        if app_row is None:
            raise LookupError(f"Application '{application_id}' not found.")

        comp_row = self.db.execute(
            select(ComplianceResultModel)
            .where(ComplianceResultModel.application_id == application_id)
            .order_by(ComplianceResultModel.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        dec_row = self.db.execute(
            select(LoanDecisionModel)
            .where(LoanDecisionModel.application_id == application_id)
            .order_by(LoanDecisionModel.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        if comp_row is None or dec_row is None:
            raise LookupError(f"Decision/Compliance records missing for '{application_id}'.")

        compliance = ComplianceResult(
            application_id=application_id,
            compliance_status=comp_row.compliance_status,  # type: ignore[arg-type]
            recommendation=comp_row.recommendation,
            passed_rules=comp_row.passed_rules,
            failed_rules=comp_row.failed_rules,
            warnings=comp_row.warnings,
            mandatory_failure=comp_row.mandatory_failure,
            foir_percentage=comp_row.foir_percentage,
            proposed_emi=comp_row.proposed_emi,
            explanation=comp_row.explanation,
        )
        decision = DecisionResult(
            application_id=application_id,
            ai_recommendation=dec_row.ai_recommendation,  # type: ignore[arg-type]
            final_decision=dec_row.final_decision,  # type: ignore[arg-type]
            is_binding=dec_row.is_binding,
            requires_human_authorization=dec_row.requires_human_authorization,
            reasons=dec_row.reasons,
            policy_triggers=dec_row.policy_triggers,
            explanation=dec_row.explanation,
            recommended_loan_amount=dec_row.recommended_loan_amount,
            recommended_interest_rate=dec_row.recommended_interest_rate,
            recommended_tenure_months=dec_row.recommended_tenure_months,
            proposed_emi=dec_row.proposed_emi,
        )

        finalized = self.decision_agent.apply_human_authorization(
            decision_result=decision,
            compliance=compliance,
            authorization=authorization,
            audit_service=self.audit,
            trace_id=resolved_trace,
        )

        dec_row.final_decision = finalized.final_decision
        dec_row.is_binding = finalized.is_binding
        dec_row.authorized_by_id = authorization.reviewer_id
        dec_row.authorized_by_name = authorization.reviewer_name
        dec_row.authorized_by_role = authorization.reviewer_role
        dec_row.authorization_comments = authorization.comments
        dec_row.authorized_at = authorization.authorized_at
        dec_row.explanation = finalized.explanation
        app_row.status = finalized.final_decision or app_row.status
        self.db.commit()

        sanction_meta: Optional[SanctionLetterMetadata] = None
        if generate_pdf and finalized.final_decision == "APPROVED":
            applicant = ApplicantInfo(
                application_id=application_id,
                full_name=app_row.applicant.full_name,
                age=app_row.applicant.age,
                monthly_income=app_row.applicant.monthly_income,
                existing_debt=app_row.applicant.existing_debt,
                credit_score=app_row.applicant.credit_score,
                employment_type=app_row.applicant.employment_type,
                employment_years=app_row.applicant.employment_years,
                loan_amount_requested=app_row.loan_amount_requested,
                loan_term_months=app_row.loan_term_months,
                loan_purpose=app_row.loan_purpose,
                annual_interest_rate=app_row.annual_interest_rate,
            )
            sanction_meta = self.sanction_service.generate_sanction_letter(
                applicant=applicant,
                decision=finalized,
                compliance=compliance,
                trace_id=resolved_trace,
                audit_service=self.audit,
            )

        return {
            "application_id": application_id,
            "trace_id": resolved_trace,
            "decision": finalized.model_dump(mode="json"),
            "sanction_letter": sanction_meta.model_dump(mode="json") if sanction_meta else None,
        }

    def get_decision(self, application_id: str) -> Optional[Dict[str, Any]]:
        row = self.db.execute(
            select(LoanDecisionModel)
            .where(LoanDecisionModel.application_id == application_id)
            .order_by(LoanDecisionModel.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        if row is None:
            return None
        return {
            "application_id": row.application_id,
            "ai_recommendation": row.ai_recommendation,
            "final_decision": row.final_decision,
            "is_binding": row.is_binding,
            "requires_human_authorization": row.requires_human_authorization,
            "reasons": row.reasons,
            "policy_triggers": row.policy_triggers,
            "explanation": row.explanation,
            "authorized_by_name": row.authorized_by_name,
            "authorized_by_role": row.authorized_by_role,
            "authorized_at": row.authorized_at.isoformat() if row.authorized_at else None,
            "trace_id": row.trace_id,
            "decided_at": row.decided_at.isoformat(),
        }

    def get_audit_history(
        self,
        application_id: str,
        *,
        actor_id: str = "system",
        actor_role: str = "SYSTEM",
    ) -> list[Dict[str, Any]]:
        records = self.audit.get_application_audit_history(
            application_id,
            access_context=AuditAccessContext(actor_id=actor_id, role=actor_role),
        )
        return [
            {
                "event_id": r.event_id,
                "application_id": r.application_id,
                "sequence_number": r.sequence_number,
                "agent_name": r.agent_name,
                "event_type": r.event_type,
                "timestamp": r.timestamp.isoformat(),
                "input_summary": r.input_summary,
                "output_summary": r.output_summary,
                "execution_status": r.execution_status,
                "explanation": r.explanation,
                "trace_id": r.trace_id,
                "record_hash": r.record_hash,
            }
            for r in records
        ]

    def _upsert_application(
        self, applicant: ApplicantInfo, trace_id: str
    ) -> LoanApplicationModel:
        existing = self.db.execute(
            select(LoanApplicationModel).where(
                LoanApplicationModel.application_id == applicant.application_id
            )
        ).scalar_one_or_none()
        if existing is not None:
            existing.current_trace_id = trace_id
            return existing

        appl_row = ApplicantModel(
            full_name=applicant.full_name or "Unknown Applicant",
            age=applicant.age,
            dependents=applicant.dependents,
            monthly_income=applicant.monthly_income,
            existing_debt=applicant.existing_debt,
            credit_score=applicant.credit_score,
            employment_type=applicant.employment_type,
            employment_years=applicant.employment_years,
            kyc_verified=bool(applicant.kyc_completed),
        )
        self.db.add(appl_row)
        self.db.flush()

        app_row = LoanApplicationModel(
            application_id=applicant.application_id,
            applicant_pk=appl_row.id,
            loan_amount_requested=float(applicant.loan_amount_requested or 0.0),
            loan_term_months=int(applicant.loan_term_months or 12),
            loan_purpose=applicant.loan_purpose,
            annual_interest_rate=applicant.annual_interest_rate,
            status="PROCESSING",
            current_trace_id=trace_id,
        )
        self.db.add(app_row)
        self.db.flush()
        return app_row

    def _persist_upstream_agent_result(
        self,
        application_id: str,
        agent_name: str,
        status: str,
        payload: Dict[str, Any],
        trace_id: str,
    ) -> None:
        self.db.add(
            AgentResultModel(
                application_id=application_id,
                agent_name=agent_name,
                execution_status=status,
                trace_id=trace_id,
                summary=payload.get("summary") or "",
                payload_json=payload,
            )
        )
