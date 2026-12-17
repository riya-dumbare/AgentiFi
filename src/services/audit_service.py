"""Tamper-evident, PII-safe Audit Trail Service for AgentiFi.

Records every agent execution, error, and decision event in PostgreSQL (via
SQLAlchemy) using JSONB payloads, monotonic per-application sequence numbers,
and a SHA-256 hash chain for tamper detection.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.db.models import AuditLogModel


GENESIS_HASH = "0" * 64

SENSITIVE_KEY_PATTERNS = (
    "password",
    "passwd",
    "secret",
    "api_key",
    "apikey",
    "token",
    "authorization",
    "bearer",
    "bank_account",
    "account_number",
    "acct_num",
    "ifsc",
    "routing_number",
    "iban",
    "swift",
    "aadhaar",
    "aadhar",
    "pan",
    "ssn",
    "passport",
    "driving_license",
    "voter_id",
    "cvv",
    "card_number",
    "pin",
)

AUTHORIZED_AUDIT_READ_ROLES = frozenset(
    {"ADMIN", "AUDITOR", "COMPLIANCE_OFFICER", "UNDERWRITER", "SYSTEM"}
)

_CARD_OR_ACCOUNT_DIGITS = re.compile(r"\b\d{9,18}\b")
_PAN_PATTERN = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")


class AuditAccessError(PermissionError):
    """Raised when an unauthorized actor attempts to access audit records."""


@dataclass(frozen=True)
class AuditAccessContext:
    """Caller identity and role used to enforce audit trail access controls."""

    actor_id: str
    role: str

    def validate_read_access(self) -> None:
        if self.role.strip().upper() not in AUTHORIZED_AUDIT_READ_ROLES:
            raise AuditAccessError(
                f"Role '{self.role}' is not authorized to read audit records."
            )


def _is_sensitive_key(key: str) -> bool:
    lowered = key.strip().lower()
    return any(
        lowered == pattern or pattern in lowered for pattern in SENSITIVE_KEY_PATTERNS
    )


def _redact_string(value: str) -> str:
    masked = _PAN_PATTERN.sub("[REDACTED_ID]", value)
    masked = _CARD_OR_ACCOUNT_DIGITS.sub("[REDACTED_NUMBER]", masked)
    return masked


def sanitize_payload(payload: Any) -> Dict[str, Any]:
    """Strip or mask secrets, passwords, account numbers, and unnecessary ID data."""
    if payload is None:
        return {}
    if not isinstance(payload, dict):
        if hasattr(payload, "model_dump"):
            payload = payload.model_dump()
        else:
            return {"value": _sanitize_value(payload)}

    sanitized: Dict[str, Any] = {}
    for key, val in payload.items():
        key_str = str(key)
        if _is_sensitive_key(key_str):
            sanitized[key_str] = "[REDACTED]"
        else:
            sanitized[key_str] = _sanitize_value(val)
    return sanitized


def _sanitize_value(val: Any) -> Any:
    if isinstance(val, dict):
        return sanitize_payload(val)
    if isinstance(val, list):
        return [_sanitize_value(item) for item in val]
    if isinstance(val, tuple):
        return [_sanitize_value(item) for item in val]
    if isinstance(val, datetime):
        return val.astimezone(timezone.utc).isoformat()
    if isinstance(val, str):
        return _redact_string(val)
    if isinstance(val, (int, float, bool)) or val is None:
        return val
    return _redact_string(str(val))


def _compute_record_hash(
    *,
    event_id: str,
    application_id: str,
    sequence_number: int,
    agent_name: str,
    event_type: str,
    timestamp_iso: str,
    input_summary: Dict[str, Any],
    output_summary: Dict[str, Any],
    execution_status: str,
    explanation: str,
    trace_id: Optional[str],
    previous_hash: str,
) -> str:
    canonical = json.dumps(
        {
            "event_id": event_id,
            "application_id": application_id,
            "sequence_number": sequence_number,
            "agent_name": agent_name,
            "event_type": event_type,
            "timestamp": timestamp_iso,
            "input_summary": input_summary,
            "output_summary": output_summary,
            "execution_status": execution_status,
            "explanation": explanation,
            "trace_id": trace_id,
            "previous_hash": previous_hash,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _normalize_timestamp(ts: datetime) -> str:
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc).isoformat()


class AuditService:
    """Service for logging and querying immutable, hash-chained audit events."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def log_event(
        self,
        *,
        application_id: str,
        agent_name: str,
        event_type: str,
        execution_status: str,
        explanation: str,
        input_summary: Optional[Dict[str, Any]] = None,
        output_summary: Optional[Dict[str, Any]] = None,
        trace_id: Optional[str] = None,
        timestamp: Optional[datetime] = None,
        commit: bool = True,
    ) -> AuditLogModel:
        """Append a sanitized, hash-chained audit event for an application."""
        if not application_id or not application_id.strip():
            raise ValueError("application_id is required for audit logging.")
        if not agent_name or not agent_name.strip():
            raise ValueError("agent_name is required for audit logging.")
        if not event_type or not event_type.strip():
            raise ValueError("event_type is required for audit logging.")

        ts = (timestamp or datetime.now(timezone.utc)).astimezone(timezone.utc)
        ts_iso = _normalize_timestamp(ts)
        event_id = str(uuid.uuid4())

        last_entry = self.db.execute(
            select(AuditLogModel)
            .where(AuditLogModel.application_id == application_id)
            .order_by(AuditLogModel.sequence_number.desc())
            .limit(1)
        ).scalar_one_or_none()

        next_seq = 1 if last_entry is None else last_entry.sequence_number + 1
        previous_hash = GENESIS_HASH if last_entry is None else last_entry.record_hash

        clean_input = sanitize_payload(input_summary)
        clean_output = sanitize_payload(output_summary)
        clean_explanation = _redact_string(explanation or "")

        record_hash = _compute_record_hash(
            event_id=event_id,
            application_id=application_id,
            sequence_number=next_seq,
            agent_name=agent_name,
            event_type=event_type,
            timestamp_iso=ts_iso,
            input_summary=clean_input,
            output_summary=clean_output,
            execution_status=execution_status,
            explanation=clean_explanation,
            trace_id=trace_id,
            previous_hash=previous_hash,
        )

        record = AuditLogModel(
            event_id=event_id,
            application_id=application_id,
            sequence_number=next_seq,
            agent_name=agent_name,
            event_type=event_type,
            timestamp=ts,
            input_summary=clean_input,
            output_summary=clean_output,
            execution_status=execution_status,
            explanation=clean_explanation,
            trace_id=trace_id,
            previous_hash=previous_hash,
            record_hash=record_hash,
        )
        self.db.add(record)
        if commit:
            self.db.commit()
            self.db.refresh(record)
        else:
            self.db.flush()
        return record

    def log_error(
        self,
        *,
        application_id: str,
        agent_name: str,
        error: Exception | str,
        input_summary: Optional[Dict[str, Any]] = None,
        trace_id: Optional[str] = None,
        commit: bool = True,
    ) -> AuditLogModel:
        """Record a sanitized execution error event."""
        error_type = type(error).__name__ if isinstance(error, Exception) else "Error"
        error_message = str(error)
        return self.log_event(
            application_id=application_id,
            agent_name=agent_name,
            event_type="AGENT_ERROR",
            execution_status="ERROR",
            explanation=f"{error_type}: {_redact_string(error_message)}",
            input_summary=input_summary,
            output_summary={"error_type": error_type, "message": error_message},
            trace_id=trace_id,
            commit=commit,
        )

    def get_application_audit_history(
        self,
        application_id: str,
        *,
        access_context: Optional[AuditAccessContext] = None,
        agent_name: Optional[str] = None,
        event_type: Optional[str] = None,
    ) -> List[AuditLogModel]:
        """Return chronological audit events for an application."""
        if access_context is not None:
            access_context.validate_read_access()

        stmt = select(AuditLogModel).where(
            AuditLogModel.application_id == application_id
        )
        if agent_name:
            stmt = stmt.where(AuditLogModel.agent_name == agent_name)
        if event_type:
            stmt = stmt.where(AuditLogModel.event_type == event_type)

        stmt = stmt.order_by(
            AuditLogModel.timestamp.asc(),
            AuditLogModel.sequence_number.asc(),
            AuditLogModel.id.asc(),
        )
        return list(self.db.execute(stmt).scalars().all())

    def get_decision_history(
        self,
        application_id: str,
        *,
        access_context: Optional[AuditAccessContext] = None,
    ) -> List[AuditLogModel]:
        """Return chronological decision & human authorization events."""
        if access_context is not None:
            access_context.validate_read_access()

        decision_event_types: Sequence[str] = (
            "DECISION_RECOMMENDED",
            "HUMAN_AUTHORIZATION_RECORDED",
            "SANCTION_LETTER_GENERATED",
        )
        stmt = (
            select(AuditLogModel)
            .where(
                AuditLogModel.application_id == application_id,
                AuditLogModel.event_type.in_(decision_event_types),
            )
            .order_by(
                AuditLogModel.timestamp.asc(),
                AuditLogModel.sequence_number.asc(),
                AuditLogModel.id.asc(),
            )
        )
        return list(self.db.execute(stmt).scalars().all())

    def verify_chain_integrity(self, application_id: str) -> bool:
        """Verify tamper-evident SHA-256 hash chaining for an application's audit log."""
        records = list(
            self.db.execute(
                select(AuditLogModel)
                .where(AuditLogModel.application_id == application_id)
                .order_by(AuditLogModel.sequence_number.asc(), AuditLogModel.id.asc())
            )
            .scalars()
            .all()
        )
        expected_prev = GENESIS_HASH
        for idx, rec in enumerate(records, start=1):
            if rec.sequence_number != idx:
                return False
            if rec.previous_hash != expected_prev:
                return False
            recomputed = _compute_record_hash(
                event_id=rec.event_id,
                application_id=rec.application_id,
                sequence_number=rec.sequence_number,
                agent_name=rec.agent_name,
                event_type=rec.event_type,
                timestamp_iso=_normalize_timestamp(rec.timestamp),
                input_summary=rec.input_summary,
                output_summary=rec.output_summary,
                execution_status=rec.execution_status,
                explanation=rec.explanation,
                trace_id=rec.trace_id,
                previous_hash=rec.previous_hash,
            )
            if rec.record_hash != recomputed:
                return False
            expected_prev = rec.record_hash
        return True

    def count_events(self, application_id: str) -> int:
        return int(
            self.db.execute(
                select(func.count(AuditLogModel.id)).where(
                    AuditLogModel.application_id == application_id
                )
            ).scalar_one()
        )
