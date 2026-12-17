"""LangSmith observability configuration and LangGraph correlation helpers.

Reads ``LANGCHAIN_TRACING_V2``, ``LANGCHAIN_API_KEY``, and ``LANGCHAIN_PROJECT``
from environment variables and correlates every traced agent run with
``application_id`` and ``trace_id`` in the PostgreSQL Audit Trail.
"""

from __future__ import annotations

import functools
import logging
import os
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Callable, Dict, Generator, Optional

from dotenv import load_dotenv
from langsmith import traceable
from langsmith.run_helpers import get_current_run_tree
from sqlalchemy.orm import Session

from src.services.audit_service import AuditService

load_dotenv()
logger = logging.getLogger("agentifi.observability")


@dataclass(frozen=True)
class LangSmithSettings:
    """Resolved LangSmith configuration."""

    tracing_enabled: bool
    api_key_configured: bool
    project_name: str
    endpoint: str


def configure_langsmith(
    *,
    project_name: Optional[str] = None,
    enable_tracing: Optional[bool] = None,
) -> LangSmithSettings:
    """Configure LangSmith environment variables safely without logging API keys."""
    if project_name:
        os.environ["LANGCHAIN_PROJECT"] = project_name
    elif not os.getenv("LANGCHAIN_PROJECT"):
        os.environ["LANGCHAIN_PROJECT"] = "AgentiFi"

    if enable_tracing is not None:
        os.environ["LANGCHAIN_TRACING_V2"] = "true" if enable_tracing else "false"
    elif not os.getenv("LANGCHAIN_TRACING_V2"):
        os.environ["LANGCHAIN_TRACING_V2"] = "true"

    api_key = os.getenv("LANGCHAIN_API_KEY", "").strip()
    tracing_flag = os.getenv("LANGCHAIN_TRACING_V2", "false").strip().lower() == "true"
    resolved_project = os.getenv("LANGCHAIN_PROJECT", "AgentiFi")
    endpoint = os.getenv("LANGCHAIN_ENDPOINT", "https://api.smith.langchain.com")

    # Disable remote upload automatically when tracing is requested without an API key
    # so offline/local runs never fail with auth errors.
    effective_tracing = tracing_flag and bool(api_key)
    if tracing_flag and not api_key:
        logger.warning(
            "LANGCHAIN_TRACING_V2=true but LANGCHAIN_API_KEY is empty; "
            "running with local trace_id correlation only."
        )

    return LangSmithSettings(
        tracing_enabled=effective_tracing,
        api_key_configured=bool(api_key),
        project_name=resolved_project,
        endpoint=endpoint,
    )


def generate_trace_id() -> str:
    """Return a correlation trace ID compatible with UUID/LangSmith run IDs."""
    run_tree = get_current_run_tree()
    if run_tree is not None and getattr(run_tree, "trace_id", None):
        return str(run_tree.trace_id)
    return str(uuid.uuid4())


def build_langgraph_run_config(
    *,
    application_id: str,
    trace_id: Optional[str] = None,
    agent_name: Optional[str] = None,
    extra_metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build a ``RunnableConfig`` dict for Person 2's LangGraph ``graph.invoke(..., config=...)``."""
    resolved_trace = trace_id or generate_trace_id()
    metadata: Dict[str, Any] = {
        "application_id": application_id,
        "trace_id": resolved_trace,
        "project": os.getenv("LANGCHAIN_PROJECT", "AgentiFi"),
    }
    if agent_name:
        metadata["agent_name"] = agent_name
    if extra_metadata:
        metadata.update(extra_metadata)

    tags = ["AgentiFi", f"app:{application_id}"]
    if agent_name:
        tags.append(f"agent:{agent_name}")

    return {
        "run_name": f"AgentiFi:{agent_name or 'LoanWorkflow'}:{application_id}",
        "tags": tags,
        "metadata": metadata,
        "configurable": {
            "application_id": application_id,
            "trace_id": resolved_trace,
        },
    }


@contextmanager
def trace_agent_execution(
    *,
    application_id: str,
    agent_name: str,
    trace_id: Optional[str] = None,
    db_session: Optional[Session] = None,
    audit_service: Optional[AuditService] = None,
    input_summary: Optional[Dict[str, Any]] = None,
) -> Generator[Dict[str, Any], None, None]:
    """Context manager correlating LangSmith execution metadata with AuditService."""
    configure_langsmith()
    resolved_trace = trace_id or generate_trace_id()
    auditor = audit_service or (AuditService(db_session) if db_session else None)
    context: Dict[str, Any] = {
        "application_id": application_id,
        "agent_name": agent_name,
        "trace_id": resolved_trace,
        "status": "RUNNING",
    }

    if auditor is not None:
        auditor.log_event(
            application_id=application_id,
            agent_name=agent_name,
            event_type="AGENT_EXECUTION_STARTED",
            execution_status="STARTED",
            explanation=f"Started {agent_name} execution.",
            input_summary=input_summary or {"application_id": application_id},
            trace_id=resolved_trace,
        )

    try:
        yield context
        context["status"] = "SUCCESS"
    except Exception as exc:
        context["status"] = "ERROR"
        context["error"] = str(exc)
        if auditor is not None:
            auditor.log_error(
                application_id=application_id,
                agent_name=agent_name,
                error=exc,
                input_summary=input_summary or {"application_id": application_id},
                trace_id=resolved_trace,
            )
        raise


def traced_langgraph_node(
    agent_name: str,
    *,
    audit_service_getter: Optional[Callable[[Dict[str, Any]], Optional[AuditService]]] = None,
) -> Callable[[Callable[..., Dict[str, Any]]], Callable[..., Dict[str, Any]]]:
    """Decorator wrapping a LangGraph node with LangSmith tracing and audit error correlation."""

    def decorator(node_fn: Callable[..., Dict[str, Any]]) -> Callable[..., Dict[str, Any]]:
        def _execute(state: Dict[str, Any], *args: Any, **kwargs: Any) -> Dict[str, Any]:
            app_id = str(state.get("application_id") or "UNASSIGNED")
            trace_id = state.get("trace_id") or generate_trace_id()
            auditor = audit_service_getter(state) if audit_service_getter else None

            with trace_agent_execution(
                application_id=app_id,
                agent_name=agent_name,
                trace_id=trace_id,
                audit_service=auditor,
                input_summary={"application_id": app_id},
            ):
                updated_state = dict(state)
                updated_state.setdefault("trace_id", trace_id)
                result = node_fn(updated_state, *args, **kwargs)
                if isinstance(result, dict) and "trace_id" not in result:
                    result["trace_id"] = trace_id
                return result

        traced_execute = traceable(name=agent_name, run_type="chain")(_execute)

        @functools.wraps(node_fn)
        def wrapper(state: Dict[str, Any], *args: Any, **kwargs: Any) -> Dict[str, Any]:
            settings = configure_langsmith()
            if settings.tracing_enabled:
                return traced_execute(state, *args, **kwargs)
            return _execute(state, *args, **kwargs)

        return wrapper

    return decorator
