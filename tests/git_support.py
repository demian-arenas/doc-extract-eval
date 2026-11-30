"""Throwaway git repositories for the result and lock gates."""

from __future__ import annotations

import shutil
from pathlib import Path

from evals.runner import lock
from evals.runner.git import git

ROOT = Path(__file__).resolve().parents[1]
ISOLATED = (
    "-c",
    "user.name=Fixture",
    "-c",
    "user.email=fixture",
    "-c",
    "commit.gpgsign=false",
    "-c",
    "core.hooksPath=/dev/null",
)


class Repo:
    """A git repository in ``root`` seeded with ``uv.lock`` and the committed lock and ADR-003.

    The lock and ADR-003 are reset to their pre-seal state, so each test can seal
    its own fixture manifest.
    """

    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        git(root, "init", "--quiet", "--initial-branch=main")
        for relative in (lock.LOCK, lock.ADR, Path("uv.lock")):
            self.copy(relative)
        self.unseal()

    def unseal(self) -> None:
        committed = lock.load_lock(self.root)
        if not committed.sealed:
            return
        plans = {
            name: plan.model_copy(update={"packages": None}) if name != "test_redraw" else plan
            for name, plan in committed.sealed_splits.items()
        }
        dev_caps = {k: v for k, v in committed.spend_caps_usd.items() if k == "dev"}
        lock.save_lock(
            self.root,
            committed.model_copy(
                update={
                    "sealed_test_manifest_sha": "TBD",
                    "sealed_splits": plans,
                    "spend_caps_usd": dev_caps,
                    "frozen": None,
                    "amendments": (),
                }
            ),
        )
        adr = self.root / lock.ADR
        sealed_line = lock.ADR_LINE + committed.sealed_test_manifest_sha
        adr.write_text(
            adr.read_text(encoding="utf-8").replace(sealed_line, lock.ADR_PENDING), encoding="utf-8"
        )

    def copy(self, relative: Path) -> None:
        target = self.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative, target)

    def write(self, relative: str | Path, text: str) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def commit(self, message: str) -> str:
        git(self.root, "add", "--all")
        git(self.root, *ISOLATED, "commit", "--quiet", "--allow-empty", "-m", message)
        return git(self.root, "rev-parse", "HEAD").stdout.strip()
