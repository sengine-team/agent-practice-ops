"""Tests for divisions, prefix/remote resolution, hierarchy, briefs, and division oversee."""

from __future__ import annotations

import json
import shlex
import subprocess
from typing import TYPE_CHECKING

import pytest
from agent_ops import briefs, cli, divisions, divisions_match, handoffs, message_walky
from agent_ops.commands import CommandResult
from agent_ops.message import DeliveryRequest
from agent_ops.message_delivery import send

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


def _init_git(repo: Path, remote_url: str = "") -> Path:
    git_dir = repo / ".git"
    (git_dir / "objects").mkdir(parents=True, exist_ok=True)
    (git_dir / "HEAD").write_text("ref: refs/heads/master\n", encoding="utf-8")
    cfg = "[core]\n\trepositoryformatversion = 0\n"
    if remote_url:
        cfg += f'[remote "origin"]\n\turl = {remote_url}\n'
    _ = (git_dir / "config").write_text(cfg, encoding="utf-8")
    return repo


def _sample_divisions(tmp_path: Path) -> dict[str, divisions.Division]:
    config = tmp_path / "agent-ops" / "config.toml"
    config.parent.mkdir()
    _ = config.write_text(
        f"""
[divisions.books]
short = "books"
[divisions.scans]
short = "pd"
parent = "books"
repo_prefixes = ["scans", "sc-"]
excluded_repos = ["sc-png-optimizer"]
repos = ["{tmp_path / "scans" / "example-trainer-app"}"]
remote_prefixes = ["https://github.com/example-org/"]
[divisions.example-binding]
short = "oxi"
remotes = ["https://github.com/example-org/example-binding"]
[divisions.data-engine]
short = "se"
parent = "books"
repos = ["{tmp_path / "data-workbench"}"]
[divisions.agent-practice]
short = "ap"
repo_prefixes = ["data-work"]
""",
        encoding="utf-8",
    )
    return divisions.load_divisions(config)


def test_resolve_by_explicit_prefix_remote_and_standalone(tmp_path: Path) -> None:
    divs = _sample_divisions(tmp_path)
    wb = _init_git(tmp_path / "data-workbench")
    pd_data = _init_git(tmp_path / "scans-data")
    trainer = _init_git(
        tmp_path / "trainer", "https://github.com/example-org/example-trainer-app.git"
    )
    archived_origin = "https://github.com/example-org/sc-png-optimizer.git"
    archived = _init_git(tmp_path / "sc-png-optimizer", archived_origin)

    assert divisions_match.resolve_division(wb, divs).name == "data-engine"
    assert divisions_match.resolve_division(pd_data, divs).name == "scans"
    assert divisions_match.resolve_division(trainer, divs).name == "scans"
    standalone = divisions_match.resolve_division(archived, divs)
    assert standalone.standalone is True
    assert standalone.name == "sc-png-optimizer"
    assert divisions.workspace_label(standalone) == "sc-png-optimizer:ovr"


def test_loading_a_remote_prefix_only_creates_the_declared_division(
    tmp_path: Path,
) -> None:
    config = tmp_path / "config.toml"
    config.write_text(
        '[divisions.scans]\nremote_prefixes = ["https://github.com/example-org/"]\n',
        encoding="utf-8",
    )
    assert set(divisions.load_divisions(config)) == {"scans"}


def test_nested_title_routes_to_library_division(tmp_path: Path) -> None:
    library = _init_git(tmp_path / "data-engine-library")
    title = _init_git(library / "sample-novel-annotated")
    sibling = _init_git(tmp_path / "sample-novel-annotated")
    data_engine = divisions.Division(
        "data-engine", short="data-eng", repo_prefixes=("data-engine",)
    )
    known = {data_engine.name: data_engine}

    assert divisions_match.resolve_division(title, known).standalone
    owner = divisions_match.resolve_division(title, known, inherit_checkout=True)
    assert owner == data_engine
    assert divisions.worker_workspace_label(owner) == "data-eng:ao"
    assert divisions_match.resolve_division(
        sibling, known, inherit_checkout=True
    ).standalone

    title_owner = divisions.Division("title", repos=(title,))
    known[title_owner.name] = title_owner
    assert (
        divisions_match.resolve_division(title, known, inherit_checkout=True)
        == title_owner
    )


