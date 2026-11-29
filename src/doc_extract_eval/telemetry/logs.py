"""JSON-lines logging with ``run_id`` and ``trace_id`` (SPEC §7.4).

Only the fields in `FIELDS` leave a log record, so a call site cannot leak
document content or a credential through an ``extra`` it did not mean to log.
Exceptions are reduced to their error code; tracebacks are never written.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Final, TextIO

from opentelemetry import trace

from .tracing import error_code

LOGGER: Final = "doc_extract_eval"
FIELDS: Final = (
    "event",
    "run_id",
    "arm",
    "provider_mode",
    "status",
    "code",
    "http_status",
    "cost_usd",
    "items",
    "config",
    "host",
    "port",
)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        context = trace.get_current_span().get_span_context()
        line: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "run_id": None,
            "trace_id": format(context.trace_id, "032x") if context.is_valid else None,
        }
        for name in FIELDS:
            if name in record.__dict__:
                line[name] = record.__dict__[name]
        if record.exc_info and record.exc_info[1] is not None:
            line["error.type"] = error_code(record.exc_info[1])
        return json.dumps(line, sort_keys=True, default=str, ensure_ascii=False)


def configure_logging(level: str = "INFO", stream: TextIO | None = None) -> logging.Logger:
    """Send the package's records as JSON lines to ``stream`` (stderr by default)."""
    logger = logging.getLogger(LOGGER)
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(JsonFormatter())
    logger.handlers = [handler]
    logger.setLevel(level.upper())
    logger.propagate = False
    return logger
