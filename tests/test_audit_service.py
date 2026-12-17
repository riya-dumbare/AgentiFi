"""Tests for the Audit Trail Service."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from src.services.audit_service import (
    AuditAccessContext,
    AuditAccessError,
    AuditService,
    sanitize_payload,
)


def test_audit_event_creation_and_chronological_order(db_session) -> None:
    service = AuditService(db_session)
    t0 = datetime(2026, 12, 17, 10, 0, 0, tzinfo=timezone.utc)

    service.log_event(
        application_id="APP-2001",
        agent_name="DecisionAgent",
        event_type="DECISION_RECOMMENDED",
        execution_status="SUCCESS",
        explanation="Recommended MANUAL_REVIEW",
        input_summary={"compliance_status": "NEEDS_REVIEW"},
        output_summary={"ai_recommendation": "MANUAL_REVIEW"},
        trace_id="trace-xyz",
        timestamp=t0 + timedelta(seconds=10),
    )
    service.log_event(
        application_id="APP-2001",
        agent_name="ComplianceAgent",
        event_type="COMPLIANCE_EVALUATED",
        execution_status="SUCCESS",
        explanation="Compliance review required",
        input_summary={"monthly_income": 85000},
        output_summary={"compliance_status": "NEEDS_REVIEW"},
        trace_id="trace-xyz",
        timestamp=t0,
    )

    history = service.get_application_audit_history("APP-2001")
    assert len(history) == 2
    assert history[0].agent_name == "ComplianceAgent"
    assert history[1].agent_name == "DecisionAgent"
    assert history[0].trace_id == "trace-xyz"
    assert service.verify_chain_integrity("APP-2001") is True


def test_audit_sanitizes_sensitive_fields_and_values() -> None:
    raw = {
        "applicant_name": "Rohan Verma",
        "api_key": "lsv2_pt_secret_token",
        "password": "my-secret-password",
        "bank_account_number": "123456789012",
        "pan_number": "ABCDE1234F",
        "notes": "Account 987654321098 and PAN ABCDE1234F verified",
    }
    clean = sanitize_payload(raw)
    assert clean["applicant_name"] == "Rohan Verma"
    assert clean["api_key"] == "[REDACTED]"
    assert clean["password"] == "[REDACTED]"
    assert clean["bank_account_number"] == "[REDACTED]"
    assert clean["pan_number"] == "[REDACTED]"
    assert "987654321098" not in clean["notes"]
    assert "ABCDE1234F" not in clean["notes"]


def test_audit_error_logging_and_decision_history(db_session) -> None:
    service = AuditService(db_session)
    service.log_error(
        application_id="APP-2002",
        agent_name="CreditRiskAgent",
        error=RuntimeError("Upstream timeout with api_key=123456789012"),
        input_summary={"application_id": "APP-2002"},
        trace_id="trace-err",
    )
    service.log_event(
        application_id="APP-2002",
        agent_name="DecisionAgent",
        event_type="DECISION_RECOMMENDED",
        execution_status="SUCCESS",
        explanation="Recommended REJECTED",
        output_summary={"ai_recommendation": "REJECTED"},
        trace_id="trace-err",
    )
    service.log_event(
        application_id="APP-2002",
        agent_name="HumanReviewer",
        event_type="HUMAN_AUTHORIZATION_RECORDED",
        execution_status="SUCCESS",
        explanation="Human underwriter confirmed rejection",
        output_summary={"final_decision": "REJECTED"},
        trace_id="trace-err",
    )

    decisions = service.get_decision_history("APP-2002")
    assert len(decisions) == 2
    assert [d.event_type for d in decisions] == [
        "DECISION_RECOMMENDED",
        "HUMAN_AUTHORIZATION_RECORDED",
    ]
    all_events = service.get_application_audit_history("APP-2002")
    assert all_events[0].execution_status == "ERROR"


def test_audit_tamper_detection_and_access_control(db_session) -> None:
    service = AuditService(db_session)
    rec = service.log_event(
        application_id="APP-2003",
        agent_name="ComplianceAgent",
        event_type="COMPLIANCE_EVALUATED",
        execution_status="SUCCESS",
        explanation="Passed all checks",
    )

    # Unauthorized reader is blocked
    with pytest.raises(AuditAccessError):
        service.get_application_audit_history(
            "APP-2003",
            access_context=AuditAccessContext(actor_id="user-9", role="APPLICANT"),
        )

    # Authorized reader succeeds
    events = service.get_application_audit_history(
        "APP-2003",
        access_context=AuditAccessContext(actor_id="aud-1", role="AUDITOR"),
    )
    assert len(events) == 1

    # Tampering breaks hash chain verification
    rec.explanation = "Tampered explanation"
    db_session.commit()
    assert service.verify_chain_integrity("APP-2003") is False
