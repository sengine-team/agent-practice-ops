"""`plan verify --sha` runs contracts in scratch and records per-unit verdicts."""

import json
import os
import subprocess
import tempfile
from pathlib import Path

import pytest
from agent_ops import hook
from agent_ops.cli import main
from agent_ops.verification_receipt import receipts_path, verdict
from agent_ops.verification_scratch import CheckResult

_DISPATCH = "d-20261220-1100-bbbb"
_PLAN = """# Demo

## Units

| id | title |
| --- | --- |
| u1 | Shipped |
| u2 | Partial |
| u3 | Missing node |
| u4 | Live only |
| u5 | Unlinked |

## Acceptance contract

```toml
[[unit]]
id = "u1"
[[unit.check]]
kind = "path"
path = "tests/test_demo.py"
[[unit.check]]
kind = "pytest"
node = "tests/test_demo.py::test_ok"
[[unit.check]]
kind = "cli"
argv = ["plugin/scripts/agent-ops", "hello"]
expect = "hello"

[[unit]]
id = "u2"
[[unit.check]]
kind = "pytest"
node = "tests/test_demo.py::test_ok"
[[unit.check]]
kind = "pytest"
node = "tests/test_demo.py::test_flag"

[[unit]]
id = "u3"
[[unit.check]]
kind = "pytest"
node = "tests/test_demo.py::test_nope"

[[unit]]
id = "u4"
[[unit.check]]
kind = "live"
argv = ["agent-ops", "--help"]
expect = "usage"
[[unit.check]]
kind = "manual"
reviewer = "expert"

[[unit]]
id = "u5"
[[unit.check]]
kind = "path"
path = "tests/test_demo.py"
```
"""
_TESTS = """from pathlib import Path


def test_ok():
    assert True


def test_flag():
    assert Path("flag.txt").read_text().strip() == "ok"
"""
_SCRIPT = """#!/bin/sh
echo "home=$HOME"
echo "state=${AGENT_OPS_STATE_DIR:-unset}"
echo "temp=$TMPDIR"
touch "$HOME/marker"
echo "$1"
"""


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }
    done = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    return done.stdout.strip()


def _commit(repo: Path, files: dict[str, str], message: str) -> str:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        _ = path.write_text(text, encoding="utf-8")
        if name.startswith("plugin/scripts/"):
            path.chmod(0o755)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    sha = _commit(
        repo,
        {
            "docs/plan.md": _PLAN,
            "tests/test_demo.py": _TESTS,
            "plugin/scripts/agent-ops": _SCRIPT,
            "flag.txt": "ok\n",
        },
        "base",
    )
    return repo, sha


def _link(repo: Path, sha: str, *units: str) -> None:
    for unit in units:
        assert (
            main(
                [
                    "plan",
                    "links",
                    "add",
                    "--repo",
                    str(repo),
                    "--commit",
                    sha,
                    "--plan",
                    "docs/plan.md",
                    "--unit",
                    unit,
                    "--dispatch",
                    _DISPATCH,
                ]
            )
            == 0
        )


def _verify(repo: Path, sha: str, *extra: str) -> int:
    plan = str(repo / "docs" / "plan.md")
    return main(["plan", "verify", plan, "--sha", sha, "--repo", str(repo), *extra])


def _receipts() -> list[dict[str, object]]:
    path = receipts_path()
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _verdicts(receipt: dict[str, object]) -> dict[str, str]:
    units = receipt["units"]
    assert isinstance(units, list)
    return {str(row["id"]): str(row["verdict"]) for row in units}


