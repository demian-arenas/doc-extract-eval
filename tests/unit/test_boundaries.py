"""Import-boundary guard for the product package (SPEC §1, AC #3)."""

from __future__ import annotations

from pathlib import Path

import pytest

from evals.runner.lock import load_lock
from tools.check_boundaries import PACKAGE, check_package

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_PACKAGE = REPO_ROOT / "src" / PACKAGE


def plant(root: Path, files: dict[str, str]) -> Path:
    """Write a throwaway copy of the package layout and return its root directory."""
    package = root / PACKAGE
    for relative, source in files.items():
        path = package / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        for parent in [path.parent, *path.parent.parents]:
            if parent == root:
                break
            (parent / "__init__.py").touch()
        path.write_text(source, encoding="utf-8")
    (package / "__init__.py").touch()
    return package


def test_real_package_respects_layering() -> None:
    assert check_package(SRC_PACKAGE) == []


def test_scanner_and_rule_code_exist_only_under_a_sealed_lock() -> None:
    # AC #19: scanner and rule code land after the seal (the commit order is `make lock`).
    assert load_lock(REPO_ROOT).sealed
    assert (SRC_PACKAGE / "ingestion" / "__init__.py").exists()
    assert (SRC_PACKAGE / "extraction" / "deterministic" / "__init__.py").exists()


@pytest.mark.parametrize(
    ("module", "source"),
    [
        ("domain/models.py", "import evals\n"),
        ("domain/models.py", "from evals.schemas import EvalReport\n"),
        ("llm/client.py", "import data.synthetic\n"),
        ("api/app.py", "from tools import scan_confidentiality\n"),
        ("cli/main.py", "import importlib\nimportlib.import_module('evals.runner')\n"),
        ("store/runs.py", "__import__('tools')\n"),
    ],
)
def test_rejects_imports_of_repo_only_trees(tmp_path: Path, module: str, source: str) -> None:
    violations = check_package(plant(tmp_path, {module: source}))
    assert len(violations) == 1
    assert violations[0].module == f"{PACKAGE}.{module.removesuffix('.py').replace('/', '.')}"
    assert violations[0].line >= 1


@pytest.mark.parametrize(
    ("module", "source"),
    [
        ("domain/models.py", "from doc_extract_eval.llm import client\n"),
        ("domain/models.py", "from .. import __version__\n"),
        ("domain/models.py", "from doc_extract_eval import extraction\n"),
        ("ingestion/scanner.py", "from doc_extract_eval.llm import client\n"),
        ("ingestion/scanner.py", "from ..extraction import verify\n"),
        ("ingestion/scanner.py", "import pydantic\n"),
        ("ingestion/scanner.py", "from openpyxl import load_workbook\n"),
        ("ingestion/scanner.py", "import python_calamine\n"),
        ("ingestion/scanner.py", "from defusedxml.ElementTree import iterparse\n"),
        ("ingestion/scanner.py", "import pypdf\n"),
        ("ingestion/scanner.py", "def f():\n    import pypdf\n"),
        ("ingestion/pdf.py", "import pypdf\n"),
        ("ingestion/pdf.py", "def f():\n    import openpyxl\n"),
        ("ingestion/scanner.py", "import importlib\nimportlib.import_module('lxml.etree')\n"),
        ("extraction/deterministic/rules.py", "from ...llm import client\n"),
        ("extraction/deterministic/rules.py", "import doc_extract_eval.ingestion.scanner\n"),
        ("extraction/deterministic/rules.py", "from doc_extract_eval.extraction import verify\n"),
        ("extraction/deterministic/rules.py", "import pydantic\n"),
        ("extraction/deterministic/rules.py", "from httpx import Client\n"),
        ("extraction/verify.py", "from doc_extract_eval.ingestion import scanner\n"),
        ("extraction/gate.py", "from doc_extract_eval.store import runs\n"),
        ("llm/client.py", "from doc_extract_eval.extraction import render\n"),
        ("llm/client.py", "from ..telemetry import spans\n"),
        ("llm/client.py", "if TYPE_CHECKING:\n    from doc_extract_eval.api import app\n"),
    ],
)
def test_rejects_layering_violations(tmp_path: Path, module: str, source: str) -> None:
    violations = check_package(plant(tmp_path, {module: source}))
    assert len(violations) == 1, violations


@pytest.mark.parametrize(
    ("module", "source"),
    [
        ("domain/models.py", "from .enums import BaseUom\nimport decimal\n"),
        ("ingestion/scanner.py", "from doc_extract_eval.domain import models\n"),
        (
            "ingestion/scanner.py",
            "from __future__ import annotations\nimport zlib\nimport xml.etree.ElementTree as ET\n"
            "from urllib.parse import unquote\nfrom .errors import CorruptZipError\n",
        ),
        (
            "ingestion/pdf.py",
            "from __future__ import annotations\n"
            "from doc_extract_eval.domain.models import TextDocIR\n"
            "def _load():\n    import pypdf\n    return pypdf\n",
        ),
        ("extraction/deterministic/rules.py", "from ...domain import models\n"),
        ("extraction/deterministic/rules.py", "from .headers import match\n"),
        ("extraction/deterministic/rules.py", "import re\nfrom decimal import Decimal\n"),
        ("extraction/pipeline.py", "from doc_extract_eval.extraction.deterministic import rules\n"),
        (
            "extraction/verify.py",
            "from doc_extract_eval.llm import client\nfrom ..domain import m\n",
        ),
        ("llm/client.py", "from doc_extract_eval.domain import models\nimport httpx\n"),
        ("api/app.py", "from doc_extract_eval import extraction, ingestion, llm, store\n"),
        ("cli/main.py", "from doc_extract_eval.api import app\n"),
        ("telemetry/spans.py", "from doc_extract_eval.llm import client\n"),
        ("store/runs.py", "from doc_extract_eval.domain import models\n"),
    ],
)
def test_accepts_allowed_imports(tmp_path: Path, module: str, source: str) -> None:
    assert check_package(plant(tmp_path, {module: source})) == []


def test_rejects_modules_outside_every_layer(tmp_path: Path) -> None:
    violations = check_package(plant(tmp_path, {"utils/helpers.py": "import json\n"}))
    assert [v.module for v in violations] == [f"{PACKAGE}.utils", f"{PACKAGE}.utils.helpers"]
