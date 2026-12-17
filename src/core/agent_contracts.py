"""Shared state contracts and interfaces for AgentiFi multi-agent workflows.

Designed to integrate cleanly with:
- Existing prototype models in ``src/core/schemas.py``
- Person 2's LangGraph workflow state (snake_case fields expected by frontend)
- Person 3's Credit Risk and Fraud Investigation outputs
- Person 4's Compliance, Decision, Audit, and Sanction services
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional, TypedDict

from pydantic import BaseModel, Field, field_validator


ComplianceStatus = Literal["PASS", "FAIL", "NEEDS_REVIEW"]
DecisionOutcome = Literal[
    "APPROVED",
    "REJECTED",
    "MANUAL_REVIEW",
    "PENDING_DOCUMENTS",
]
RiskLevel = Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]


def _parse_months(term_value: Any) -> Optional[int]:
    """Parse loan term values such as ``36``, ``'36'``, or ``'36 months'``."""
    if term_value is None:
        return None
    if isinstance(term_value, int):
        return term_value
    if isinstance(term_value, float):
        return int(term_value)
    match = re.search(r"\d+", str(term_value))
    if not match:
        return None
    value = int(match.group())
    if "year" in str(term_value).lower():
        return value * 12
    return value


def _parse_years(length_value: Any) -> Optional[float]:
    """Parse employment length such as ``5``, ``2.5``, or ``'3 years'``."""
    if length_value is None:
        return None
    if isinstance(length_value, (int, float)):
        return float(length_value)
    match = re.search(r"\d+(?:\.\d+)?", str(length_value))
    if not match:
        return None
    num = float(match.group())
    if "month" in str(length_value).lower():
        return round(num / 12.0, 2)
    return num


class ApplicantInfo(BaseModel):
    """Normalized applicant and loan request profile."""

    application_id: str = Field(..., min_length=1)
    full_name: Optional[str] = None
    age: Optional[int] = Field(default=None, ge=0, le=120)
    dependents: int = Field(default=0, ge=0)
    monthly_income: Optional[float] = Field(default=None, ge=0)
    existing_debt: float = Field(default=0.0, ge=0)
    credit_score: Optional[int] = Field(default=None, ge=300, le=900)
    employment_type: Optional[str] = None
    employment_years: Optional[float] = Field(default=None, ge=0)
    loan_amount_requested: Optional[float] = Field(default=None, gt=0)
    loan_term_months: Optional[int] = Field(default=None, gt=0)
    loan_purpose: Optional[str] = None
    annual_interest_rate: Optional[float] = Field(default=None, ge=0, le=100)
    pan_verified: Optional[bool] = None
    kyc_completed: Optional[bool] = None
    extra_metadata: Dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def from_payload(
        cls,
        payload: Dict[str, Any],
        application_id: Optional[str] = None,
    ) -> "ApplicantInfo":
        """Normalize either prototype ``schemas.Application`` or frontend ``state.py`` payloads."""
        app_id = (
            application_id
            or payload.get("application_id")
            or payload.get("id")
            or "UNASSIGNED"
        )
        full_name = payload.get("full_name") or payload.get("applicant_name")
        existing_debt = payload.get("existing_debt")
        if existing_debt is None:
            existing_debt = payload.get("existing_monthly_debt", 0.0)
        loan_amount = payload.get("loan_amount_requested")
        if loan_amount is None:
            loan_amount = payload.get("loan_amount")
        loan_term = payload.get("loan_term_months")
        if loan_term is None:
            loan_term = _parse_months(payload.get("loan_term"))
        emp_years = payload.get("employment_years")
        if emp_years is None:
            emp_years = _parse_years(payload.get("employment_length"))

        return cls(
            application_id=str(app_id),
            full_name=full_name,
            age=payload.get("age"),
            dependents=payload.get("dependents", 0) or 0,
            monthly_income=payload.get("monthly_income"),
            existing_debt=float(existing_debt or 0.0),
            credit_score=payload.get("credit_score"),
            employment_type=payload.get("employment_type"),
            employment_years=emp_years,
            loan_amount_requested=loan_amount,
            loan_term_months=loan_term,
            loan_purpose=payload.get("loan_purpose"),
            annual_interest_rate=payload.get("annual_interest_rate"),
            pan_verified=payload.get("pan_verified"),
            kyc_completed=payload.get("kyc_completed"),
        )


class DocumentVerificationResult(BaseModel):
    """Output contract expected from Person 2's Document Verification Agent."""

    status: Literal["VERIFIED", "FAILED", "INCOMPLETE", "PENDING"] = "PENDING"
    all_mandatory_present: bool = False
    verified_documents: List[str] = Field(default_factory=list)
    missing_documents: List[str] = Field(default_factory=list)
    discrepancies: List[str] = Field(default_factory=list)
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    summary: str = ""


