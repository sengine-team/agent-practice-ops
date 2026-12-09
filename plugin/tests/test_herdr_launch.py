"""Tests for shared Herdr agent startup and verified folder-trust approval."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import pytest
from agent_ops import herdr_launch, oversee, route_spawn
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

AGY_TRUST = (
    "Do you trust the contents of this project?\n"
    "> 1. Yes, I trust this folder\n"
    "  2. No, exit\n"
    "↑/↓ Navigate · enter Confirm\n"
)

CLAUDE_TRUST = (
    "Quick safety check: Is this a project you created or one you trust?\n"
    "Do you trust the files in this folder?\n"
    "> 1. Yes, proceed\n"
)

CODEX_TRUST = "Do you trust the contents of this directory?\n> 1. Yes, continue\n"

HOOKS_PROMPT = (
    "Review project hooks before running?\nYes, I trust this folder and its hooks\n"
)

PERM_PROMPT = "Requesting permission for: rm -rf /tmp/x\n↑/↓ Navigate · tab Amend\n"


@dataclass
class FakeHerdr:
    """Scriptable Herdr runner for startup, trust, route, and oversee flows."""

    start_code: str = ""
    start_stderr: str = ""
    read_out: str = ""
    wait_rc: int = 0
    send_keys_rc: int = 0
    prompt_rc: int = 0
    existing_ws: str = ""
    live_agents: list[dict[str, str]] = field(default_factory=list[dict[str, str]])
    calls: list[list[str]] = field(default_factory=list[list[str]])

    def _handle_start(self) -> CommandResult:
        if self.start_code:
            err = {"code": self.start_code, "message": "blocked during startup"}
            return CommandResult(1, json.dumps({"error": err}), self.start_stderr)
        if self.start_stderr:
            return CommandResult(1, "", self.start_stderr)
        return CommandResult(0, json.dumps({"result": {"type": "agent_started"}}), "")

    def _handle_workspace(self, verb: str, cmd: list[str]) -> CommandResult:
        if verb == "workspace list":
            rows = (
                [{"workspace_id": self.existing_ws, "label": "agent-ops:demo"}]
                if self.existing_ws
                else []
            )
            return CommandResult(0, json.dumps({"result": {"workspaces": rows}}), "")
        if verb == "workspace create":
            body = {
                "result": {"root_pane": {"workspace_id": "wR1", "pane_id": "wR1:p1"}}
            }
            return CommandResult(0, json.dumps(body), "")
        ws = cmd[cmd.index("--workspace") + 1]
        body = {"result": {"root_pane": {"workspace_id": ws, "pane_id": f"{ws}:p2"}}}
        return CommandResult(0, json.dumps(body), "")

    def __call__(self, args: Sequence[str]) -> CommandResult:
        cmd = list(args)
        self.calls.append(cmd)
        verb = " ".join(cmd[:2])
        if verb in ("workspace list", "workspace create", "tab create"):
            return self._handle_workspace(verb, cmd)
        if verb == "agent start":
            return self._handle_start()
        table = {
            "agent list": CommandResult(
                0, json.dumps({"result": {"agents": self.live_agents}}), ""
            ),
            "agent read": CommandResult(0, self.read_out, ""),
            "agent send-keys": CommandResult(self.send_keys_rc, "{}", ""),
            "agent wait": CommandResult(
                self.wait_rc, "{}", "timed out" if self.wait_rc else ""
            ),
            "agent prompt": CommandResult(
                self.prompt_rc, "{}", "prompt failed" if self.prompt_rc else ""
            ),
        }
        return table.get(verb, CommandResult(0, "{}", ""))

    def verbs(self) -> list[str]:
        return [" ".join(c[:2]) for c in self.calls]


@pytest.mark.parametrize(
    ("text", "kind", "expected"),
    [
        (AGY_TRUST, "agy", True),
        (CLAUDE_TRUST, "claude", True),
        (CODEX_TRUST, "codex", True),
        ("Trust this folder to continue", "grok", True),
        (HOOKS_PROMPT, "agy", False),
        (PERM_PROMPT, "agy", False),
        ("Please sign in with OAuth to continue", "agy", False),
        ("", "agy", False),
    ],
)
def test_is_folder_trust_prompt_is_strict_and_rejects_unsafe_dialogs(
    text: str, kind: str, expected: bool
) -> None:
    assert herdr_launch.is_folder_trust_prompt(text, kind) is expected


def test_start_agent_approves_agy_folder_trust_and_waits_for_idle() -> None:
    runner = FakeHerdr(start_code="agent_not_ready", read_out=AGY_TRUST)
    res = herdr_launch.start_agent(
        runner,
        herdr_launch.LaunchOptions(
            name="ar-c072-route",
            kind="agy",
            pane="wR1:p1",
            approve_trust=True,
            use_default_agy_model=True,
        ),
    )
    assert res == herdr_launch.LaunchResult(
        ready=True, waiting_on_prompt=False, trust_approved=True, error=""
    )
    assert runner.verbs() == [
        "agent start",
        "agent read",
        "agent send-keys",
        "agent wait",
    ]
    assert runner.calls[1] == ["agent", "read", "ar-c072-route", "--source", "visible"]
    assert runner.calls[2] == ["agent", "send-keys", "ar-c072-route", "enter"]
    assert runner.calls[3][:4] == ["agent", "wait", "ar-c072-route", "--until"]


def test_start_agent_sends_y_for_yn_trust_and_handles_agy_ready_banner() -> None:
    yn_runner = FakeHerdr(
        start_code="agent_not_ready", read_out="Trust this folder? [y/N]:"
    )
    res_yn = herdr_launch.start_agent(
        yn_runner,
        herdr_launch.LaunchOptions(name="ao-w1", kind="agy", pane="w1:p1"),
    )
    assert res_yn == herdr_launch.LaunchResult(
        ready=True, waiting_on_prompt=False, trust_approved=True, error=""
    )
    assert yn_runner.calls[2] == ["agent", "send-keys", "ao-w1", "y", "enter"]

    banner = (
        "Antigravity CLI 1.5.27\nAuto mode: edits & safe commands auto-approved\n> "
    )
    calls: list[list[str]] = []

    def ready_herdr(args: Sequence[str]) -> CommandResult:
        cmd = list(args)
        calls.append(cmd)
        if cmd[:2] == ["agent", "start"]:
            return CommandResult(
                1, json.dumps({"error": {"code": "agent_not_ready"}}), ""
            )
        if cmd[:2] == ["agent", "read"]:
            return CommandResult(0, banner, "")
        if cmd[:2] == ["agent", "get"]:
            return CommandResult(
                0,
                json.dumps(
                    {
                        "result": {
                            "agent": {
                                "agent_status": "idle",
                                "interactive_ready": True,
                            }
                        }
                    }
                ),
                "",
            )
        return CommandResult(0, "{}", "")

    res_ready = herdr_launch.start_agent(
        ready_herdr,
        herdr_launch.LaunchOptions(name="ao-w2", kind="agy", pane="w1:p2"),
    )
    assert res_ready == herdr_launch.LaunchResult(
        ready=True, waiting_on_prompt=False, trust_approved=False, error=""
    )
    assert ["agent", "send-keys", "ao-w2", "enter"] not in calls


def test_start_agent_refuses_to_auto_approve_hooks_or_timeout() -> None:
    hooks_runner = FakeHerdr(start_code="agent_not_ready", read_out=HOOKS_PROMPT)
    res = herdr_launch.start_agent(
        hooks_runner,
        herdr_launch.LaunchOptions(name="ar-1-route", kind="agy", pane="w1:p1"),
    )
    assert res.ready is False
    assert res.waiting_on_prompt is True
    assert res.trust_approved is False
    assert hooks_runner.verbs() == ["agent start", "agent read"]

    slow_runner = FakeHerdr(start_code="agent_not_ready", read_out=AGY_TRUST, wait_rc=1)
    res2 = herdr_launch.start_agent(
        slow_runner,
        herdr_launch.LaunchOptions(name="ar-1-route", kind="agy", pane="w1:p1"),
    )
    assert res2.ready is False
    assert res2.waiting_on_prompt is True
    assert res2.trust_approved is True


def test_spawn_route_approves_folder_trust_and_sends_brief_with_title(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "demo"
    repo.mkdir()
    runner = FakeHerdr(start_code="agent_not_ready", read_out=AGY_TRUST)
    spec = route_spawn.RouteSpec(
        run_id="r-20261207-1545-c072",
        title="Run names & overseer",
        goal="Add human-readable run titles and descriptions",
        repo=repo,
        kind="agy",
    )
    res = route_spawn.spawn_route(runner, spec)
    assert res.error == ""
    assert res.trust_approved is True
    assert res.waiting_on_prompt is False
    assert res.prompt_error == ""
    prompt_call = next(c for c in runner.calls if c[:2] == ["agent", "prompt"])
    assert "Run names & overseer" in prompt_call[3]
    assert "Add human-readable run titles and descriptions" in prompt_call[3]
    assert "ask_question" in prompt_call[3]
    assert "AskUserQuestion" in prompt_call[3]
    lines = route_spawn.format_route_lines(spec, res)
    assert "(approved folder trust)" in lines[0]


def test_spawn_route_keeps_brief_visible_on_non_trust_startup_prompt(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "demo"
    repo.mkdir()
    runner = FakeHerdr(start_code="agent_not_ready", read_out=HOOKS_PROMPT)
    spec = route_spawn.RouteSpec(
        run_id="r-20261207-1545-c072",
        title="Run names & overseer",
        goal="Add titles",
        repo=repo,
        kind="agy",
    )
    res = route_spawn.spawn_route(runner, spec)
    assert res.error == ""
    assert res.waiting_on_prompt is True
    assert not any(c[:2] == ["agent", "prompt"] for c in runner.calls)
    lines = route_spawn.format_route_lines(spec, res)
    assert "waiting on a startup prompt" in lines[0]
    assert "herdr agent prompt" in lines[1]


def test_spawn_route_reuses_existing_live_route_in_project_workspace(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "demo"
    repo.mkdir()
    runner = FakeHerdr(
        existing_ws="wR9",
        live_agents=[
            {"name": "ar-aaaa-route", "workspace_id": "wR9", "pane_id": "wR9:p1"}
        ],
    )
    spec = route_spawn.RouteSpec(
        run_id="r-20261209-0730-bbbb",
        title="Follow-up work",
        goal="Ship follow-up",
        repo=repo,
        kind="agy",
    )
    res = route_spawn.spawn_route(runner, spec)
    assert res.reused is True
    assert res.name == "ar-aaaa-route"
    assert res.pane == "wR9:p1"
    assert not any(c[:2] == ["tab", "create"] for c in runner.calls)
    assert not any(c[:2] == ["agent", "start"] for c in runner.calls)
    assert any(c[:3] == ["agent", "prompt", "ar-aaaa-route"] for c in runner.calls)
    assert (
        "reused existing route session" in route_spawn.format_route_lines(spec, res)[0]
    )


def test_route_and_oversee_replace_and_prune_duplicate_tabs(tmp_path: Path) -> None:
    from agent_ops import divisions, oversee_herdr, rotate_herdr

    repo = tmp_path / "demo"
    repo.mkdir()
    calls: list[list[str]] = []
    panes = [
        {"workspace_id": "wH2", "pane_id": p, "tab_id": t, "agent_status": st}
        for p, t, st in (
            ("wH2:p6", "wH2:t6", "unknown"),
            ("wH2:p5", "wH2:t5", "unknown"),
            ("wH2:p7", "wH2:t7", "idle"),
            ("wH2:p9", "wH2:t9", "unknown"),
        )
    ]
    tabs = [
        {"workspace_id": "wH2", "tab_id": t, "label": lbl}
        for t, lbl in (
            ("wH2:t6", "demo:ovr"),
            ("wH2:t5", "demo"),
            ("wH2:t7", "demo:ovr"),
            ("wH2:t9", "int:pair"),
        )
    ]
    agents: list[dict[str, str]] = []
    fail_start = False
    empty_new_pane = False

    def fake_herdr(args: Sequence[str]) -> CommandResult:
        calls.append(list(args))
        head = tuple(args[:2])
        if fail_start and head == ("agent", "start"):
            return CommandResult(1, "", "boom")
        new_pid = "" if empty_new_pane else "wH2:p8"
        replies: dict[tuple[str, ...], object] = {
            ("workspace", "list"): {
                "workspaces": [{"workspace_id": "wH2", "label": "demo:ovr"}]
            },
            ("agent", "list"): {"agents": agents},
            ("pane", "list"): {"panes": panes},
            ("tab", "list"): {"tabs": tabs},
            ("tab", "create"): {
                "root_pane": {"workspace_id": "wH2", "pane_id": new_pid}
            },
        }
        return CommandResult(0, json.dumps({"result": replies.get(head, {})}), "")

    empty_new_pane = True
    _ = route_spawn.spawn_route(
        fake_herdr, route_spawn.RouteSpec("r-0", "T", "G", repo, "agy")
    )
    assert not any(c[:2] == ["pane", "close"] for c in calls)
    empty_new_pane = False
    calls.clear()

    res = route_spawn.spawn_route(
        fake_herdr, route_spawn.RouteSpec("r-1", "T", "G", repo, "agy")
    )
    assert (res.error, res.pane) == ("", "wH2:p8")
    assert ["pane", "close", "wH2:p6"] in calls
    assert ["pane", "close", "wH2:p5"] in calls
    assert ["pane", "close", "wH2:p9"] not in calls

    calls.clear()
    agents.append({"name": "ovr-demo", "workspace_id": "wH2", "pane_id": "wH2:p7"})
    reused = route_spawn.spawn_route(
        fake_herdr, route_spawn.RouteSpec("r-2", "T2", "G2", repo, "agy")
    )
    assert (reused.reused, reused.pane) == (True, "wH2:p7")
    assert ["pane", "close", "wH2:p6"] in calls
    assert ["pane", "close", "wH2:p5"] in calls
    assert ["pane", "close", "wH2:p7"] not in calls
    assert ["pane", "close", "wH2:p9"] not in calls

    calls.clear()
    divs = divisions.parse_divisions({"demo": {"short": "demo"}})
    live = oversee.ensure_oversee(
        oversee.OverseeOptions(division="demo"), runner=fake_herdr, configured=divs
    )
    assert live == oversee.OverseeResult(
        "running", "wH2", "wH2:p7", False, label="demo:ovr"
    )
    assert ["pane", "close", "wH2:p6"] in calls
    assert ["pane", "close", "wH2:p5"] in calls
    assert ["pane", "close", "wH2:p7"] not in calls
    assert ["pane", "close", "wH2:p9"] not in calls

    fail_start = True
    spec = rotate_herdr.RelaunchSpec("wH2", "/tmp", None, "agy", False, "bypass")
    with pytest.raises(oversee.OverseeError, match="boom"):
        _ = oversee_herdr.relaunch_in_workspace(spec, fake_herdr)
    assert ["pane", "close", "wH2:p8"] in calls


def test_oversee_approves_folder_trust_and_handles_non_trust_prompt() -> None:
    trust_runner = FakeHerdr(start_code="agent_not_ready", read_out=AGY_TRUST)
    res = oversee.ensure_oversee(
        oversee.OverseeOptions(cwd="/tmp/projects"),
        environ={"HERDR_SOCKET_PATH": "/tmp/herdr.sock"},
        runner=trust_runner,
        move_fn=lambda _ws, _sock: None,
    )
    assert res.trust_approved is True
    assert res.waiting_on_prompt is False
    assert any(c[:2] == ["agent", "prompt"] for c in trust_runner.calls)

    hooks_runner = FakeHerdr(start_code="agent_not_ready", read_out=HOOKS_PROMPT)
    res2 = oversee.ensure_oversee(
        oversee.OverseeOptions(cwd="/tmp/projects"),
        environ={"HERDR_SOCKET_PATH": "/tmp/herdr.sock"},
        runner=hooks_runner,
        move_fn=lambda _ws, _sock: None,
    )
    assert res2.waiting_on_prompt is True
    assert res2.trust_approved is False
    assert not any(c[:2] == ["agent", "prompt"] for c in hooks_runner.calls)


_NEON = ["--model", "gemini-4-neon-high"]


@pytest.mark.parametrize(
    ("kind", "level", "role", "extra", "expected_prefix"),
    [
        (
            "agy",
            "bypass",
            "route",
            (),
            [*_NEON, "--dangerously-skip-permissions", "--settings"],
        ),
        ("agy", "auto", "oversee", (), [*_NEON, "--mode", "auto", "--settings"]),
        ("agy", "prompt", "route", (), _NEON),
        (
            "claude",
            "bypass",
            "build",
            (),
            ["--dangerously-skip-permissions", "--disallowedTools"],
        ),
        (
            "claude",
            "auto",
            "build",
            (),
            ["--permission-mode", "auto", "--allowedTools"],
        ),
        (
            "claude",
            "accept-edits",
            "build",
            (),
            ["--permission-mode", "acceptEdits", "--allowedTools"],
        ),
        ("codex", "bypass", "build", (), ["--no-daemon", "--yolo"]),
        (
            "codex",
            "auto",
            "build",
            (),
            [
                "--no-daemon",
                "--ask-for-approval",
                "never",
                "--sandbox",
                "workspace-write",
            ],
        ),
        ("codex", "auto", "oversee", (), ["--no-daemon", "--approve-for-me"]),
        ("grok", "bypass", "build", (), ["--always-approve", "--deny"]),
        ("grok", "auto", "build", (), ["--permission-mode", "auto", "--allow"]),
        (
            "codex",
            "auto",
            "build",
            ("--ask-for-approval", "on-request"),
            ["--no-daemon", "--ask-for-approval", "on-request"],
        ),
        ("agy", "auto", "route", ("--mode", "plan"), [*_NEON, "--mode", "plan"]),
    ],
)
def test_host_args_maps_permissions_and_preserves_explicit_overrides(
    kind: str,
    level: str,
    role: str,
    extra: tuple[str, ...],
    expected_prefix: list[str],
) -> None:
    spec = herdr_launch.PermSpec(level=level, role=role)
    got = herdr_launch.host_args(
        kind, extra, use_default_agy_model=True, permissions=spec
    )
    assert got[: len(expected_prefix)] == expected_prefix


def test_role_allow_and_deny_rules_for_agy_and_claude() -> None:
    oversee_args = herdr_launch.host_args(
        "agy",
        permissions=herdr_launch.PermSpec(
            "auto", "oversee", ("custom-tool",), ("docker rmi",)
        ),
    )
    payload = json.loads(oversee_args[oversee_args.index("--settings") + 1])
    assert "unsandboxed(agent-ops *)" in payload["permissions"]["allow"]
    assert "command(custom-tool *)" in payload["permissions"]["allow"]
    assert "command(git commit *)" not in payload["permissions"]["allow"]
    assert "command(git push *)" not in payload["permissions"]["allow"]
    assert "command(gh release *)" in payload["permissions"]["deny"]
    assert "command(git push --force *)" in payload["permissions"]["deny"]
    assert "command(docker rmi *)" in payload["permissions"]["deny"]
    assert "read_file(~/.ssh/**)" in payload["permissions"]["deny"]

    route_claude = herdr_launch.host_args(
        "claude", permissions=herdr_launch.PermSpec("auto", "route")
    )
    allowed_str = route_claude[route_claude.index("--allowedTools") + 1]
    denied_str = route_claude[route_claude.index("--disallowedTools") + 1]
    assert "Bash(agent-ops *)" in allowed_str
    assert "Bash(git commit *)" not in allowed_str
    assert "Bash(git push *)" not in allowed_str
    assert "Bash(gh release *)" in denied_str
    assert "Bash(git push --tags *)" in denied_str
    build_claude = herdr_launch.host_args(
        "claude", permissions=herdr_launch.PermSpec("auto", "build")
    )
    build_allowed = build_claude[build_claude.index("--allowedTools") + 1]
    assert "Bash(git commit *)" in build_allowed
    assert "Bash(git push *)" in build_allowed
    assert "Bash(wait-for-cpu *)" in build_allowed
    bypass_agy = herdr_launch.host_args(
        "agy", permissions=herdr_launch.PermSpec("bypass", "route")
    )
    b_payload = json.loads(bypass_agy[bypass_agy.index("--settings") + 1])
    assert "allow" not in b_payload["permissions"]
    assert "command(gh release *)" in b_payload["permissions"]["deny"]
    assert "command(rm -rf ~ *)" in b_payload["permissions"]["deny"]
