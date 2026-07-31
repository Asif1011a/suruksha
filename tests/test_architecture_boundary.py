"""core/ must never import from domains/ -- the domain-agnostic boundary from docs/CLAUDE.md."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

CORE_DIR = Path(__file__).resolve().parent.parent / "core"


def _core_python_files() -> list[Path]:
    return sorted(CORE_DIR.rglob("*.py"))


def _imported_top_level_names(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                names.add(node.module.split(".")[0])
    return names


@pytest.mark.parametrize("path", _core_python_files(), ids=lambda p: str(p.relative_to(CORE_DIR)))
def test_core_file_does_not_import_domains(path: Path) -> None:
    assert "domains" not in _imported_top_level_names(path)
