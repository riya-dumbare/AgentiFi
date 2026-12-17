"""SQLAlchemy database engine, session management, and pgvector setup."""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Any, Dict, Generator, Optional

from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from src.db.models import Base

load_dotenv()

_ENGINE_CACHE: Dict[str, Engine] = {}


def get_database_url(override_url: Optional[str] = None) -> str:
    """Resolve database URL from explicit override or environment variables."""
    if override_url:
        return override_url
    env_url = os.getenv("DATABASE_URL")
    if env_url:
        return env_url

    host = os.getenv("POSTGRES_HOST", "localhost")
    port = os.getenv("POSTGRES_PORT", "5432")
    db_name = os.getenv("POSTGRES_DB", "agentifi")
    user = os.getenv("POSTGRES_USER", "agentifi_user")
    password = os.getenv("POSTGRES_PASSWORD", "")
    auth = f"{user}:{password}@" if password else f"{user}@"
    return f"postgresql+psycopg://{auth}{host}:{port}/{db_name}"


def get_engine(database_url: Optional[str] = None, echo: bool = False) -> Engine:
    """Create or reuse a SQLAlchemy Engine for the given database URL."""
    url = get_database_url(database_url)
    cache_key = f"{url}|echo={echo}"
    if cache_key not in _ENGINE_CACHE:
        connect_args: Dict[str, Any] = {}
        if url.startswith("sqlite"):
            connect_args["check_same_thread"] = False
        _ENGINE_CACHE[cache_key] = create_engine(
            url,
            echo=echo,
            pool_pre_ping=True,
            future=True,
            connect_args=connect_args,
        )
    return _ENGINE_CACHE[cache_key]


def get_session_factory(
    database_url: Optional[str] = None,
    engine: Optional[Engine] = None,
) -> sessionmaker[Session]:
    """Return a configured sessionmaker bound to the target engine."""
    target_engine = engine or get_engine(database_url)
    return sessionmaker(
        bind=target_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        class_=Session,
    )


def get_db(database_url: Optional[str] = None) -> Generator[Session, None, None]:
    """FastAPI dependency yielding a SQLAlchemy session."""
    factory = get_session_factory(database_url=database_url)
    db = factory()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def session_scope(
    database_url: Optional[str] = None,
    engine: Optional[Engine] = None,
) -> Generator[Session, None, None]:
    """Transactional context manager for service-layer DB operations."""
    factory = get_session_factory(database_url=database_url, engine=engine)
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def ensure_pgvector_extension(engine: Engine) -> bool:
    """Enable pgvector extension when connected to PostgreSQL.

    Returns True if pgvector was verified/enabled, False on non-PostgreSQL backends.
    """
    if engine.dialect.name != "postgresql":
        return False
    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    return True


def init_db(
    database_url: Optional[str] = None,
    engine: Optional[Engine] = None,
    enable_pgvector: bool = True,
) -> Engine:
    """Initialize extensions (pgvector on PostgreSQL) and create all ORM tables."""
    target_engine = engine or get_engine(database_url)
    if enable_pgvector and target_engine.dialect.name == "postgresql":
        ensure_pgvector_extension(target_engine)
    Base.metadata.create_all(bind=target_engine)
    return target_engine


def check_database_health(
    database_url: Optional[str] = None,
    engine: Optional[Engine] = None,
) -> Dict[str, Any]:
    """Verify database connectivity and pgvector extension status."""
    target_engine = engine or get_engine(database_url)
    result: Dict[str, Any] = {
        "status": "unhealthy",
        "dialect": target_engine.dialect.name,
        "pgvector_enabled": False,
        "detail": "",
    }
    try:
        with target_engine.connect() as conn:
            conn.execute(text("SELECT 1"))
            if target_engine.dialect.name == "postgresql":
                ext = conn.execute(
                    text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
                ).scalar()
                result["pgvector_enabled"] = bool(ext)
            result["status"] = "healthy"
            result["detail"] = "Database connection verified"
    except Exception as exc:
        result["detail"] = str(exc)
    return result
