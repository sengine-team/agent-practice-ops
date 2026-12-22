"""Gate output signatures, so the same failure is recognised when reworded."""

from __future__ import annotations

import hashlib
import re

TAIL_LINES = 40

# Order matters: timestamps and paths hold digits, so they go first.
_PLACEHOLDERS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?"
            r"|\b\d{1,2}:\d{2}:\d{2}(?:[.,]\d+)?\b"
        ),
        "<time>",
    ),
    (re.compile(r"[\w.~@+-]*(?:/[\w.~@+-]+)+/?"), "<path>"),
    # A 0x-prefixed run is hex by its prefix. Any other run needs a digit and an
    # a-f letter, so a digit-only run such as a 6-digit timing is left to <n>.
    (
        re.compile(
            r"\b(?:0x(?=[0-9a-fA-F]*\d)|(?=[0-9a-fA-F]*\d)(?=[0-9a-fA-F]*[a-fA-F]))[0-9a-fA-F]{6,}\b"
        ),
        "<hex>",
    ),
    # A letter-free run of digits is a number, even when it is a short SHA that
    # happens to have no a-f letter, so `commit 1234567` normalizes to <n>.
    (re.compile(r"\d+"), "<n>"),
)

# Words that mean a gate failed, for hosts that give no exit code (Codex).
# "0 failed" and "0 errors" are passing summaries, so a bare zero is excluded.
_FAILURE = re.compile(
    r"\bFAILED\b|\bFAILURES\b|(?<!\b0 )\bfailed\b|\berror(?:\[\w+\])?:|\bError\b|\bERROR\b"
    r"|\bTraceback\b|\bpanicked\b|exit code [1-9]|exited with (?:a )?non-zero"
)


def normalize(output: str) -> str:
    """The last 40 lines with times, paths, hex strings and numbers replaced."""
    lines = [line.rstrip() for line in output.splitlines()[-TAIL_LINES:]]
    text = "\n".join(lines)
    for pattern, placeholder in _PLACEHOLDERS:
        text = pattern.sub(placeholder, text)
    return text


def gate_signature(output: str) -> str:
    """sha256 of the normalized output tail, shortened to 16 hex digits."""
    return hashlib.sha256(normalize(output).encode()).hexdigest()[:16]


def looks_failed(output: str) -> bool:
    """Whether a gate's output reads as a failure."""
    return _FAILURE.search(output) is not None


def defect(gate: str, repo: str, output: str) -> tuple[str, str]:
    """A failing gate run's defect ID and evidence.

    The ID is ``<gate>@<repo>:<head>``: ``<head>`` hashes the first failure
    line of the tail, normalized, or is the whole signature when no line
    reads as a failure. The evidence is the whole tail's signature.
    """
    evidence = gate_signature(output)
    head = evidence
    for line in output.splitlines()[-TAIL_LINES:]:
        if _FAILURE.search(line):
            head = hashlib.sha256(normalize(line).encode()).hexdigest()[:12]
            break
    return f"{gate}@{repo}:{head}", evidence
