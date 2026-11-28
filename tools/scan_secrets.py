"""PII and secret regex scan (SPEC §9), plus local-path hygiene.

Reports path, line, and pattern name, never the matched text.

    uv run python -m tools.scan_secrets            # tracked + untracked, non-ignored files
    uv run python -m tools.scan_secrets PATH...    # explicit files
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Sequence
from pathlib import Path

from tools.repo_files import read_text, repo_files

REPO_ROOT = Path(__file__).resolve().parents[1]
RERUN = "uv run python -m tools.scan_secrets"

# Literal path fragments are written with a character class (``[p]``) so this file
# never contains the text it forbids.
PATTERNS: dict[str, re.Pattern[str]] = {
    "email": re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b"),
    "us_phone": re.compile(
        r"(?<![\w-])(?:\+1[ .-]?)?(?:\(\d{3}\) ?|\d{3}[ .-])\d{3}[ .-]\d{4}(?![\w-])"
    ),
    "ssn": re.compile(r"(?<![\w-])\d{3}-\d{2}-\d{4}(?![\w-])"),
    "ein": re.compile(r"(?<![\w-])\d{2}-\d{7}(?![\w-])"),
    "openai_key": re.compile(r"(?<![\w-])sk-[A-Za-z0-9_-]{20,}"),
    "google_api_key": re.compile(r"AIza[0-9A-Za-z_-]{35}"),
    "github_token": re.compile(r"ghp_[A-Za-z0-9]{36}"),
    "private_key": re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"),
    "llm_api_key": re.compile(
        r"^[ \t]*(?:export[ \t]+)?LLM_API_KEY[ \t]*=[ \t]*[\"']?[^\s\"'#]", re.MULTILINE
    ),
    "scratch_path": re.compile(r"(?<![\w.])/tm[p]/"),
    "internal_path": re.compile(r"\.factor[y]/"),
    "home_path": re.compile(r"(?<![\w.])/(?:User[s]|hom[e])/[^/\s]+/"),
}


def scan_text(text: str) -> list[tuple[int, str]]:
    """Return sorted unique (line, pattern name) pairs."""
    hits: set[tuple[int, str]] = set()
    for name, pattern in PATTERNS.items():
        for match in pattern.finditer(text):
            hits.add((text.count("\n", 0, match.start()) + 1, name))
    return sorted(hits)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scan_secrets", description=__doc__.split("\n")[0])
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    parser.add_argument("paths", nargs="*")
    args = parser.parse_args(argv)
    root: Path = args.root
    paths = [Path(p) for p in args.paths] if args.paths else repo_files(root)

    found = 0
    for path in paths:
        text = read_text(path)
        if text is None:
            continue
        relative = path.resolve().relative_to(root.resolve()).as_posix()
        for line, name in scan_text(text):
            print(f"{relative}:{line}: {name}")
            found += 1
    if found:
        print(
            "Fix: remove the value (keep secrets in an untracked .env; use example.org-style "
            "placeholders assembled at runtime in tests; use repo-relative paths), then rerun "
            f"`{RERUN}`."
        )
        return 1
    print(f"secrets: ok ({len(paths)} file(s))")
    return 0


if __name__ == "__main__":
    sys.exit(main())
