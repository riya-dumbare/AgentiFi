"""SQLAlchemy ORM models for AgentiFi retail lending infrastructure.

Tables owned/provisioned by Person 4:
- applicants
- loan_applications
- agent_results
- compliance_results
- loan_decisions
- sanction_letters
- audit_logs

Note on pgvector coordination with Person 2 (Document Embeddings & RAG):
Person 2 owns document chunking, embedding generation, and RAG retrieval.
When Person 2 creates the ``document_embeddings`` table, it should reference
``loan_applications.application_id`` (VARCHAR(64)) as its foreign key and use
``pgvector.sqlalchemy.Vector(<dim>)`` with the ``vector`` extension enabled by
Person 4's database initialization and Alembic migration.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


# Use PostgreSQL JSONB in production and standard JSON on SQLite for unit tests.
JSONType = JSON().with_variant(JSONB(), "postgresql")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _uuid_str() -> str:
    return str(uuid.uuid4())


class Base(DeclarativeBase):
    """Declarative base for all AgentiFi ORM models."""


class ApplicantModel(Base):
    """Applicant profile and non-sensitive demographic/financial attributes."""

    __tablename__ = "applicants"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    applicant_id: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False, default=_uuid_str, index=True
    )
    full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    age: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    dependents: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    monthly_income: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    existing_debt: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    credit_score: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    employment_type: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    employment_years: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    kyc_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )

    applications: Mapped[List["LoanApplicationModel"]] = relationship(
        back_populates="applicant", cascade="all, delete-orphan"
    )


class LoanApplicationModel(Base):
    """Core retail loan application record."""

    __tablename__ = "loan_applications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    application_id: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False, index=True
    )
    applicant_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("applicants.id", ondelete="CASCADE"), nullable=False
    )
    loan_amount_requested: Mapped[float] = mapped_column(Float, nullable=False)
    loan_term_months: Mapped[int] = mapped_column(Integer, nullable=False)
    loan_purpose: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    annual_interest_rate: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(
        String(40), nullable=False, default="SUBMITTED", index=True
    )
    current_trace_id: Mapped[Optional[str]] = mapped_column(
        String(128), nullable=True, index=True
    )
    metadata_json: Mapped[Dict[str, Any]] = mapped_column(
        JSONType, nullable=False, default=dict
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )

    applicant: Mapped["ApplicantModel"] = relationship(back_populates="applications")
    agent_results: Mapped[List["AgentResultModel"]] = relationship(
        back_populates="application", cascade="all, delete-orphan"
    )
    compliance_results: Mapped[List["ComplianceResultModel"]] = relationship(
        back_populates="application", cascade="all, delete-orphan"
    )
    decisions: Mapped[List["LoanDecisionModel"]] = relationship(
        back_populates="application", cascade="all, delete-orphan"
    )
    sanction_letters: Mapped[List["SanctionLetterModel"]] = relationship(
        back_populates="application", cascade="all, delete-orphan"
    )


class AgentResultModel(Base):
    """Persisted output of individual agent runs (Document, Credit Risk, Fraud, etc.)."""

    __tablename__ = "agent_results"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    application_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("loan_applications.application_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    agent_name: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    execution_status: Mapped[str] = mapped_column(String(32), nullable=False)
    trace_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
    summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    payload_json: Mapped[Dict[str, Any]] = mapped_column(
        JSONType, nullable=False, default=dict
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    application: Mapped["LoanApplicationModel"] = relationship(
        back_populates="agent_results"
    )


class ComplianceResultModel(Base):
    """Persisted Compliance Agent rule arbitration output."""

    __tablename__ = "compliance_results"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    application_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("loan_applications.application_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    compliance_status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    recommendation: Mapped[str] = mapped_column(String(64), nullable=False)
    mandatory_failure: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    foir_percentage: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    proposed_emi: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    passed_rules: Mapped[List[Dict[str, Any]]] = mapped_column(
        JSONType, nullable=False, default=list
    )
    failed_rules: Mapped[List[Dict[str, Any]]] = mapped_column(
        JSONType, nullable=False, default=list
    )
    warnings: Mapped[List[Dict[str, Any]]] = mapped_column(
        JSONType, nullable=False, default=list
    )
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    trace_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
    evaluated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    application: Mapped["LoanApplicationModel"] = relationship(
        back_populates="compliance_results"
    )


class LoanDecisionModel(Base):
    """Persisted AI recommendation and separate authorized human decision."""

    __tablename__ = "loan_decisions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    application_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("loan_applications.application_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    ai_recommendation: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    final_decision: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    is_binding: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    requires_human_authorization: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    reasons: Mapped[List[str]] = mapped_column(JSONType, nullable=False, default=list)
    policy_triggers: Mapped[List[str]] = mapped_column(
        JSONType, nullable=False, default=list
    )
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    recommended_loan_amount: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    recommended_interest_rate: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    recommended_tenure_months: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    proposed_emi: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    authorized_by_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    authorized_by_name: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    authorized_by_role: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    authorization_comments: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    authorized_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    trace_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    application: Mapped["LoanApplicationModel"] = relationship(
        back_populates="decisions"
    )


class SanctionLetterModel(Base):
    """Generated PDF sanction letter metadata (never exposed publicly)."""

    __tablename__ = "sanction_letters"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sanction_id: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False, default=_uuid_str, index=True
    )
    application_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("loan_applications.application_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    loan_amount: Mapped[float] = mapped_column(Float, nullable=False)
    interest_rate: Mapped[float] = mapped_column(Float, nullable=False)
    loan_tenure_months: Mapped[int] = mapped_column(Integer, nullable=False)
    monthly_emi: Mapped[float] = mapped_column(Float, nullable=False)
    approval_date: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    authorized_reviewer_id: Mapped[str] = mapped_column(String(64), nullable=False)
    authorized_reviewer_name: Mapped[str] = mapped_column(String(200), nullable=False)
    authorized_reviewer_role: Mapped[str] = mapped_column(String(80), nullable=False)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    storage_path: Mapped[str] = mapped_column(String(500), nullable=False)
    sha256_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    application: Mapped["LoanApplicationModel"] = relationship(
        back_populates="sanction_letters"
    )


class AuditLogModel(Base):
    """Append-only, hash-chained audit trail record."""

    __tablename__ = "audit_logs"
    __table_args__ = (
        UniqueConstraint("application_id", "sequence_number", name="uq_audit_app_seq"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False, default=_uuid_str, index=True
    )
    application_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    sequence_number: Mapped[int] = mapped_column(Integer, nullable=False)
    agent_name: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    event_type: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, index=True
    )
    input_summary: Mapped[Dict[str, Any]] = mapped_column(
        JSONType, nullable=False, default=dict
    )
    output_summary: Mapped[Dict[str, Any]] = mapped_column(
        JSONType, nullable=False, default=dict
    )
    execution_status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    trace_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
    previous_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    record_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
