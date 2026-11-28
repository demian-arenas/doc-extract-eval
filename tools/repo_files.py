"""File discovery shared by the repository scans."""

from __future__ import annotations

import subprocess
from pathlib import Path


def repo_files(root: Path) -> list[Path]:
    """Return tracked and untracked, non-ignored files that exist, so new files are scanned too."""
    listing = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=root,
        check=True,
        capture_output=True,
    ).stdout.decode("utf-8")
    paths = {root / name for name in listing.split("\0") if name}
    return sorted(path for path in paths if path.is_file())


def read_text(path: Path) -> str | None:
    """Return a file's text, or None for binary content (a NUL byte)."""
    data = path.read_bytes()
    if b"\0" in data:
        return None
    return data.decode("utf-8", errors="replace")
