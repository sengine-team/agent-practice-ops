"""Tests for human-readable run titles, concise descriptions, and JSON summaries."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
from agent_runs import claims, cli, collide, hook, ledger, paths, summary, units
from agent_runs.declare import describe, parse_short
from agent_runs.runs import create_run, load_run, locked_session
from agent_runs.titles import derive_title, run_title

if TYPE_CHECKING:
    from collections.abc import Iterator

NOW = 1_800_000_000.0
FIXTURES = Path(__file__).parent / "fixtures"

PLAN = """# A plan

## Units

| id | title | modules | depends_on | skeleton | check | tier | mode | irreversibility |
|----|-------|---------|------------|----------|-------|------|------|-----------------|
| a | Core | core | - | no | `true` | T2-build | build | 1 |
| b | Schema | schema | - | no | `true` | T2-build | build | 3 |
"""

SPRAWL = """[growth]
tests = ["tests/**"]

[[module]]
name = "core"
paths = ["src/core/**"]
budget_lines = 1000
reason = "core"

[[module]]
name = "schema"
paths = ["src/schema/**"]
budget_lines = 1000
reason = "schema"
"""


@pytest.fixture(autouse=True)
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    empty = tmp_path / "gitconfig"
    _ = empty.write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for key in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{key}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{key}_EMAIL", "test@example.invalid")
    for key in ("CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "AGENT_RUNS_UNIT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(hook, "progress_stamp", lambda _run, _repos: (0.0, ""))
    return tmp_path / "state"


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def _init_repo(tmp_path: Path, name: str = "demo-repo") -> Path:
    repo = tmp_path / name
    files = {
        "docs/plans/run.md": PLAN,
        ".gitignore": ".worktrees/\n",
        "agent-practice-sprawl.toml": SPRAWL,
        "src/core/a.py": "x = 1\n",
    }
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        _ = (repo / rel).write_text(text)
    _ = _git(repo, "init", "-q", "-b", "main")
    _ = _git(repo, "add", "-A")
    _ = _git(repo, "commit", "-q", "-m", "init")
    return repo.resolve()


def test_derive_title_handles_short_clause_word_and_empty_fallbacks() -> None:
    assert derive_title("Fix cache invalidation") == "Fix cache invalidation"
    long_goal = (
        "Add human-readable run names/titles, descriptions, and richer overseer "
        "context to agent-runs and oversee-runs"
    )
    assert (
        derive_title(long_goal) == "Add human-readable run names/titles, descriptions"
    )
    no_punct = (
        "Refactor the entire background worker queue scheduler across every "
        "repository without losing any state"
    )
    derived = derive_title(no_punct)
    assert derived.endswith("…")
    assert len(derived) <= 50
    assert derive_title("", project="demo-repo") == "demo-repo run"
    assert (
        derive_title("", project="demo-repo", source="overnight")
        == "demo-repo overnight"
    )
    assert derive_title("", source="loop") == "loop run"
    assert derive_title("") == "Untitled run"


def test_start_explicit_title_description_and_repo_recording(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _init_repo(tmp_path, "alpha-app")
    code = cli.main(
        [
            "start",
            "2h",
            "--title",
            "Run names & overseer",
            "--description",
            "Show titles and descriptions across CLI and oversee-runs",
        ],
        now=NOW,
        cwd=str(repo),
    )
    assert code == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith('Run "Run names & overseer" (r-')
    assert '"Show titles and descriptions across CLI and oversee-runs"' in lines[0]

    code = cli.main(["list", "--json"], now=NOW + 600)
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload["runs"]) == 1
    entry = payload["runs"][0]
    assert entry["title"] == "Run names & overseer"
    assert (
        entry["description"]
        == "Show titles and descriptions across CLI and oversee-runs"
    )
    assert entry["project"] == "alpha-app"
    assert entry["repo"] == str(repo)
    assert entry["time_remaining"] == "1h50m left"
    assert entry["time_remaining_s"] == 6600


def test_old_run_json_without_title_loads_and_auto_derives_title() -> None:
    run = parse_short("4h Build issue log triage dashboard for operators", NOW)
    create_run(run)
    path = paths.run_dir(run.id) / "run.json"
    raw = cast("dict[str, object]", json.loads(path.read_text()))
    _ = raw.pop("title", None)
    _ = path.write_text(json.dumps(raw))
    loaded = load_run(run.id)
    assert loaded is not None
    assert loaded.title == ""
    assert run_title(loaded) == "Build issue log triage dashboard for operators"
    assert describe(loaded).startswith(
        f'Run "Build issue log triage dashboard for operators" ({run.id}):'
    )


def test_list_and_status_json_include_progress_blockers_and_time_remaining(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _init_repo(tmp_path, "beta-service")
    run = parse_short(
        "4h Roll out search indexing, pagination, and observability dashboards", NOW
    )
    run.title = "Search rollout"
    create_run(run)
    monkeypatch.setenv("AGENT_RUNS_RUN_ID", run.id)
    assert cli.main(["units", "init", "docs/plans/run.md"], now=NOW, cwd=str(repo)) == 0
    found = units.load_units(repo, run.id)
    assert found is not None
    assert units.record_approval(repo, run.id, units.approve_phrase(found), NOW)
    folder = units.units_dir(repo, run.id)
    assert folder is not None
    got = claims.claim(
        repo,
        run.id,
        "a",
        "sess-1",
        str(tmp_path / "wt-a"),
        f"run/{run.id}/a",
        NOW + 10,
        base="0" * 40,
    )
    assert not isinstance(got, str)
    ledger.append(
        folder, "need", NOW + 20, session="sess-1", unit="a", text="need API key"
    )
    ledger.append(
        folder,
        collide.COLLISION,
        NOW + 25,
        branch=f"run/{run.id}/a",
        other=f"run/{run.id}/b",
        paths=["src/core/a.py"],
    )
    _ = capsys.readouterr()

    assert cli.main(["list"], now=NOW + 600) == 0
    list_line = capsys.readouterr().out.strip()
    assert list_line.startswith(f"[beta-service] Search rollout ({run.id})")
    assert "3h50m left" in list_line
    assert "0/2 merged, 1 active" in list_line
    assert "blockers: 3" in list_line
    assert "— Roll out search indexing" in list_line

    assert cli.main(["status", run.id, "--json"], now=NOW + 600) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["title"] == "Search rollout"
    assert data["project"] == "beta-service"
    assert data["progress"]["claimed"] == 1
    assert data["progress"]["active_workers"] == 1
    assert any("unit b: needs consult approval" in b for b in data["blockers"])
    assert any("need (a): need API key" in b for b in data["blockers"])
    assert any("collision:" in b for b in data["blockers"])

    assert cli.main(["status", "--json"], now=NOW + 600) == 0
    all_live = json.loads(capsys.readouterr().out)
    assert [r["id"] for r in all_live["runs"]] == [run.id]

    assert cli.main(["status", run.id], now=NOW + 600) == 0
    status_text = capsys.readouterr().out
    assert f'Run "Search rollout" ({run.id}):' in status_text
    assert f"Project: beta-service ({repo})" in status_text
    assert "3h50m left" in status_text
    assert "Blockers:" in status_text


def test_time_remaining_overdue_and_ended() -> None:
    run = parse_short("1h quick fix", NOW)
    secs, label = summary.time_remaining(run, NOW + 4200)
    assert secs == -600
    assert label == "overdue 10m"
    run.status = "ended"
    assert summary.time_remaining(run, NOW + 4200) == (0, "ended")


def test_spawn_route_start_does_not_bind_calling_session(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = cast(
        "dict[str, object]",
        json.loads((FIXTURES / "claude-post-bash.json").read_text()),
    )
    payload = cast("dict[str, object]", data["payload"])
    payload.pop("agent_id", None)
    payload.pop("agent_type", None)
    payload["cwd"] = str(tmp_path)
    run = parse_short("2h spawned run", NOW)
    create_run(run)
    payload["tool_input"] = {
        "command": 'agent-runs start 2h "spawned run" --spawn-route --kind agy'
    }
    payload["tool_response"] = {"stdout": f"{describe(run)}\n", "stderr": ""}
    _ = hook.handle("claude", "PostToolUse", payload, environ={}, now=NOW + 1)
    with locked_session("54d0d384-0aad-4761-93aa-529d4ac9903f") as session:
        assert session.run_id is None
    _ = capsys.readouterr()
