"""Tests for divisions, prefix/remote resolution, hierarchy, briefs, and division oversee."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from agent_ops import briefs, divisions, divisions_match, oversee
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
    assert divisions.workspace_label(standalone) == "random-tool:ovr"


def test_short_labels_and_lookup_by_acronym(tmp_path: Path) -> None:
    divs = _sample_divisions(tmp_path)
    found = divisions.find_division("PD", divs)
    assert found is not None
    assert found.name == "pdomain"
    assert divisions.workspace_label(found) == "pd:ovr"
    assert divisions_match.division_tag_from_label("pd:ovr") == "pd"
    assert divisions_match.division_tag_from_label("ovr:pd") == "pd"
    assert divisions_match.division_tag_from_label("pd:ao") == ""
    assert divisions.worker_workspace_label(found) == "pd:ao"
    assert divisions.is_worker_workspace("ap:ao") is True
    assert divisions.is_worker_workspace("ap:ovr") is False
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
    ws_rows: list[dict[str, str]] = []

    def fake_herdr(args: Sequence[str]) -> CommandResult:
        calls.append(list(args))
        head = tuple(args[:2])
        if head == ("workspace", "list"):
            return CommandResult(0, json.dumps({"result": {"workspaces": ws_rows}}), "")
        if head == ("agent", "list"):
            return CommandResult(0, json.dumps({"result": {"agents": []}}), "")
        if head in (("workspace", "create"), ("tab", "create")):
            root = {"workspace_id": "wPD", "pane_id": "wPD:p1"}
            return CommandResult(0, json.dumps({"result": {"root_pane": root}}), "")
        return CommandResult(0, json.dumps({"result": {}}), "")

    res = oversee.ensure_oversee(
        oversee.OverseeOptions(division="pd", kind="agy"),
        runner=fake_herdr,
        move_fn=lambda ws, _sock: moved.append(ws),
        configured=divs,
    )
    assert (res.label, res.moved_to_top, moved) == ("pd:ovr", False, [])
    ws_create = next(c for c in calls if c[:2] == ["workspace", "create"])
    assert {"--label", "pd:ovr", "AGENT_RUNS_DIVISION=pdomain"} <= set(ws_create)

    ws_rows.append({"workspace_id": "wLEG", "label": "ovr:pd"})
    migrated = oversee.ensure_oversee(
        oversee.OverseeOptions(division="pd", kind="agy"),
        runner=fake_herdr,
        configured=divs,
    )
    assert (migrated.action, migrated.workspace_id) == ("restarted", "wLEG")
    assert ["workspace", "rename", "wLEG", "pd:ovr"] in calls


@pytest.mark.parametrize("legacy", [False, True])
def test_manual_result_resolves_only_its_stop_notice(*, legacy: bool) -> None:
    env = {"AGENT_OPS_DISPATCH_ID": "d-match", "AGENT_OPS_DIVISION": "pdomain"}
    notice = briefs.auto_brief_on_stop(env, now=1000)
    assert notice is not None
    assert notice.run_id == "d-match"
    assert notice.division == "pdomain"
    assert briefs.auto_brief_on_stop(env, now=1000.5) is None
    if legacy:
        path = briefs.briefs_dir() / "pdomain.json"
        row = notice.to_dict()
        row["summary"] = (
            "Worker d-match stopped without filing a manual brief; "
            "inspect its pane or git status if action is needed."
        )
        divisions.write_json_list(path, [row])
    other = briefs.auto_brief_on_stop(
        {**env, "AGENT_OPS_DISPATCH_ID": "d-other"}, now=1001
    )
    assert other is not None
    result = briefs.add_brief(
        briefs.BriefInput(
            "pdomain", "Verified", "Gate passed", "info", run_id="d-match"
        ),
        now=1002,
    )

    assert briefs.list_briefs("pdomain") == [result, other]
    entries = briefs.list_briefs("pdomain", include_resolved=True)
    assert [(entry.id, entry.resolved) for entry in entries] == [
        (result.id, None),
        (other.id, None),
        (notice.id, 1002),
    ]
    assert briefs.auto_brief_on_stop(env, now=1003) is None
