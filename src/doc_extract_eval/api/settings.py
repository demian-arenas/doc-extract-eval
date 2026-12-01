"""Service configuration from the environment (SPEC §8).

``PROVIDER_MODE`` is server configuration only: no request can change it, so a
client can never trigger live spend. Keys are read only from the environment,
kept out of ``repr``, and never placed in messages: `Settings.summary` reports
only whether a key is set.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Final, Literal, cast, get_args

from doc_extract_eval.domain.models import Arm
from doc_extract_eval.ingestion import IngestionLimits
from doc_extract_eval.llm.budget import Pricing
from doc_extract_eval.llm.client import DEFAULT_MAX_OUTPUT_TOKENS, PricingRequiredError

ProviderMode = Literal["deterministic", "replay", "live"]
ReasoningFormat = Literal["openai", "openrouter"]
ARMS: Final[tuple[Arm, ...]] = (
    "deterministic",
    "llm_only",
    "llm_only_verified",
    "hybrid",
    "hybrid_verified",
    "hybrid_chunked",
    "hybrid_chunked_verified",
)
DEFAULT_MAX_USD_PER_RUN: Final = Decimal("0.25")
DEFAULT_MAX_CONCURRENT_EXTRACTIONS: Final = 4
DEFAULT_UPLOAD_READ_TIMEOUT_S: Final = 15.0
# Service endpoints materialize full DocumentIR (~2.0 KiB/cell in 100k-ingest); cap below the
# 1M streaming-scan limit so MAX_CONCURRENT_EXTRACTIONS concurrent uploads stay bounded in RAM.
DEFAULT_SERVICE_MAX_CELLS: Final = 200_000
PRICE_VARIABLES: Final = (
    "LLM_INPUT_COST_PER_1M",
    "LLM_CACHED_INPUT_COST_PER_1M",
    "LLM_OUTPUT_COST_PER_1M",
)


class ConfigError(ValueError):
    """The environment does not describe a runnable service; names variables, never values."""

    code: Final = "config.invalid"

    def __init__(self, message: str) -> None:
        super().__init__(f"{self.code}: {message}")


def _decimal(name: str, text: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise ConfigError(f"{name} must be a decimal amount") from None
    if not value.is_finite() or value < 0:
        raise ConfigError(f"{name} must be a finite non-negative amount")
    return value


def _optional(env: Mapping[str, str], name: str) -> str | None:
    value = env.get(name, "").strip()
    return value or None


def _is_ascii_uint(text: str) -> bool:
    """ASCII digits only: ``str.isdigit`` also accepts "²", which ``int`` then rejects."""
    return text.isascii() and text.isdigit()


@dataclass(frozen=True)
class Settings:
    provider_mode: ProviderMode = "deterministic"
    cassette_path: Path | None = None
    runs_dir: Path = Path(".runs")
    llm_base_url: str | None = None
    llm_api_key: str | None = field(default=None, repr=False)
    llm_model: str | None = None
    llm_provider_model: str | None = None
    llm_reasoning_effort: str | None = None
    llm_reasoning_format: ReasoningFormat = "openai"
    llm_max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS
    pricing: Pricing | None = None
    max_usd_per_run: Decimal = DEFAULT_MAX_USD_PER_RUN
    otel_service_name: str = "doc-extract-eval"
    otel_exporter_otlp_endpoint: str | None = None
    otel_traces_exporter: str | None = None
    log_level: str = "INFO"
    max_concurrent_extractions: int = DEFAULT_MAX_CONCURRENT_EXTRACTIONS
    upload_read_timeout_s: float = DEFAULT_UPLOAD_READ_TIMEOUT_S
    limits: IngestionLimits = field(
        default_factory=lambda: IngestionLimits(max_cells=DEFAULT_SERVICE_MAX_CELLS)
    )

    def __post_init__(self) -> None:
        if self.provider_mode not in get_args(ProviderMode):
            raise ConfigError("PROVIDER_MODE must be deterministic, replay, or live")
        if self.llm_reasoning_format not in get_args(ReasoningFormat):
            raise ConfigError("LLM_REASONING_FORMAT must be openai or openrouter")
        if not self.max_usd_per_run.is_finite() or self.max_usd_per_run < 0:
            raise ConfigError("MAX_USD_PER_RUN must be a finite non-negative amount")
        if self.llm_max_output_tokens < 1:
            raise ConfigError("LLM_MAX_OUTPUT_TOKENS must be a positive integer")
        if self.max_concurrent_extractions < 1:
            raise ConfigError("MAX_CONCURRENT_EXTRACTIONS must be a positive integer")
        if not (self.upload_read_timeout_s > 0 and self.upload_read_timeout_s < float("inf")):
            raise ConfigError("UPLOAD_READ_TIMEOUT_S must be a positive finite number")
        if self.log_level.upper() not in logging.getLevelNamesMapping():
            raise ConfigError("LOG_LEVEL must be a logging level name such as INFO")
        if self.provider_mode == "deterministic":
            return
        if self.llm_model is None:
            raise ConfigError(f"PROVIDER_MODE={self.provider_mode} needs LLM_MODEL")
        if self.pricing is None or self.pricing.model != self.llm_model:
            raise PricingRequiredError(self.llm_model)
        if self.provider_mode == "replay":
            if self.cassette_path is None:
                raise ConfigError("PROVIDER_MODE=replay needs CASSETTE_PATH")
            if not self.cassette_path.is_file():
                raise ConfigError("CASSETTE_PATH does not name a cassette file")
        if self.provider_mode == "live" and self.llm_base_url is None:
            raise ConfigError("PROVIDER_MODE=live needs LLM_BASE_URL")

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Settings:
        model = _optional(env, "LLM_MODEL")
        prices = [_optional(env, name) for name in PRICE_VARIABLES]
        pricing = None
        if any(prices):
            if not all(prices):
                raise ConfigError(f"set all of {', '.join(PRICE_VARIABLES)}, or none")
            if model is None:
                raise ConfigError("service prices need LLM_MODEL")
            values = [
                _decimal(n, cast(str, p)) for n, p in zip(PRICE_VARIABLES, prices, strict=True)
            ]
            pricing = Pricing(model, *values)
        tokens = _optional(env, "LLM_MAX_OUTPUT_TOKENS")
        if tokens is not None and not _is_ascii_uint(tokens):
            raise ConfigError("LLM_MAX_OUTPUT_TOKENS must be a positive integer")
        conc = _optional(env, "MAX_CONCURRENT_EXTRACTIONS")
        if conc is not None and not _is_ascii_uint(conc):
            raise ConfigError("MAX_CONCURRENT_EXTRACTIONS must be a positive integer")
        upload_timeout_raw = _optional(env, "UPLOAD_READ_TIMEOUT_S")
        upload_timeout = DEFAULT_UPLOAD_READ_TIMEOUT_S
        if upload_timeout_raw is not None:
            try:
                upload_timeout = float(upload_timeout_raw)
            except ValueError:
                raise ConfigError(
                    "UPLOAD_READ_TIMEOUT_S must be a positive finite number"
                ) from None
        cap = _optional(env, "MAX_USD_PER_RUN")
        cassette = _optional(env, "CASSETTE_PATH")
        max_cells_raw = _optional(env, "INGESTION_MAX_CELLS")
        if max_cells_raw is not None and (
            not _is_ascii_uint(max_cells_raw) or int(max_cells_raw) < 1
        ):
            raise ConfigError("INGESTION_MAX_CELLS must be a positive integer")
        max_cells = DEFAULT_SERVICE_MAX_CELLS if max_cells_raw is None else int(max_cells_raw)
        return cls(
            provider_mode=cast(ProviderMode, _optional(env, "PROVIDER_MODE") or "deterministic"),
            cassette_path=None if cassette is None else Path(cassette),
            runs_dir=Path(_optional(env, "RUNS_DIR") or ".runs"),
            llm_base_url=_optional(env, "LLM_BASE_URL"),
            llm_api_key=_optional(env, "LLM_API_KEY"),
            llm_model=model,
            llm_provider_model=_optional(env, "LLM_PROVIDER_MODEL"),
            llm_reasoning_effort=_optional(env, "LLM_REASONING_EFFORT"),
            llm_reasoning_format=cast(
                ReasoningFormat, _optional(env, "LLM_REASONING_FORMAT") or "openai"
            ),
            llm_max_output_tokens=DEFAULT_MAX_OUTPUT_TOKENS if tokens is None else int(tokens),
            pricing=pricing,
            max_usd_per_run=(
                DEFAULT_MAX_USD_PER_RUN if cap is None else _decimal("MAX_USD_PER_RUN", cap)
            ),
            otel_service_name=_optional(env, "OTEL_SERVICE_NAME") or "doc-extract-eval",
            otel_exporter_otlp_endpoint=_optional(env, "OTEL_EXPORTER_OTLP_ENDPOINT"),
            otel_traces_exporter=_optional(env, "OTEL_TRACES_EXPORTER"),
            log_level=_optional(env, "LOG_LEVEL") or "INFO",
            max_concurrent_extractions=(
                DEFAULT_MAX_CONCURRENT_EXTRACTIONS if conc is None else int(conc)
            ),
            upload_read_timeout_s=upload_timeout,
            limits=IngestionLimits(max_cells=max_cells),
        )

    @property
    def arms(self) -> tuple[Arm, ...]:
        """The arms this provider mode can run: LLM arms need replay or live."""
        return ("deterministic",) if self.provider_mode == "deterministic" else ARMS

    def summary(self) -> dict[str, object]:
        """The configuration as safe to log: the key is reported only as set or unset."""
        return {
            "provider_mode": self.provider_mode,
            "cassette_path": None if self.cassette_path is None else str(self.cassette_path),
            "runs_dir": str(self.runs_dir),
            "llm_base_url": self.llm_base_url,
            "llm_api_key": "set" if self.llm_api_key else "unset",
            "llm_model": self.llm_model,
            "llm_provider_model": self.llm_provider_model,
            "llm_reasoning_effort": self.llm_reasoning_effort,
            "llm_reasoning_format": self.llm_reasoning_format,
            "llm_max_output_tokens": self.llm_max_output_tokens,
            "pricing_sha": None if self.pricing is None else self.pricing.sha,
            "max_usd_per_run": str(self.max_usd_per_run),
            "otel_exporter_otlp_endpoint": self.otel_exporter_otlp_endpoint,
            "otel_traces_exporter": self.otel_traces_exporter,
            "log_level": self.log_level,
            "max_concurrent_extractions": self.max_concurrent_extractions,
            "upload_read_timeout_s": self.upload_read_timeout_s,
            "limits_sha": self.limits.limits_sha,
        }
