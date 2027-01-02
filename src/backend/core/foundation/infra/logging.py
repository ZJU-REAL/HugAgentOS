"""Structured logging configuration for HugAgentOS (JSON in prod, colored console in dev)."""

import logging
import os
import sys
import tempfile
import uuid
from contextvars import ContextVar
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

import structlog
from core.foundation.config.settings import settings
from core.foundation.infra.log_redaction import protect_log_sinks
from core.foundation.infra.text.data_masking import mask_log_data
from structlog.types import EventDict, Processor

trace_id_var: ContextVar[str] = ContextVar("trace_id", default="")
user_id_var: ContextVar[str] = ContextVar("user_id", default="")
chat_id_var: ContextVar[str] = ContextVar("chat_id", default="")
run_id_var: ContextVar[str] = ContextVar("run_id", default="")

_QUIET_ACCESS_LOG = "__quiet_access_log__"
_SENSITIVE_LOG_KEYS = (
    "password",
    "token",
    "secret",
    "api_key",
    "access_key",
    "secret_key",
    "authorization",
)


def quiet_access_log(endpoint):
    """Mark a high-frequency polling endpoint to omit per-request access logs."""
    setattr(endpoint, _QUIET_ACCESS_LOG, True)
    return endpoint


def is_quiet_access_log(endpoint) -> bool:
    return bool(getattr(endpoint, _QUIET_ACCESS_LOG, False))


def generate_trace_id() -> str:
    return str(uuid.uuid4())


def add_trace_id(logger: Any, method_name: str, event_dict: EventDict) -> EventDict:
    if trace_id := trace_id_var.get():
        event_dict["trace_id"] = trace_id
    return event_dict


def add_user_context(logger: Any, method_name: str, event_dict: EventDict) -> EventDict:
    for key, var in (("user_id", user_id_var), ("chat_id", chat_id_var), ("run_id", run_id_var)):
        if value := var.get():
            event_dict.setdefault(key, value)
    return event_dict


def add_service_info(logger: Any, method_name: str, event_dict: EventDict) -> EventDict:
    event_dict["service"] = "hugagent"
    return event_dict


def drop_color_message_key(logger: Any, method_name: str, event_dict: EventDict) -> EventDict:
    event_dict.pop("color_message", None)
    return event_dict


def mask_sensitive_fields(logger: Any, method_name: str, event_dict: EventDict) -> EventDict:
    if isinstance(event := event_dict.get("event"), str) and event:
        event_dict["event"] = mask_log_data(event)
    for key in _SENSITIVE_LOG_KEYS:
        if key in event_dict:
            event_dict[key] = "***"
    for key, value in list(event_dict.items()):
        if isinstance(value, dict) or (isinstance(value, str) and len(value) > 20):
            event_dict[key] = mask_log_data(value)
    return event_dict


def get_log_level() -> int:
    return getattr(logging, settings.server.log_level, logging.INFO)


def _resolve_writable_log_path(configured_path: str) -> Path:
    candidates = [
        Path(configured_path),
        Path(__file__).resolve().parents[5] / "logs" / "backend.log",
        Path(tempfile.gettempdir()) / "hugagent" / "backend.log",
    ]
    for path in candidates:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            if os.access(path.parent, os.W_OK):
                return path
        except OSError:
            continue
    return candidates[-1]


def _build_log_handlers(log_level: int) -> list[logging.Handler]:
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if os.getenv("LOG_TO_FILE", "").strip().lower() not in {"1", "true", "yes", "y", "on"}:
        return handlers
    max_bytes = (
        settings.server.log_file_max_bytes
        if settings.server.log_file_max_bytes > 0
        else 10 * 1024 * 1024
    )
    backup_count = (
        settings.server.log_file_backup_count if settings.server.log_file_backup_count >= 0 else 5
    )
    try:
        fh = RotatingFileHandler(
            filename=str(_resolve_writable_log_path(settings.server.log_file_path)),
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
        )
        fh.setLevel(log_level)
        handlers.append(fh)
    except Exception as exc:
        print(f"[logging] failed to configure file handler: {exc}", file=sys.stderr)
    return handlers


def is_production() -> bool:
    return settings.server.is_prod


def setup_logging() -> None:
    log_level = get_log_level()
    handlers = _build_log_handlers(log_level)
    shared: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        add_trace_id,
        add_user_context,
        add_service_info,
        mask_sensitive_fields,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
    ]
    tail = (
        [
            drop_color_message_key,
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ]
        if is_production()
        else [structlog.processors.format_exc_info, structlog.dev.ConsoleRenderer(colors=True)]
    )
    structlog.configure(
        processors=shared + tail,
        wrapper_class=structlog.stdlib.BoundLogger,
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )
    logging.basicConfig(format="%(message)s", handlers=handlers, level=log_level, force=True)
    protect_log_sinks(handlers)


def get_logger(name: str = None) -> Any:
    return structlog.get_logger(name)


class LogContext:
    """Context manager for setting logging context variables."""

    def __init__(self, trace_id: str = None, user_id: str = None, chat_id: str = None):
        self.trace_id, self.user_id, self.chat_id = trace_id, user_id, chat_id
        self._tokens: list[tuple[ContextVar[str], Any]] = []

    def __enter__(self):
        for var, val in (
            (trace_id_var, self.trace_id),
            (user_id_var, self.user_id),
            (chat_id_var, self.chat_id),
        ):
            if val:
                self._tokens.append((var, var.set(val)))
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        for var, tok in self._tokens:
            var.reset(tok)
        self._tokens.clear()


setup_logging()
