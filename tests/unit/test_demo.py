"""The demo's network tripwire refuses connections inside and restores them after."""

from __future__ import annotations

import socket

import pytest

from evals.demo import NetworkBlockedError, offline


def test_offline_refuses_connections_and_lookups_then_restores_them() -> None:
    connect = socket.socket.connect
    with offline():
        with pytest.raises(NetworkBlockedError):
            socket.create_connection(("192.0.2.1", 443), timeout=0.1)
        with pytest.raises(NetworkBlockedError):
            socket.getaddrinfo("provider.invalid", 443)
        with socket.socket() as sock, pytest.raises(NetworkBlockedError):
            sock.connect(("192.0.2.1", 443))
    assert socket.socket.connect is connect
