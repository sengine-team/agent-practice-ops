"""Tests for gate names and failure words."""

from __future__ import annotations

import pytest
from agent_runs.gates import gate_name
from agent_runs.signature import looks_failed


@pytest.mark.parametrize(
    ("command", "name"),
    [
        ("uv run pytest -q tests", "pytest"),
        ("cd x && cargo test --all", "cargo test"),
        ("cargo +nightly clippy -- -D warnings", "cargo clippy"),
        ("just check", "just check"),
        ("make -C sub gate", "make gate"),
        ("pnpm run test", "npm test"),
        ("uv run ruff check scripts", "ruff check"),
        ("uv run basedpyright scripts", "basedpyright"),
        ("./test-all.bash", "test-all"),
        ("go test ./...", "go test"),
        ("git status", None),
        ("ruff format scripts", None),
    ],
)
def test_gate_names(command: str, name: str | None) -> None:
    assert gate_name(command) == name


@pytest.mark.parametrize(
    ("output", "failed"),
    [
        ("FAILED tests/test_a.py::test_x", True),
        ("Traceback (most recent call last):", True),
        ("error: could not compile `x`", True),
        ("thread 'main' panicked at src/lib.rs", True),
        ("make: *** [gate] exited with non-zero status", True),
        ("test result: ok. 5 passed; 0 failed; 0 ignored", False),
        ("0 errors, 0 warnings, 0 notes", False),
        ("All checks passed!", False),
        ("12 passed in 0.40s", False),
    ],
)
def test_failure_words(output: str, failed: bool) -> None:
    assert looks_failed(output) is failed
