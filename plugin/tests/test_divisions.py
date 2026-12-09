"""Tests for divisions, prefix/remote resolution, hierarchy, briefs, and division oversee."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops import briefs, divisions, divisions_match, garden, oversee
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


def _init_git(repo: Path, remote_url: str = "") -> Path:
    git_dir = repo / ".git"
    git_dir.mkdir(parents=True, exist_ok=True)
    cfg = "[core]\n\trepositoryformatversion = 0\n"
    if remote_url:
        cfg += f'[remote "origin"]\n\turl = {remote_url}\n'
    _ = (git_dir / "config").write_text(cfg, encoding="utf-8")
    return repo


def _sample_divisions(tmp_path: Path) -> dict[str, divisions.Division]:
    raw = {
        "books": {
            "short": "books",
            "description": "Books parent",
            "cwd": str(tmp_path),
        },
        "pdomain": {
            "short": "pd",
            "parent": "books",
            "cwd": str(tmp_path / "pdomain"),
            "repo_prefixes": ["pdomain", "pd-"],
            "remote_prefixes": ["https://github.com/pdomain/"],
        },
        "series-engine": {
            "short": "se",
            "parent": "books",
            "repos": [str(tmp_path / "book-workbench")],
            "repo_prefixes": ["series-engine"],
            "remote_prefixes": ["https://github.com/sengine-team/"],
        },
        "agent-practice": {
            "short": "ap",
            "repo_prefixes": ["agent-practice-"],
        },
    }
    return divisions.parse_divisions(raw)


def test_resolve_by_explicit_prefix_remote_and_standalone(tmp_path: Path) -> None:
    divs = _sample_divisions(tmp_path)
    wb = _init_git(tmp_path / "book-workbench")
    pd_data = _init_git(tmp_path / "pdomain-data")
    oxipng = _init_git(
        tmp_path / "oxipng-pybind", "https://github.com/pdomain/oxipng-pybind"
    )
    lone = _init_git(tmp_path / "random-tool")

    assert divisions_match.resolve_division(wb, divs).name == "series-engine"
    assert divisions_match.resolve_division(pd_data, divs).name == "pdomain"
    assert divisions_match.resolve_division(oxipng, divs).name == "pdomain"
    standalone = divisions_match.resolve_division(lone, divs)
    assert standalone.standalone is True
    assert standalone.name == "random-tool"
    assert divisions.workspace_label(standalone) == "ovr:random-tool"


def test_short_labels_and_lookup_by_acronym(tmp_path: Path) -> None:
    divs = _sample_divisions(tmp_path)
    found = divisions.find_division("PD", divs)
    assert found is not None
    assert found.name == "pdomain"
    assert divisions.workspace_label(found) == "ovr:pd"
    assert divisions.worker_workspace_label(found) == "pd:ao"
    assert divisions.is_worker_workspace("ap:ao") is True
    assert divisions.is_worker_workspace("ovr:ap") is False
    assert divisions.agent_name(found) == "ovr-pd"
    assert divisions.workspace_label(None) == "oversee"
    assert divisions.agent_name(None) == "oversee"


def test_hierarchy_descendants_and_repos(tmp_path: Path) -> None:
    divs = _sample_divisions(tmp_path)
    _ = _init_git(tmp_path / "pdomain-data")
    _ = _init_git(tmp_path / "book-workbench")
    _ = _init_git(tmp_path / "agent-practice-ops")

    assert divisions_match.descendant_names("books", divs) == (
        "books",
        "pdomain",
        "series-engine",
    )
    books_repos = divisions_match.division_repos(
        divs["books"], divs, search_root=tmp_path
    )
    assert {r.name for r in books_repos} == {"pdomain-data", "book-workbench"}


def test_briefs_parent_rollup_and_resolve(tmp_path: Path, monkeypatch: object) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))  # type: ignore[attr-defined]
    divs = _sample_divisions(tmp_path)

    b1 = briefs.add_brief(
        briefs.BriefInput(
            division="pdomain",
            title="Mirror lag",
            summary="B2 mirror paused on rate limit",
            severity="blocker",
        ),
        now=1000.0,
    )
    b2 = briefs.add_brief(
        briefs.BriefInput(
            division="agent-practice",
            title="Sprawl ceiling",
            summary="Need budget review",
            severity="decision",
        ),
        now=1001.0,
    )

    books_briefs = briefs.list_briefs("books", divisions=divs)
    assert [b.id for b in books_briefs] == [b1.id]
    assert len(briefs.list_briefs()) == 2

    resolved = briefs.resolve_brief(b1.id, now=2000.0)
    assert resolved is not None
    assert resolved.resolved == 2000.0
    assert [b.id for b in briefs.list_briefs()] == [b2.id]


def test_oversee_division_does_not_pin_top(tmp_path: Path) -> None:
    divs = _sample_divisions(tmp_path)
    calls: list[list[str]] = []
    moved: list[str] = []

    def fake_herdr(args: Sequence[str]) -> CommandResult:
        calls.append(list(args))
        head = tuple(args[:2])
        if head == ("workspace", "list"):
            return CommandResult(0, json.dumps({"result": {"workspaces": []}}), "")
        if head == ("agent", "list"):
            return CommandResult(0, json.dumps({"result": {"agents": []}}), "")
        if head == ("workspace", "create"):
            return CommandResult(
                0,
                json.dumps(
                    {
                        "result": {
                            "root_pane": {"workspace_id": "wPD", "pane_id": "wPD:p1"}
                        }
                    }
                ),
                "",
            )
        return CommandResult(0, json.dumps({"result": {}}), "")

    res = oversee.ensure_oversee(
        oversee.OverseeOptions(division="pd", kind="agy"),
        runner=fake_herdr,
        move_fn=lambda ws, _sock: moved.append(ws),
        configured=divs,
    )
    assert res.label == "ovr:pd"
    assert res.moved_to_top is False
    assert moved == []
    ws_create = next(c for c in calls if c[:2] == ["workspace", "create"])
    assert "--label" in ws_create
    assert "ovr:pd" in ws_create
    assert "AGENT_RUNS_DIVISION=pdomain" in ws_create


def test_garden_includes_briefs_and_writes_division_digests(
    tmp_path: Path, monkeypatch: object
) -> None:
    state_dir = tmp_path / "state"
    cfg_dir = tmp_path / "config" / "agent-ops"
    cfg_dir.mkdir(parents=True)
    monkeypatch.setenv("XDG_STATE_HOME", str(state_dir))  # type: ignore[attr-defined]
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))  # type: ignore[attr-defined]
    repo = _init_git(tmp_path / "pdomain-data")
    _ = (cfg_dir / "config.toml").write_text(
        f'[divisions.pdomain]\nshort = "pd"\nrepos = ["{repo}"]\n',
        encoding="utf-8",
    )
    _ = briefs.add_brief(
        briefs.BriefInput(
            division="pdomain",
            title="Check corpus",
            summary="Verify batch 4",
            severity="decision",
        ),
        now=1700000000.0,
    )

    def fake_exec(argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        if argv[0] == "herdr":
            return CommandResult(0, json.dumps({"result": {"agents": []}}), "")
        return CommandResult(0, "", "")

    digest = garden.run_garden(
        garden.GardenOptions(since="24h", repos=(repo,)),
        now=1700000000.0,
        events_path=tmp_path / "none.jsonl",
        nightly_dir=tmp_path / "no-nightly",
        exec_fn=fake_exec,
    )
    assert any("Check corpus" in f for f in digest.findings)
    latest = state_dir / "agent-ops" / "garden" / "latest.md"
    div_md = state_dir / "agent-ops" / "garden" / "divisions" / "pdomain.md"
    assert latest.is_file()
    assert "Check corpus" in latest.read_text(encoding="utf-8")
    assert div_md.is_file()
    assert "Check corpus" in div_md.read_text(encoding="utf-8")


def test_clean_closes_finished_worker_panes_and_prunes_stale_sessions(
    tmp_path: Path,
) -> None:
    import os

    from agent_ops import clean

    state_dir = tmp_path / "state"
    sessions_dir = state_dir / "sessions"
    runs_dir = state_dir / "runs" / "r-live"
    sessions_dir.mkdir(parents=True)
    runs_dir.mkdir(parents=True)
    _ = (runs_dir / "run.json").write_text(
        json.dumps({"id": "r-live", "status": "running"}), encoding="utf-8"
    )
    old_stale = sessions_dir / "s-old.json"
    _ = old_stale.write_text(json.dumps({"run_id": "r-ended"}), encoding="utf-8")
    old_live = sessions_dir / "s-live.json"
    _ = old_live.write_text(json.dumps({"run_id": "r-live"}), encoding="utf-8")
    now = 1_700_000_000.0
    old_time = now - 10 * 86400
    os.utime(old_stale, (old_time, old_time))
    os.utime(old_live, (old_time, old_time))

    closed_cmds: list[list[str]] = []

    def fake_herdr(args: Sequence[str]) -> CommandResult:
        head = tuple(args[:2])
        if head == ("workspace", "list"):
            return CommandResult(
                0,
                json.dumps(
                    {
                        "result": {
                            "workspaces": [
                                {"workspace_id": "wAO", "label": "ap:ao"},
                                {"workspace_id": "wLEG", "label": "agent-runs:se-llm"},
                                {"workspace_id": "wOV", "label": "oversee"},
                                {"workspace_id": "wDIV", "label": "ovr:pd"},
                                {"workspace_id": "wUSR", "label": "se-llm"},
                            ]
                        }
                    }
                ),
                "",
            )
        if head == ("pane", "list"):
            return CommandResult(
                0,
                json.dumps(
                    {
                        "result": {
                            "panes": [
                                {
                                    "workspace_id": "wAO",
                                    "pane_id": "wAO:p1",
                                    "agent_status": "done",
                                    "focused": False,
                                },
                                {
                                    "workspace_id": "wAO",
                                    "pane_id": "wAO:p2",
                                    "agent_status": "working",
                                    "focused": False,
                                },
                                {
                                    "workspace_id": "wAO",
                                    "pane_id": "wAO:p3",
                                    "agent_status": "done",
                                    "focused": True,
                                },
                                {
                                    "workspace_id": "wLEG",
                                    "pane_id": "wLEG:p1",
                                    "agent_status": "done",
                                    "focused": False,
                                },
                                {
                                    "workspace_id": "wOV",
                                    "pane_id": "wOV:p1",
                                    "agent_status": "done",
                                    "focused": False,
                                },
                                {
                                    "workspace_id": "wUSR",
                                    "pane_id": "wUSR:p1",
                                    "agent_status": "done",
                                    "focused": False,
                                },
                            ]
                        }
                    }
                ),
                "",
            )
        if head == ("pane", "close"):
            closed_cmds.append(list(args))
            return CommandResult(0, json.dumps({"result": {}}), "")
        return CommandResult(0, json.dumps({"result": {}}), "")

    res = clean.run_clean(
        clean.CleanOptions(session_age="7d", include_done=True),
        now=now,
        runner=fake_herdr,
        state_dir=state_dir,
    )
    assert res.closed_panes == ("wAO:p1", "wLEG:p1")
    assert closed_cmds == [["pane", "close", "wAO:p1"], ["pane", "close", "wLEG:p1"]]
    assert res.pruned_sessions == (old_stale,)
    assert not old_stale.exists()
    assert old_live.exists()


def test_auto_brief_on_stop_is_idempotent(tmp_path: Path, monkeypatch: object) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))  # type: ignore[attr-defined]
    env = {
        "AGENT_OPS_DISPATCH_ID": "ao-flaky",
        "AGENT_OPS_DIVISION": "pdomain",
        "AGENT_OPS_REPO": "pdomain-data",
    }
    first = briefs.auto_brief_on_stop(env, now=1000.0)
    assert first is not None
    assert first.run_id == "ao-flaky"
    assert first.division == "pdomain"
    assert briefs.auto_brief_on_stop(env, now=1001.0) is None
    assert len(briefs.list_briefs("pdomain")) == 1
