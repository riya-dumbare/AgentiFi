"""Tests for LangSmith observability, workflow adapter, and FastAPI router integration."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.agents.compliance_agent import run_compliance_node
from src.agents.decision_agent import run_decision_node
from src.observability.langsmith_config import (
    build_langgraph_run_config,
    configure_langsmith,
    traced_langgraph_node,
)
from src.routes.person4_routes import router as person4_router
from src.db.session import get_db
from src.services.audit_service import AuditService


def test_langsmith_configuration_and_run_config(monkeypatch) -> None:
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")
    monkeypatch.setenv("LANGCHAIN_API_KEY", "")
    monkeypatch.setenv("LANGCHAIN_PROJECT", "AgentiFi")

    settings = configure_langsmith()
    assert settings.project_name == "AgentiFi"
    assert settings.api_key_configured is False
    assert settings.tracing_enabled is False

    cfg = build_langgraph_run_config(
        application_id="APP-OBS-1",
        trace_id="trace-obs-1",
        agent_name="ComplianceAgent",
    )
    assert cfg["metadata"]["application_id"] == "APP-OBS-1"
    assert cfg["metadata"]["trace_id"] == "trace-obs-1"
    assert cfg["configurable"]["trace_id"] == "trace-obs-1"


def test_traced_langgraph_node_correlates_errors_with_audit(db_session) -> None:
    auditor = AuditService(db_session)

    @traced_langgraph_node("FailingTestAgent", audit_service_getter=lambda _s: auditor)
    def failing_node(state):
        raise RuntimeError("Simulated LangGraph node failure")

    with pytest.raises(RuntimeError):
        failing_node({"application_id": "APP-ERR-1", "trace_id": "trace-err-1"})

    history = auditor.get_application_audit_history("APP-ERR-1")
    assert len(history) == 2
    assert history[0].event_type == "AGENT_EXECUTION_STARTED"
    assert history[1].event_type == "AGENT_ERROR"
    assert history[1].trace_id == "trace-err-1"


def test_langgraph_node_helpers_run_compliance_and_decision(db_session) -> None:
    auditor = AuditService(db_session)
    state = {
        "application_id": "APP-LG-1",
        "trace_id": "trace-lg-1",
        "applicant": {
            "full_name": "Devika Menon",
            "age": 29,
            "monthly_income": 110000.0,
            "existing_debt": 5000.0,
            "credit_score": 775,
            "employment_type": "Salaried",
            "employment_length": "4 years",
            "loan_amount_requested": 350000.0,
            "loan_term": "36 months",
            "loan_purpose": "Personal",
        },
        "document_verification": {
            "status": "VERIFIED",
            "all_mandatory_present": True,
            "verified_documents": ["identity_proof", "income_proof", "bank_statement"],
        },
        "credit_risk": {"risk_score": 20.0, "risk_level": "LOW", "credit_score": 775},
        "fraud_investigation": {"fraud_score": 5.0, "risk_level": "LOW"},
    }
    state.update(run_compliance_node(state, audit_service=auditor))
    state.update(run_decision_node(state, audit_service=auditor))

    assert state["compliance_result"]["compliance_status"] == "PASS"
    assert state["decision_result"]["ai_recommendation"] == "APPROVED"
    assert state["decision_result"]["is_binding"] is False
    history = auditor.get_application_audit_history("APP-LG-1")
    assert all(ev.trace_id == "trace-lg-1" for ev in history)


def test_person4_router_end_to_end(db_session, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SANCTION_OUTPUT_DIR", str(tmp_path / "sanctions"))
    app = FastAPI()
    app.include_router(person4_router)
    app.dependency_overrides[get_db] = lambda: db_session

    client = TestClient(app)
    proc_resp = client.post(
        "/loan/process",
        json={
            "applicant": {
                "application_id": "APP-API-1",
                "full_name": "Siddharth Rao",
                "age": 35,
                "monthly_income": 140000.0,
                "existing_debt": 8000.0,
                "credit_score": 790,
                "employment_type": "Salaried",
                "loan_amount_requested": 400000.0,
                "loan_term_months": 36,
            },
            "document_verification": {
                "status": "VERIFIED",
                "all_mandatory_present": True,
                "verified_documents": ["identity_proof", "income_proof", "bank_statement"],
            },
            "credit_risk": {"risk_score": 16.0, "risk_level": "LOW", "credit_score": 790},
            "fraud_investigation": {"fraud_score": 4.0, "risk_level": "LOW"},
            "trace_id": "trace-api-1",
        },
    )
    assert proc_resp.status_code == 200
    assert proc_resp.json()["decision"]["ai_recommendation"] == "APPROVED"
    assert proc_resp.json()["decision"]["is_binding"] is False

    # Sanction letter unavailable before human authorization
    assert client.get("/loan/APP-API-1/sanction-letter").status_code == 404

    auth_resp = client.post(
        "/loan/APP-API-1/authorize",
        json={
            "reviewer_id": "UW-99",
            "reviewer_name": "Anjali Deshpande",
            "reviewer_role": "SENIOR_UNDERWRITER",
            "decision": "APPROVED",
            "comments": "Approved after review.",
            "generate_pdf": True,
        },
    )
    assert auth_resp.status_code == 200
    assert auth_resp.json()["decision"]["is_binding"] is True
    assert auth_resp.json()["sanction_letter"]["application_id"] == "APP-API-1"

    pdf_resp = client.get("/loan/APP-API-1/sanction-letter")
    assert pdf_resp.status_code == 200
    assert pdf_resp.headers["content-type"] == "application/pdf"

    audit_resp = client.get("/loan/APP-API-1/audit", headers={"X-Actor-Role": "AUDITOR"})
    assert audit_resp.status_code == 200
    assert len(audit_resp.json()["events"]) >= 4
