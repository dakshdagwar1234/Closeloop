"""Structured JSON-lines logging for the sandbox collections service."""

from datetime import datetime, timezone
import json
import logging
from pathlib import Path
from typing import Any


_STANDARD_RECORD_ATTRS = frozenset(logging.LogRecord("", 0, "", 0, "", (), None).__dict__.keys())


class JsonLineFormatter(logging.Formatter):
    """Formats log records as single-line JSON objects."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key, value in record.__dict__.items():
            if key not in _STANDARD_RECORD_ATTRS and not key.startswith("_"):
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def get_logger(log_file_path: Path, level: str = "INFO") -> logging.Logger:
    """Return a logger configured to emit JSON lines to log_file_path."""
    log_file_path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("sandbox.collections")
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    logger.propagate = False

    resolved_target = str(log_file_path.resolve())
    for handler in list(logger.handlers):
        if isinstance(handler, logging.FileHandler) and handler.baseFilename == resolved_target:
            return logger
        logger.removeHandler(handler)
        handler.close()

    file_handler = logging.FileHandler(resolved_target, encoding="utf-8")
    file_handler.setFormatter(JsonLineFormatter())
    logger.addHandler(file_handler)
    return logger
