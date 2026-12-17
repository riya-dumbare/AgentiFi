"""Initial AgentiFi database schema with pgvector extension.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-17
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial_schema"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _json_type() -> sa.JSON:
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    json_col = _json_type()

    op.create_table(
        "applicants",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("applicant_id", sa.String(length=64), nullable=False),
        sa.Column("full_name", sa.String(length=200), nullable=False),
        sa.Column("age", sa.Integer(), nullable=True),
        sa.Column("dependents", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("monthly_income", sa.Float(), nullable=True),
        sa.Column("existing_debt", sa.Float(), nullable=False, server_default="0"),
        sa.Column("credit_score", sa.Integer(), nullable=True),
        sa.Column("employment_type", sa.String(length=80), nullable=True),
        sa.Column("employment_years", sa.Float(), nullable=True),
        sa.Column("kyc_verified", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("applicant_id"),
    )
    op.create_index("ix_applicants_applicant_id", "applicants", ["applicant_id"])

    op.create_table(
        "loan_applications",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("application_id", sa.String(length=64), nullable=False),
        sa.Column("applicant_pk", sa.Integer(), nullable=False),
        sa.Column("loan_amount_requested", sa.Float(), nullable=False),
        sa.Column("loan_term_months", sa.Integer(), nullable=False),
        sa.Column("loan_purpose", sa.String(length=120), nullable=True),
        sa.Column("annual_interest_rate", sa.Float(), nullable=True),
        sa.Column("status", sa.String(length=40), nullable=False),
        sa.Column("current_trace_id", sa.String(length=128), nullable=True),
        sa.Column("metadata_json", json_col, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["applicant_pk"], ["applicants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("application_id"),
    )
    op.create_index("ix_loan_applications_application_id", "loan_applications", ["application_id"])
    op.create_index("ix_loan_applications_status", "loan_applications", ["status"])
    op.create_index("ix_loan_applications_current_trace_id", "loan_applications", ["current_trace_id"])

    op.create_table(
        "agent_results",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("application_id", sa.String(length=64), nullable=False),
        sa.Column("agent_name", sa.String(length=80), nullable=False),
        sa.Column("execution_status", sa.String(length=32), nullable=False),
        sa.Column("trace_id", sa.String(length=128), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("payload_json", json_col, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["application_id"], ["loan_applications.application_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_agent_results_application_id", "agent_results", ["application_id"])
    op.create_index("ix_agent_results_agent_name", "agent_results", ["agent_name"])
    op.create_index("ix_agent_results_trace_id", "agent_results", ["trace_id"])

    op.create_table(
        "compliance_results",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("application_id", sa.String(length=64), nullable=False),
        sa.Column("compliance_status", sa.String(length=32), nullable=False),
        sa.Column("recommendation", sa.String(length=64), nullable=False),
        sa.Column("mandatory_failure", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("foir_percentage", sa.Float(), nullable=True),
        sa.Column("proposed_emi", sa.Float(), nullable=True),
        sa.Column("passed_rules", json_col, nullable=False),
        sa.Column("failed_rules", json_col, nullable=False),
        sa.Column("warnings", json_col, nullable=False),
        sa.Column("explanation", sa.Text(), nullable=False),
        sa.Column("trace_id", sa.String(length=128), nullable=True),
        sa.Column("evaluated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["application_id"], ["loan_applications.application_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_compliance_results_application_id", "compliance_results", ["application_id"])
    op.create_index("ix_compliance_results_compliance_status", "compliance_results", ["compliance_status"])
    op.create_index("ix_compliance_results_trace_id", "compliance_results", ["trace_id"])

    op.create_table(
        "loan_decisions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("application_id", sa.String(length=64), nullable=False),
        sa.Column("ai_recommendation", sa.String(length=32), nullable=False),
        sa.Column("final_decision", sa.String(length=32), nullable=True),
        sa.Column("is_binding", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("requires_human_authorization", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("reasons", json_col, nullable=False),
        sa.Column("policy_triggers", json_col, nullable=False),
        sa.Column("explanation", sa.Text(), nullable=False),
        sa.Column("recommended_loan_amount", sa.Float(), nullable=True),
        sa.Column("recommended_interest_rate", sa.Float(), nullable=True),
        sa.Column("recommended_tenure_months", sa.Integer(), nullable=True),
        sa.Column("proposed_emi", sa.Float(), nullable=True),
        sa.Column("authorized_by_id", sa.String(length=64), nullable=True),
        sa.Column("authorized_by_name", sa.String(length=200), nullable=True),
        sa.Column("authorized_by_role", sa.String(length=80), nullable=True),
        sa.Column("authorization_comments", sa.Text(), nullable=True),
        sa.Column("authorized_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("trace_id", sa.String(length=128), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["application_id"], ["loan_applications.application_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_loan_decisions_application_id", "loan_decisions", ["application_id"])
    op.create_index("ix_loan_decisions_ai_recommendation", "loan_decisions", ["ai_recommendation"])
    op.create_index("ix_loan_decisions_trace_id", "loan_decisions", ["trace_id"])

    op.create_table(
        "sanction_letters",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("sanction_id", sa.String(length=64), nullable=False),
        sa.Column("application_id", sa.String(length=64), nullable=False),
        sa.Column("loan_amount", sa.Float(), nullable=False),
        sa.Column("interest_rate", sa.Float(), nullable=False),
        sa.Column("loan_tenure_months", sa.Integer(), nullable=False),
        sa.Column("monthly_emi", sa.Float(), nullable=False),
        sa.Column("approval_date", sa.DateTime(timezone=True), nullable=False),
        sa.Column("authorized_reviewer_id", sa.String(length=64), nullable=False),
        sa.Column("authorized_reviewer_name", sa.String(length=200), nullable=False),
        sa.Column("authorized_reviewer_role", sa.String(length=80), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("storage_path", sa.String(length=500), nullable=False),
        sa.Column("sha256_checksum", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["application_id"], ["loan_applications.application_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("sanction_id"),
    )
    op.create_index("ix_sanction_letters_sanction_id", "sanction_letters", ["sanction_id"])
    op.create_index("ix_sanction_letters_application_id", "sanction_letters", ["application_id"])

    op.create_table(
        "audit_logs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("event_id", sa.String(length=64), nullable=False),
        sa.Column("application_id", sa.String(length=64), nullable=False),
        sa.Column("sequence_number", sa.Integer(), nullable=False),
        sa.Column("agent_name", sa.String(length=80), nullable=False),
        sa.Column("event_type", sa.String(length=80), nullable=False),
        sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
        sa.Column("input_summary", json_col, nullable=False),
        sa.Column("output_summary", json_col, nullable=False),
        sa.Column("execution_status", sa.String(length=32), nullable=False),
        sa.Column("explanation", sa.Text(), nullable=False),
        sa.Column("trace_id", sa.String(length=128), nullable=True),
        sa.Column("previous_hash", sa.String(length=64), nullable=False),
        sa.Column("record_hash", sa.String(length=64), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("event_id"),
        sa.UniqueConstraint("application_id", "sequence_number", name="uq_audit_app_seq"),
    )
    op.create_index("ix_audit_logs_event_id", "audit_logs", ["event_id"])
    op.create_index("ix_audit_logs_application_id", "audit_logs", ["application_id"])
    op.create_index("ix_audit_logs_agent_name", "audit_logs", ["agent_name"])
    op.create_index("ix_audit_logs_event_type", "audit_logs", ["event_type"])
    op.create_index("ix_audit_logs_timestamp", "audit_logs", ["timestamp"])
    op.create_index("ix_audit_logs_execution_status", "audit_logs", ["execution_status"])
    op.create_index("ix_audit_logs_trace_id", "audit_logs", ["trace_id"])
    op.create_index("ix_audit_logs_record_hash", "audit_logs", ["record_hash"])


def downgrade() -> None:
    op.drop_table("audit_logs")
    op.drop_table("sanction_letters")
    op.drop_table("loan_decisions")
    op.drop_table("compliance_results")
    op.drop_table("agent_results")
    op.drop_table("loan_applications")
    op.drop_table("applicants")
