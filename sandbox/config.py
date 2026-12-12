"""Configuration loader for the sandbox collections service."""

from dataclasses import dataclass
from datetime import time
import os
from pathlib import Path
import yaml


BASE_DIR = Path(__file__).resolve().parent
REPO_ROOT = BASE_DIR.parent
DEFAULT_CONFIG_PATH = BASE_DIR / "config.yaml"


@dataclass(frozen=True)
class CallingWindowConfig:
    """Outbound calling restriction window settings."""

    timezone: str
    blocked_start: time
    blocked_end: time
    reason: str


@dataclass(frozen=True)
class SandboxConfig:
    """Complete configuration for the sandbox collections app."""

    calling_window: CallingWindowConfig
    log_file_path: Path
    log_level: str
    db_path: Path


def _parse_hhmm(value: str) -> time:
    hour_str, minute_str = value.strip().split(":", maxsplit=1)
    return time(hour=int(hour_str), minute=int(minute_str))


def _resolve_repo_path(raw_path: str) -> Path:
    candidate = Path(raw_path)
    if candidate.is_absolute():
        return candidate
    return REPO_ROOT / candidate


def load_config(config_path: Path | None = None) -> SandboxConfig:
    """Load sandbox configuration from YAML with optional environment overrides."""
    resolved_config_path = Path(
        os.environ.get("SANDBOX_CONFIG_PATH")
        or (str(config_path) if config_path else str(DEFAULT_CONFIG_PATH))
    )
    with resolved_config_path.open("r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)

    cw_raw = raw["calling_window"]
    calling_window = CallingWindowConfig(
        timezone=cw_raw["timezone"],
        blocked_start=_parse_hhmm(cw_raw["blocked_start"]),
        blocked_end=_parse_hhmm(cw_raw["blocked_end"]),
        reason=cw_raw["reason"],
    )

    log_override = os.environ.get("SANDBOX_LOG_PATH")
    log_file_path = (
        Path(log_override)
        if log_override
        else _resolve_repo_path(raw["logging"]["file_path"])
    )
    log_level = str(raw["logging"].get("level", "INFO")).upper()

    db_override = os.environ.get("SANDBOX_DB_PATH")
    db_path = (
        Path(db_override)
        if db_override
        else _resolve_repo_path(raw["database"]["path"])
    )

    return SandboxConfig(
        calling_window=calling_window,
        log_file_path=log_file_path,
        log_level=log_level,
        db_path=db_path,
    )