def test_binding_has_its_own_top_level_division(tmp_path: Path) -> None:
    loaded = _sample_divisions(tmp_path)
    origin = "https://github.com/example-org/example-binding"
    binding = _init_git(tmp_path / "bindings", f"{origin}.git")
    sibling = _init_git(tmp_path / "tools", f"{origin}-tools.git")

    found = divisions_match.resolve_division(binding, loaded)
    assert (found.name, found.parent, found.tag) == ("example-binding", None, "oxi")
    assert divisions_match.resolve_division(sibling, loaded).name == "scans"


def test_oxi_cli_routing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _ = _sample_divisions(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert cli.main(shlex.split("handoff add oxi Review 'Check ownership'")) == 0
    brief_args = "brief add --division oxi --title Reviewed --summary Verified"
    assert cli.main(shlex.split(brief_args)) == 0
    items = handoffs.list_handoffs("example-binding")
    assert [i.title for i in items if not i.inbox] == ["Review"]
    assert [i.title for i in items if i.inbox] == ["Message for ovr-oxi"]
    assert [item.title for item in briefs.list_briefs("example-binding")] == [
        "Reviewed"
    ]


@pytest.mark.parametrize("mode", ["name", "worktree", "missing", "ambiguous"])
def test_brief_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    repo = _init_git(tmp_path / "data-workbench")
    gitdir = repo / ".git" / "worktrees" / "worker"
    _init_git(tmp_path / "other" / repo.name)
    gitdir.mkdir(parents=True)
    (gitdir / "commondir").write_text("../..\n", encoding="utf-8")
    worker = tmp_path / "worker"
    worker.mkdir()
    (worker / ".git").write_text(f"gitdir: {gitdir}\n", encoding="utf-8")
    _ = _sample_divisions(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv(
        "AGENT_OPS_PROJECTS_ROOT",
        str(tmp_path / "other" if mode == "ambiguous" else tmp_path),
    )
    monkeypatch.chdir(worker)
    raw = {"worktree": "../worker", "missing": "../missing"}.get(mode, repo.name)
    args = (
        "brief add --division books --title Reviewed --summary Verified --severity info"
    )
    assert cli.main([*shlex.split(args), "--repo", raw]) == 0
    [stored] = briefs.list_briefs("books")
    assert stored.repo == (str(repo) if mode in {"name", "worktree"} else raw)


def test_short_labels_and_lookup_by_acronym(tmp_path: Path) -> None:
    divs = _sample_divisions(tmp_path)
    found = divisions.find_division("PD", divs)
    assert found is not None
    assert found.name == "scans"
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
    videos = _init_git(tmp_path / "scans-videos")
    trainer = _init_git(tmp_path / "scans" / "example-trainer-app")
    workbench = _init_git(tmp_path / "data-workbench")
    _ = _init_git(tmp_path / "sc-png-optimizer")

    assert divisions_match.descendant_names("books", divs) == (
        "books",
        "scans",
        "data-engine",
    )
    repos = divisions_match.division_repos(divs["books"], divs, search_root=tmp_path)
    assert set(repos) == {workbench, trainer, videos}


def test_briefs_parent_rollup_and_resolve(tmp_path: Path, monkeypatch: object) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))  # type: ignore[attr-defined]
    divs = _sample_divisions(tmp_path)

    b1 = briefs.add_brief(
        briefs.BriefInput(
            division="scans",
            title="Mirror lag",
            summary="Mirror paused on rate limit",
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


@pytest.mark.parametrize("legacy", [False, True])
def test_manual_result_resolves_only_its_stop_notice(*, legacy: bool) -> None:
    env = {"AGENT_OPS_DISPATCH_ID": "d-match", "AGENT_OPS_DIVISION": "scans"}
    notice = briefs.auto_brief_on_stop(env, now=1000)
    assert notice is not None
    assert notice.run_id == "d-match"
    assert notice.division == "scans"
    assert briefs.auto_brief_on_stop(env, now=1000.5) is None
    if legacy:
        path = briefs.briefs_dir() / "scans.json"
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
        briefs.BriefInput("scans", "Verified", "Gate passed", "info", run_id="d-match"),
        now=1002,
    )

    assert briefs.list_briefs("scans") == [result, other]
    entries = briefs.list_briefs("scans", include_resolved=True)
    assert [(entry.id, entry.resolved) for entry in entries] == [
        (result.id, None),
        (other.id, None),
        (notice.id, 1002),
    ]
    assert briefs.auto_brief_on_stop(env, now=1003) is None


@pytest.mark.parametrize(
    ("filters", "titles"),
    [
        (["--status", "open", "--severity", "blocker,decision"], ["B", "D"]),
        (["--severity", "decision"], ["D"]),
        (["--all", "--status", "open"], ["B", "D"]),
        (["--status", "review"], ["I"]),
        (["--status", "resolved"], ["R"]),
        (["--all"], ["R", "I", "B", "D"]),
    ],
)
def test_brief_list_filters(
    filters: list[str], titles: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    for now, (title, level) in enumerate(
        [("D", "decision"), ("B", "blocker"), ("I", "info"), ("R", "blocker")]
    ):
        item = briefs.add_brief(
            briefs.BriefInput("media", title, title, briefs.parse_severity(level)),
            now=now,
        )
        if title == "R":
            briefs.resolve_brief(item.id, now=5)
    assert cli.main(["brief", "list", "--division", "media", "--json", *filters]) == 0
    rows = json.loads(capsys.readouterr().out)["briefs"]
    assert [row["title"] for row in rows] == titles


def test_handoff_list_filters(capsys: pytest.CaptureFixture[str]) -> None:
    queued, delivered, done = [
        handoffs.add_handoff(
            handoffs.HandoffInput("media", name, "task", inbox=True), now=i
        )
        for i, name in enumerate(("queued", "delivered", "done"))
    ]
    handoffs.acknowledge(delivered, now=5)
    handoffs.mark_done(done.id, now=6)
    for status, expected in [
        ("pending", [delivered, queued]),
        ("queued", [queued]),
        ("delivered", [delivered]),
        ("done", [done]),
    ]:
        assert cli.main(["handoff", "list", "--status", status, "--json"]) == 0
        rows = json.loads(capsys.readouterr().out)["handoffs"]
        assert [row["id"] for row in rows] == [item.id for item in expected]


def _configure_practice_lead(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HERDR_WORKSPACE_ID", "wL")
    monkeypatch.setenv("HERDR_PANE_ID", "wL:p1")
    divisions.atomic_write(
        divisions.config_path(), '[divisions.agent-practice]\nshort = "practice"\n'
    )


def _practice_herdr_replies(
    worker: dict[str, str | bool], caller: str, desk: str, worker_workspace: str
) -> dict[tuple[str, ...], object]:
    lead = {"name": caller, "pane_id": "wL:p1", "workspace_id": "wL"}
    replies: dict[tuple[str, ...], object] = {
        ("agent", "list"): {"agents": [lead, worker]},
        ("pane", "get", "wW:p2"): {"pane": worker},
    }
    for wid, label in (("wL", desk), ("wW", worker_workspace)):
        workspace = {"workspace_id": wid, "label": label}
        replies["workspace", "get", wid] = {"workspace": workspace}
    return replies


@pytest.mark.parametrize(
    ("caller_name", "desk", "worker_workspace", "record", "owned"),
    [
        ("ovr-practice", "practice:ovr", "practice:ao", {}, True),
        ("ovr-practice", "practice:ovr", "foreign:ao", {"machine": "local"}, True),
        ("ovr-practice", "practice:ovr", "foreign:ao", {}, False),
        ("ovr-practice", "practice:ovr", "foreign:ao", {"machine": "peer"}, False),
        ("ovr-practice", "practice:ovr", "foreign:ao", {"agent": "old-worker"}, False),
        ("ovr-practice", "practice:ovr", "foreign:ao", {"division": "foreign"}, False),
        ("ovr-practice", "foreign:ovr", "practice:ao", {}, False),
        ("worker-caller", "practice:ovr", "practice:ao", {}, False),
    ],
)
def test_lead_owns_pane(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caller_name: str,
    desk: str,
    worker_workspace: str,
    record: dict[str, str],
    owned: bool,
) -> None:
    _configure_practice_lead(tmp_path, monkeypatch)
    worker: dict[str, str | bool] = {
        "name": "worker",
        "pane_id": "wW:p2",
        "workspace_id": "wW",
    }
    replies = _practice_herdr_replies(worker, caller_name, desk, worker_workspace)
    if record:
        data = {
            "division": "agent-practice",
            "pane": "wW:p2",
            "agent": "worker",
            **record,
        }
        divisions.atomic_write(
            divisions.state_path() / "dispatches/d-worker.json", json.dumps(data)
        )

    def herdr(args: Sequence[str]) -> CommandResult:
        return CommandResult(0, json.dumps({"result": replies[tuple(args)]}))

    assert divisions.lead_owns_pane("wW:p2", herdr) is owned


def test_message_retries_cross_space_send_to_owned_idle_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure_practice_lead(tmp_path, monkeypatch)
    worker = {
        "name": "worker",
        "pane_id": "wW:p2",
        "workspace_id": "wW",
        "agent_status": "idle",
        "interactive_ready": True,
    }
    address = "local/wW:p2#worker"
    inventory = {
        "self": "local/wL:p1#self",
        "agents": [{"name": "worker", "address": address}],
    }
    replies = _practice_herdr_replies(
        worker, "ovr-practice", "practice:ovr", "practice:ao"
    )
    replies["agent", "get", "worker"] = {"agent": worker}
    events: list[tuple[str, ...]] = []

    def collie(args: Sequence[str]) -> CommandResult:
        assert tuple(args) == ("walky", "who", "--all", "--json")
        return CommandResult(0, json.dumps(inventory))

    def herdr(args: Sequence[str]) -> CommandResult:
        command = tuple(args)
        if command == ("agent", "read", "worker", "--source", "visible"):
            return CommandResult(0, "\u276f \n")
        if command[0] in {"pane", "workspace"}:
            events.append(command)
        return CommandResult(0, json.dumps({"result": replies[command]}))

    def send_walky(
        target: str, subject: str, body: str, *, outside: bool = False
    ) -> CommandResult:
        assert (target, subject, body) == (address, "Continue work", "Please continue.")
        events.append(("send", "--outside") if outside else ("send",))
        return (
            CommandResult(0)
            if outside
            else CommandResult(3, stderr="not sent: outside your space")
        )

    monkeypatch.setattr(message_walky, "send_walky", send_walky)
    result = send(
        DeliveryRequest(
            "worker", "Continue work", "Please continue.", collie=collie, herdr=herdr
        )
    )
    assert (result.receipt_state, result.result.route) == ("delivered", "walky")
    assert events == [
        ("send",),
        ("workspace", "get", "wL"),
        ("pane", "get", "wW:p2"),
        ("workspace", "get", "wW"),
        ("send", "--outside"),
    ]


def test_linked_dispatch_worktree_routes_as_its_main_checkout(
    tmp_path: Path,
) -> None:
    main = tmp_path / "agent-practice-ops"
    main.mkdir()
    remote = "https://github.com/sengine-team/agent-practice-ops.git"
    for args in (
        ("init", "-q", "-b", "master"),
        ("remote", "add", "origin", remote),
        (
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "init",
        ),
    ):
        subprocess.run(("git", "-C", str(main), *args), check=True)
    worktree = main / ".worktrees" / "dispatch-d-20261220-0000-abcd"
    subprocess.run(
        (
            "git",
            "-C",
            str(main),
            "worktree",
            "add",
            "-q",
            "-b",
            "dispatch/x",
            str(worktree),
        ),
        check=True,
    )
    config = tmp_path / "config.toml"
    config.write_text(
        f'[divisions.agent-practice]\nrepos = ["{main}"]\n'
        "[divisions.data-engine]\n"
        'remote_prefixes = ["https://github.com/sengine-team/"]\n',
        encoding="utf-8",
    )
    loaded = divisions.load_divisions(config)

    assert divisions_match.resolve_division(worktree, loaded).name == "agent-practice"


def test_work_views_preserve_receipts_and_count_linked_work_once(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "handoffs"
    folder.mkdir()
    path = folder / "books.json"
    path.write_text('[{"id":"h1","division":"books","done":null,"delivered":1}]')
    for work, owner in (
        ("", ""),
        ("action", ""),
        ("history", ""),
        ("", "h1"),
        ("", "missing"),
    ):
        briefs.add_brief(
            briefs.BriefInput(
                "books",
                "gate: pass",
                "receipt",
                "info",
                notify=False,
                work=work,
                handoff_id=owner,
            ),
            state_dir=tmp_path,
        )
    raw = briefs.list_briefs("books", state_dir=tmp_path)
    assert len(raw) == 5
    counts = briefs.work_counter({}, tmp_path)("books")
    assert counts["open_briefs"] == 1
    assert counts["linked_briefs"] == 1
    assert counts["review_briefs"] == 2
    assert counts["open_work"] == 2
    path.write_text("not json")
    incomplete = briefs.work_evidence(tmp_path)
    assert incomplete.incomplete == ("books.json",)
    assert incomplete.classify(next(b for b in raw if b.handoff_id == "h1")) == "review"
    receipt = next(b for b in raw if b.work == "history")
    closed = briefs.resolve_brief(receipt.id, state_dir=tmp_path)
    assert closed is not None
    assert closed.work == "history"
    (tmp_path / "merge-holds.json").write_text(
        json.dumps([{"key": receipt.id, "released": None}])
    )
    assert briefs.work_evidence(tmp_path).classify(closed) == "open"
