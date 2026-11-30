"""The clean-tree write guard and the reproduction gate over `evals/results/` (ADR-002 §4).

Tracked results are written only from a clean tree and stamped with that tree's
commit; anything else goes to the gitignored `evals/results/scratch/`.
`verify_results` re-checks every tracked result: schema, clean stamp, ancestry,
a machine-dependent stamp on benchmarks, and, for offline-reproducible results,
byte-identical `metrics` after a re-run. The confirmatory summary is
re-derived from the committed reports it names and must match them exactly.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from pathlib import Path

from pydantic import ValidationError

from doc_extract_eval.domain.canonical import canonical_json
from evals.schemas import BenchmarkReport, ConfirmatorySummary, EvalReport, Metrics

from . import git

RESULTS = Path("evals/results")
EXPLORATORY = RESULTS / "exploratory"
SCRATCH = RESULTS / "scratch"

Report = EvalReport | BenchmarkReport | ConfirmatorySummary
Reproducer = Callable[[EvalReport, Path], Metrics]
# Re-derives the summary's (inputs, analysis) from the committed reports, canonical JSON.
Summarizer = Callable[[Path, Sequence[EvalReport]], bytes]
SUMMARY_NAME = "confirmatory-summary.json"
ANALYZED_SPLITS = frozenset({"test", "twins_test", "test_redraw", "external_q60"})


class DirtyTreeError(RuntimeError):
    """Refusal to write a tracked result from a tree with uncommitted changes."""


class NotReproducibleError(RuntimeError):
    """No offline path re-runs this result yet."""


def report_bytes(report: Report) -> bytes:
    data = json.loads(canonical_json(report))
    return (json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode()


class ResultWriter:
    """Writes results; tracked ones only from a clean tree at the stamped commit.

    Cleanliness is checked when the writer is created. Later writes tolerate only
    the paths this writer itself wrote, so one run can write several results and
    append to the sealed access log.
    """

    def __init__(self, root: Path, *, scratch: bool = False) -> None:
        self.root = root
        self.scratch = scratch
        self.written: set[str] = set()
        if not scratch:
            self._require_clean()
            self.commit = git.head(root)

    def _require_clean(self) -> None:
        changes = [p for p in git.porcelain(self.root) if p not in self.written]
        if changes:
            shown = ", ".join(changes[:5]) + (" ..." if len(changes) > 5 else "")
            raise DirtyTreeError(
                f"refusing to write under {RESULTS}/: git status --porcelain is non-empty "
                f"({shown}). Commit or stash first, or pass --scratch to write to {SCRATCH}/."
            )

    def _write(self, relative: Path, data: bytes, *, append: bool = False) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("ab" if append else "wb") as handle:
            handle.write(data)
        self.written.add(relative.as_posix())
        return path

    def write(self, report: Report, *, exploratory: bool = False) -> Path:
        name = f"{report.report_id}.json"
        if self.scratch:
            return self._write(SCRATCH / name, report_bytes(report))
        self._require_clean()
        if report.stamp.git_dirty or report.stamp.git_commit != self.commit:
            raise DirtyTreeError(
                f"refusing to write {name}: its stamp must carry git_dirty=false and "
                f"git_commit={self.commit} (got {report.stamp.git_dirty}, "
                f"{report.stamp.git_commit}). Rebuild the stamp from this tree."
            )
        target = EXPLORATORY / name if exploratory else RESULTS / name
        return self._write(target, report_bytes(report))

    def append_jsonl(self, relative: Path, entry: object) -> Path:
        if not self.scratch:
            self._require_clean()
        return self._write(relative, canonical_json(entry) + b"\n", append=True)


def no_reproducer(report: EvalReport, root: Path) -> Metrics:
    raise NotReproducibleError(
        f"no offline reproducer for split {report.split!r} yet; the deterministic and "
        "replay arms land with the arm runner (docs/BUILD_PLAN.md Phase 1c-1d)"
    )


def load_result(path: Path) -> Report:
    """A result file as its schema: summary, benchmark, or evaluation report."""
    data = json.loads(path.read_bytes())
    model: type[Report]
    if path.name == SUMMARY_NAME:
        model = ConfirmatorySummary
    elif "measurements" in data:
        model = BenchmarkReport
    else:
        model = EvalReport
    return model.model_validate(data)


def summary_problems(
    root: Path,
    summary: ConfirmatorySummary | None,
    evals: Sequence[EvalReport],
    summarize: Summarizer,
) -> list[str]:
    """The committed summary must equal its re-derivation; sealed results need one."""
    name = f"{RESULTS.as_posix()}/{SUMMARY_NAME}"
    if summary is None:
        if any(r.split in ANALYZED_SPLITS for r in evals):
            return [
                f"{name} is missing although sealed or external results are committed; run "
                "`python -m evals analyze` from a clean tree and commit it"
            ]
        return []
    expected = summarize(root, evals)
    committed = canonical_json({"inputs": summary.inputs, "analysis": summary.analysis})
    if committed != expected:
        return [
            f"{name}: re-deriving it from the committed results gives a different analysis; "
            "regenerate it with `python -m evals analyze` (never edit it by hand)"
        ]
    return []


def verify_results(
    root: Path, reproduce: Reproducer = no_reproducer, summarize: Summarizer | None = None
) -> list[str]:
    """Every problem with the tracked results; empty when the gate passes (or has nothing to do).

    With ``summarize``, the confirmatory summary is re-derived as well.
    """
    problems: list[str] = []
    evals: list[EvalReport] = []
    summary: ConfirmatorySummary | None = None
    tracked_files = [
        (name, False) for name in git.tracked(root, f"{RESULTS.as_posix()}/*.json")
    ] + [(name, True) for name in git.tracked(root, f"{EXPLORATORY.as_posix()}/*.json")]
    for name, is_exploratory in tracked_files:
        try:
            report = load_result(root / name)
        except (ValidationError, ValueError) as error:
            first = str(error).splitlines()[0]
            problems.append(
                f"{name}: does not validate as EvalReport, BenchmarkReport, or "
                f"ConfirmatorySummary: {first}"
            )
            continue
        stamp = report.stamp
        if stamp.git_dirty:
            problems.append(f"{name}: stamped git_dirty=true; regenerate it from a clean tree")
        ancestry = git.is_ancestor(stamp.git_commit, "HEAD", root)
        if ancestry is not True:
            state = "unknown to this repository" if ancestry is None else "not an ancestor of HEAD"
            problems.append(f"{name}: git_commit {stamp.git_commit} is {state}")
        if (
            isinstance(report, BenchmarkReport)
            and stamp.reproducible_offline != "machine-dependent"
        ):
            problems.append(
                f"{name}: a benchmark is stamped reproducible_offline="
                f"{stamp.reproducible_offline}; it must be machine-dependent"
            )
        if isinstance(report, ConfirmatorySummary):
            summary = report
            continue
        if isinstance(report, EvalReport) and not is_exploratory:
            evals.append(report)
        if isinstance(report, EvalReport) and stamp.reproducible_offline is True:
            try:
                rerun = reproduce(report, root)
            except NotReproducibleError as error:
                problems.append(f"{name}: cannot re-run offline: {error}")
                continue
            if canonical_json(rerun) != canonical_json(report.metrics):
                problems.append(
                    f"{name}: re-running gives different metrics; regenerate the result by "
                    "replay (never edit metrics by hand)"
                )
    if summarize is not None:
        problems += summary_problems(root, summary, evals, summarize)
    return problems
