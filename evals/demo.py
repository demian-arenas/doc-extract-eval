"""``python -m evals demo``: the offline end-to-end demo behind ``make demo``.

It runs with every socket connection refused, so a step that tried to reach a
provider would fail instead of spending money. It writes the first dev package
to a temporary directory and drives the ``dee`` CLI over it: ingestion, the
deterministic arm, the ``hybrid_verified`` arm replayed from the committed dev
cassette, and citation re-verification. It then replays all five arms over the
dev split and prints that frontier, checking it against the committed result.
"""

from __future__ import annotations

import os
import socket
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from doc_extract_eval import cli as dee
from evals.runner import report
from evals.runner.pricing import PRICING, load_pricing
from evals.runner.run import ARMS, RunSpec, default_cassette, run_eval
from evals.synth.package import build_package
from evals.synth.splits import dev_specs

MODEL = "gpt-6-luna"
# Removed so nothing in the demo could authenticate to a provider even if a socket opened.
CREDENTIALS = ("LLM_API_KEY", "LLM_BASE_URL", "OTEL_EXPORTER_OTLP_ENDPOINT")


class NetworkBlockedError(OSError):
    """Raised by every socket connection the demo attempts."""


@contextmanager
def offline() -> Iterator[None]:
    """Refuse every outbound connection and DNS lookup for the duration."""

    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise NetworkBlockedError("make demo is offline; a step tried to open a connection")

    patched: dict[tuple[object, str], Callable[..., Any]] = {
        (socket.socket, "connect"): socket.socket.connect,
        (socket.socket, "connect_ex"): socket.socket.connect_ex,
        (socket, "create_connection"): socket.create_connection,
        (socket, "getaddrinfo"): socket.getaddrinfo,
    }
    for (owner, name), _ in patched.items():
        setattr(owner, name, refuse)
    try:
        yield
    finally:
        for (owner, name), original in patched.items():
            setattr(owner, name, original)


def _step(title: str) -> None:
    print(f"\n==> {title}", flush=True)


def _dee(*argv: str) -> None:
    print("$ dee " + " ".join(Path(a).name if os.sep in a else a for a in argv), flush=True)
    code = dee.main(list(argv))
    if code != 0:
        raise SystemExit(f"demo: `dee {argv[0]}` exited {code}")


def _replay_env(root: Path) -> dict[str, str]:
    entry = load_pricing(root / PRICING, MODEL)
    return {
        "LLM_MODEL": MODEL,
        "LLM_REASONING_EFFORT": entry.reasoning_effort or "",
        "LLM_INPUT_COST_PER_1M": str(entry.pricing.input_per_1m),
        "LLM_CACHED_INPUT_COST_PER_1M": str(entry.pricing.cached_input_per_1m),
        "LLM_OUTPUT_COST_PER_1M": str(entry.pricing.output_per_1m),
        "LOG_LEVEL": "WARNING",
    }


def _cli_tour(root: Path, workdir: Path) -> None:
    generated = build_package(dev_specs()[0])
    documents = {generated.gold.documents[0]: generated.xlsx, **generated.model.text_bytes()}
    files = []
    for name, data in documents.items():
        path = workdir / name
        path.write_bytes(data)
        files.append(str(path))
    cassette = root / default_cassette(RunSpec(split="dev", arms=("hybrid",), model=MODEL))

    _step(f"Ingest one synthetic package: {', '.join(documents)}")
    _dee("ingest", *files)
    _step("Deterministic arm: rules only, abstain on ambiguity, zero LLM cost")
    _dee("extract", *files, "--arm", "deterministic", "--out", str(workdir / "deterministic.json"))
    _step(f"hybrid_verified arm: abstained units go to {MODEL}, replayed from the dev cassette")
    hybrid = str(workdir / "hybrid.json")
    _dee(
        "extract",
        *files,
        "--arm",
        "hybrid_verified",
        "--provider-mode",
        "replay",
        "--cassette",
        str(cassette),
        "--out",
        hybrid,
    )
    _step("Re-verify every emitted claim against the package")
    _dee("verify", hybrid, *files)


def _frontier(root: Path) -> None:
    spec = RunSpec(split="dev", arms=ARMS, model=MODEL)
    _step(f"Dev-split frontier: all {len(ARMS)} arms replayed over every dev package")
    replayed = run_eval(spec, root, provider_mode="replay")
    print(report.frontier([replayed]), end="")
    committed = {r.report_id: r for r in report.load_results(root).evals}.get(spec.report_id)
    if committed is None:
        print(f"demo: no committed result {spec.report_id} to compare with")
    elif committed.metrics != replayed.metrics:
        raise SystemExit(f"demo: replayed metrics differ from evals/results/{spec.report_id}.json")
    else:
        print(f"demo: matches the committed result {spec.report_id}")
    print(f"demo: recorded LLM cost {replayed.stamp.cost_usd} USD, replayed at $0 now")
    print(
        "demo: note — dev (dialects A–D) is in-distribution for the deterministic rules "
        "(held-out deterministic F1 drops to 0.31 on test and 0.00 on test_v2)"
    )


def run_demo(root: Path) -> int:
    started = time.perf_counter()
    for name in CREDENTIALS:
        os.environ.pop(name, None)
    os.environ.update(_replay_env(root))
    with offline(), tempfile.TemporaryDirectory(prefix="dee-demo-") as workdir:
        _cli_tour(root, Path(workdir))
        _frontier(root)
    print(f"\ndemo: done in {time.perf_counter() - started:.1f}s, offline, no API key")
    return 0
