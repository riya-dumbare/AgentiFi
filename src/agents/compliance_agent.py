"""Rule-Based Compliance Arbitration Agent for AgentiFi.

Evaluates applicant data alongside outputs from Document Verification,
Credit Risk, and Fraud Investigation agents using externalized YAML policy rules.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml
from sqlalchemy.orm import Session

from src.core.agent_contracts import (
    AgentState,
    ApplicantInfo,
    ComplianceResult,
    ComplianceStatus,
    CreditRiskResult,
    DocumentVerificationResult,
    FraudInvestigationResult,
    RuleEvaluation,
)
from src.services.audit_service import AuditService


DEFAULT_COMPLIANCE_CONFIG_PATH = Path("config/compliance_rules.yaml")


def load_compliance_rules(
    config_path: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """Load compliance thresholds and policy rules from YAML."""
    resolved = Path(
        config_path
        or os.getenv("COMPLIANCE_RULES_PATH")
        or DEFAULT_COMPLIANCE_CONFIG_PATH
    )
    if not resolved.exists():
        raise FileNotFoundError(
            f"Compliance rules configuration not found at: {resolved}"
        )
    with resolved.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError("Compliance rules YAML must deserialize to a mapping.")
    return data


def calculate_monthly_emi(
    principal: float,
    tenure_months: int,
    annual_interest_rate_percent: float,
) -> float:
    """Compute monthly EMI using reducing-balance amortization."""
    if principal <= 0 or tenure_months <= 0:
        raise ValueError("Principal and tenure_months must be positive.")
    monthly_rate = (annual_interest_rate_percent / 100.0) / 12.0
    if monthly_rate == 0:
        return round(principal / tenure_months, 2)
    factor = (1.0 + monthly_rate) ** tenure_months
    emi = principal * monthly_rate * factor / (factor - 1.0)
    return round(emi, 2)


def calculate_foir(
    existing_emi: float,
    proposed_emi: float,
    monthly_income: float,
) -> float:
    """FOIR = (Existing EMI + Proposed EMI) / Monthly Income * 100."""
    if monthly_income <= 0:
        raise ValueError("Monthly income must be greater than zero to compute FOIR.")
    foir = ((existing_emi + proposed_emi) / monthly_income) * 100.0
    return round(foir, 2)


class ComplianceAgent:
    """Deterministic, configurable rule-based compliance arbitrator."""

    agent_name = "ComplianceAgent"

    def __init__(
        self,
        config_path: Optional[str | Path] = None,
        rules: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.rules = rules if rules is not None else load_compliance_rules(config_path)

    def evaluate(
        self,
        *,
        applicant: ApplicantInfo | Dict[str, Any],
        document_verification: Optional[DocumentVerificationResult | Dict[str, Any]] = None,
        credit_risk: Optional[CreditRiskResult | Dict[str, Any]] = None,
        fraud_investigation: Optional[FraudInvestigationResult | Dict[str, Any]] = None,
        audit_service: Optional[AuditService] = None,
        db_session: Optional[Session] = None,
        trace_id: Optional[str] = None,
    ) -> ComplianceResult:
        """Run all configured compliance checks and return structured arbitration."""
        applicant_model = (
            applicant
            if isinstance(applicant, ApplicantInfo)
            else ApplicantInfo.from_payload(applicant)
        )
        doc_model = self._coerce_doc_result(document_verification)
        credit_model = self._coerce_credit_result(credit_risk, applicant_model)
        fraud_model = self._coerce_fraud_result(fraud_investigation)

        passed_rules: List[RuleEvaluation] = []
        failed_rules: List[RuleEvaluation] = []
        warnings: List[RuleEvaluation] = []

        # 1. Missing mandatory information check
        missing_fields = self._check_mandatory_fields(applicant_model)
        if missing_fields:
            failed_rules.append(
                RuleEvaluation(
                    rule_id="MANDATORY_INFO",
                    rule_name="Mandatory Application Information",
                    category="completeness",
                    status="FAIL",
                    mandatory=True,
                    actual_value=missing_fields,
                    threshold=self.rules.get("mandatory_fields", []),
                    message=f"Missing mandatory fields: {', '.join(missing_fields)}.",
                )
            )
        else:
            passed_rules.append(
                RuleEvaluation(
                    rule_id="MANDATORY_INFO",
                    rule_name="Mandatory Application Information",
                    category="completeness",
                    status="PASS",
                    mandatory=True,
                    actual_value="all_present",
                    threshold=self.rules.get("mandatory_fields", []),
                    message="All mandatory applicant and loan fields are provided.",
                )
            )

        # 2. Applicant minimum/maximum age check
        self._evaluate_age(applicant_model, passed_rules, failed_rules)

        # 3. Minimum monthly income check
        self._evaluate_income(applicant_model, passed_rules, failed_rules)

        # 4. Document verification check
        missing_docs = self._evaluate_documents(
            doc_model, passed_rules, failed_rules, warnings
        )

        # 5. Fraud risk check
        self._evaluate_fraud_risk(fraud_model, passed_rules, failed_rules, warnings)

        # 6. Credit risk check
        self._evaluate_credit_risk(
            credit_model, applicant_model, passed_rules, failed_rules, warnings
        )

        # 7. FOIR calculation check
        proposed_emi, foir_pct = self._evaluate_foir(
            applicant_model, credit_model, passed_rules, failed_rules, warnings
        )

        mandatory_failure = any(r.mandatory for r in failed_rules)
        if failed_rules and mandatory_failure:
            compliance_status: ComplianceStatus = "FAIL"
            recommendation = "REJECT_MANDATORY_COMPLIANCE_FAILURE"
        elif failed_rules or warnings:
            compliance_status = "NEEDS_REVIEW"
            recommendation = (
                "REQUEST_DOCUMENTS" if missing_docs else "ESCALATE_MANUAL_REVIEW"
            )
        else:
            compliance_status = "PASS"
            recommendation = "ELIGIBLE_FOR_DECISION"

        explanation = self._build_explanation(
            compliance_status=compliance_status,
            mandatory_failure=mandatory_failure,
            passed_rules=passed_rules,
            failed_rules=failed_rules,
            warnings=warnings,
            foir_pct=foir_pct,
        )

        result = ComplianceResult(
            application_id=applicant_model.application_id,
            compliance_status=compliance_status,
            recommendation=recommendation,
            passed_rules=passed_rules,
            failed_rules=failed_rules,
            warnings=warnings,
            mandatory_failure=mandatory_failure,
            foir_percentage=foir_pct,
            proposed_emi=proposed_emi,
            missing_mandatory_fields=missing_fields,
            missing_documents=missing_docs,
            explanation=explanation,
        )

        auditor = audit_service or (AuditService(db_session) if db_session else None)
        if auditor is not None:
            auditor.log_event(
                application_id=applicant_model.application_id,
                agent_name=self.agent_name,
                event_type="COMPLIANCE_EVALUATED",
                execution_status="SUCCESS",
                explanation=explanation,
                input_summary={
                    "monthly_income": applicant_model.monthly_income,
                    "loan_amount_requested": applicant_model.loan_amount_requested,
                    "loan_term_months": applicant_model.loan_term_months,
                    "doc_status": doc_model.status,
                    "credit_risk_score": credit_model.risk_score,
                    "fraud_score": fraud_model.fraud_score,
                },
                output_summary={
                    "compliance_status": compliance_status,
                    "recommendation": recommendation,
                    "mandatory_failure": mandatory_failure,
                    "foir_percentage": foir_pct,
                    "failed_rule_ids": [r.rule_id for r in failed_rules],
                    "warning_rule_ids": [r.rule_id for r in warnings],
                },
                trace_id=trace_id,
            )

        return result

    def _coerce_doc_result(
        self, raw: Optional[DocumentVerificationResult | Dict[str, Any]]
    ) -> DocumentVerificationResult:
        if raw is None:
            return DocumentVerificationResult(status="PENDING")
        if isinstance(raw, DocumentVerificationResult):
            return raw
        return DocumentVerificationResult(**raw)

    def _coerce_credit_result(
        self,
        raw: Optional[CreditRiskResult | Dict[str, Any]],
        applicant: ApplicantInfo,
    ) -> CreditRiskResult:
        if raw is None:
            return CreditRiskResult(credit_score=applicant.credit_score)
        if isinstance(raw, CreditRiskResult):
            return raw
        return CreditRiskResult(**raw)

    def _coerce_fraud_result(
        self, raw: Optional[FraudInvestigationResult | Dict[str, Any]]
    ) -> FraudInvestigationResult:
        if raw is None:
            return FraudInvestigationResult()
        if isinstance(raw, FraudInvestigationResult):
            return raw
        return FraudInvestigationResult(**raw)

    def _check_mandatory_fields(self, applicant: ApplicantInfo) -> List[str]:
        required = self.rules.get("mandatory_fields", [])
        missing: List[str] = []
        for field_name in required:
            val = getattr(applicant, field_name, None)
            if val is None or (isinstance(val, str) and not val.strip()):
                missing.append(field_name)
        return missing

    def _evaluate_age(
        self,
        applicant: ApplicantInfo,
        passed: List[RuleEvaluation],
        failed: List[RuleEvaluation],
    ) -> None:
        cfg = self.rules.get("applicant", {})
        min_age = int(cfg.get("min_age", 21))
        max_age = int(cfg.get("max_age", 65))
        if applicant.age is None:
            failed.append(
                RuleEvaluation(
                    rule_id="MIN_AGE",
                    rule_name="Applicant Age Eligibility",
                    category="eligibility",
                    status="FAIL",
                    mandatory=True,
                    actual_value=None,
                    threshold={"min": min_age, "max": max_age},
                    message="Applicant age is missing.",
                )
            )
            return

        if applicant.age < min_age or applicant.age > max_age:
            failed.append(
                RuleEvaluation(
                    rule_id="MIN_AGE",
                    rule_name="Applicant Age Eligibility",
                    category="eligibility",
                    status="FAIL",
                    mandatory=True,
                    actual_value=applicant.age,
                    threshold={"min": min_age, "max": max_age},
                    message=(
                        f"Applicant age {applicant.age} is outside allowed range "
                        f"[{min_age}, {max_age}]."
                    ),
                )
            )
        else:
            passed.append(
                RuleEvaluation(
                    rule_id="MIN_AGE",
                    rule_name="Applicant Age Eligibility",
                    category="eligibility",
                    status="PASS",
                    mandatory=True,
                    actual_value=applicant.age,
                    threshold={"min": min_age, "max": max_age},
                    message=f"Applicant age {applicant.age} meets policy [{min_age}, {max_age}].",
                )
            )

    def _evaluate_income(
        self,
        applicant: ApplicantInfo,
        passed: List[RuleEvaluation],
        failed: List[RuleEvaluation],
    ) -> None:
        cfg = self.rules.get("applicant", {})
        min_income = float(cfg.get("min_monthly_income", 25000.0))
        if applicant.monthly_income is None or applicant.monthly_income <= 0:
            failed.append(
                RuleEvaluation(
                    rule_id="MIN_MONTHLY_INCOME",
                    rule_name="Minimum Monthly Income",
                    category="affordability",
                    status="FAIL",
                    mandatory=True,
                    actual_value=applicant.monthly_income,
                    threshold=min_income,
                    message="Valid positive monthly income is required.",
                )
            )
            return

        if applicant.monthly_income < min_income:
            failed.append(
                RuleEvaluation(
                    rule_id="MIN_MONTHLY_INCOME",
                    rule_name="Minimum Monthly Income",
                    category="affordability",
                    status="FAIL",
                    mandatory=True,
                    actual_value=applicant.monthly_income,
                    threshold=min_income,
                    message=(
                        f"Monthly income {applicant.monthly_income:.2f} is below "
                        f"minimum requirement {min_income:.2f}."
                    ),
                )
            )
        else:
            passed.append(
                RuleEvaluation(
                    rule_id="MIN_MONTHLY_INCOME",
                    rule_name="Minimum Monthly Income",
                    category="affordability",
                    status="PASS",
                    mandatory=True,
                    actual_value=applicant.monthly_income,
                    threshold=min_income,
                    message=(
                        f"Monthly income {applicant.monthly_income:.2f} meets "
                        f"minimum {min_income:.2f}."
                    ),
                )
            )

    def _evaluate_documents(
        self,
        doc_result: DocumentVerificationResult,
        passed: List[RuleEvaluation],
        failed: List[RuleEvaluation],
        warnings: List[RuleEvaluation],
    ) -> List[str]:
        cfg = self.rules.get("document_verification", {})
        mandatory_docs = set(cfg.get("mandatory_documents", []))
        verified = set(doc_result.verified_documents)
        inferred_missing = sorted(mandatory_docs - verified) if mandatory_docs else []
        missing_docs = sorted(set(doc_result.missing_documents) | (set(inferred_missing) if not doc_result.all_mandatory_present else set()))

        if doc_result.status == "FAILED" and cfg.get("fail_on_verification_failure", True):
            failed.append(
                RuleEvaluation(
                    rule_id="DOCUMENT_VERIFICATION",
                    rule_name="Document Verification",
                    category="kyc_documents",
                    status="FAIL",
                    mandatory=True,
                    actual_value=doc_result.status,
                    threshold="VERIFIED",
                    message=(
                        "Document verification failed: "
                        + (", ".join(doc_result.discrepancies) or "discrepancy detected.")
                    ),
                )
            )
            return missing_docs

        if (
            doc_result.status in {"INCOMPLETE", "PENDING"}
            or not doc_result.all_mandatory_present
            or len(missing_docs) > 0
        ):
            target = warnings if cfg.get("review_on_incomplete", True) else failed
            status_val = "WARNING" if target is warnings else "FAIL"
            target.append(
                RuleEvaluation(
                    rule_id="DOCUMENT_VERIFICATION",
                    rule_name="Document Verification",
                    category="kyc_documents",
                    status=status_val,
                    mandatory=(target is failed),
                    actual_value={"status": doc_result.status, "missing": missing_docs},
                    threshold="VERIFIED",
                    message=(
                        f"Documents incomplete/pending. Missing: {', '.join(missing_docs) or 'verification pending'}."
                    ),
                )
            )
            return missing_docs

        if doc_result.discrepancies:
            warnings.append(
                RuleEvaluation(
                    rule_id="DOCUMENT_VERIFICATION",
                    rule_name="Document Verification",
                    category="kyc_documents",
                    status="WARNING",
                    mandatory=False,
                    actual_value=doc_result.discrepancies,
                    threshold="no_discrepancies",
                    message=(
                        "Document discrepancies noted for review: "
                        + "; ".join(doc_result.discrepancies)
                    ),
                )
            )
            return []

        passed.append(
            RuleEvaluation(
                rule_id="DOCUMENT_VERIFICATION",
                rule_name="Document Verification",
                category="kyc_documents",
                status="PASS",
                mandatory=True,
                actual_value=doc_result.status,
                threshold="VERIFIED",
                message="All mandatory KYC and income documents are verified.",
            )
        )
        return []

    def _evaluate_fraud_risk(
        self,
        fraud: FraudInvestigationResult,
        passed: List[RuleEvaluation],
        failed: List[RuleEvaluation],
        warnings: List[RuleEvaluation],
    ) -> None:
        cfg = self.rules.get("fraud_risk", {})
        max_score = float(cfg.get("max_fraud_score", 75.0))
        review_score = float(cfg.get("review_fraud_score", 45.0))
        disallowed_levels = {lvl.upper() for lvl in cfg.get("disallowed_levels", ["CRITICAL"])}
        review_levels = {lvl.upper() for lvl in cfg.get("review_levels", ["HIGH"])}

        if fraud.fraud_score >= max_score or fraud.risk_level in disallowed_levels:
            failed.append(
                RuleEvaluation(
                    rule_id="FRAUD_RISK",
                    rule_name="Fraud Risk Threshold",
                    category="fraud",
                    status="FAIL",
                    mandatory=True,
                    actual_value={"score": fraud.fraud_score, "level": fraud.risk_level},
                    threshold={"max_score": max_score, "disallowed": sorted(disallowed_levels)},
                    message=(
                        f"Fraud risk ({fraud.risk_level}, score={fraud.fraud_score}) "
                        f"exceeds mandatory limit ({max_score})."
                    ),
                )
            )
        elif (
            fraud.fraud_score >= review_score
            or fraud.risk_level in review_levels
            or fraud.is_suspicious
            or fraud.requires_manual_investigation
        ):
            warnings.append(
                RuleEvaluation(
                    rule_id="FRAUD_RISK",
                    rule_name="Fraud Risk Threshold",
                    category="fraud",
                    status="WARNING",
                    mandatory=False,
                    actual_value={"score": fraud.fraud_score, "level": fraud.risk_level},
                    threshold={"review_score": review_score},
                    message=(
                        f"Elevated fraud risk ({fraud.risk_level}, score={fraud.fraud_score}) "
                        "requires manual investigation."
                    ),
                )
            )
        else:
            passed.append(
                RuleEvaluation(
                    rule_id="FRAUD_RISK",
                    rule_name="Fraud Risk Threshold",
                    category="fraud",
                    status="PASS",
                    mandatory=True,
                    actual_value={"score": fraud.fraud_score, "level": fraud.risk_level},
                    threshold={"review_score": review_score, "max_score": max_score},
                    message=f"Fraud risk is acceptable ({fraud.risk_level}, score={fraud.fraud_score}).",
                )
            )

    def _evaluate_credit_risk(
        self,
        credit: CreditRiskResult,
        applicant: ApplicantInfo,
        passed: List[RuleEvaluation],
        failed: List[RuleEvaluation],
        warnings: List[RuleEvaluation],
    ) -> None:
        app_cfg = self.rules.get("applicant", {})
        cr_cfg = self.rules.get("credit_risk", {})
        min_credit_score = int(app_cfg.get("min_credit_score", 600))
        review_credit_score = int(app_cfg.get("review_credit_score", 680))
        max_risk_score = float(cr_cfg.get("max_risk_score", 80.0))
        review_risk_score = float(cr_cfg.get("review_risk_score", 55.0))
        disallowed_levels = {lvl.upper() for lvl in cr_cfg.get("disallowed_levels", ["CRITICAL"])}
        review_levels = {lvl.upper() for lvl in cr_cfg.get("review_levels", ["HIGH"])}

        effective_score = (
            credit.credit_score if credit.credit_score is not None else applicant.credit_score
        )

        if effective_score is None:
            failed.append(
                RuleEvaluation(
                    rule_id="CREDIT_RISK",
                    rule_name="Credit Risk & Score Threshold",
                    category="credit",
                    status="FAIL",
                    mandatory=True,
                    actual_value=None,
                    threshold=min_credit_score,
                    message="Credit score is missing and mandatory for underwriting.",
                )
            )
            return

        if (
            effective_score < min_credit_score
            or (credit.risk_score is not None and credit.risk_score >= max_risk_score)
            or credit.risk_level in disallowed_levels
        ):
            failed.append(
                RuleEvaluation(
                    rule_id="CREDIT_RISK",
                    rule_name="Credit Risk & Score Threshold",
                    category="credit",
                    status="FAIL",
                    mandatory=True,
                    actual_value={
                        "credit_score": effective_score,
                        "risk_score": credit.risk_score,
                        "risk_level": credit.risk_level,
                    },
                    threshold={
                        "min_credit_score": min_credit_score,
                        "max_risk_score": max_risk_score,
                    },
                    message=(
                        f"Credit profile breaches mandatory threshold "
                        f"(credit_score={effective_score}, risk_score={credit.risk_score}, "
                        f"level={credit.risk_level})."
                    ),
                )
            )
        elif (
            effective_score < review_credit_score
            or (credit.risk_score is not None and credit.risk_score >= review_risk_score)
            or credit.risk_level in review_levels
        ):
            warnings.append(
                RuleEvaluation(
                    rule_id="CREDIT_RISK",
                    rule_name="Credit Risk & Score Threshold",
                    category="credit",
                    status="WARNING",
                    mandatory=False,
                    actual_value={
                        "credit_score": effective_score,
                        "risk_score": credit.risk_score,
                        "risk_level": credit.risk_level,
                    },
                    threshold={
                        "review_credit_score": review_credit_score,
                        "review_risk_score": review_risk_score,
                    },
                    message=(
                        f"Borderline credit risk (credit_score={effective_score}, "
                        f"risk_score={credit.risk_score}, level={credit.risk_level}) "
                        "flagged for review."
                    ),
                )
            )
        else:
            passed.append(
                RuleEvaluation(
                    rule_id="CREDIT_RISK",
                    rule_name="Credit Risk & Score Threshold",
                    category="credit",
                    status="PASS",
                    mandatory=True,
                    actual_value={
                        "credit_score": effective_score,
                        "risk_score": credit.risk_score,
                        "risk_level": credit.risk_level,
                    },
                    threshold={
                        "min_credit_score": min_credit_score,
                        "max_risk_score": max_risk_score,
                    },
                    message=(
                        f"Credit profile meets policy (credit_score={effective_score}, "
                        f"level={credit.risk_level})."
                    ),
                )
            )

    def _evaluate_foir(
        self,
        applicant: ApplicantInfo,
        credit: CreditRiskResult,
        passed: List[RuleEvaluation],
        failed: List[RuleEvaluation],
        warnings: List[RuleEvaluation],
    ) -> tuple[Optional[float], Optional[float]]:
        foir_cfg = self.rules.get("foir", {})
        emi_cfg = self.rules.get("emi_calculation", {})
        max_foir = float(foir_cfg.get("max_foir_percent", 60.0))
        warn_foir = float(foir_cfg.get("warning_foir_percent", 50.0))
        annual_rate = float(
            applicant.annual_interest_rate
            or credit.recommended_interest_rate
            or emi_cfg.get("default_annual_interest_rate_percent", 12.0)
        )

        if (
            applicant.monthly_income is None
            or applicant.monthly_income <= 0
            or applicant.loan_amount_requested is None
            or applicant.loan_amount_requested <= 0
            or applicant.loan_term_months is None
            or applicant.loan_term_months <= 0
        ):
            failed.append(
                RuleEvaluation(
                    rule_id="FOIR_LIMIT",
                    rule_name="Fixed Obligation to Income Ratio (FOIR)",
                    category="affordability",
                    status="FAIL",
                    mandatory=True,
                    actual_value=None,
                    threshold=max_foir,
                    message="Cannot compute FOIR without valid income, loan amount, and tenure.",
                )
            )
            return None, None

        proposed_emi = calculate_monthly_emi(
            principal=applicant.loan_amount_requested,
            tenure_months=applicant.loan_term_months,
            annual_interest_rate_percent=annual_rate,
        )
        foir_pct = calculate_foir(
            existing_emi=applicant.existing_debt,
            proposed_emi=proposed_emi,
            monthly_income=applicant.monthly_income,
        )

        if foir_pct > max_foir:
            failed.append(
                RuleEvaluation(
                    rule_id="FOIR_LIMIT",
                    rule_name="Fixed Obligation to Income Ratio (FOIR)",
                    category="affordability",
                    status="FAIL",
                    mandatory=True,
                    actual_value=foir_pct,
                    threshold=max_foir,
                    message=f"FOIR {foir_pct:.2f}% exceeds maximum limit of {max_foir:.2f}%.",
                )
            )
        elif foir_pct > warn_foir:
            warnings.append(
                RuleEvaluation(
                    rule_id="FOIR_LIMIT",
                    rule_name="Fixed Obligation to Income Ratio (FOIR)",
                    category="affordability",
                    status="WARNING",
                    mandatory=False,
                    actual_value=foir_pct,
                    threshold=warn_foir,
                    message=f"FOIR {foir_pct:.2f}% is above soft threshold {warn_foir:.2f}%.",
                )
            )
        else:
            passed.append(
                RuleEvaluation(
                    rule_id="FOIR_LIMIT",
                    rule_name="Fixed Obligation to Income Ratio (FOIR)",
                    category="affordability",
                    status="PASS",
                    mandatory=True,
                    actual_value=foir_pct,
                    threshold=max_foir,
                    message=f"FOIR {foir_pct:.2f}% is within policy limit ({max_foir:.2f}%).",
                )
            )

        return proposed_emi, foir_pct

    @staticmethod
    def _build_explanation(
        *,
        compliance_status: ComplianceStatus,
        mandatory_failure: bool,
        passed_rules: List[RuleEvaluation],
        failed_rules: List[RuleEvaluation],
        warnings: List[RuleEvaluation],
        foir_pct: Optional[float],
    ) -> str:
        parts = [f"Compliance status: {compliance_status}."]
        if mandatory_failure:
            parts.append(
                "Mandatory compliance check(s) failed and cannot be overridden by credit score: "
                + "; ".join(r.message for r in failed_rules)
            )
        elif warnings:
            parts.append(
                "Warnings requiring review: " + "; ".join(w.message for w in warnings)
            )
        else:
            parts.append(f"All {len(passed_rules)} compliance rules passed.")
        if foir_pct is not None:
            parts.append(f"Computed FOIR: {foir_pct:.2f}%.")
        return " ".join(parts)


def run_compliance_node(
    state: AgentState,
    *,
    config_path: Optional[str | Path] = None,
    audit_service: Optional[AuditService] = None,
) -> Dict[str, Any]:
    """LangGraph-compatible node function for the Compliance Agent."""
    applicant_payload = dict(state.get("applicant_info") or state.get("applicant") or {})
    app_id = state.get("application_id") or applicant_payload.get("application_id") or "UNASSIGNED"
    applicant = ApplicantInfo.from_payload(applicant_payload, application_id=app_id)

    agent = ComplianceAgent(config_path=config_path)
    result = agent.evaluate(
        applicant=applicant,
        document_verification=state.get("document_verification"),
        credit_risk=state.get("credit_risk"),
        fraud_investigation=state.get("fraud_investigation"),
        audit_service=audit_service,
        trace_id=state.get("trace_id"),
    )
    return {"compliance_result": result.model_dump(mode="json")}
