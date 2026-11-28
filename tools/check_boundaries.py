"""AST import-boundary check for ``src/doc_extract_eval`` (SPEC §1).

Every module belongs to exactly one layer, and each layer may import only the
internal layers listed in ``ALLOWED``. No product module may import the
repository-only trees ``evals``, ``data``, or ``tools``. The layers in
``STDLIB_ONLY`` may import nothing outside the package except the standard
library, so ingestion never depends on a native or third-party parser and the
deterministic rules read only the domain model.

Run alone with ``uv run python -m tools.check_boundaries``.
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

PACKAGE = "doc_extract_eval"
REPO_ONLY_TREES = frozenset({"evals", "data", "tools"})

# Layer of a module = the longest matching prefix below the package root.
LAYERS: dict[str, str] = {
    "domain": "domain",
    "ingestion": "ingestion",
    "extraction.deterministic": "extraction.deterministic",
    "extraction": "extraction",
    "llm": "llm",
    "api": "surface",
    "cli": "surface",
    "telemetry": "surface",
    "store": "surface",
    "__init__": "surface",
    "__main__": "surface",
}
ALL_LAYERS = frozenset({*LAYERS.values(), "root"})
ALLOWED: dict[str, frozenset[str]] = {
    "domain": frozenset({"domain"}),
    "ingestion": frozenset({"domain", "ingestion"}),
    "extraction.deterministic": frozenset({"domain", "extraction.deterministic"}),
    "extraction": frozenset({"domain", "llm", "extraction", "extraction.deterministic"}),
    "llm": frozenset({"domain", "llm"}),
    "surface": ALL_LAYERS,
}

STDLIB_ONLY = frozenset({"ingestion", "extraction.deterministic"})
# SPEC §1: optional `external` extra (`pypdf==7.2.0`) is allowed only lazily in `ingestion.pdf`.
LAZY_OPTIONAL_EXTRAS: dict[str, frozenset[str]] = {
    f"{PACKAGE}.ingestion.pdf": frozenset({"pypdf"}),
}

FIX_HINT = (
    "Fix: move the import behind an allowed layer (layering table: docs/SPEC.md §1; "
    "rules: tools/check_boundaries.py), then rerun `uv run python -m tools.check_boundaries`."
)


@dataclass(frozen=True)
class Violation:
    path: Path
    line: int
    module: str
    imported: str
    reason: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.module} imports {self.imported}: {self.reason}"


def layer_of(module: str) -> str | None:
    """Return the layer of an internal module name, or None if no layer claims it."""
    if module == PACKAGE:
        return "surface"
    relative = module.removeprefix(f"{PACKAGE}.")
    for prefix in sorted(LAYERS, key=len, reverse=True):
        if relative == prefix or relative.startswith(f"{prefix}."):
            return LAYERS[prefix]
    return None


def _target_layer(imported: str) -> str:
    # The package root and its attributes (e.g. ``__version__``) form the "root" target.
    layer = layer_of(imported)
    return "root" if imported == PACKAGE or layer is None else layer


def _module_name(package_dir: Path, path: Path) -> str:
    parts = list(path.relative_to(package_dir.parent).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _imports(tree: ast.Module, module: str, is_package: bool) -> Iterator[tuple[int, str, bool]]:
    """Yield ``(line, imported_name, in_function)`` for every static or literal dynamic import."""
    package_parts = module.split(".") if is_package else module.split(".")[:-1]

    def walk(node: ast.AST, in_function: bool) -> Iterator[tuple[int, str, bool]]:
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name, in_function
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base_parts = package_parts[: len(package_parts) - (node.level - 1)]
                base = ".".join([*base_parts, *([node.module] if node.module else [])])
            else:
                base = node.module or ""
            for alias in node.names:
                yield (
                    node.lineno,
                    base if alias.name == "*" else f"{base}.{alias.name}",
                    in_function,
                )
        elif isinstance(node, ast.Call) and node.args:
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            first = node.args[0]
            if (
                name in {"import_module", "__import__"}
                and isinstance(first, ast.Constant)
                and isinstance(first.value, str)
                and not first.value.startswith(".")
            ):
                yield node.lineno, first.value, in_function
        child_in_fn = in_function or isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        for child in ast.iter_child_nodes(node):
            yield from walk(child, child_in_fn)

    yield from walk(tree, False)


def check_package(package_dir: Path) -> list[Violation]:
    """Return every boundary violation in the package rooted at ``package_dir``."""
    violations: list[Violation] = []
    for path in sorted(package_dir.rglob("*.py")):
        module = _module_name(package_dir, path)
        layer = layer_of(module)
        if layer is None:
            violations.append(
                Violation(path, 1, module, "-", "module belongs to no layer of SPEC §1")
            )
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        optional_extras = LAZY_OPTIONAL_EXTRAS.get(module, frozenset())
        for line, imported, in_function in _imports(tree, module, path.name == "__init__.py"):
            top = imported.split(".")[0]
            if top in REPO_ONLY_TREES:
                violations.append(
                    Violation(path, line, module, imported, f"src/ must never import {top}/")
                )
            elif top == PACKAGE:
                target = _target_layer(imported)
                if target not in ALLOWED[layer]:
                    allowed = ", ".join(sorted(ALLOWED[layer]))
                    reason = f"{layer} may import only: {allowed}"
                    violations.append(Violation(path, line, module, imported, reason))
            elif layer in STDLIB_ONLY and top not in sys.stdlib_module_names:
                if top in optional_extras:
                    if not in_function:
                        reason = f"optional extra {top} must be imported lazily inside a function"
                        violations.append(Violation(path, line, module, imported, reason))
                else:
                    reason = f"{layer} may import only the standard library outside {PACKAGE}"
                    violations.append(Violation(path, line, module, imported, reason))
    return violations


def main() -> int:
    package_dir = Path(__file__).resolve().parents[1] / "src" / PACKAGE
    violations = check_package(package_dir)
    for violation in violations:
        print(violation)
    if violations:
        print(FIX_HINT)
        return 1
    print(f"boundaries: ok ({PACKAGE})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
