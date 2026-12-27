"""Unit and CLI integration tests for deterministic ready-work auto-wake."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import time
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    cli,
    desk_hook,
    desk_ready,
    division_pause,
    division_ready,
    divisions,
    garden_prune,
    garden_prune_handoffs,
    handoffs,
    handoffs_deliver,
    merge_holds,
    wake,
)
from agent_ops.commands import CommandResult
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_ops.commands import Runner

NOW = 1_800_000_000.0


@pytest.fixture(autouse=True)
def _isolated_projects_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_OPS_PROJECTS_ROOT", str(tmp_path))


def _git(repo: Path, *args: str, ts: float | None = None) -> None:
    env = dict(os.environ)
    env.update(
        {
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "t@example.com",
        }
    )
    if ts is not None:
        stamp = f"{int(ts)} +0000"
        env["GIT_AUTHOR_DATE"] = stamp
        env["GIT_COMMITTER_DATE"] = stamp
    subprocess.run(
        ["git", "-C", str(repo), *args], check=True, env=env, capture_output=True
    )


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "master")
    _ = (path / "README.md").write_text("hi\n", encoding="utf-8")
    _git(path, "add", "README.md")
    _git(path, "commit", "-m", "init", ts=NOW - 10 * 86400)
    return path


def _commit_plan(repo: Path, name: str, body: str, ts: float) -> Path:
    path = repo / "docs" / "plans" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(body, encoding="utf-8")
    _git(repo, "add", str(path.relative_to(repo)))
    _git(repo, "commit", "-m", f"plan {name}", ts=ts)
    return path


def _divs(repo: Path) -> tuple[divisions.Division, dict[str, divisions.Division]]:
    loaded = divisions.parse_divisions(
        {"agent-practice": {"short": "ap", "repos": [str(repo)]}}
    )
    return loaded["agent-practice"], loaded


def _herdr_runner(
    agents: Sequence[dict[str, object]],
    workspaces: Sequence[dict[str, str]] = (),
):
    def run(args: Sequence[str]) -> CommandResult:
        head = tuple(args[:2])
        if head == ("agent", "list"):
            return CommandResult(0, json.dumps({"result": {"agents": list(agents)}}))
        if head == ("workspace", "list"):
            return CommandResult(
                0, json.dumps({"result": {"workspaces": list(workspaces)}})
            )
        return CommandResult(0, "{}")

    return run


def test_ready_work_detects_newly_landed_plans_and_filters_terminal_or_old(
    tmp_path: Path,
) -> None:
    repo = _init_repo(tmp_path / "agent-practice-ops")
    div, loaded = _divs(repo)
    _commit_plan(repo, "old.md", "---\nkind: plan\nstatus: draft\n---\n", NOW - 90_000)
    _commit_plan(
        repo, "done.md", "---\nkind: plan\nstatus: implemented\n---\n", NOW - 600
    )
    _commit_plan(
        repo, "blocked.md", "---\nkind: plan\nstatus: blocked\n---\n", NOW - 600
    )
    for state in ("waiting-on-decision", "parked"):
        _commit_plan(
            repo,
            f"{state}.md",
            f"---\nkind: plan\nstatus: active\nreadiness: {state}\n---\n",
            NOW - 600,
        )
    _commit_plan(
        repo, "note.md", "---\nkind: process\nstatus: active\n---\n", NOW - 600
    )
    _commit_plan(repo, "too-new.md", "---\nkind: plan\nstatus: draft\n---\n", NOW - 60)
    _commit_plan(repo, "ready.md", "---\nkind: plan\nstatus: draft\n---\n", NOW - 600)
    untracked = repo / "docs" / "plans" / "draft-local.md"
    _ = untracked.write_text("---\nkind: plan\nstatus: active\n---\n", encoding="utf-8")
    os.utime(untracked, (NOW - 90_000, NOW - 90_000))
    bad_utf8 = repo / "docs" / "plans" / "binary.md"
    _ = bad_utf8.write_bytes(b"\xff\xfe\x00\x00")
    os.utime(bad_utf8, (NOW - 500, NOW - 500))

    scope = division_ready.ReadyScope(tmp_path / "state", NOW)
    items = division_ready.ready_work_items(div, loaded, scope)
    assert items == ("plan agent-practice-ops/docs/plans/draft-local.md",)

    # An active plan stays eligible after newer work lands.
    divisions.write_json_list(
        scope.root / "dispatch-worktrees.json",
        [
            {
                "dispatch_id": "d-after",
                "division": "agent-practice",
                "repo": str(repo),
                "status": "merged",
                "created_at": NOW - 400,
            }
        ],
    )
    assert division_ready.ready_work_items(div, loaded, scope) == (
        "plan agent-practice-ops/docs/plans/draft-local.md",
    )


def test_ready_work_detects_open_handoffs_and_actionable_briefs(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    div, loaded = _divs(repo)
    root = tmp_path / "state"
    divisions.write_json_list(
        root / "handoffs" / "agent-practice.json",
        [
            {
                "id": "h-open",
                "division": "agent-practice",
                "title": "Audit wake gaps",
                "message": "fix them",
                "created": NOW - 900,
                "delivered": NOW - 600,
                "done": None,
                "run_length": "",
            },
            {
                "id": "h-standing",
                "division": "agent-practice",
                "title": "Standing build",
                "message": "build",
                "created": NOW - 900,
                "delivered": NOW - 600,
                "done": None,
                "run_length": "2h",
            },
            {
                "id": "h-fresh",
                "division": "agent-practice",
                "title": "Just delivered",
                "message": "wait",
                "created": NOW - 60,
                "delivered": NOW - 60,
                "done": None,
                "run_length": "",
            },
            {
                "id": "h-obsolete",
                "division": "agent-practice",
                "title": "Cleared dialog",
                "message": "old",
                "created": NOW - 900,
                "delivered": NOW - 600,
                "done": None,
                "run_length": "",
            },
        ],
    )
    divisions.write_json_list(
        root / "dispatch-worktrees.json",
        [
            {
                "dispatch_id": "d-routine",
                "division": "agent-practice",
                "repo": str(repo),
                "status": "merged",
                "created_at": NOW - 1200,
            },
            {
                "dispatch_id": "d-plan",
                "division": "agent-practice",
                "repo": str(repo),
                "status": "merged",
                "created_at": NOW - 1100,
            },
        ],
    )
    for inp in (
        briefs.BriefInput("agent-practice", "Merge conflict", "fix it", "blocker"),
        briefs.BriefInput("agent-practice", "Owner choice", "pick", "decision"),
        briefs.BriefInput(
            "agent-practice", "Audit findings", "3 gaps found", "info", "repo", "d-inv"
        ),
        briefs.BriefInput(
            "agent-practice", "gate: pass fix typo", "done", "info", "repo", "d-routine"
        ),
        briefs.BriefInput(
            "agent-practice",
            "gate: pass wake-gap plan",
            "Added docs/plans/x.md remediation",
            "info",
            "repo",
            "d-plan",
        ),
        briefs.BriefInput(
            "agent-practice",
            "Dispatched worker ended a turn (repo)",
            "Worker d-hb ended a turn without filing a manual brief.",
            "info",
            "repo",
            "d-hb",
        ),
    ):
        _ = briefs.add_brief(inp, now=NOW - 600, state_dir=root)

    scope = division_ready.ReadyScope(root, NOW, obsolete=frozenset({"h-obsolete"}))
    items = division_ready.ready_work_items(div, loaded, scope)
    assert any(i.startswith("handoff h-open:") for i in items)
    assert any(i.startswith("blocker ") and "Merge conflict" in i for i in items)
    assert len(items) == 2
    assert not any(
        "h-standing" in i or "h-fresh" in i or "h-obsolete" in i for i in items
    )
    assert not any(
        "Owner choice" in i or "fix typo" in i or "ended a turn" in i for i in items
    )


def test_ready_replay_after_ack_ignores_passive_and_held_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _init_repo(tmp_path / "repo")
    _, loaded = _divs(repo)
    _commit_plan(repo, "ready.md", "---\nkind: plan\nstatus: active\n---\n", NOW - 600)
    monkeypatch.setattr(divisions, "load_divisions", lambda *_a, **_k: loaded)
    idle = _herdr_runner([{"name": "ovr-ap", "agent_status": "idle"}])
    assert desk_ready.wake_idle_ready("ap", NOW, herdr=idle) == ["agent-practice"]
    [notice] = handoffs.list_handoffs("agent-practice", inbox=True)
    assert handoffs.acknowledge(notice, now=NOW + 1) is not None

    for item in (
        briefs.BriefInput(
            "agent-practice",
            "Decision disposition",
            "acknowledged",
            "info",
            run_id="d-1",
        ),
        briefs.BriefInput(
            "agent-practice",
            "Dispatch integration deferred for repo",
            "wrong branch",
            "blocker",
            "repo",
            "d-2",
        ),
        briefs.BriefInput("agent-practice", "Waiting", "hold: owner review", "blocker"),
    ):
        _ = briefs.add_brief(item, now=NOW - 400)
    generated = handoffs.add_handoff(
        handoffs.HandoffInput(
            "agent-practice", "Garden escalation (1 L2, 0 L3)", "digest", inbox=True
        ),
        now=NOW - 400,
        receipt="h-garden-esc-agent-practice-sample",
    )
    assert handoffs.acknowledge(generated, now=NOW + 2) is not None
    wakes: list[str] = []
    desk_hook.register(lambda _target, reason: (wakes.append(reason), "awake")[1])
    existing = handoffs.list_handoffs("agent-practice", include_done=True)
    existing_briefs = briefs.list_briefs("agent-practice")
    for step in range(10):
        assert desk_ready.wake_idle_ready("ap", NOW + 10 + step * 30, herdr=idle) == []
    assert handoffs.list_handoffs("agent-practice", include_done=True) == existing
    assert briefs.list_briefs("agent-practice") == existing_briefs
    assert wakes == []

    _ = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice", "Merge conflict", "fix", "blocker", notify=False
        ),
        now=NOW - 400,
    )
    assert desk_ready.wake_idle_ready("ap", NOW + 320, herdr=idle) == ["agent-practice"]


def test_fresh_division_garden_repo_fix_is_ready(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    div, loaded = _divs(repo)
    root = tmp_path / "state"
    digest = root / "garden" / "divisions" / "agent-practice.md"
    digest.parent.mkdir(parents=True)
    _ = digest.write_text(
        "# Garden\n\n## System & repo findings\n\n"
        "- doc-drift (repo): stale docs x2\n"
        "- other: sprawl 1 fail, 5 warn\n",
        encoding="utf-8",
    )
    os.utime(digest, (NOW, NOW))
    assert division_ready.ready_work_items(
        div, loaded, division_ready.ReadyScope(root, NOW)
    ) == ("garden fixes for repo",)


@pytest.mark.parametrize(
    "kind", ["worktree", "queue", "run", "owner-question", "live-run"]
)
def test_only_observed_or_queued_work_and_owner_questions_suppress_ready_work(
    tmp_path: Path, kind: str
) -> None:
    repo = _init_repo(tmp_path / "repo")
    div, loaded = _divs(repo)
    _commit_plan(repo, "ready.md", "---\nkind: plan\nstatus: active\n---\n", NOW - 600)
    root = tmp_path / "state"
    if kind == "worktree":
        divisions.write_json_list(
            root / "dispatch-worktrees.json",
            [
                {
                    "dispatch_id": "d-1",
                    "division": "agent-practice",
                    "status": "active",
                    "created_at": NOW - 900,
                }
            ],
        )
    elif kind == "queue":
        divisions.atomic_write(
            root / "dispatch-queue.json",
            json.dumps(
                {"queue": [{"id": "q-1", "division": "agent-practice"}], "launches": []}
            ),
        )
    elif kind == "run":
        run_dir = root / "runs" / "r-1"
        run_dir.mkdir(parents=True)
        _ = (run_dir / "run.json").write_text(
            json.dumps(
                {
                    "id": "r-1",
                    "status": "running",
                    "units_repo": str(repo),
                    "deadline": NOW + 3600,
                }
            ),
            encoding="utf-8",
        )
    elif kind == "owner-question":
        divisions.write_json_list(
            root / "decisions.json",
            [
                {
                    "id": "q-1",
                    "division": "agent-practice",
                    "active": True,
                    "cleared": None,
                    "answer": None,
                }
            ],
        )
    workers = (
        [
            JsonObject(
                pane_id="wR:p1",
                agent_status="working",
                cwd=str(repo / ".worktrees" / "run-r-20261215-0101-123a-worker"),
            )
        ]
        if kind == "live-run"
        else []
    )
    activity = division_ready.load_activity_index(root, loaded, workers)
    items = division_ready.ready_work_items(
        div, loaded, division_ready.ReadyScope(root, NOW, activity=activity)
    )
    assert items == (
        ("plan repo/docs/plans/ready.md",) if kind != "owner-question" else ()
    )


@pytest.fixture
def with_worker() -> Runner:
    return _herdr_runner(
        [
            {"name": "ovr-ap", "agent_status": "idle"},
            {"name": "ao-inv", "agent_status": "working", "workspace_id": "wA"},
        ],
        [{"workspace_id": "wA", "label": "ap:ao"}],
    )


def test_ready_work_ack_suppresses_repeats_until_capacity_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_worker: Runner
) -> None:
    repo = _init_repo(tmp_path / "repo")
    _, loaded = _divs(repo)
    _commit_plan(repo, "ready.md", "---\nkind: plan\nstatus: active\n---\n", NOW - 600)
    monkeypatch.setattr(divisions, "load_divisions", lambda *_a, **_k: loaded)

    idle = _herdr_runner(
        [{"name": "ovr-ap", "agent_status": "idle", "workspace_id": "wH"}],
        [{"workspace_id": "wA", "label": "ap:ao"}],
    )
    working = _herdr_runner([{"name": "ovr-ap", "agent_status": "working"}])
    blocked = _herdr_runner([{"name": "ovr-ap", "agent_status": "blocked"}])

    def herdr_down(_args: Sequence[str]) -> CommandResult:
        return CommandResult(1, "", "herdr unavailable")

    assert desk_ready.wake_idle_ready("ap", NOW, herdr=herdr_down) == []
    assert desk_ready.wake_idle_ready("ap", NOW, herdr=_herdr_runner([])) == []
    assert desk_ready.wake_idle_ready("ap", NOW, herdr=working) == []
    assert desk_ready.wake_idle_ready("ap", NOW, herdr=blocked) == []
    monkeypatch.setattr(
        "agent_ops.desk_capacity.offload_herdr_machines", lambda: (("peer", "peer"),)
    )

    def with_peer_worker(args: Sequence[str]) -> CommandResult:
        return (
            with_worker(args[2:]) if args[:2] == ["--machine", "peer"] else idle(args)
        )

    _ = division_pause.change(["ap"], pause=True, now=NOW)
    assert desk_ready.wake_idle_ready("ap", NOW, herdr=idle) == []
    _ = division_pause.change(["ap"], pause=False, now=NOW)

    # An idle leader with a running worker gets a pointer for new work.
    assert desk_ready.wake_idle_ready("ap", NOW, herdr=with_worker) == [
        "agent-practice"
    ]
    assert wake.pointer_mark("agent-practice").exists()
    [first] = handoffs.list_handoffs("agent-practice", inbox=True)
    assert desk_ready.READY_WORK_MARK in first.message
    assert "without waiting for the owner" in first.message

    # An unread notice blocks duplicates. Acknowledgment keeps it suppressed.
    assert desk_ready.wake_idle_ready("ap", NOW + 120, herdr=idle) == []
    assert handoffs.acknowledge(first, now=NOW + 130) is not None
    for step in (1, 2, 3):
        assert desk_ready.wake_idle_ready("ap", NOW + step * 1900, herdr=idle) == []
    [check] = handoffs.list_handoffs("agent-practice", include_done=True)
    assert check.id == first.id

    freed = NOW + 6000
    assert desk_ready.wake_idle_ready("ap", freed - 1, herdr=with_peer_worker) == []
    assert desk_ready.wake_idle_ready("ap", freed, herdr=idle) == ["agent-practice"]
    [second] = handoffs.list_handoffs("agent-practice", inbox=True)
    assert handoffs.acknowledge(second, now=freed + 10) is not None
    later = freed + 1900
    assert garden_prune_handoffs.prune_handoffs(
        divisions.state_path(), later, garden_prune.PrunePolicy(retention_days=0), None
    ) == (2, 0)
    assert desk_ready.wake_idle_ready("ap", later, herdr=idle) == []


@pytest.mark.parametrize("record", ["decision", "hold"])
def test_ready_wake_resumes_after_exact_covering_record_closes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, record: str, with_worker: Runner
) -> None:
    repo = _init_repo(tmp_path / "repo")
    _, loaded = _divs(repo)
    _commit_plan(repo, "ready.md", "---\nkind: plan\nstatus: active\n---\n", NOW - 600)
    monkeypatch.setattr(divisions, "load_divisions", lambda *_a, **_k: loaded)
    idle = _herdr_runner([{"name": "ovr-ap", "agent_status": "idle"}])
    root = divisions.state_path()

    old_blocker = briefs.BriefInput(
        "agent-practice", "Old blocker", "pending", "blocker"
    )
    blockers = [
        briefs.add_brief(old_blocker, now=NOW - 600 - 60 * n, state_dir=root)
        for n in range(5)
    ]

    assert desk_ready.wake_idle_ready("ap", NOW, herdr=idle) == ["agent-practice"]
    [first] = handoffs.list_handoffs("agent-practice", inbox=True)
    assert "+1 more" in first.message.splitlines()[0]
    assert "plan repo/docs/plans/ready.md" not in first.message.splitlines()[0]
    assert handoffs.acknowledge(first, now=NOW + 10) is not None
    fingerprint = first.message.split("[")[1].split("]")[0]
    key = f"ready-work:agent-practice:{fingerprint}"
    retry = NOW + 60

    _ = briefs.add_brief(
        briefs.BriefInput("other-division", "Unrelated choice", key, "decision"),
        now=NOW + 20,
        state_dir=root,
    )
    if record == "decision":
        choice = briefs.add_brief(
            briefs.BriefInput(
                "agent-practice", "Owner choice", "Decide scope", "decision"
            ),
            now=NOW + 25,
            state_dir=root,
        )
        evidence = "\n".join(
            f"defer authority {choice.id} {item}"
            for item in desk_ready.snapshot_items(first.message)
        )
        brief = briefs.add_brief(
            briefs.BriefInput("agent-practice", "Scope pending", evidence, "decision"),
            now=NOW + 30,
            state_dir=root,
        )
    else:
        hold = merge_holds.add_hold(
            merge_holds.new_hold(key, "Waiting on a dependency", "lead"),
            state_dir=root,
        )
    assert desk_ready.wake_idle_ready("ap", retry, herdr=idle) == []

    assert garden_prune_handoffs.prune_handoffs(
        root, retry, garden_prune.PrunePolicy(retention_days=0), None
    ) == (1, 0)
    for blocker in blockers:
        assert briefs.resolve_brief(blocker.id, now=retry, state_dir=root)
    assert desk_ready.wake_idle_ready("ap", retry, herdr=idle) == []
    assert desk_ready.wake_idle_ready("ap", retry, herdr=with_worker) == []

    # A covering record only applies to the original set of work.
    _commit_plan(repo, "new.md", "---\nkind: plan\nstatus: active\n---\n", retry - 600)
    assert desk_ready.wake_idle_ready("ap", retry, herdr=with_worker) == [
        "agent-practice"
    ]
    [new] = [
        item
        for item in handoffs.list_handoffs("agent-practice", inbox=True)
        if item.delivered is None
    ]
    assert "plan repo/docs/plans/new.md" in new.message
    assert "plan repo/docs/plans/ready.md" not in new.message
    assert handoffs.acknowledge(new, now=retry + 5) is not None
    assert desk_ready.wake_idle_ready("ap", retry + 6, herdr=with_worker) == []
    assert desk_ready.wake_idle_ready("ap", retry + 7, herdr=idle) == []
    _commit_plan(
        repo,
        "new.md",
        "---\nkind: plan\nstatus: active\nreadiness: parked\n---\n",
        retry + 5,
    )
    assert desk_ready.wake_idle_ready("ap", retry + 9, herdr=idle) == []
    if record == "decision":
        assert briefs.resolve_brief(brief.id, now=retry + 10, state_dir=root)
    else:
        monkeypatch.setattr(merge_holds.time, "time", lambda: retry + 10)
        assert isinstance(
            merge_holds.release_hold(hold.id, {}, state_dir=root), merge_holds.Hold
        )
    assert desk_ready.wake_idle_ready("ap", retry + 20, herdr=idle) == [
        "agent-practice"
    ]


def test_handoff_deliver_cli_wakes_and_flushes_pointer_for_idle_ready_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _init_repo(tmp_path / "agent-practice-ops")
    now = time.time()
    _commit_plan(
        repo, "ready-cli.md", "---\nkind: plan\nstatus: active\n---\n", now - 600
    )
    cfg = tmp_path / "config" / "agent-ops"
    cfg.mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg.parent))
    _ = (cfg / "config.toml").write_text(
        f'[divisions.agent-practice]\nshort = "ap"\nrepos = ["{repo}"]\n',
        encoding="utf-8",
    )
    herdr_dir = tmp_path / "herdr"
    bindir = herdr_dir / "bin"
    bindir.mkdir(parents=True)
    script = (
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "root, args = Path(os.environ['FAKE_READY_HERDR']), sys.argv[1:]\n"
        "with (root / 'calls.jsonl').open('a', encoding='utf-8') as f:\n"
        "    f.write(json.dumps(args) + '\\n')\n"
        "d = {'name': 'ovr-ap', 'pane_id': 'wAP:p1', 'workspace_id': 'wAP', 'tab_id': 't1',\n"
        "     'agent_status': 'idle', 'focused': False, 'interactive_ready': True}\n"
        "d['completion_seq'] = (root / 'calls.jsonl').read_text().count('\"prompt\"')\n"
        "ws = [{'workspace_id': 'wAP', 'label': 'ap:ovr'}, {'workspace_id': 'wAO', 'label': 'ap:ao'}]\n"
        "out = {('agent', 'list'): {'agents': [d]}, ('agent', 'get'): {'agent': d},\n"
        "       ('workspace', 'list'): {'workspaces': ws}}\n"
        "if tuple(args[:2]) in out: print(json.dumps({'result': out[tuple(args[:2])]}))\n"
        "elif args[:2] == ['agent', 'read']: sys.stdout.write('\\u276f \\n')\n"
        "elif args[:2] != ['agent', 'prompt']: raise SystemExit(1)\n"
    )
    tool = bindir / "herdr"
    _ = tool.write_text(script, encoding="utf-8")
    tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("FAKE_READY_HERDR", str(herdr_dir))
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")

    assert cli.main(["handoff", "deliver", "--skip-messages", "--division", "ap"]) == 0
    out = capsys.readouterr().out
    assert "Inbox queued: 1 eligible unread notice(s)." in out
    assert "Pane notified: 1 pointer(s)." in out
    assert "typed inbox pointer into ovr-ap" in out
    calls = [
        json.loads(ln) for ln in (herdr_dir / "calls.jsonl").read_text().splitlines()
    ]
    prompts = [c for c in calls if c[:2] == ["agent", "prompt"]]
    assert len(prompts) == 1
    assert prompts[0][:3] == ["agent", "prompt", "ovr-ap"]


def test_parent_ignores_child_repo_and_expired_run_does_not_suppress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    child_repo = _init_repo(tmp_path / "scans-data")
    _commit_plan(
        child_repo, "child.md", "---\nkind: plan\nstatus: active\n---\n", NOW - 600
    )
    loaded = divisions.parse_divisions(
        {
            "books": {"short": "books", "cwd": str(tmp_path)},
            "scans": {"short": "pd", "parent": "books", "repos": [str(child_repo)]},
        }
    )
    monkeypatch.setattr(divisions, "load_divisions", lambda *_a, **_k: loaded)
    run_dir = divisions.state_path() / "runs" / "r-expired"
    run_dir.mkdir(parents=True)
    _ = (run_dir / "run.json").write_text(
        json.dumps(
            {
                "id": "r-expired",
                "status": "running",
                "units_repo": str(child_repo),
                "created": NOW - 7200,
                "deadline": NOW - 3600,
            }
        ),
        encoding="utf-8",
    )
    idle = _herdr_runner(
        [
            {"name": "ovr-books", "agent_status": "idle"},
            {"name": "ovr-pd", "agent_status": "idle"},
        ],
        [{"workspace_id": "wPD", "label": "pd:ao"}],
    )
    assert desk_ready.wake_idle_ready("", NOW, herdr=idle) == ["scans"]


def test_ready_wake_body_names_every_ack_evidence_flag() -> None:
    """The wake must teach the evidence the ready_ack guard demands, or leaders ack bare."""
    body = desk_ready._format_wake_body("agent-practice", "abc123", ("plan x",))  # pyright: ignore[reportPrivateUsage]
    for flag in ("--dispatched ID", "--hold ID", "ready-work:agent-practice:abc123"):
        assert flag in body


def test_prune_archives_single_class_reviews_once_a_summary_exists() -> None:
    title = "Class-Level Architecture Finding"
    line = f"{title} [media] '/repo' 'path:a.py' | commits {'0' * 40}"
    single = wake.queue_handoff(
        wake.HandoffInput("media", title, line),
        now=NOW,
        receipt=f"h-garden-esc-review-{'a' * 32}",
    )
    other = wake.queue_handoff(wake.HandoffInput("media", "Unrelated", "keep"), now=NOW)
    policy = garden_prune.PrunePolicy(retention_days=30)
    root = divisions.state_path()
    assert garden_prune_handoffs.prune_handoffs(root, NOW + 60, policy, None) == (0, 2)
    summary = wake.queue_handoff(
        wake.HandoffInput("media", f"{title}s (1)", f"- {line}"),
        now=NOW,
        receipt=f"h-garden-esc-recurrence-{'b' * 32}",
    )
    assert garden_prune_handoffs.prune_handoffs(root, NOW + 60, policy, None) == (1, 2)
    pending = {item.id for item in handoffs.list_handoffs("media")}
    assert pending == {other.id, summary.id}
    assert single.id not in pending


def test_prune_archives_delivery_notices_once_their_handoff_is_finished() -> None:
    target = wake.queue_handoff(wake.HandoffInput("media", "Fix", "do it"), now=NOW)
    body = (
        "New handoff queued for division `media` (mark finished with "
        f"`agent-ops handoff done <id>`):\n- {target.id}: **Fix** — do it"
    )
    notice = handoffs.add_handoff(
        handoffs.HandoffInput("media", "Message for ovr-media", body, inbox=True),
        now=NOW,
        receipt=wake.receipt_id("media", "", f"handoff:{target.id}"),
    )
    unique = handoffs.add_handoff(
        handoffs.HandoffInput(
            "media", "Message for ovr-media", "free text", inbox=True
        ),
        now=NOW,
        receipt="h-message-" + "d" * 20,
    )
    policy = garden_prune.PrunePolicy(retention_days=30)
    root = divisions.state_path()
    assert garden_prune_handoffs.prune_handoffs(root, NOW + 60, policy, None) == (0, 3)
    done = handoffs.mark_done(target.id, now=NOW + 1)
    assert done is not None
    _ = handoffs_deliver.acknowledge_receipt(done, now=NOW + 2, close=True)
    assert getattr(handoffs.find_handoff(notice.id), "done", None) == NOW + 2
    assert garden_prune_handoffs.prune_handoffs(root, NOW + 60, policy, None) == (2, 1)
    remaining = {item.id for item in handoffs.list_handoffs("media", inbox=True)}
    assert remaining == {unique.id}
    assert notice.id not in remaining


def test_fingerprint_canonicalizes_sorted_item_ids() -> None:
    fp_a = desk_ready._fingerprint(("handoff h-2: Title B", "handoff h-1: Title A"))  # pyright: ignore[reportPrivateUsage]
    fp_b = desk_ready._fingerprint(  # pyright: ignore[reportPrivateUsage]
        ("handoff h-1: Different Title", "handoff h-2: Other Title")
    )
    assert fp_a == fp_b


def test_alternating_subset_worker_churn_and_cooldown_suppress_rewake(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_worker: Runner
) -> None:
    repo = _init_repo(tmp_path / "repo")
    _, loaded = _divs(repo)
    _commit_plan(repo, "a.md", "---\nkind: plan\nstatus: active\n---\n", NOW - 600)
    monkeypatch.setattr(divisions, "load_divisions", lambda *_a, **_k: loaded)
    idle = _herdr_runner([{"name": "ovr-ap", "agent_status": "idle"}])

    # Initial wake for {A}.
    assert desk_ready.wake_idle_ready("ap", NOW, herdr=idle) == ["agent-practice"]
    [first] = handoffs.list_handoffs("agent-practice", inbox=True)
    assert handoffs.acknowledge(first, now=NOW + 5) is not None

    # Add B so {A, B} wakes once.
    _commit_plan(repo, "b.md", "---\nkind: plan\nstatus: active\n---\n", NOW - 500)
    assert desk_ready.wake_idle_ready("ap", NOW + 10, herdr=idle) == ["agent-practice"]
    [second] = [
        h
        for h in handoffs.list_handoffs("agent-practice", inbox=True)
        if h.done is None
    ]
    assert handoffs.acknowledge(second, now=NOW + 15) is not None

    # Alternating {A} <-> {A, B} with worker churn within cooldown must not re-wake.
    for step in range(4):
        tick = NOW + 30 + step * 60
        status = "parked" if step % 2 == 0 else "ready"
        readiness = f"readiness: {status}\n" if status == "parked" else ""
        _commit_plan(
            repo,
            "b.md",
            f"---\nkind: plan\nstatus: active\n{readiness}---\n",
            NOW - 500,
        )
        assert desk_ready.wake_idle_ready("ap", tick, herdr=with_worker) == []
        assert desk_ready.wake_idle_ready("ap", tick + 10, herdr=idle) == []

    # After cooldown elapses and capacity frees, re-announcement is allowed once.
    later = NOW + 10 + desk_ready.REANNOUNCE_COOLDOWN_S + 10
    assert desk_ready.wake_idle_ready("ap", later - 1, herdr=with_worker) == []
    assert desk_ready.wake_idle_ready("ap", later, herdr=idle) == ["agent-practice"]


def test_wake_idle_ready_retires_superseded_and_stale_unread_notices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _init_repo(tmp_path / "repo")
    _, loaded = _divs(repo)
    _commit_plan(repo, "a.md", "---\nkind: plan\nstatus: active\n---\n", NOW - 600)
    _commit_plan(repo, "b.md", "---\nkind: plan\nstatus: active\n---\n", NOW - 600)
    monkeypatch.setattr(divisions, "load_divisions", lambda *_a, **_k: loaded)
    idle = _herdr_runner([{"name": "ovr-ap", "agent_status": "idle"}])
    old_body = desk_ready._format_wake_body(  # pyright: ignore[reportPrivateUsage]
        "agent-practice", "111111111111", ("plan repo/docs/plans/a.md",)
    )
    new_body = desk_ready._format_wake_body(  # pyright: ignore[reportPrivateUsage]
        "agent-practice", "222222222222", ("plan repo/docs/plans/b.md",)
    )
    older = handoffs.add_handoff(
        handoffs.HandoffInput("agent-practice", "ready", old_body, inbox=True),
        now=NOW + 1,
        receipt="h-ready-older",
    )
    newer = handoffs.add_handoff(
        handoffs.HandoffInput("agent-practice", "ready", new_body, inbox=True),
        now=NOW + 2,
        receipt="h-ready-newer",
    )
    assert desk_ready.wake_idle_ready("ap", NOW + 10, herdr=idle) == []
    assert getattr(handoffs.find_handoff(older.id), "done", None) == NOW + 10
    assert getattr(handoffs.find_handoff(newer.id), "done", None) is None

    _commit_plan(
        repo,
        "b.md",
        "---\nkind: plan\nstatus: active\nreadiness: parked\n---\n",
        NOW - 500,
    )
    assert desk_ready.wake_idle_ready("ap", NOW + 20, herdr=idle) == []
    assert getattr(handoffs.find_handoff(newer.id), "done", None) == NOW + 20


def test_awake_idle_desk_renudges_after_cooldown_when_zero_workers_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_worker: Runner
) -> None:
    repo = _init_repo(tmp_path / "repo")
    _, loaded = _divs(repo)
    _commit_plan(repo, "a.md", "---\nkind: plan\nstatus: active\n---\n", NOW - 600)
    monkeypatch.setattr(divisions, "load_divisions", lambda *_a, **_k: loaded)
    idle = _herdr_runner([{"name": "ovr-ap", "agent_status": "idle"}])

    assert desk_ready.wake_idle_ready("ap", NOW, herdr=idle) == ["agent-practice"]
    [first] = [
        h
        for h in handoffs.list_handoffs("agent-practice", inbox=True)
        if h.done is None
    ]
    assert handoffs.acknowledge(first, now=NOW + 5) is not None

    # Quiet before IDLE_RENUDGE_COOLDOWN_S elapses.
    before = NOW + desk_ready.IDLE_RENUDGE_COOLDOWN_S - 10
    assert desk_ready.wake_idle_ready("ap", before, herdr=idle) == []

    # Suppressed while a worker is running even after cooldown elapses.
    after = NOW + desk_ready.IDLE_RENUDGE_COOLDOWN_S + 10
    assert desk_ready.wake_idle_ready("ap", after, herdr=with_worker) == []

    # Re-nudges once with 0 workers running after cooldown elapses.
    assert desk_ready.wake_idle_ready("ap", after + 5, herdr=idle) == ["agent-practice"]
    assert desk_ready.wake_idle_ready("ap", after + 65, herdr=idle) == []
