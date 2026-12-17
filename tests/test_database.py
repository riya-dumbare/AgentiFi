"""Database connectivity, schema, and migration tests."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect

from src.db.models import (
    AgentResultModel,
    ApplicantModel,
    AuditLogModel,
    ComplianceResultModel,
    LoanApplicationModel,
    LoanDecisionModel,
    SanctionLetterModel,
)
from src.db.session import (
    check_database_health,
    ensure_pgvector_extension,
    get_database_url,
    init_db,
)


EXPECTED_TABLES = {
    "applicants",
    "loan_applications",
    "agent_results",
    "compliance_results",
    "loan_decisions",
    "sanction_letters",
    "audit_logs",
}


def test_database_connectivity_and_tables(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'connectivity.db'}"
    engine = init_db(database_url=db_url)
    health = check_database_health(engine=engine)
    assert health["status"] == "healthy"
    assert health["dialect"] == "sqlite"
    assert ensure_pgvector_extension(engine) is False

    inspector = inspect(engine)
    assert EXPECTED_TABLES.issubset(set(inspector.get_table_names()))
    engine.dispose()


def test_database_url_built_from_env(monkeypatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("POSTGRES_HOST", "pg.internal")
    monkeypatch.setenv("POSTGRES_PORT", "5433")
    monkeypatch.setenv("POSTGRES_DB", "lending_db")
    monkeypatch.setenv("POSTGRES_USER", "lending_user")
    monkeypatch.setenv("POSTGRES_PASSWORD", "secret_pw")

    url = get_database_url()
    assert url == "postgresql+psycopg://lending_user:secret_pw@pg.internal:5433/lending_db"


def test_orm_relationships_persist_across_all_tables(db_session) -> None:
    applicant = ApplicantModel(
        applicant_id="APPL-001",
        full_name="Aarav Sharma",
        age=32,
        monthly_income=120000.0,
        existing_debt=10000.0,
        credit_score=760,
        employment_type="Salaried",
        employment_years=5.0,
        kyc_verified=True,
    )
    db_session.add(applicant)
    db_session.flush()

    app = LoanApplicationModel(
        application_id="APP-1001",
        applicant_pk=applicant.id,
        loan_amount_requested=500000.0,
        loan_term_months=36,
        loan_purpose="Home Renovation",
        annual_interest_rate=11.5,
        status="SUBMITTED",
        current_trace_id="trace-1001",
    )
    db_session.add(app)
    db_session.flush()

    db_session.add(
        AgentResultModel(
            application_id="APP-1001",
            agent_name="CreditRiskAgent",
            execution_status="SUCCESS",
            trace_id="trace-1001",
            summary="Low credit risk",
            payload_json={"risk_score": 22.0, "risk_level": "LOW"},
        )
    )
    db_session.add(
        ComplianceResultModel(
            application_id="APP-1001",
            compliance_status="PASS",
            recommendation="PROCEED_TO_APPROVAL",
            mandatory_failure=False,
            foir_percentage=22.1,
            proposed_emi=16488.0,
            passed_rules=[{"rule_id": "MIN_AGE", "status": "PASS"}],
            failed_rules=[],
            warnings=[],
            explanation="All compliance rules passed.",
            trace_id="trace-1001",
        )
    )
    db_session.add(
        LoanDecisionModel(
            application_id="APP-1001",
            ai_recommendation="APPROVED",
            final_decision="APPROVED",
            is_binding=True,
            requires_human_authorization=True,
            reasons=["Compliance passed"],
            policy_triggers=["AUTO_ELIGIBLE_PENDING_HUMAN"],
            explanation="Authorized approval.",
            authorized_by_id="UW-01",
            authorized_by_name="Priya Nair",
            authorized_by_role="Senior Underwriter",
            trace_id="trace-1001",
        )
    )
    db_session.add(
        SanctionLetterModel(
            sanction_id="SAN-1001",
            application_id="APP-1001",
            loan_amount=500000.0,
            interest_rate=11.5,
            loan_tenure_months=36,
            monthly_emi=16488.0,
            authorized_reviewer_id="UW-01",
            authorized_reviewer_name="Priya Nair",
            authorized_reviewer_role="Senior Underwriter",
            filename="sanction_APP-1001_abc.pdf",
            storage_path="data/sanctions/sanction_APP-1001_abc.pdf",
            sha256_checksum="a" * 64,
        )
    )
    db_session.add(
        AuditLogModel(
            event_id="EVT-1",
            application_id="APP-1001",
            sequence_number=1,
            agent_name="System",
            event_type="TEST_EVENT",
            input_summary={"application_id": "APP-1001"},
            output_summary={"ok": True},
            execution_status="SUCCESS",
            explanation="Initial test record",
            trace_id="trace-1001",
            previous_hash="0" * 64,
            record_hash="b" * 64,
        )
    )
    db_session.commit()

    persisted_app = (
        db_session.query(LoanApplicationModel)
        .filter_by(application_id="APP-1001")
        .one()
    )
    assert persisted_app.applicant.full_name == "Aarav Sharma"
    assert len(persisted_app.agent_results) == 1
    assert len(persisted_app.compliance_results) == 1
    assert len(persisted_app.decisions) == 1
    assert len(persisted_app.sanction_letters) == 1


def test_alembic_initial_migration_runs(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "alembic_test.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")

    alembic_cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    command.upgrade(alembic_cfg, "head")

    engine = init_db(database_url=f"sqlite:///{db_path}", enable_pgvector=False)
    inspector = inspect(engine)
    assert EXPECTED_TABLES.issubset(set(inspector.get_table_names()))
    engine.dispose()
