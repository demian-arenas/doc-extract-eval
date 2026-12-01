"""The filesystem run store (SPEC §7.3).

Runs live at ``RUNS_DIR/<run_id>.json``. The ``run_id`` is the content address
of (semantic hash, `RunConfig`), so content addressing is the idempotency
mechanism: there is no database and no ``Idempotency-Key``. Writes go to a
temporary file in the same directory and land with ``os.replace``, so a reader
never sees a partial run. A per-``run_id`` in-process lock makes concurrent
identical requests compute the run once.
"""

from __future__ import annotations

import os
import re
import tempfile
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Final

from doc_extract_eval.domain.models import ExtractionRun

RUN_ID: Final = re.compile(r"run_[0-9a-f]{32}")


class RunNotFoundError(LookupError):
    """No stored run has this ID; a malformed ID is never resolved to a path."""

    code: Final = "run.not_found"
    http_status: Final = 404

    def __init__(self, run_id: str) -> None:
        shown = run_id if RUN_ID.fullmatch(run_id) else "a malformed run_id"
        super().__init__(f"{self.code}: no stored run for {shown}")


class _Locks:
    """One lock per key, dropped when its last holder releases it."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._locks: dict[str, tuple[threading.Lock, int]] = {}

    @contextmanager
    def hold(self, key: str) -> Iterator[None]:
        with self._guard:
            lock, users = self._locks.get(key, (threading.Lock(), 0))
            self._locks[key] = (lock, users + 1)
        try:
            with lock:
                yield
        finally:
            with self._guard:
                lock, users = self._locks[key]
                if users == 1:
                    del self._locks[key]
                else:
                    self._locks[key] = (lock, users - 1)


class RunStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._locks = _Locks()

    def _path(self, run_id: str) -> Path:
        if not RUN_ID.fullmatch(run_id):
            raise RunNotFoundError(run_id)
        return self.root / f"{run_id}.json"

    def find(self, run_id: str) -> ExtractionRun | None:
        """The stored run, or None for an unknown or malformed ID."""
        try:
            return self.get(run_id)
        except RunNotFoundError:
            return None

    def get(self, run_id: str) -> ExtractionRun:
        path = self._path(run_id)
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            raise RunNotFoundError(run_id) from None
        return ExtractionRun.model_validate_json(data)

    def put(self, run: ExtractionRun) -> None:
        path = self._path(run.run_id)
        self.root.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.root, prefix=f".{run.run_id}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(run.model_dump_json(indent=2).encode("utf-8") + b"\n")
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    @contextmanager
    def lock(self, run_id: str) -> Iterator[None]:
        with self._locks.hold(run_id):
            yield

    def get_or_create(
        self,
        run_id: str,
        factory: Callable[[], ExtractionRun],
        *,
        should_persist: Callable[[ExtractionRun], bool] | None = None,
    ) -> tuple[ExtractionRun, bool]:
        """The stored run, or the factory's new run; True when this call created it."""
        stored = self.find(run_id)
        if stored is not None:
            return stored, False
        with self.lock(run_id):
            stored = self.find(run_id)
            if stored is not None:
                return stored, False
            run = factory()
            if run.run_id != run_id:
                raise ValueError(f"the factory built {run.run_id}, not the requested run_id")
            if should_persist is None or should_persist(run):
                self.put(run)
            return run, True


__all__ = ["RUN_ID", "RunNotFoundError", "RunStore"]
