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
    """A git repository in ``root`` seeded with the committed lock, ADR-003, and ``uv.lock``."""

    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        git(root, "init", "--quiet", "--initial-branch=main")
        for relative in (lock.LOCK, lock.ADR, Path("uv.lock")):
            self.copy(relative)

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
