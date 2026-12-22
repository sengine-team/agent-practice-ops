"""Tests for gate names and failure words."""

from __future__ import annotations

import pytest
from agent_ops.gates import gate_name
from agent_ops.signature import defect, gate_signature, looks_failed, normalize

# Three runs of one failure. Only the timestamp, pid and timing differ, and the
# timing has 5, 6 and 5 digits, so the digit run must not decide the signature.
SAME_FAILURE_RUNS: tuple[str, ...] = (
    "Exit code 1\ncollected 3 items\n"
    "FAILED tests/test_export.py::test_csv at 11:09:13 (pid 353245)\n"
    "1 failed, 2 passed in 0.04217 s",
    "Exit code 1\ncollected 3 items\n"
    "FAILED tests/test_export.py::test_csv at 11:09:15 (pid 353314)\n"
    "1 failed, 2 passed in 0.029293 s",
    "Exit code 1\ncollected 3 items\n"
    "FAILED tests/test_export.py::test_csv at 11:09:17 (pid 353856)\n"
    "1 failed, 2 passed in 0.03802 s",
)


def test_long_digit_runs_share_a_gate_signature() -> None:
    signatures = {gate_signature(output) for output in SAME_FAILURE_RUNS}
    assert len(signatures) == 1


def test_git_sha_normalizes_to_hex() -> None:
    assert normalize("commit a1b2c3d4e5 failed") == "commit <hex> failed"


def test_letter_free_digit_runs_are_numbers_even_as_short_shas() -> None:
    assert normalize("commit 1234567 failed") == "commit <n> failed"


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


def test_defect_ignores_line_numbers_and_paths() -> None:
    first = "/home/a/x.py:12: AssertionError\nFAILED t.py::test_x - assert 3 == 4"
    second = "/tmp/b/x.py:40: AssertionError\nFAILED t.py::test_x - assert 3 == 4"
    assert defect("pytest", "/r", first) == defect("pytest", "/r", second)


def test_defect_id_stays_when_a_second_failure_is_appended() -> None:
    first = "FAILED t.py::test_x - assert 3 == 4"
    more = first + "\nFAILED t.py::test_y - assert 1 == 2"
    one, two = defect("pytest", "/r", first), defect("pytest", "/r", more)
    assert one[0] == two[0]
    assert one[1] != two[1]


def test_defect_without_a_failure_line_uses_the_signature() -> None:
    tail = "something went sideways"
    assert defect("make", "/r", tail) == (
        f"make@/r:{gate_signature(tail)}",
        gate_signature(tail),
    )
