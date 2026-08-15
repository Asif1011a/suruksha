"""Every standalone entry point must import core/config.py (which calls
load_dotenv() once, at import time) before anything in it reads os.environ --
otherwise a value that works everywhere else silently doesn't work there. This
is exactly how evals/run_evals.py went unnoticed for a while: it read
MODEL_API_KEY/MODEL_NAME directly without ever loading .env (docs/BUGS_FOUND.md
bug 8). suraksha/cli.py had the identical gap, found the same way while writing
this test.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent

# Every module that gets run directly as a process's entry point -- not just
# imported as a library by one of the others -- and therefore must load .env
# itself rather than relying on something upstream having already done it.
# This is a fixed, hand-maintained list: "is this an entry point" isn't
# something a file's own AST can answer, unlike core/'s domain boundary
# (tests/test_architecture_boundary.py), which is mechanically derivable from
# every file under one directory. Add to this list whenever a new standalone
# entry point (a new script, a new `python -m` command, a new CI/deploy
# hook) is introduced.
ENTRY_POINTS = [
    _ROOT / "api" / "main.py",
    _ROOT / "migrations" / "env.py",
    _ROOT / "evals" / "run_evals.py",
    _ROOT / "suraksha" / "cli.py",
    _ROOT / "scripts" / "warm_demo_cache.py",
]


def _imports_core_config(path: Path) -> bool:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "core" and any(alias.name == "config" for alias in node.names):
            return True
        if isinstance(node, ast.Import) and any(alias.name == "core.config" for alias in node.names):
            return True
    return False


@pytest.mark.parametrize("path", ENTRY_POINTS, ids=lambda p: str(p.relative_to(_ROOT)))
def test_entry_point_loads_dotenv(path: Path) -> None:
    assert path.exists(), f"{path} is listed as an entry point but no longer exists -- update ENTRY_POINTS"
    assert _imports_core_config(path), (
        f"{path.relative_to(_ROOT)} is a standalone entry point but doesn't import core.config -- "
        "os.environ reads in it (or anything it calls before core.config is imported elsewhere) "
        "won't see .env. See docs/BUGS_FOUND.md bug 8."
    )
