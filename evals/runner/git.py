"""The few git facts the result gates need, read through the `git` command line."""

from __future__ import annotations

import subprocess
from pathlib import Path


class GitError(RuntimeError):
    """A git command failed or the directory is not a usable repository."""


def git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, check=False
    )
    if check and result.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result


def head(root: Path) -> str:
    return git(root, "rev-parse", "HEAD").stdout.strip()


def porcelain(root: Path) -> list[str]:
    """Paths reported by ``git status --porcelain`` (tracked changes and untracked files)."""
    lines = git(root, "status", "--porcelain", "--untracked-files=all").stdout.splitlines()
    return [line[3:] for line in lines if line]


def is_ancestor(commit: str, descendant: str, root: Path) -> bool | None:
    """Whether ``commit`` is an ancestor of, or equal to, ``descendant`` (None: unknown commit)."""
    result = git(root, "merge-base", "--is-ancestor", commit, descendant, check=False)
    return {0: True, 1: False}.get(result.returncode)


def is_shallow(root: Path) -> bool:
    return git(root, "rev-parse", "--is-shallow-repository").stdout.strip() == "true"


def tracked(root: Path, pattern: str) -> list[str]:
    """Tracked paths matching a glob pathspec (``*`` does not cross ``/``)."""
    return git(root, "ls-files", "-z", "--", f":(glob){pattern}").stdout.split("\0")[:-1]


def show(root: Path, commit: str, path: str) -> str | None:
    result = git(root, "show", f"{commit}:{path}", check=False)
    return result.stdout if result.returncode == 0 else None
