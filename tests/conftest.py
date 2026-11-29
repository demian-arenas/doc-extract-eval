"""Shared pytest configuration.

The Hypothesis ``ci`` profile is derandomized so property tests are reproducible;
``make check`` and CI select it with ``--hypothesis-profile=ci``.
"""

import socket

import pytest
from hypothesis import settings

from evals.synth.package import GeneratedPackage, build_package
from evals.synth.splits import DevSplit, build_dev, scratch_specs

settings.register_profile("ci", derandomize=True, max_examples=200, deadline=None)


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--max-usd",
        default=None,
        help="spend cap (USD) for one `-m live` session; live tests refuse to run without it",
    )


HELD_OUT_SEED = "structure-v1"  # throwaway seed for held-out structure tests


@pytest.fixture(scope="session")
def dev_split() -> DevSplit:
    return build_dev()


@pytest.fixture(scope="session")
def held_out() -> dict[str, list[GeneratedPackage]]:
    """Three throwaway packages per held-out dialect E-H (never the sealed seeds)."""
    return {
        dialect: [build_package(spec) for spec in scratch_specs(HELD_OUT_SEED, [dialect], 3)]
        for dialect in ("E", "F", "G", "H")
    }


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail the test on any outbound connection attempt."""

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("a network connection was attempted")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
