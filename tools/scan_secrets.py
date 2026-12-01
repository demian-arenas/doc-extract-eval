"""PII and secret regex scan (SPEC §9), plus local-path hygiene.

Reports path, line, and pattern name, never the matched text.

    uv run python -m tools.scan_secrets                # tracked + untracked, non-ignored files
    uv run python -m tools.scan_secrets PATH...        # explicit files
    uv run python -m tools.scan_secrets --git-history  # every blob reachable from any ref

The history mode also requires the committed denylists to stay empty in every
commit that touched them, since salted hashes of real terms are themselves leaks.
"""

from __future__ import annotations

import argparse
import gzip
import io
import json
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from tools.repo_files import MAX_DECOMPRESSED_BYTES, read_text, repo_files

REPO_ROOT = Path(__file__).resolve().parents[1]
RERUN = "uv run python -m tools.scan_secrets"
# Committed denylists hold a salt only; real terms live in an untracked local file.
COMMITTED_DENYLISTS = ("tools/denylist.json", "evals/external/screen_denylist.json")
GZIP_MAGIC = b"\x1f\x8b"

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
    "home_path": re.compile(r"(?<![\w.])/(?:User[s]|hom[e])/[^/\s]+/"),
}


def scan_text(text: str) -> list[tuple[int, str]]:
    """Return sorted unique (line, pattern name) pairs."""
    hits: set[tuple[int, str]] = set()
    for name, pattern in PATTERNS.items():
        for match in pattern.finditer(text):
            hits.add((text.count("\n", 0, match.start()) + 1, name))
    return sorted(hits)


def _git(root: Path, *args: str, stdin: bytes | None = None) -> bytes:
    return subprocess.run(
        ["git", *args], cwd=root, input=stdin, check=True, capture_output=True
    ).stdout


def history_blobs(root: Path) -> list[tuple[str, str]]:
    """Every distinct blob reachable from any ref, as (object ID, a path it had)."""
    listing = _git(root, "rev-list", "--objects", "--all").decode("utf-8", errors="replace")
    named: dict[str, str] = {}
    for line in listing.splitlines():
        oid, _, path = line.partition(" ")
        if path:
            named.setdefault(oid, path)
    checks = _git(
        root,
        "cat-file",
        "--batch-check=%(objecttype) %(objectname)",
        stdin="".join(f"{oid}\n" for oid in named).encode("ascii"),
    ).decode("ascii")
    blobs = {oid for kind, oid in (row.split(" ") for row in checks.splitlines()) if kind == "blob"}
    return [(oid, path) for oid, path in named.items() if oid in blobs]


def blob_text(root: Path, oid: str, path: str) -> str | None:
    """A blob's text, decompressed like `read_text`; None for binary content."""
    data = _git(root, "cat-file", "blob", oid)
    if path.endswith(".gz") or data.startswith(GZIP_MAGIC):
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as handle:
            data = handle.read(MAX_DECOMPRESSED_BYTES + 1)
        if len(data) > MAX_DECOMPRESSED_BYTES:
            raise ValueError(f"{path}@{oid[:12]} inflates past {MAX_DECOMPRESSED_BYTES} bytes")
    if b"\0" in data:
        return None
    return data.decode("utf-8", errors="replace")


def denylist_history_hits(root: Path) -> list[str]:
    """Commits in which a committed denylist held any entry or exemption."""
    hits: list[str] = []
    for path in COMMITTED_DENYLISTS:
        commits = _git(root, "log", "--all", "--format=%H", "--", path).decode("ascii").split()
        for commit in commits:
            shown = subprocess.run(
                ["git", "show", f"{commit}:{path}"], cwd=root, capture_output=True, check=False
            )
            if shown.returncode != 0:
                continue  # the commit deleted the file
            try:
                data = json.loads(shown.stdout)
            except ValueError:
                hits.append(f"{path}@{commit[:12]}: not valid JSON")
                continue
            committed = [
                key
                for key in ("entries", "exemptions")
                if not isinstance(data, dict) or data.get(key, [])
            ]
            if committed:
                hits.append(f"{path}@{commit[:12]}: committed {' and '.join(committed)}")
    return hits


def scan_history(root: Path) -> int:
    blobs = history_blobs(root)
    found = 0
    for oid, path in blobs:
        text = blob_text(root, oid, path)
        if text is None:
            continue
        for line, name in scan_text(text):
            print(f"{path}@{oid[:12]}:{line}: {name}")
            found += 1
    denylist_hits = denylist_history_hits(root)
    for hit in denylist_hits:
        print(hit)
    if found or denylist_hits:
        print(
            "Fix: a value already committed stays in history; purge it from every commit "
            "(rewrite history or recreate the repository), rotate any exposed credential, "
            f"keep denylist terms in the untracked local file, then rerun `{RERUN} --git-history`."
        )
        return 1
    print(f"secrets: git history ok ({len(blobs)} blob(s); committed denylists empty)")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scan_secrets", description=__doc__.split("\n")[0])
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    parser.add_argument(
        "--git-history",
        action="store_true",
        help="scan every blob in git history and require empty committed denylists",
    )
    parser.add_argument("paths", nargs="*")
    args = parser.parse_args(argv)
    root: Path = args.root
    if args.git_history:
        if args.paths:
            parser.error("--git-history takes no paths")
        return scan_history(root)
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
