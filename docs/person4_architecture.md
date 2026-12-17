# AgentiFi — Person 4 Architecture & Integration Guide

This document describes the Person 4 modules implemented for **AgentiFi**:
Compliance Arbitration, Decision Governance, Sanction Letter PDF Generation,
Tamper-Evident Audit Trail Management, PostgreSQL + `pgvector` Infrastructure,
LangSmith Observability, and Deployment Configuration.

---

## 1. Compliance Agent (`src/agents/compliance_agent.py`)

- **Policy source**: `config/compliance_rules.yaml` (override via `COMPLIANCE_RULES_PATH`).
- **Inputs**:
  - Normalized applicant & loan request (`ApplicantInfo`)
  - Document Verification output (`DocumentVerificationResult`)
  - Credit Risk output (`CreditRiskResult`)
  - Fraud Investigation output (`FraudInvestigationResult`)
- **Evaluated checks**:
  1. Missing mandatory information (`mandatory_fields`)
  2. Applicant age bounds (`applicant.min_age`, `applicant.max_age`)
  3. Minimum monthly income (`applicant.min_monthly_income`)
  4. Document verification status & mandatory document checklist
  5. Fraud risk thresholds (`fraud_risk.review_fraud_score`, `fraud_risk.max_fraud_score`)
  6. Credit risk & credit score thresholds (`applicant.min_credit_score`, `credit_risk.*`)
  7. Fixed Obligation to Income Ratio:
     $$\text{FOIR} = \frac{\text{Existing EMI} + \text{Proposed EMI}}{\text{Monthly Income}} \times 100$$
- **Output (`ComplianceResult`)**:
  - `compliance_status`: `PASS` | `FAIL` | `NEEDS_REVIEW`
  - `recommendation`, `passed_rules`, `failed_rules`, `warnings`, `explanation`
  - **Non-overridable policy**: Any mandatory rule failure forces `compliance_status = "FAIL"` and `mandatory_failure = True`, regardless of credit score.

---

## 2. Decision Agent (`src/agents/decision_agent.py`)

- **Policy source**: `config/decision_policy.yaml` (override via `DECISION_POLICY_PATH`).
- **Supported AI recommendations**:
  - `APPROVED` (non-binding until authorized human sign-off)
  - `REJECTED` (mandatory compliance failure, failed documents, or critical fraud/credit risk)
  - `PENDING_DOCUMENTS` (missing or pending mandatory documents)
  - `MANUAL_REVIEW` (elevated fraud/credit risk, borderline FOIR, or document discrepancies)
- **Human-in-the-loop separation**:
  - `recommend()` always returns `is_binding = False` and `final_decision = None`.
  - `apply_human_authorization()` validates authorized reviewer roles (`human_authorization.authorized_roles`) and blocks overrides when `mandatory_failure` is `True`.

---

## 3. Sanction Letter PDF Generation (`src/services/pdf_generator.py`, `src/services/sanction_service.py`)

- Built with **ReportLab** (`SimpleDocTemplate`, styled facility summary table, terms & conditions, authorized reviewer sign-off).
- **Authorization gate**: `SanctionService.generate_sanction_letter()` raises `SanctionAuthorizationError` unless `decision.is_binding is True`, `decision.final_decision == "APPROVED"`, `decision.human_authorization` is present, and `compliance.mandatory_failure is False`.
- **Security**:
  - Stored privately in `SANCTION_OUTPUT_DIR` (default `data/sanctions`, excluded from Git).
  - Non-guessable filenames (`sanction_<app_id>_<24-hex-token>.pdf`) with SHA-256 checksums persisted in `sanction_letters`.

---

## 4. Database Infrastructure (`src/db/session.py`, `src/db/models.py`, `alembic/`)

- **PostgreSQL + pgvector**:
  - `ensure_pgvector_extension()` executes `CREATE EXTENSION IF NOT EXISTS vector`.
  - Alembic initial migration (`alembic/versions/0001_initial_schema.py`) provisions `vector` extension and all 7 tables:
    - `applicants`
    - `loan_applications`
    - `agent_results`
    - `compliance_results`
    - `loan_decisions`
    - `sanction_letters`
    - `audit_logs`
  - Uses PostgreSQL `JSONB` (with portable `JSON` fallback for SQLite unit tests).
- **Coordination with Person 2 (Document Embeddings & RAG)**:
  - Person 2 should create `document_embeddings` referencing `loan_applications.application_id` (`VARCHAR(64)`) and `pgvector.sqlalchemy.Vector(<dim>)`. Person 4 provisions the `vector` extension without duplicating RAG logic.

---

## 5. Audit Trail Service (`src/services/audit_service.py`)

- Records every agent execution, error, decision recommendation, human authorization, and sanction generation event in `audit_logs`.
- **Privacy / PII protection**: `sanitize_payload()` automatically redacts keys and patterns for passwords, API keys, tokens, bank account numbers, PANs, and identity document numbers.
- **Tamper-evident hash chain**: Each record stores `sequence_number`, `previous_hash`, and `record_hash` (SHA-256 over canonical JSON). `verify_chain_integrity(application_id)` detects tampering or missing rows.
- **Access control**: `AuditAccessContext` restricts read access to authorized roles (`ADMIN`, `AUDITOR`, `COMPLIANCE_OFFICER`, `UNDERWRITER`, `SYSTEM`).

---

## 6. LangSmith Observability (`src/observability/langsmith_config.py`)

- Configured via environment variables:
  - `LANGCHAIN_TRACING_V2=true`
  - `LANGCHAIN_API_KEY=<your-key>`
  - `LANGCHAIN_PROJECT=AgentiFi`
- Helpers for Person 2's LangGraph workflow:
  - `build_langgraph_run_config(application_id=..., trace_id=...)` attaches `application_id`, `trace_id`, and tags to `graph.invoke(state, config=...)`.
  - `traced_langgraph_node(agent_name)` and `trace_agent_execution(...)` correlate LangSmith runs with `AuditService` logs via `trace_id`.

---

## 7. Integration Guide for Persons 2 & 3

- **Shared state**: `src/core/agent_contracts.py` defines `AgentState` (`TypedDict`) and `ApplicantInfo.from_payload()` supporting both `src/core/schemas.py` and the frontend's `snake_case` payload (`monthly_income`, `loan_amount_requested`, `loan_purpose`, `employment_type`).
- **LangGraph nodes**: Person 2 can add `run_compliance_node` (`src/agents/compliance_agent.py`) and `run_decision_node` (`src/agents/decision_agent.py`) directly into the graph.
- **FastAPI integration**: Person 2 can mount `src/routes/person4_routes.py` into `src/api.py`:
  ```python
  from src.routes.person4_routes import router as person4_router
  app.include_router(person4_router)
  ```
  This exposes `POST /loan/process`, `POST /loan/{application_id}/authorize`, `GET /loan/{application_id}/decision`, `GET /loan/{application_id}/audit`, `GET /loan/{application_id}/sanction-letter`, and `GET /health` without modifying existing endpoints.

---

## 8. Environment Setup & Running Tests

1. Copy environment template and configure credentials:
   ```bash
   cp .env.example .env
   ```
2. Start PostgreSQL + pgvector (optional for unit tests, required for Postgres runs):
   ```bash
   docker compose up -d postgres
   alembic upgrade head
   ```
3. Run the unit test suite:
   ```bash
   pytest -v
   ```
