"""Which shell commands are gate runs: tests, linters and type checkers.

agent-runs keeps its own list rather than importing growth-checks. The name a
command maps to, with the repo it ran in, is the key for the hourly cap, so
``uv run pytest -k a`` and ``pytest tests`` in one repo count as the same gate.
"""

from __future__ import annotations

import re
from pathlib import Path

_GATES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("pytest", re.compile(r"\bpytest\b")),
    (
        "cargo",
        re.compile(r"\bcargo\s+(?:\+\S+\s+)?(test|nextest|clippy|check|build)\b"),
    ),
    ("just", re.compile(r"\bjust\s+(check|test|gate)\b")),
    ("make", re.compile(r"\bmake\b[^;&|\n]*?\s(check|test|gate)\b")),
    ("npm", re.compile(r"\b(?:npm|pnpm|yarn)\s+(?:run\s+)?(test)\b")),
    ("ruff", re.compile(r"\bruff\s+(check)\b")),
    ("basedpyright", re.compile(r"\bbasedpyright\b")),
    ("mypy", re.compile(r"\bmypy\b")),
    ("bats", re.compile(r"\bbats\b")),
    ("shellcheck", re.compile(r"\bshellcheck\b")),
    ("go", re.compile(r"\bgo\s+(test|vet)\b")),
    ("test-all", re.compile(r"(?:^|[\s/])test-all\.bash\b")),
)


def gate_name(command: str) -> str | None:
    """A stable name for the gate a shell command runs, or None."""
    for name, pattern in _GATES:
        match = pattern.search(command)
        if match is None:
            continue
        if match.groups():
            return f"{name} {match.group(1)}"
        return name
    return None


def git_root(cwd: str) -> str:
    """The repo holding ``cwd``, found by looking for ``.git``; empty when none.

    No subprocess, so it is cheap enough for every gate run.
    """
    if not cwd:
        return ""
    start = Path(cwd)
    for folder in (start, *start.parents):
        if (folder / ".git").exists():
            return str(folder)
    return ""


def common_dir(root: Path) -> Path | None:
    """The git common dir of a worktree, read from its ``.git`` entry with no
    subprocess: a folder for the main checkout, or a ``gitdir:`` file whose
    folder names the common dir in ``commondir``."""
    dot_git = root / ".git"
    if dot_git.is_dir():
        return dot_git.resolve()
    try:
        line = dot_git.read_text().strip()
    except OSError:
        return None
    if not line.startswith("gitdir:"):
        return None
    gitdir = (root / line.removeprefix("gitdir:").strip()).resolve()
    try:
        common = (gitdir / "commondir").read_text().strip()
    except FileNotFoundError:
        return gitdir
    except OSError:
        return None
    return (gitdir / common).resolve()
