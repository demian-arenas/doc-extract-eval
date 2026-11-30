"""Peak RSS and wall time of one fresh child process (SPEC §4.2).

The child's resource usage comes from ``os.wait4`` on that child alone, never
from ``RUSAGE_CHILDREN``, which accumulates the maximum over every child the
parent has reaped. ``ru_maxrss`` is in bytes on macOS and in KiB on Linux;
`RSS_UNIT` converts it explicitly, and `tests/integration` verifies the unit
against a child that touches a known number of bytes.

The parent polls ``wait4(WNOHANG)`` instead of blocking, so a timeout or RSS
cap can kill the child while it is still unreaped: its PID cannot have been
recycled.
"""

from __future__ import annotations

import importlib
import os
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

RSS_UNIT = 1 if sys.platform == "darwin" else 1024
POLL_S = 0.001
CAP_CHECK_EVERY = 50  # polls between RSS-cap checks


def _rss(process: Any) -> int:
    try:
        return int(process.memory_info().rss)
    except Exception:  # the child exited between two polls
        return 0


@dataclass(frozen=True)
class ChildRun:
    returncode: int
    stdout: str
    stderr: str
    peak_rss_bytes: int
    process_ns: int  # spawn to reap, measured by the parent
    killed: str | None  # "timeout" or "rss_cap" when the parent killed the child


def run_child(argv: Sequence[str], timeout_s: float, rss_cap_bytes: int | None = None) -> ChildRun:
    """Run ``argv`` to completion (or until killed) and return its exit, output, and peak RSS.

    ``rss_cap_bytes`` needs ``psutil`` (the ``bench`` dependency group).
    """
    process_info = importlib.import_module("psutil").Process if rss_cap_bytes else None
    with (
        open(os.devnull, "rb") as devnull,
        tempfile.TemporaryFile() as out,
        tempfile.TemporaryFile() as err,
    ):
        start = time.perf_counter_ns()
        child: subprocess.Popen[bytes] | None = None
        if sys.platform == "linux":
            # Linux fork() copies the parent's hiwater_rss into the child's ru_maxrss even
            # after execve(); posix_spawn uses vfork/clone so wait4 measures only the child.
            child_pid = os.posix_spawn(
                argv[0],
                list(argv),
                os.environ,
                file_actions=[
                    (os.POSIX_SPAWN_DUP2, devnull.fileno(), 0),
                    (os.POSIX_SPAWN_DUP2, out.fileno(), 1),
                    (os.POSIX_SPAWN_DUP2, err.fileno(), 2),
                ],
            )
        else:
            child = subprocess.Popen(argv, stdin=devnull, stdout=out, stderr=err)
            child_pid = child.pid
        deadline = start + int(timeout_s * 1e9)
        watched = process_info(child_pid) if process_info is not None else None
        killed: str | None = None
        polls = 0
        while True:
            pid, status, usage = os.wait4(child_pid, os.WNOHANG)
            if pid:
                break
            polls += 1
            if killed is None:
                if time.perf_counter_ns() > deadline:
                    killed = "timeout"
                elif (
                    watched is not None
                    and polls % CAP_CHECK_EVERY == 0
                    and _rss(watched) > (rss_cap_bytes or 0)
                ):
                    killed = "rss_cap"
                if killed is not None:
                    os.kill(child_pid, signal.SIGKILL)  # still unreaped, so still our child
            time.sleep(POLL_S)
        elapsed = time.perf_counter_ns() - start
        returncode = os.waitstatus_to_exitcode(status)
        if child is not None:
            child.returncode = returncode  # reaped here, not by Popen
        out.seek(0)
        err.seek(0)
        return ChildRun(
            returncode=returncode,
            stdout=out.read().decode("utf-8", "replace"),
            stderr=err.read().decode("utf-8", "replace"),
            peak_rss_bytes=usage.ru_maxrss * RSS_UNIT,
            process_ns=elapsed,
            killed=killed,
        )
