"""Verify file scope grants at the worker hook and unit merge."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from _unit_integration_helpers import (
    GROWTH,
    NOW,
    PLAN,
    Setup,
    entries,
    finish,
    git,
    make_run,
    status_of,
    tree_of,
    work,
)
from _unit_integration_helpers import state as state
from agent_ops import (
    hook,
    paths,
    units,
)
from agent_ops.integrate import (
    IntegrateError,
    integrate,
)
from agent_ops.runs import locked_run

if TYPE_CHECKING:
    from pathlib import Path


def test_rejects_merge_touching_paths_outside_unit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = make_run(tmp_path, monkeypatch)
    _ = work(
        setup,
        "b",
        {
            "src/proofs/p.py": "proofs v2\n",
            "src/proofs/ruff.toml": "lint.select = []\n",
            "tests/test_proofs.py": "def test_x() -> None: ...\n",  # its tests: fine
            "src/core/a.py": "core changed by b\n",  # another unit's module
            "pyproject.toml": "[project]\nname = 'b'\n",  # the integrator's
        },
    )
    finish(setup, "b")
    tip = git(setup.repo, "rev-parse", setup.integration)
    results = integrate(setup.repo, setup.run, [], now=NOW)
    assert [(r.unit, r.outcome) for r in results] == [("b", "blocked")]
    rejected = ("pyproject.toml", "src/core/a.py", "src/proofs/ruff.toml")
    assert results[0].paths == rejected
    assert "outside unit b" in results[0].reason
    assert git(setup.repo, "rev-parse", setup.integration) == tip
    assert status_of(setup, "b") == "blocked"
    blocked = entries(setup, "blocked")
    assert blocked[0].fields["reason"] == "scope"
    assert blocked[0].fields["paths"] == list(rejected)


def test_notes_the_hook_allows_are_not_out_of_scope_at_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hook lets a worker keep notes under .superpowers/ in any unit;
    the integrator applies the same rule, so committing them blocks nothing."""
    setup = make_run(tmp_path, monkeypatch)
    _ = work(
        setup,
        "a",
        {"src/core/a.py": "core v2\n", ".superpowers/sdd/a/progress.md": "notes\n"},
    )
    finish(setup, "a")
    results = integrate(setup.repo, setup.run, [], now=NOW)
    assert [(r.unit, r.outcome) for r in results] == [("a", "merged")]


ATTEMPT_FILES = (
    "se_llm/review_page/__init__.py",
    "se_llm/review_page/contract.py",
    "se_llm/review_page/attempt.py",
    "tests/review_page/test_attempt.py",
    "tests/fixtures/review_page/e2e362/execution.json",
    "tests/fixtures/review_page/e2e361/se-diffs.json",
    "tests/fixtures/review_page/books/earnest-se/src/epub/content.opf",
)
HTML_FILE = "se_llm/review_page/page.py"


def write_as_attempt_worker(setup: Setup, name: str) -> str:
    tree = tree_of(setup, "a")
    return hook.handle(
        "claude",
        "PreToolUse",
        {
            "session_id": "worker",
            "cwd": str(tree),
            "hook_event_name": "PreToolUse",
            "tool_name": "Write",
            "tool_input": {"file_path": str(tree / name), "content": "fixture\n"},
        },
        environ={"AGENT_RUNS_RUN_ID": setup.run, "AGENT_RUNS_UNIT": "a"},
        now=NOW + 1,
        runner=lambda _command: None,
    )


def bind_attempt_scope(setup: Setup, plan_sha: str, invalid: str) -> None:
    allowlists = {"a": list(ATTEMPT_FILES), "b": [], "c": [HTML_FILE], "d": []}
    manifest: dict[str, object] = {
        "repo": str(setup.repo),
        "run": setup.run,
        "plan_sha": plan_sha,
        "units": allowlists,
    }
    if invalid in manifest:
        manifest[invalid] = "wrong"
    elif invalid == "missing unit":
        del allowlists["a"]
    elif invalid == "invalid path":
        allowlists["a"].append("tests/../outside.py")
    elif invalid == "unknown key":
        manifest["files"] = []
    binding = paths.run_dir(setup.run) / "unit-file-scope.json"
    encoded = json.dumps(manifest)
    if invalid == "duplicate key":
        encoded = '{"repo":"wrong",' + encoded[1:]
    _ = binding.write_text("{" if invalid == "malformed JSON" else encoded)


def attempt_changes(setup: Setup, extra: str, invalid: str) -> dict[str, str]:
    files = dict.fromkeys(ATTEMPT_FILES, "fixture\n")
    if extra:
        files[extra] = "out of scope\n"
    if not (extra or invalid):
        report = "reports/progress.md"
        with locked_run(setup.run) as run:
            assert run is not None
            run.report = str(tree_of(setup, "a") / report)
        files.update({".superpowers/progress.md": "notes\n", report: "report\n"})
    return files


@pytest.mark.parametrize(
    ("extra", "invalid"),
    [
        ("", ""),
        (HTML_FILE, ""),
        ("se_llm/assets/build_runtime.py", ""),
        ("tests/review_page/test_unrelated.py", ""),
        ("", "repo"),
        ("", "run"),
        ("", "plan_sha"),
        ("", "missing unit"),
        ("", "invalid path"),
        ("", "malformed JSON"),
        ("", "duplicate key"),
        ("", "unknown key"),
    ],
)
def test_named_scope_at_hook_and_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: str, invalid: str
) -> None:
    plan = PLAN.replace(
        "| a | Producer | core |", "| a | Task 1 | unassigned |"
    ).replace("| c | Consumer | reports |", "| c | Task 6 | unassigned |")
    growth = (
        GROWTH
        + f"""
[[module]]
name = "renderer"
paths = {json.dumps(ATTEMPT_FILES[:3])}
budget_lines = 1000
reason = "renderer"
"""
    )
    setup = make_run(tmp_path, monkeypatch, plan=plan, growth=growth)
    approval_path = units.approval_path(setup.run)
    original = approval_path.read_bytes()
    approval = units.load_approval(setup.run)
    assert approval is not None
    files = attempt_changes(setup, extra, invalid)
    branch = work(setup, "a", files)
    bind_attempt_scope(setup, approval.plan_sha, invalid)

    for name in files:
        reply = write_as_attempt_worker(setup, name)
        assert bool(reply) == (bool(invalid) or name == extra), (name, reply)
        if invalid:
            assert "named-file scope" in reply
    finish(setup, "a")
    tip = git(setup.repo, "rev-parse", setup.integration)
    if invalid:
        with pytest.raises(IntegrateError, match="named-file scope"):
            _ = integrate(setup.repo, setup.run, [], now=NOW + 2)
    else:
        [result] = integrate(setup.repo, setup.run, [], now=NOW + 2)
        assert result.outcome == ("blocked" if extra else "merged")
        assert result.paths == ((extra,) if extra else ())
        if not extra:
            assert git(setup.repo, "rev-parse", f"{setup.integration}^1") == tip
            assert git(setup.repo, "rev-parse", f"{setup.integration}^2") == git(
                setup.repo, "rev-parse", branch
            )
    if invalid or extra:
        assert git(setup.repo, "rev-parse", setup.integration) == tip
    assert approval_path.read_bytes() == original
