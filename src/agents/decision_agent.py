"""Deterministic Loan Decision Agent for AgentiFi.

Combines applicant information with outputs from Document Verification,
Credit Risk, Fraud Investigation, and Compliance agents.

Strictly separates AI-generated recommendations from authorized human
decisions so a binding loan approval is never issued automatically without
authorized human confirmation.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml
from sqlalchemy.orm import Session

from src.agents.compliance_agent import calculate_monthly_emi
from src.core.agent_contracts import (
    AgentState,
    ApplicantInfo,
    ComplianceResult,
    CreditRiskResult,
    DecisionOutcome,
    DecisionResult,
    DocumentVerificationResult,
    FraudInvestigationResult,
    HumanAuthorization,
)
from src.services.audit_service import AuditService


DEFAULT_DECISION_POLICY_PATH = Path("config/decision_policy.yaml")


class HumanAuthorizationError(ValueError):
    """Raised when human decision authorization fails policy validation."""


def load_decision_policy(
    config_path: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """Load decision policy thresholds and authorization rules from YAML."""
    resolved = Path(
        config_path
        or os.getenv("DECISION_POLICY_PATH")
        or DEFAULT_DECISION_POLICY_PATH
    )
    if not resolved.exists():
        raise FileNotFoundError(
            f"Decision policy configuration not found at: {resolved}"
        )
    with resolved.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError("Decision policy YAML must deserialize to a mapping.")
    return data


class DecisionAgent:
    """Deterministic decision recommendation and authorization validator."""

    agent_name = "DecisionAgent"

    def __init__(
        self,
        config_path: Optional[str | Path] = None,
        policy: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.policy = policy if policy is not None else load_decision_policy(config_path)

    def recommend(
        self,
        *,
        applicant: ApplicantInfo | Dict[str, Any],
        compliance: ComplianceResult | Dict[str, Any],
        document_verification: Optional[DocumentVerificationResult | Dict[str, Any]] = None,
        credit_risk: Optional[CreditRiskResult | Dict[str, Any]] = None,
        fraud_investigation: Optional[FraudInvestigationResult | Dict[str, Any]] = None,
        audit_service: Optional[AuditService] = None,
        db_session: Optional[Session] = None,
        trace_id: Optional[str] = None,
    ) -> DecisionResult:
        """Compute deterministic AI recommendation (never binding without human sign-off)."""
        applicant_model = (
            applicant
            if isinstance(applicant, ApplicantInfo)
            else ApplicantInfo.from_payload(applicant)
        )
        compliance_model = (
            compliance
            if isinstance(compliance, ComplianceResult)
            else ComplianceResult(**compliance)
        )
        doc_model = (
            document_verification
            if isinstance(document_verification, DocumentVerificationResult)
            else DocumentVerificationResult(**(document_verification or {"status": "PENDING"}))
        )
        credit_model = (
            credit_risk
            if isinstance(credit_risk, CreditRiskResult)
            else CreditRiskResult(**(credit_risk or {}))
        )
        fraud_model = (
            fraud_investigation
            if isinstance(fraud_investigation, FraudInvestigationResult)
            else FraudInvestigationResult(**(fraud_investigation or {}))
        )

        reasons: List[str] = []
        policy_triggers: List[str] = []
        outcome: DecisionOutcome

        fraud_cfg = self.policy.get("fraud_policy", {})
        credit_cfg = self.policy.get("credit_policy", {})
        doc_cfg = self.policy.get("document_policy", {})
        defaults_cfg = self.policy.get("defaults", {})

        critical_fraud_score = float(fraud_cfg.get("critical_fraud_score_threshold", 75.0))
        high_fraud_score = float(fraud_cfg.get("high_fraud_score_threshold", 45.0))
        critical_credit_score = float(credit_cfg.get("critical_risk_score_threshold", 80.0))
        high_credit_score = float(credit_cfg.get("high_risk_score_threshold", 55.0))

        # Rule 1: Failed document verification (e.g. forgery/mismatch) or mandatory compliance failure
        if doc_model.status == "FAILED":
            outcome = doc_cfg.get("verification_failed_action", "REJECTED")
            policy_triggers.append("DOCUMENT_VERIFICATION_FAILED")
            reasons.append(
                "Document verification failed: "
                + (", ".join(doc_model.discrepancies) or "invalid documents.")
            )
        elif compliance_model.mandatory_failure or compliance_model.compliance_status == "FAIL":
            outcome = "REJECTED"
            policy_triggers.append("MANDATORY_COMPLIANCE_FAILURE")
            reasons.extend(r.message for r in compliance_model.failed_rules)
        # Rule 2: Critical / High fraud risk per configured policy
        elif (
            fraud_model.risk_level == "CRITICAL"
            or fraud_model.fraud_score >= critical_fraud_score
        ):
            outcome = fraud_cfg.get("critical_fraud_action", "REJECTED")
            policy_triggers.append("CRITICAL_FRAUD_RISK")
            reasons.append(
                f"Critical fraud risk detected (score={fraud_model.fraud_score}, "
                f"level={fraud_model.risk_level})."
            )
        elif (
            fraud_model.risk_level == "HIGH"
            or fraud_model.fraud_score >= high_fraud_score
            or fraud_model.is_suspicious
            or fraud_model.requires_manual_investigation
        ):
            outcome = fraud_cfg.get("high_fraud_action", "MANUAL_REVIEW")
            policy_triggers.append("HIGH_FRAUD_RISK")
            reasons.append(
                f"High fraud risk requires {outcome} "
                f"(score={fraud_model.fraud_score}, flags={fraud_model.flags})."
            )
        # Rule 3: Missing / incomplete documents -> PENDING_DOCUMENTS
        elif (
            doc_model.status in {"INCOMPLETE", "PENDING"}
            or not doc_model.all_mandatory_present
            or len(compliance_model.missing_documents) > 0
            or len(doc_model.missing_documents) > 0
        ):
            missing = sorted(
                set(doc_model.missing_documents) | set(compliance_model.missing_documents)
            )
            outcome = doc_cfg.get("missing_documents_action", "PENDING_DOCUMENTS")
            policy_triggers.append("MISSING_MANDATORY_DOCUMENTS")
            reasons.append(
                "Mandatory documents missing or pending verification: "
                + (", ".join(missing) if missing else doc_model.status)
            )
        # Rule 4: Critical / High credit risk
        elif (
            credit_model.risk_level == "CRITICAL"
            or (
                credit_model.risk_score is not None
                and credit_model.risk_score >= critical_credit_score
            )
        ):
            outcome = credit_cfg.get("critical_credit_risk_action", "REJECTED")
            policy_triggers.append("CRITICAL_CREDIT_RISK")
            reasons.append(
                f"Critical credit risk (score={credit_model.risk_score}, "
                f"level={credit_model.risk_level})."
            )
        elif (
            credit_model.risk_level == "HIGH"
            or (
                credit_model.risk_score is not None
                and credit_model.risk_score >= high_credit_score
            )
        ):
            outcome = credit_cfg.get("high_credit_risk_action", "MANUAL_REVIEW")
            policy_triggers.append("HIGH_CREDIT_RISK")
            reasons.append(
                f"Elevated credit risk requires manual review "
                f"(score={credit_model.risk_score}, level={credit_model.risk_level})."
            )
        # Rule 5: Uncertain / warning compliance checks or document discrepancies -> MANUAL_REVIEW
        elif (
            compliance_model.compliance_status == "NEEDS_REVIEW"
            or len(compliance_model.warnings) > 0
            or len(doc_model.discrepancies) > 0
        ):
            outcome = "MANUAL_REVIEW"
            policy_triggers.append("UNCERTAIN_OR_BORDERLINE_CASE")
            reasons.extend(w.message for w in compliance_model.warnings)
            if doc_model.discrepancies:
                reasons.append(
                    "Document discrepancies: " + "; ".join(doc_model.discrepancies)
                )
        # Rule 6: All checks clean -> AI recommends APPROVED (still non-binding pending human auth)
        else:
            outcome = "APPROVED"
            policy_triggers.append("ALL_POLICY_CHECKS_PASSED")
            reasons.append(
                "All compliance, document verification, credit risk, and fraud checks passed."
            )

        interest_rate = float(
            applicant_model.annual_interest_rate
            or credit_model.recommended_interest_rate
            or defaults_cfg.get("annual_interest_rate_percent", 12.0)
        )
        proposed_emi = compliance_model.proposed_emi
        if (
            proposed_emi is None
            and applicant_model.loan_amount_requested
            and applicant_model.loan_term_months
        ):
            proposed_emi = calculate_monthly_emi(
                principal=applicant_model.loan_amount_requested,
                tenure_months=applicant_model.loan_term_months,
                annual_interest_rate_percent=interest_rate,
            )

        requires_human = bool(
            defaults_cfg.get("require_human_authorization_for_approval", True)
        )
        explanation = (
            f"AI recommendation: {outcome} (non-binding; human authorization required "
            f"before binding approval). Triggers: {', '.join(policy_triggers)}. "
            f"Reasons: {' '.join(reasons)}"
        )

        result = DecisionResult(
            application_id=applicant_model.application_id,
            ai_recommendation=outcome,
            final_decision=None,
            is_binding=False,
            requires_human_authorization=requires_human,
            reasons=reasons,
            policy_triggers=policy_triggers,
            explanation=explanation,
            recommended_loan_amount=applicant_model.loan_amount_requested,
            recommended_interest_rate=interest_rate,
            recommended_tenure_months=applicant_model.loan_term_months,
            proposed_emi=proposed_emi,
            human_authorization=None,
        )

        auditor = audit_service or (AuditService(db_session) if db_session else None)
        if auditor is not None:
            auditor.log_event(
                application_id=applicant_model.application_id,
                agent_name=self.agent_name,
                event_type="DECISION_RECOMMENDED",
                execution_status="SUCCESS",
                explanation=explanation,
                input_summary={
                    "compliance_status": compliance_model.compliance_status,
                    "mandatory_failure": compliance_model.mandatory_failure,
                    "doc_status": doc_model.status,
                    "credit_risk_level": credit_model.risk_level,
                    "fraud_risk_level": fraud_model.risk_level,
                },
                output_summary={
                    "ai_recommendation": outcome,
                    "is_binding": False,
                    "policy_triggers": policy_triggers,
                },
                trace_id=trace_id,
            )

        return result

    def apply_human_authorization(
        self,
        *,
        decision_result: DecisionResult,
        compliance: ComplianceResult,
        authorization: HumanAuthorization | Dict[str, Any],
        audit_service: Optional[AuditService] = None,
        db_session: Optional[Session] = None,
        trace_id: Optional[str] = None,
    ) -> DecisionResult:
        """Validate and record an authorized human reviewer's binding decision."""
        auth_model = (
            authorization
            if isinstance(authorization, HumanAuthorization)
            else HumanAuthorization(**authorization)
        )
        auth_cfg = self.policy.get("human_authorization", {})
        allowed_roles = {
            r.strip().upper()
            for r in auth_cfg.get(
                "authorized_roles",
                ["UNDERWRITER", "SENIOR_UNDERWRITER", "CREDIT_MANAGER", "COMPLIANCE_OFFICER", "ADMIN"],
            )
        }
        normalized_role = auth_model.reviewer_role.strip().upper().replace(" ", "_")
        if normalized_role not in allowed_roles:
            raise HumanAuthorizationError(
                f"Reviewer role '{auth_model.reviewer_role}' is not authorized to finalize loan decisions."
            )

        allow_override = bool(
            auth_cfg.get("allow_override_of_mandatory_compliance_failure", False)
        )
        if (
            auth_model.decision == "APPROVED"
            and compliance.mandatory_failure
            and not allow_override
        ):
            raise HumanAuthorizationError(
                "Cannot approve application with a mandatory compliance failure."
            )

        if (
            auth_model.decision == "APPROVED"
            and decision_result.ai_recommendation == "PENDING_DOCUMENTS"
            and compliance.missing_documents
        ):
            raise HumanAuthorizationError(
                "Cannot issue binding approval while mandatory documents are missing."
            )

        updated = decision_result.model_copy(
            update={
                "final_decision": auth_model.decision,
                "is_binding": True,
                "human_authorization": auth_model,
                "decided_at": datetime.now(timezone.utc),
                "explanation": (
                    f"{decision_result.explanation} | Authorized human decision: "
                    f"{auth_model.decision} by {auth_model.reviewer_name} "
                    f"({auth_model.reviewer_role}): {auth_model.comments}"
                ),
            }
        )

        auditor = audit_service or (AuditService(db_session) if db_session else None)
        if auditor is not None:
            auditor.log_event(
                application_id=decision_result.application_id,
                agent_name=f"HumanReviewer:{auth_model.reviewer_id}",
                event_type="HUMAN_AUTHORIZATION_RECORDED",
                execution_status="SUCCESS",
                explanation=(
                    f"Authorized {auth_model.decision} by {auth_model.reviewer_name} "
                    f"({auth_model.reviewer_role}). Reason: {auth_model.comments}"
                ),
                input_summary={
                    "ai_recommendation": decision_result.ai_recommendation,
                    "reviewer_id": auth_model.reviewer_id,
                    "reviewer_role": auth_model.reviewer_role,
                },
                output_summary={
                    "final_decision": auth_model.decision,
                    "is_binding": True,
                },
                trace_id=trace_id,
            )

        return updated


def run_decision_node(
    state: AgentState,
    *,
    config_path: Optional[str | Path] = None,
    audit_service: Optional[AuditService] = None,
) -> Dict[str, Any]:
    """LangGraph-compatible node function for the Decision Agent."""
    applicant_payload = dict(state.get("applicant_info") or state.get("applicant") or {})
    app_id = state.get("application_id") or applicant_payload.get("application_id") or "UNASSIGNED"
    applicant = ApplicantInfo.from_payload(applicant_payload, application_id=app_id)

    compliance_raw = state.get("compliance_result")
    if not compliance_raw:
        raise ValueError("compliance_result is required in AgentState before running DecisionAgent.")

    agent = DecisionAgent(config_path=config_path)
    result = agent.recommend(
        applicant=applicant,
        compliance=compliance_raw,
        document_verification=state.get("document_verification"),
        credit_risk=state.get("credit_risk"),
        fraud_investigation=state.get("fraud_investigation"),
        audit_service=audit_service,
        trace_id=state.get("trace_id"),
    )
    return {"decision_result": result.model_dump(mode="json")}