class CreditRiskResult(BaseModel):
    """Output contract expected from Person 3's Credit Risk Agent."""

    risk_score: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    normalized_pd: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    risk_level: RiskLevel = "MEDIUM"
    credit_score: Optional[int] = Field(default=None, ge=300, le=900)
    recommended_interest_rate: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    recommendation: Optional[str] = None
    factors: List[str] = Field(default_factory=list)
    summary: str = ""

    @field_validator("risk_level", mode="before")
    @classmethod
    def _normalize_risk_level(cls, v: Any) -> str:
        if isinstance(v, str):
            upper = v.strip().upper()
            if upper in {"LOW", "MEDIUM", "HIGH", "CRITICAL"}:
                return upper
        return "MEDIUM"


class FraudInvestigationResult(BaseModel):
    """Output contract expected from Person 3's Fraud Investigation Agent."""

    fraud_score: float = Field(default=0.0, ge=0.0, le=100.0)
    risk_level: RiskLevel = "LOW"
    is_suspicious: bool = False
    flags: List[str] = Field(default_factory=list)
    requires_manual_investigation: bool = False
    summary: str = ""

    @field_validator("risk_level", mode="before")
    @classmethod
    def _normalize_risk_level(cls, v: Any) -> str:
        if isinstance(v, str):
            upper = v.strip().upper()
            if upper in {"LOW", "MEDIUM", "HIGH", "CRITICAL"}:
                return upper
        return "LOW"


class RuleEvaluation(BaseModel):
    """Single rule evaluation trace inside ComplianceResult."""

    rule_id: str
    rule_name: str
    category: str
    status: Literal["PASS", "FAIL", "WARNING"]
    mandatory: bool = True
    actual_value: Optional[Any] = None
    threshold: Optional[Any] = None
    message: str


class ComplianceResult(BaseModel):
    """Structured output returned by the Compliance Agent."""

    application_id: str
    compliance_status: ComplianceStatus
    recommendation: str
    passed_rules: List[RuleEvaluation] = Field(default_factory=list)
    failed_rules: List[RuleEvaluation] = Field(default_factory=list)
    warnings: List[RuleEvaluation] = Field(default_factory=list)
    mandatory_failure: bool = False
    foir_percentage: Optional[float] = None
    proposed_emi: Optional[float] = None
    missing_mandatory_fields: List[str] = Field(default_factory=list)
    missing_documents: List[str] = Field(default_factory=list)
    explanation: str
    evaluated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class HumanAuthorization(BaseModel):
    """Authorized human underwriter / reviewer confirmation."""

    reviewer_id: str = Field(..., min_length=1)
    reviewer_name: str = Field(..., min_length=1)
    reviewer_role: str = Field(..., min_length=1)
    decision: Literal["APPROVED", "REJECTED"]
    comments: str = Field(..., min_length=3)
    authorized_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class DecisionResult(BaseModel):
    """Structured output returned by the Decision Agent.

    Strictly separates ``ai_recommendation`` from ``authorized_human_decision``
    so a binding loan approval is never issued without authorized human confirmation.
    """

    application_id: str
    ai_recommendation: DecisionOutcome
    final_decision: Optional[Literal["APPROVED", "REJECTED"]] = None
    is_binding: bool = False
    requires_human_authorization: bool = True
    reasons: List[str] = Field(default_factory=list)
    policy_triggers: List[str] = Field(default_factory=list)
    explanation: str
    recommended_loan_amount: Optional[float] = None
    recommended_interest_rate: Optional[float] = None
    recommended_tenure_months: Optional[int] = None
    proposed_emi: Optional[float] = None
    human_authorization: Optional[HumanAuthorization] = None
    decided_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class SanctionLetterMetadata(BaseModel):
    """Metadata for a generated sanction letter PDF."""

    sanction_id: str
    application_id: str
    applicant_name: str
    loan_amount: float
    interest_rate: float
    loan_tenure_months: int
    monthly_emi: float
    approval_date: datetime
    authorized_reviewer_name: str
    authorized_reviewer_role: str
    authorized_reviewer_id: str
    filename: str
    storage_path: str
    sha256_checksum: str


class AgentState(TypedDict, total=False):
    """Shared LangGraph-compatible state dictionary for AgentiFi."""

    application_id: str
    trace_id: str
    applicant: Dict[str, Any]
    applicant_info: Dict[str, Any]
    document_verification: Dict[str, Any]
    credit_risk: Dict[str, Any]
    fraud_investigation: Dict[str, Any]
    compliance_result: Dict[str, Any]
    decision_result: Dict[str, Any]
    human_authorization: Dict[str, Any]
    sanction_letter: Dict[str, Any]
    audit_trail: List[Dict[str, Any]]
    errors: List[str]
