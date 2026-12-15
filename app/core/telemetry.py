import json
import logging
import sys
from typing import Any


def configure_logging(level: int = logging.INFO) -> None:
    """Ensure application INFO flow logs are emitted under Uvicorn, Celery, and CLI runs."""
    app_logger = logging.getLogger("app")
    app_logger.setLevel(level)
    app_logger.propagate = True

    root_logger = logging.getLogger()
    if root_logger.handlers:
        app_logger.handlers.clear()
    elif not app_logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setLevel(level)
        handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s"))
        app_logger.addHandler(handler)


def sanitize_db_error(exc: Exception) -> dict[str, Any]:
    """Extract safe SQLSTATE and sanitized one-line diagnostic info without leaking data."""
    orig = getattr(exc, "orig", None)
    sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    raw = str(orig or exc).splitlines()[0] if str(orig or exc) else ""
    info: dict[str, Any] = {
        "error_type": type(exc).__name__,
        "sqlstate": sqlstate,
        "error_detail": raw[:240],
    }
    if sqlstate in {"42703", "42P01"} or "does not exist" in raw.lower():
        info["hint"] = "Database schema is out of date; run 'alembic upgrade head'"
    return info


def log_event(logger: logging.Logger, level: int, event: str, **attributes) -> None:
    """Emit one JSON log event. Callers must pass identifiers and metrics, never document text."""
    logger.log(level, json.dumps({"event": event, **attributes}, separators=(",", ":"), sort_keys=True))
