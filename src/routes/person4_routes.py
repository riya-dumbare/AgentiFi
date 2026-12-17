"""Coordinated FastAPI APIRouter for Person 4 capabilities.

Person 2 owns ``src/api.py`` and can mount this router with:
``app.include_router(person4_router)`` without replacing the existing app.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from src.core.agent_contracts import HumanAuthorization
from src.db.session import check_database_health, get_db
from src.observability.langsmith_config import configure_langsmith
from src.services.audit_service import AuditAccessError
from src.services.loan_workflow_adapter import LoanWorkflowAdapter
from src.services.sanction_service import SanctionService


router = APIRouter(tags=["compliance-decision-audit"])


class LoanProcessRequest(BaseModel):
    """Payload accepted by POST /loan/process."""

    applicant: Dict[str, Any]
    document_verification: Optional[Dict[str, Any]] = None
    credit_risk: Optional[Dict[str, Any]] = None
    fraud_investigation: Optional[Dict[str, Any]] = None
    trace_id: Optional[str] = None


class HumanAuthorizationRequest(BaseModel):
    """Payload accepted for human sign-off."""

    reviewer_id: str = Field(..., min_length=1)
    reviewer_name: str = Field(..., min_length=1)
    reviewer_role: str = Field(..., min_length=1)
    decision: str
    comments: str = Field(..., min_length=3)
    generate_pdf: bool = True


@router.post("/loan/process")
def process_loan_application(
    request: LoanProcessRequest,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    adapter = LoanWorkflowAdapter(db)
    return adapter.process_application(
        applicant_payload=request.applicant,
        document_verification=request.document_verification,
        credit_risk=request.credit_risk,
        fraud_investigation=request.fraud_investigation,
        trace_id=request.trace_id,
    )


@router.post("/loan/{application_id}/authorize")
def authorize_loan_decision(
    application_id: str,
    request: HumanAuthorizationRequest,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    adapter = LoanWorkflowAdapter(db)
    try:
        auth = HumanAuthorization(
            reviewer_id=request.reviewer_id,
            reviewer_name=request.reviewer_name,
            reviewer_role=request.reviewer_role,
            decision=request.decision.strip().upper(),  # type: ignore[arg-type]
            comments=request.comments,
        )
        return adapter.authorize_and_optionally_sanction(
            application_id=application_id,
            authorization=auth,
            generate_pdf=request.generate_pdf,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/loan/{application_id}/decision")
def get_loan_decision(
    application_id: str,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    adapter = LoanWorkflowAdapter(db)
    decision = adapter.get_decision(application_id)
    if decision is None:
        raise HTTPException(status_code=404, detail="Decision not found")
    return decision


@router.get("/loan/{application_id}/audit")
def get_loan_audit_history(
    application_id: str,
    x_actor_id: str = Header(default="api-caller"),
    x_actor_role: str = Header(default="AUDITOR"),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    adapter = LoanWorkflowAdapter(db)
    try:
        events = adapter.get_audit_history(
            application_id,
            actor_id=x_actor_id,
            actor_role=x_actor_role,
        )
    except AuditAccessError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return {"application_id": application_id, "events": events}


@router.get("/loan/{application_id}/sanction-letter")
def download_sanction_letter(
    application_id: str,
    db: Session = Depends(get_db),
) -> FileResponse:
    service = SanctionService(db=db)
    pdf_path = service.get_sanction_file_path(application_id)
    if pdf_path is None:
        raise HTTPException(
            status_code=404,
            detail="Sanction letter not found or application not yet authorized.",
        )
    return FileResponse(
        path=str(pdf_path),
        media_type="application/pdf",
        filename=f"AgentiFi_Sanction_{application_id}.pdf",
    )


@router.get("/health")
def health_check() -> Dict[str, Any]:
    db_health = check_database_health()
    langsmith_cfg = configure_langsmith()
    overall = "healthy" if db_health["status"] == "healthy" else "degraded"
    return {
        "status": overall,
        "database": db_health,
        "langsmith": {
            "project": langsmith_cfg.project_name,
            "tracing_enabled": langsmith_cfg.tracing_enabled,
            "api_key_configured": langsmith_cfg.api_key_configured,
        },
    }
