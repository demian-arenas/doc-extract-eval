"""``python -m evals``: the evaluation harness command line."""

from __future__ import annotations

import sys

from evals.synth.cli import main

if __name__ == "__main__":
    sys.exit(main())
