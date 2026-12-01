"""Salted-hash confidentiality scanner (SPEC §9).

Text is NFKC-normalized and casefolded, split into ``[a-z0-9]+`` tokens, and
every n-gram (n = 1-3, spanning line breaks) is hashed as
``sha256(salt || 0x00 || ngram)``, with ``salt`` the hex-decoded bytes stored in
the denylist and ``ngram`` its tokens joined by single spaces. Hashes are compared
with the committed category denylist (``tools/denylist.json``: a salt and,
by design, no entries, since salted hashes of short terms are dictionary-guessable)
plus an optional plaintext local denylist named by ``DEE_LOCAL_DENYLIST`` (one
term per line, ``#`` comments, never committed; its hits use the category
``local``). The local file carries the sensitive vocabulary.

Reports carry path, line, and category, never the matched term. A committed
exemption silences one exact line of one file (pinned by the SHA-256 of the raw
line); it must keep matching a hit, or it is reported as stale.

    uv run python -m tools.scan_confidentiality            # tracked + untracked, non-ignored files
    uv run python -m tools.scan_confidentiality PATH...    # explicit files
    uv run python -m tools.scan_confidentiality add --category NAME < terms.txt
    uv run python -m tools.scan_confidentiality exempt PATH:LINE --reason TEXT
"""

from __future__ import annotations

import argparse
import bisect
import hashlib
import json
import os
import re
import sys
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from tools.repo_files import read_text, repo_files

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DENYLIST = REPO_ROOT / "tools" / "denylist.json"
LOCAL_DENYLIST_ENV = "DEE_LOCAL_DENYLIST"
LOCAL_CATEGORY = "local"
MAX_N = 3
TOKEN = re.compile(r"[a-z0-9]+")
RERUN = "uv run python -m tools.scan_confidentiality"


class DenylistError(Exception):
    """A denylist cannot be loaded; the scan fails closed."""


@dataclass(frozen=True)
class Exemption:
    path: str
    line_sha256: str
    reason: str


@dataclass
class Denylist:
    salt: str
    entries: dict[str, str]  # salted hash -> category
    exemptions: list[Exemption] = field(default_factory=list)


@dataclass(frozen=True)
class Hit:
    path: str
    line: int
    category: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: category {self.category}"


def _normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def normalize_term(term: str) -> str:
    """Return a term's canonical n-gram: its tokens joined by single spaces."""
    return " ".join(TOKEN.findall(_normalize(term)))


def ngram_hash(salt: str, ngram: str) -> str:
    return hashlib.sha256(bytes.fromhex(salt) + b"\x00" + ngram.encode("utf-8")).hexdigest()


def load_denylist(path: Path) -> Denylist:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        salt = data["salt"]
        bytes.fromhex(salt)
        entries = {e["sha256"]: e["category"] for e in data["entries"]}
        exemptions = [Exemption(**e) for e in data["exemptions"]]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise DenylistError(f"cannot load denylist {path}: {type(exc).__name__}") from exc
    return Denylist(salt, entries, exemptions)


