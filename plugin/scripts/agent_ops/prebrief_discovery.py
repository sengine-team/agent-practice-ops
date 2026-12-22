"""Locate the test auditor and select changed test paths."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops.prebrief_repo import main_checkout

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.prebrief_repo import CommandRunner


def find_test_audit(root: Path, run: CommandRunner) -> Path | None:
    """Prefer a local auditor, then the sibling builds checkout."""

    def lookup(checkout: Path) -> Path | None:
        for name in ("audit_tests.py", "test_audit.py"):
            script = checkout / "scripts" / name
            if script.is_file():
                return script
        return None

    local = lookup(root)
    if local is not None:
        return local
    main = main_checkout(root, run)
    return lookup(main.parent / "agent-practice-builds") if main else None


def test_candidate(root: Path, path: Path) -> bool:
    if (
        {"test", "tests", "__tests__"}.intersection(path.parts)
        or path.name.startswith("test_")
        or path.stem.endswith("_test")
        or path.suffix == ".bats"
        or path.stem.endswith((".test", ".spec"))
    ):
        return True
    if path.suffix != ".rs":
        return False
    try:
        with (root / path).open(encoding="utf-8", errors="replace") as stream:
            return any("#[" in line and "test" in line for line in stream)
    except OSError:
        return True