def test_fixture_contract_gives_each_verdict(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, sha = _repo(tmp_path)
    _link(repo, sha, "u1", "u2", "u3", "u4")

    assert _verify(repo, sha) == 1

    (receipt,) = _receipts()
    assert _verdicts(receipt) == {
        "u1": "shipped",
        "u2": "shipped",
        "u3": "missing",
        "u4": "not-run",
        "u5": "unlinked",
    }
    assert receipt["mode"] == "sha"
    assert receipt["commit"] == sha
    assert receipt["on_origin"] == "unknown"
    assert str(receipt["id"]).startswith("v-")
    out = capsys.readouterr().out
    assert "u5       unlinked       no ledger link resolves to this commit" in out


def test_missing_test_node_fails_and_partial_counts_passes(tmp_path: Path) -> None:
    repo, base = _repo(tmp_path)
    broken = _commit(repo, {"flag.txt": "no\n"}, "break flag")
    _link(repo, base, "u2", "u3")

    assert _verify(repo, broken, "--unit", "u2", "--unit", "u3") == 1

    (receipt,) = _receipts()
    assert _verdicts(receipt) == {"u2": "partial", "u3": "missing"}
    assert receipt["limited_to"] == ["u2", "u3"]
    units = receipt["units"]
    assert isinstance(units, list)
    (missing_check,) = units[1]["checks"]
    assert missing_check["outcome"] == "fail"
    assert "not found" in missing_check["output"]


def test_regressed_against_prior_receipt(tmp_path: Path) -> None:
    repo, base = _repo(tmp_path)
    _link(repo, base, "u2")
    assert _verify(repo, base, "--unit", "u2") == 0
    broken = _commit(repo, {"flag.txt": "no\n"}, "break flag")

    assert _verify(repo, broken, "--unit", "u2") == 1

    first, second = _receipts()
    assert _verdicts(first) == {"u2": "shipped"}
    assert _verdicts(second) == {"u2": "regressed"}


def test_checks_write_only_inside_scratch_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, sha = _repo(tmp_path)
    scratch = tmp_path / "tmp"
    scratch.mkdir()
    monkeypatch.setenv("TMPDIR", str(scratch))
    monkeypatch.setattr(tempfile, "tempdir", None)
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(tmp_path / "live-state"))
    _link(repo, sha, "u1")

    assert _verify(repo, sha, "--unit", "u1") == 0

    receipt = json.loads(
        (tmp_path / "live-state" / "verification" / "receipts.jsonl").read_text()
    )
    cli = receipt["units"][0]["checks"][2]
    assert cli["outcome"] == "pass"
    home = next(line for line in cli["output"].splitlines() if line.startswith("home="))
    assert home.startswith(f"home={scratch}/agent-ops-verify-")
    assert "state=unset" in cli["output"]
    # A temp folder shared with another pytest run loses files while in use.
    assert (
        f"temp={home.removeprefix('home=').removesuffix('/home')}/t\n" in cli["output"]
    )
    assert not (Path.home() / "marker").exists()
    assert list(scratch.iterdir()) == []
    assert sorted(p.name for p in (tmp_path / "live-state").rglob("*.jsonl")) == [
        "links.jsonl",
        "receipts.jsonl",
    ]
    assert "detached" not in _git(repo, "worktree", "list")


def test_contract_flag_and_no_contract(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, sha = _repo(tmp_path)
    bare = _commit(repo, {"docs/plan.md": "# Demo\n"}, "drop contract")
    assert _verify(repo, bare) == 2
    assert "no-contract" in capsys.readouterr().out

    outside = tmp_path / "contract.md"
    _ = outside.write_text(_PLAN, encoding="utf-8")
    _link(repo, sha, "u5")
    assert _verify(repo, bare, "--contract", str(outside), "--unit", "u5") == 0
    (receipt,) = _receipts()
    assert receipt["contract_source"] == str(outside)
    assert (
        main(["plan", "receipts", str(repo / "docs" / "plan.md"), "--repo", str(repo)])
        == 0
    )
    assert "shipped=1" in capsys.readouterr().out


def test_verdict_table_order() -> None:
    passed = CheckResult("path", "a", "pass")
    failed = CheckResult("path", "b", "fail")
    skipped = CheckResult("live", "c", "not-run")
    assert verdict((skipped,), linked=True, previously_shipped=True) == "not-run"
    assert (
        verdict((passed, failed), linked=True, previously_shipped=True) == "regressed"
    )
    assert verdict((failed,), linked=True, previously_shipped=False) == "missing"
    assert verdict((passed,), linked=False, previously_shipped=False) == "unlinked"
    assert verdict((failed,), linked=False, previously_shipped=False) == "missing"
    assert (
        verdict((passed, failed), linked=False, previously_shipped=False) == "partial"
    )
    assert verdict((passed, failed), linked=True, previously_shipped=False) == "partial"
    assert (
        verdict((passed, skipped), linked=True, previously_shipped=False) == "shipped"
    )


def test_read_only_guard_allows_plan_verify(tmp_path: Path) -> None:
    env = {"AGENT_RUNS_MODE": "route"}
    payload: dict[str, object] = {"session_id": "leader", "cwd": str(tmp_path)}

    def reply(command: str) -> str:
        payload.update(tool_name="Bash", tool_input={"command": command})
        return hook.handle("claude", "PreToolUse", payload, environ=env, now=2)

    assert reply("agent-ops plan verify docs/plan.md --sha HEAD") == ""
    assert "mutating" in reply('d=$(mktemp -d) && mv x "$d"')
