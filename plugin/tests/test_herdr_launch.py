"""Tests for shared Herdr agent startup and verified folder-trust approval."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import pytest
from agent_ops import herdr_launch, herdr_trust, oversee, route_spawn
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
CODEX_FOLDER_TRUST = (
    "Folder access\n/tmp/demo\nTrust this folder? Codex can read, edit, and run files"
    " here...\n\u203a 1. Trust and continue\n  2. Back to Agent Command Center\n"
    "enter continue · esc back · ^c quit\n"
)
CODEX_HOOK = "Hooks need review\n5 hooks are new or changed\n2. Trust all and continue"

HOOKS_PROMPT = (
    "Review project hooks before running?\nYes, I trust this folder and its hooks\n"
)
CODEX_HOOK_REVIEW = (
    "Hooks need review\n5 hooks are new or changed.\n"
    "Hooks can run outside the sandbox after you trust them.\n"
    "> 1. Trust all and continue\n"
    "  2. Continue without trusting (hooks won't run)\n"
)
CODEX_SINGLE_HOOK = (
    "Hooks need review\n1 hook is new or changed.\n> 1. Trust all and continue\n"
)
CODEX_PARTIAL_HOOK = (
    "Modified since last trusted - review required\n> 1. Trust all and continue\n"
)

PERM_PROMPT = "Requesting permission for: rm -rf /tmp/x\n↑/↓ Navigate · tab Amend\n"
_WAIT_IDLE_DONE = ("--until", "idle", "--until", "done", "--timeout", "30000")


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
        ws = "wR1" if verb == "workspace create" else cmd[cmd.index("--workspace") + 1]
        pid = f"{ws}:p1" if verb == "workspace create" else f"{ws}:p2"
        body = {"result": {"root_pane": {"workspace_id": ws, "pane_id": pid}}}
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
        (CODEX_FOLDER_TRUST, "codex", True),
        ("Trust this folder to continue", "grok", True),
        (HOOKS_PROMPT, "agy", False),
        (CODEX_HOOK_REVIEW, "codex", False),
        (CODEX_HOOK, "codex", False),
        (CODEX_SINGLE_HOOK, "codex", False),
        (CODEX_PARTIAL_HOOK, "codex", False),
        (f"{CODEX_TRUST}{CODEX_SINGLE_HOOK}", "codex", False),
        (f"{CODEX_FOLDER_TRUST}{CODEX_HOOK}", "codex", False),
        (PERM_PROMPT, "agy", False),
        ("Please sign in with OAuth to continue", "agy", False),
        ("", "agy", False),
    ],
)
def test_is_folder_trust_prompt_is_strict_and_rejects_unsafe_dialogs(
    text: str, kind: str, expected: bool
) -> None:
    assert herdr_launch.is_folder_trust_prompt(text, kind) is expected
    assert herdr_trust.trust_keys(CODEX_FOLDER_TRUST) == ("enter",)
    is_hook = herdr_launch.is_hook_review_prompt
    assert all(is_hook(p) for p in (CODEX_HOOK_REVIEW, CODEX_HOOK, CODEX_PARTIAL_HOOK))
    assert not any(is_hook(p) for p in (CODEX_TRUST, CODEX_FOLDER_TRUST))


def test_start_agent_approves_agy_folder_trust_and_waits_for_idle() -> None:
    runner = FakeHerdr(start_code="agent_not_ready", read_out=AGY_TRUST)
    opts = herdr_launch.LaunchOptions(
        "ar-c072-route", "agy", "wR1:p1", approve_trust=True, use_default_agy_model=True
    )
    res = herdr_launch.start_agent(runner, opts)
    assert res == herdr_launch.LaunchResult(True, False, True, "")
    assert runner.verbs() == [
        "agent start",
        "agent read",
        "agent send-keys",
        "agent wait",
    ]
    assert runner.calls[1] == ["agent", "read", "ar-c072-route", "--source", "visible"]
    assert runner.calls[2] == ["agent", "send-keys", "ar-c072-route", "enter"]
    assert runner.calls[3] == ["agent", "wait", "ar-c072-route", *_WAIT_IDLE_DONE]


def test_start_agent_sends_y_for_yn_trust_and_handles_agy_ready_banner() -> None:
    yn_runner = FakeHerdr(
        start_code="agent_not_ready", read_out="Trust this folder? [y/N]:"
    )
    res_yn = herdr_launch.start_agent(
        yn_runner, herdr_launch.LaunchOptions("ao-w1", "agy", "w1:p1")
    )
    assert res_yn == herdr_launch.LaunchResult(True, False, True, "")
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
            agent = {"agent_status": "idle", "interactive_ready": True}
            return CommandResult(0, json.dumps({"result": {"agent": agent}}), "")
        return CommandResult(0, "{}", "")

    res_ready = herdr_launch.start_agent(
        ready_herdr, herdr_launch.LaunchOptions("ao-w2", "agy", "w1:p2")
    )
    assert res_ready == herdr_launch.LaunchResult(True, False, False, "")
    assert ["agent", "send-keys", "ao-w2", "enter"] not in calls

    wait_runner = FakeHerdr(start_code="agent_not_ready", read_out=banner)
    opts_wait = herdr_launch.LaunchOptions("ao-w3", "agy", "w1:p3")
    assert herdr_launch.start_agent(wait_runner, opts_wait).ready is True
    assert wait_runner.calls[-1] == ["agent", "wait", "ao-w3", *_WAIT_IDLE_DONE]


def test_start_agent_refuses_to_auto_approve_hooks_or_timeout() -> None:
    hooks_runner = FakeHerdr(start_code="agent_not_ready", read_out=HOOKS_PROMPT)
    res = herdr_launch.start_agent(
        hooks_runner, herdr_launch.LaunchOptions("ar-1-route", "agy", "w1:p1")
    )
    assert res == herdr_launch.LaunchResult(False, True, False, "")
    assert hooks_runner.verbs() == ["agent start", "agent read"]

    codex_extra = ("-m", "gpt-6.2-sol", "-c", "model_reasoning_effort=medium")
    for code in ("agent_not_ready", "agent_wait_timeout"):
        codex_runner = FakeHerdr(start_code=code, read_out=CODEX_HOOK_REVIEW)
        opts = herdr_launch.LaunchOptions(
            "ovr-ap",
            "codex",
            "w1:p2",
            codex_extra,
            True,
            False,
            herdr_launch.PermSpec("bypass", "route"),
        )
        codex_res = herdr_launch.start_agent(codex_runner, opts)
        assert codex_res == herdr_launch.LaunchResult(False, True, False, "")
        assert codex_runner.verbs() == ["agent start", "agent read"]
        assert {"--no-daemon", "--yolo"} <= set(codex_runner.calls[0])
        assert "--dangerously-bypass-hook-trust" not in codex_runner.calls[0]

    slow_runner = FakeHerdr(start_code="agent_not_ready", read_out=AGY_TRUST, wait_rc=1)
    slow_res = herdr_launch.start_agent(
        slow_runner, herdr_launch.LaunchOptions("ar-1-route", "agy", "w1:p1")
    )
    assert slow_res == herdr_launch.LaunchResult(False, True, True, "")


def test_spawn_route_approves_folder_trust_and_sends_brief_with_title(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "demo"
    repo.mkdir()
    runner = FakeHerdr(start_code="agent_not_ready", read_out=AGY_TRUST)
    spec = route_spawn.RouteSpec(
        "r-20261207-1545-c072",
        "Run names & overseer",
        "Add human-readable run titles and descriptions",
        repo,
        "agy",
    )
    res = route_spawn.spawn_route(runner, spec)
    got = (res.error, res.trust_approved, res.waiting_on_prompt, res.prompt_error)
    assert got == ("", True, False, "")
    prompt_text = next(c[3] for c in runner.calls if c[:2] == ["agent", "prompt"])
    needles = (
        "Run names & overseer",
        "Add human-readable",
        "ask_question",
        "AskUserQuestion",
    )
    assert all(needle in prompt_text for needle in needles)
    assert "(approved folder trust)" in route_spawn.format_route_lines(spec, res)[0]


def test_spawn_route_keeps_brief_visible_on_non_trust_startup_prompt(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "demo"
    repo.mkdir()
    runner = FakeHerdr(start_code="agent_not_ready", read_out=HOOKS_PROMPT)
    spec = route_spawn.RouteSpec(
        "r-20261207-1545-c072", "Run names & overseer", "Add titles", repo, "agy"
    )
    res = route_spawn.spawn_route(runner, spec)
    assert (res.error, res.waiting_on_prompt) == ("", True)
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
        "r-20261209-0730-bbbb", "Follow-up work", "Ship follow-up", repo, "agy"
    )
    res = route_spawn.spawn_route(runner, spec)
    assert (res.reused, res.name, res.pane) == (True, "ar-aaaa-route", "wR9:p1")
    assert not any(
        c[:2] in (["tab", "create"], ["agent", "start"]) for c in runner.calls
    )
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

    def closed() -> list[str]:
        return [c[2] for c in calls if c[:2] == ["pane", "close"]]

    empty_new_pane = True
    _ = route_spawn.spawn_route(
        fake_herdr, route_spawn.RouteSpec("r-0", "T", "G", repo, "agy")
    )
    assert closed() == []
    empty_new_pane = False
    calls.clear()

    res = route_spawn.spawn_route(
        fake_herdr, route_spawn.RouteSpec("r-1", "T", "G", repo, "agy")
    )
    assert (res.error, res.pane, closed()) == (
        "",
        "wH2:p8",
        ["wH2:p6", "wH2:p5", "wH2:p7"],
    )

    calls.clear()
    agents.append({"name": "ovr-demo", "workspace_id": "wH2", "pane_id": "wH2:p7"})
    reused = route_spawn.spawn_route(
        fake_herdr, route_spawn.RouteSpec("r-2", "T2", "G2", repo, "agy")
    )
    assert (reused.reused, reused.pane, closed()) == (
        True,
        "wH2:p7",
        ["wH2:p6", "wH2:p5"],
    )

    calls.clear()
    divs = divisions.parse_divisions({"demo": {"short": "demo"}})
    live = oversee.ensure_oversee(
        oversee.OverseeOptions(division="demo"), runner=fake_herdr, configured=divs
    )
    assert live == oversee.OverseeResult(
        "running", "wH2", "wH2:p7", False, label="demo:ovr"
    )
    assert closed() == ["wH2:p6", "wH2:p5"]

    fail_start = True
    spec = rotate_herdr.RelaunchSpec("wH2", "/tmp", None, "agy", False, "bypass")
    with pytest.raises(oversee.OverseeError, match="boom"):
        _ = oversee_herdr.relaunch_in_workspace(spec, fake_herdr)
    assert "wH2:p8" in closed()


def test_oversee_approves_folder_trust_and_handles_non_trust_prompt() -> None:
    def run_oversee(runner: FakeHerdr, kind: str = "agy") -> oversee.OverseeResult:
        return oversee.ensure_oversee(
            oversee.OverseeOptions(kind=kind, cwd="/tmp/projects"),
            environ={"HERDR_SOCKET_PATH": "/tmp/herdr.sock"},
            runner=runner,
            move_fn=lambda _ws, _sock: None,
        )

    trust_runner = FakeHerdr(start_code="agent_not_ready", read_out=AGY_TRUST)
    res = run_oversee(trust_runner)
    assert (res.trust_approved, res.waiting_on_prompt) == (True, False)
    assert any(c[:2] == ["agent", "prompt"] for c in trust_runner.calls)

    hooks_runner = FakeHerdr(start_code="agent_not_ready", read_out=HOOKS_PROMPT)
    hooks_res = run_oversee(hooks_runner)
    assert (hooks_res.waiting_on_prompt, hooks_res.trust_approved) == (True, False)
    assert not any(c[:2] == ["agent", "prompt"] for c in hooks_runner.calls)

    codex_hooks = FakeHerdr(start_code="agent_not_ready", read_out=CODEX_HOOK_REVIEW)
    codex_res = run_oversee(codex_hooks, kind="codex")
    assert (codex_res.waiting_on_prompt, codex_res.trust_approved) == (True, False)
    assert not any(
        c[:2] in (["agent", "send-keys"], ["agent", "prompt"])
        for c in codex_hooks.calls
    )
    c_start = next(c for c in codex_hooks.calls if c[:2] == ["agent", "start"])
    tail = ["--", "--no-daemon", "--yolo", *_CODEX_MODEL]
    assert c_start[c_start.index("--") :] == tail


_NEON = ["--model", "gemini-4-neon-high"]
_SKIP = "--dangerously-skip-permissions"
_PM = "--permission-mode"
_ASK = "--ask-for-approval"
_CODEX_AUTO = ["--no-daemon", _ASK, "never", "--sandbox", "workspace-write"]
_CODEX_MODEL = ("-m", "gpt-6.2-sol", "-c", "model_reasoning_effort=medium")


@pytest.mark.parametrize(
    ("kind", "level", "role", "extra", "expected_prefix"),
    [
        ("agy", "bypass", "route", (), [*_NEON, _SKIP, "--settings"]),
        ("agy", "auto", "oversee", (), [*_NEON, "--mode", "auto", "--settings"]),
        ("agy", "prompt", "route", (), _NEON),
        ("claude", "bypass", "build", (), [_SKIP, "--disallowedTools"]),
        ("claude", "auto", "build", (), [_PM, "auto", "--allowedTools"]),
        ("claude", "accept-edits", "build", (), [_PM, "acceptEdits", "--allowedTools"]),
        ("codex", "bypass", "build", (), ["--no-daemon", "--yolo"]),
        (
            "codex",
            "bypass",
            "route",
            _CODEX_MODEL,
            ["--no-daemon", "--yolo", *_CODEX_MODEL],
        ),
        ("codex", "bypass", "oversee", (), ["--no-daemon", "--yolo"]),
        ("codex", "auto", "build", (), _CODEX_AUTO),
        ("codex", "auto", "oversee", (), ["--no-daemon", "--approve-for-me"]),
        ("grok", "bypass", "build", (), ["--always-approve", "--deny"]),
        ("grok", "auto", "build", (), [_PM, "auto", "--allow"]),
        (
            "codex",
            "auto",
            "build",
            (_ASK, "on-request"),
            ["--no-daemon", _ASK, "on-request"],
        ),
        ("agy", "auto", "route", ("--mode", "plan"), [*_NEON, "--mode", "plan"]),
    ],
)
def test_host_args_maps_permissions_and_preserves_explicit_overrides(
    kind: str, level: str, role: str, extra: tuple[str, ...], expected_prefix: list[str]
) -> None:
    got = herdr_launch.host_args(
        kind,
        extra,
        use_default_agy_model=True,
        permissions=herdr_launch.PermSpec(level, role),
    )
    assert got[: len(expected_prefix)] == expected_prefix
    assert "--dangerously-bypass-hook-trust" not in got


def test_role_allow_and_deny_rules_for_agy_and_claude() -> None:
    oversee_args = herdr_launch.host_args(
        "agy",
        permissions=herdr_launch.PermSpec(
            "auto", "oversee", ("custom-tool",), ("docker rmi",)
        ),
    )
    perms = json.loads(oversee_args[oversee_args.index("--settings") + 1])[
        "permissions"
    ]
    allow, deny = set(perms["allow"]), set(perms["deny"])
    assert {"unsandboxed(agent-ops *)", "command(custom-tool *)"} <= allow
    assert not ({"command(git commit *)", "command(git push *)"} & allow)
    assert {
        "command(gh release *)",
        "command(git push --force *)",
        "command(docker rmi *)",
        "read_file(~/.ssh/**)",
    } <= deny

    route_claude = herdr_launch.host_args(
        "claude", permissions=herdr_launch.PermSpec("auto", "route")
    )
    allowed = set(route_claude[route_claude.index("--allowedTools") + 1].split(","))
    denied = set(route_claude[route_claude.index("--disallowedTools") + 1].split(","))
    assert "Bash(agent-ops *)" in allowed
    assert not ({"Bash(git commit *)", "Bash(git push *)"} & allowed)
    assert {"Bash(gh release *)", "Bash(git push --tags *)"} <= denied

    build_claude = herdr_launch.host_args(
        "claude", permissions=herdr_launch.PermSpec("auto", "build")
    )
    build_allowed = build_claude[build_claude.index("--allowedTools") + 1]
    for cmd in ("Bash(git commit *)", "Bash(git push *)", "Bash(wait-for-cpu *)"):
        assert cmd in build_allowed

    bypass_agy = herdr_launch.host_args(
        "agy", permissions=herdr_launch.PermSpec("bypass", "route")
    )
    b_perms = json.loads(bypass_agy[bypass_agy.index("--settings") + 1])["permissions"]
    assert "allow" not in b_perms
    assert {"command(gh release *)", "command(rm -rf ~ *)"} <= set(b_perms["deny"])
