"""Repository hygiene gate for opt-in external data and cassettes (SPEC §6.7, AC #22).

Raw external documents (``data/external/``) and external-track LLM cassettes
(``evals/cassettes/external/``) are gitignored and must never be tracked by git.
This check fails if ``git ls-files`` reports any tracked or staged file under
either directory.

    uv run python -m tools.check_external_hygiene
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_PREFIXES: tuple[str, ...] = ("data/external", "evals/cassettes/external")
RERUN = "uv run python -m tools.check_external_hygiene"


def tracked_external_files(root: Path) -> list[str]:
    """Return every git-tracked path under ``data/external/`` or ``evals/cassettes/external/``."""
    result = subprocess.run(
        ["git", "ls-files", "-z", "--", *FORBIDDEN_PREFIXES],
        cwd=root,
        check=True,
        capture_output=True,
    )
    raw = result.stdout.decode("utf-8")
    return sorted(path for path in raw.split("\0") if path)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="check_external_hygiene",
        description=__doc__.split("\n")[0],
    )
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    args = parser.parse_args(argv)
    tracked = tracked_external_files(args.root)
    if tracked:
        for path in tracked:
            print(f"external-hygiene: tracked forbidden external file: {path}")
        print(
            "Fix: untrack every file under data/external/ and evals/cassettes/external/ "
            f"(e.g. `git rm --cached <path>`), then rerun `{RERUN}`."
        )
        return 1
    print(
        "external-hygiene: ok (0 tracked files under data/external/ or evals/cassettes/external/)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
