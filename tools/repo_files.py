"""File discovery shared by the repository scans."""

from __future__ import annotations

import gzip
import subprocess
from pathlib import Path

MAX_DECOMPRESSED_BYTES = 256 * 1024 * 1024  # a gzip file inflating past this fails closed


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
    """Return a file's text, or None for binary content (a NUL byte).

    A ``.gz`` file (a cassette) is scanned decompressed, so line numbers refer to
    its decompressed lines (SPEC §9).
    """
    if path.suffix == ".gz":
        with gzip.open(path, "rb") as handle:
            data = handle.read(MAX_DECOMPRESSED_BYTES + 1)
        if len(data) > MAX_DECOMPRESSED_BYTES:
            raise ValueError(f"{path} inflates past {MAX_DECOMPRESSED_BYTES} bytes; not scanned")
    else:
        data = path.read_bytes()
    if b"\0" in data:
        return None
    return data.decode("utf-8", errors="replace")
