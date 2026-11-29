"""OpenTelemetry setup, manual spans, and JSON logs (SPEC §7.4)."""

from .logs import LOGGER, configure_logging
from .tracing import (
    RunSpans,
    TelemetryConfigError,
    TracedLlmClient,
    build_tracer_provider,
    error_code,
    tracer_of,
)

__all__ = [
    "LOGGER",
    "RunSpans",
    "TelemetryConfigError",
    "TracedLlmClient",
    "build_tracer_provider",
    "configure_logging",
    "error_code",
    "tracer_of",
]
