"""Which shell commands are gate runs: tests, linters and type checkers.

agent-runs keeps its own list rather than importing growth-checks. The name a
command maps to is the key for the per-gate hourly cap, so ``uv run pytest -k
a`` and ``pytest tests`` count as the same gate.
"""

from __future__ import annotations

import re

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
