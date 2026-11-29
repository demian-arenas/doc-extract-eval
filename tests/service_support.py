"""Shared fixtures for the service surface: a dev package, settings per mode, ASGI calls.

The replay settings use the committed dev cassette and the M1 entry of
`evals/pricing.toml`, exactly as `python -m evals run` replays it, so every
replayed request hits a recorded response and nothing reaches the network.
"""

from __future__ import annotations

import asyncio
import gzip
import io
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI

from doc_extract_eval.api.settings import Settings
from evals.runner.pricing import PRICING, load_pricing
from evals.synth.package import build_package
from evals.synth.splits import dev_specs
from tests.git_support import ROOT

MODEL = "gpt-6-luna"
CASSETTE = ROOT / "evals" / "cassettes" / "synthetic" / f"dev__{MODEL}.jsonl.gz"
XLSX_CT = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
# A credential-shaped sentinel that the secret scan does not mistake for a real key.
API_KEY = "fixture-credential-never-logged-0123456789"


def dev_package() -> dict[str, bytes]:
    """The first dev package (a workbook and two addenda), written by the generator."""
    generated = build_package(dev_specs()[0])
    return {generated.gold.documents[0]: generated.xlsx, **generated.model.text_bytes()}


def deterministic_settings(runs: Path, **changes: Any) -> Settings:
    return Settings(runs_dir=runs, **changes)


def replay_settings(runs: Path, cassette: Path = CASSETTE, **changes: Any) -> Settings:
    entry = load_pricing(ROOT / PRICING, MODEL)
    return Settings(
        provider_mode="replay",
        cassette_path=cassette,
        runs_dir=runs,
        llm_model=MODEL,
        llm_reasoning_effort=entry.reasoning_effort,
        pricing=entry.pricing,
        **changes,
    )


def live_settings(runs: Path) -> Settings:
    entry = load_pricing(ROOT / PRICING, MODEL)
    return Settings(
        provider_mode="live",
        runs_dir=runs,
        llm_base_url="https://provider.invalid/v1",
        llm_api_key=API_KEY,
        llm_model=MODEL,
        llm_reasoning_effort=entry.reasoning_effort,
        pricing=entry.pricing,
    )


def empty_cassette(path: Path) -> Path:
    path.write_bytes(gzip.compress(b"", mtime=0))
    return path


def uploads(files: Mapping[str, bytes]) -> list[tuple[str, tuple[str, bytes, str]]]:
    def media(name: str) -> str:
        return XLSX_CT if name.endswith(".xlsx") else "text/plain"

    return [("files", (name, data, media(name))) for name, data in files.items()]


def call(app: FastAPI, method: str, url: str, **kwargs: Any) -> httpx.Response:
    """One request through `httpx.ASGITransport`: in process, no sockets."""

    async def send() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://dee.test") as client:
            return await client.request(method, url, **kwargs)

    return asyncio.run(send())


def without_member(data: bytes, name: str) -> bytes:
    """A copy of a ZIP package with one member left out."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(out, "w") as target:
        for info in source.infolist():
            if info.filename != name:
                target.writestr(info, source.read(info))
    return out.getvalue()
