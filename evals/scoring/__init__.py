"""The auditable scorer (SPEC §6.3-§6.5, ADR-002 §1-§2), version ``SCORER_VERSION``.

It lives in `evals/`, never in `src/`, so the product never ships its own grader.
"""

from .score import (
    SCORER_VERSION,
    FieldOutcome,
    PackageScore,
    RowOutcome,
    score_package,
)
from .taxonomy import OutcomeCode

__all__ = [
    "SCORER_VERSION",
    "FieldOutcome",
    "OutcomeCode",
    "PackageScore",
    "RowOutcome",
    "score_package",
]