def add_local_terms(denylist: Denylist, path: Path) -> int:
    """Hash a plaintext local denylist into ``denylist``; return the number of terms."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise DenylistError(
            f"{LOCAL_DENYLIST_ENV} names an unreadable file ({type(exc).__name__}): {path}"
        ) from exc
    count = 0
    for number, raw in enumerate(lines, start=1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        ngram = normalize_term(raw)
        if not ngram or ngram.count(" ") >= MAX_N:
            raise DenylistError(
                f"{path}:{number}: a local term must have 1-{MAX_N} [a-z0-9] tokens after "
                "NFKC-casefold"
            )
        denylist.entries[ngram_hash(denylist.salt, ngram)] = LOCAL_CATEGORY
        count += 1
    return count


def scan_text(text: str, denylist: Denylist) -> list[tuple[int, str]]:
    """Return sorted unique (line, category) pairs; a hit's line is its first token's."""
    normalized = _normalize(text)
    newlines = [i for i, char in enumerate(normalized) if char == "\n"]
    tokens = [
        (m.group(), bisect.bisect_left(newlines, m.start()) + 1) for m in TOKEN.finditer(normalized)
    ]
    base_hash = hashlib.sha256(bytes.fromhex(denylist.salt) + b"\x00")
    entries = denylist.entries
    hits: set[tuple[int, str]] = set()
    n_tokens = len(tokens)
    for start, (tok0, line) in enumerate(tokens):
        h1 = base_hash.copy()
        h1.update(tok0.encode("utf-8"))
        category = entries.get(h1.hexdigest())
        if category is not None:
            hits.add((line, category))
        if start + 1 < n_tokens:
            h1.update(b" ")
            h1.update(tokens[start + 1][0].encode("utf-8"))
            category = entries.get(h1.hexdigest())
            if category is not None:
                hits.add((line, category))
            if start + 2 < n_tokens:
                h1.update(b" ")
                h1.update(tokens[start + 2][0].encode("utf-8"))
                category = entries.get(h1.hexdigest())
                if category is not None:
                    hits.add((line, category))
    return sorted(hits)


@dataclass
class ScanResult:
    hits: list[Hit]
    exempted: int
    stale: list[Exemption]


def scan_files(
    paths: Iterable[Path], root: Path, denylist: Denylist, *, all_files: bool
) -> ScanResult:
    """Scan files and apply exemptions.

    With ``all_files`` (the whole repository was scanned), an exemption for a file
    that was not scanned is stale too.
    """
    hits: list[Hit] = []
    used: set[Exemption] = set()
    scanned: set[str] = set()
    for path in paths:
        text = read_text(path)
        if text is None:
            continue
        relative = path.resolve().relative_to(root.resolve()).as_posix()
        scanned.add(relative)
        lines = text.split("\n")
        for line, category in scan_text(text, denylist):
            line_sha = hashlib.sha256(lines[line - 1].encode("utf-8")).hexdigest()
            exemption = next(
                (
                    e
                    for e in denylist.exemptions
                    if e.path == relative and e.line_sha256 == line_sha
                ),
                None,
            )
            if exemption is None:
                hits.append(Hit(relative, line, category))
            else:
                used.add(exemption)
    stale = [e for e in denylist.exemptions if e not in used and (all_files or e.path in scanned)]
    return ScanResult(hits, len(used), stale)


def _write_denylist(path: Path, denylist: Denylist) -> None:
    data = {
        "format": 1,
        "salt": denylist.salt,
        "entries": [
            {"category": category, "sha256": digest}
            for digest, category in sorted(denylist.entries.items(), key=lambda kv: (kv[1], kv[0]))
        ],
        "exemptions": [
            {"path": e.path, "line_sha256": e.line_sha256, "reason": e.reason}
            for e in sorted(denylist.exemptions, key=lambda e: (e.path, e.line_sha256))
        ],
    }
    path.write_text(json.dumps(data, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")


def _cmd_add(args: argparse.Namespace) -> int:
    if not re.fullmatch(r"[a-z_]+", args.category) or args.category == LOCAL_CATEGORY:
        print("add: --category must match [a-z_]+ and must not be 'local'", file=sys.stderr)
        return 2
    denylist = load_denylist(args.denylist)
    added = 0
    for number, raw in enumerate(sys.stdin.read().splitlines(), start=1):
        ngram = normalize_term(raw)
        if not ngram:
            continue
        if ngram.count(" ") >= MAX_N:
            print(f"add: stdin line {number} has more than {MAX_N} tokens", file=sys.stderr)
            return 2
        digest = ngram_hash(denylist.salt, ngram)
        added += digest not in denylist.entries
        denylist.entries[digest] = args.category
    _write_denylist(args.denylist, denylist)
    print(f"add: {added} new salted hash(es) in category {args.category}")
    return 0


def _cmd_exempt(args: argparse.Namespace) -> int:
    path_text, _, line_text = args.location.rpartition(":")
    path = (args.root / path_text).resolve()
    text = read_text(path) if path.is_file() else None
    if text is None or not line_text.isdigit():
        print("exempt: expected PATH:LINE of a readable text file", file=sys.stderr)
        return 2
    lines = text.split("\n")
    line = int(line_text)
    if not 1 <= line <= len(lines):
        print(f"exempt: {path_text} has no line {line}", file=sys.stderr)
        return 2
    denylist = load_denylist(args.denylist)
    relative = path.relative_to(args.root.resolve()).as_posix()
    digest = hashlib.sha256(lines[line - 1].encode("utf-8")).hexdigest()
    denylist.exemptions.append(Exemption(relative, digest, args.reason))
    _write_denylist(args.denylist, denylist)
    print(f"exempt: pinned {relative}:{line}; review the diff of {args.denylist.name}")
    return 0


def _cmd_scan(args: argparse.Namespace) -> int:
    denylist = load_denylist(args.denylist)
    local_path = os.environ.get(LOCAL_DENYLIST_ENV)
    local_terms = add_local_terms(denylist, Path(local_path)) if local_path else 0
    root: Path = args.root
    all_files = not args.paths
    paths = [Path(p) for p in args.paths] if args.paths else repo_files(root)
    result = scan_files(paths, root, denylist, all_files=all_files)

    for hit in result.hits:
        print(hit)
    for exemption in result.stale:
        print(f"{exemption.path}: stale exemption ({exemption.reason}); remove it")
    local_note = f", {local_terms} local term(s)" if local_path else ", no local denylist"
    if result.hits or result.stale:
        print(
            "Fix: reword each reported line so it no longer uses that category's vocabulary, "
            f"then rerun `{RERUN}`. Delete stale exemptions from tools/denylist.json. "
            "Only the repository's own rule text may be exempted, with "
            f"`{RERUN} exempt PATH:LINE --reason TEXT`.",
        )
        return 1
    print(
        f"confidentiality: ok ({len(paths)} file(s), {result.exempted} exempted line(s)"
        f"{local_note})"
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(
        prog="scan_confidentiality", description=__doc__.split("\n")[0]
    )
    parser.add_argument("--denylist", type=Path, default=DEFAULT_DENYLIST)
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    if argv and argv[0] in {"add", "exempt"}:
        command = argv.pop(0)
        if command == "add":
            parser.add_argument("--category", required=True)
        else:
            parser.add_argument("location", metavar="PATH:LINE")
            parser.add_argument("--reason", required=True)
    else:
        command = "scan"
        parser.add_argument("paths", nargs="*")
    args = parser.parse_args(argv)
    try:
        return {"add": _cmd_add, "exempt": _cmd_exempt, "scan": _cmd_scan}[command](args)
    except DenylistError as exc:
        print(f"confidentiality: {exc}", file=sys.stderr)
        print(f"Fix: correct the denylist, then rerun `{RERUN}`.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
