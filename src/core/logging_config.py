"""Logging configuration loader for AgentiFi."""

from __future__ import annotations

import logging
import logging.config
import os
from pathlib import Path
from typing import Optional

import yaml


DEFAULT_LOG_CONFIG_PATH = Path("config/logging.yaml")


def setup_logging(config_path: Optional[str | Path] = None) -> None:
    """Initialize structured Python logging from YAML config with fallback."""
    resolved = Path(
        config_path or os.getenv("LOG_CONFIG_PATH") or DEFAULT_LOG_CONFIG_PATH
    )
    if resolved.exists():
        with resolved.open("r", encoding="utf-8") as fh:
            cfg = yaml.safe_load(fh)
        if isinstance(cfg, dict):
            logging.config.dictConfig(cfg)
            return

    level_name = os.getenv("LOG_LEVEL", "INFO").upper()
    logging.basicConfig(
        level=getattr(logging, level_name, logging.INFO),
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    )
