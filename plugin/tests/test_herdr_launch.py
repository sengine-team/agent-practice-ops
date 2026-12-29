"""Tests for shared Herdr agent startup and verified folder-trust approval."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import herdr_launch, herdr_trust, oversee, route_spawn
from agent_ops.commands import CommandResult
from agent_ops.herdr_launch import LaunchOptions, LaunchResult, PermSpec
from agent_ops.herdr_verify import start_agent_verified

if TYPE_CHECKING:
    from collections.abc import Sequence

AGY_TRUST = "Do you trust the contents of this project?\n> 1. Yes, I trust this folder\n  2. No, exit\n↑/↓ Navigate · enter Confirm\n"
_CQ = "Quick safety check: Is this a project you created or one you trust?\n"
CLAUDE_TRUST = f"{_CQ}Do you trust the files in this folder?\n> 1. Yes, proceed\n"
CLAUDE_TRUST_NO_FIRST = f"{_CQ}\u276f No, exit\n  Yes, I trust this folder\n"
CLAUDE_TRUST_YES_FIRST = f"{_CQ}\u276f Yes, I trust this folder\n  No, exit\n"
_CLAUDE_NUM_NO = "Quick safety check\n> 1. No, exit\n  2. Yes, I trust this folder"
_CLAUDE_PLAIN_NO = "Quick safety check\n1. No, exit\n2. Yes, I trust this folder"
CODEX_TRUST = "Do you trust the contents of this directory?\n> 1. Yes, continue\n"
CODEX_FOLDER_TRUST = "Folder access\n/tmp/demo\nTrust this folder? Codex can read, edit, and run files here...\n\u203a 1. Trust and continue\n  2. Back to Agent Command Center\nenter continue · esc back · ^c quit\n"
CODEX_HOOK = "Hooks need review\n5 hooks are new or changed\n2. Trust all and continue"
HOOKS_PROMPT = (
    "Review project hooks before running?\nYes, I trust this folder and its hooks\n"
)
CODEX_HOOK_REVIEW = "Hooks need review\n5 hooks are new or changed.\nHooks can run outside the sandbox after you trust them.\n> 1. Trust all and continue\n  2. Continue without trusting (hooks won't run)\n"
CODEX_SINGLE_HOOK = (
    "Hooks need review\n1 hook is new or changed.\n> 1. Trust all and continue\n"
)
CODEX_PARTIAL_HOOK = (
    "Modified since last trusted - review required\n> 1. Trust all and continue\n"
)
AGY_CONSENT = "Antigravity CLI\nTerms of Service & Data Use\nFree tier conversations may be used to improve Google products\n"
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
    idle_agent: bool = False
    after_keys_out: str = ""
    keys_sent: bool = False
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
        return CommandResult(
            0,
            json.dumps({"result": {"root_pane": {"workspace_id": ws, "pane_id": pid}}}),
            "",
        )

    def __call__(self, args: Sequence[str]) -> CommandResult:
        cmd = list(args)
        self.calls.append(cmd)
        verb = " ".join(cmd[:2])
        if verb in ("workspace list", "workspace create", "tab create"):
            return self._handle_workspace(verb, cmd)
        if verb == "agent start":
            return self._handle_start()
        if verb == "agent send-keys" and self.send_keys_rc == 0:
            self.keys_sent = True
        screen = self.after_keys_out if self.keys_sent else self.read_out
        agent = (
            {"agent_status": "idle", "interactive_ready": True}
            if self.idle_agent
            else {}
        )
        table = {
            "agent list": CommandResult(
                0, json.dumps({"result": {"agents": self.live_agents}}), ""
            ),
            "agent get": CommandResult(0, json.dumps({"result": {"agent": agent}}), ""),
            "agent read": CommandResult(0, screen, ""),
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
        (CLAUDE_TRUST_NO_FIRST, "claude", True),
        (CLAUDE_TRUST_YES_FIRST, "claude", True),
        (CODEX_TRUST, "codex", True),
        (CODEX_FOLDER_TRUST, "codex", True),
        ("Trust this folder to continue", "grok", True),
        (
            "Do you trust the contents of this directory?\nYes, proceed y\nNo, quit n\nGrok Build starting\n",
            "grok",
            False,
        ),
        (HOOKS_PROMPT, "agy", False),
        (CODEX_HOOK_REVIEW, "codex", False),
        (CODEX_HOOK, "codex", False),
        (CODEX_SINGLE_HOOK, "codex", False),
        (CODEX_PARTIAL_HOOK, "codex", False),
        (f"{CODEX_TRUST}{CODEX_SINGLE_HOOK}", "codex", False),
        (f"{CODEX_FOLDER_TRUST}{CODEX_HOOK}", "codex", False),
        (PERM_PROMPT, "agy", False),
        (AGY_CONSENT, "agy", False),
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
    assert herdr_launch.is_agy_consent_prompt(AGY_CONSENT, "agy")
    assert not herdr_trust.is_agy_ready_or_banner(AGY_CONSENT, "agy")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (CLAUDE_TRUST_NO_FIRST, ("down", "enter")),
        (CLAUDE_TRUST_YES_FIRST, ("enter",)),
        (_CLAUDE_NUM_NO, ("down", "enter")),
        (_CLAUDE_PLAIN_NO, ("down", "enter")),
        (AGY_TRUST, ("enter",)),
        (CODEX_FOLDER_TRUST, ("enter",)),
    ],
)
def test_trust_keys_selects_yes_for_claude_and_other_layouts(
    text: str, expected: tuple[str, ...]
) -> None:
    assert herdr_trust.trust_keys(text) == expected


def _echoed_claude_launch() -> str:
    perms = herdr_launch.as_perm_spec(
        herdr_launch.DEFAULT_PERMISSIONS, default_role="route"
    )
    args = herdr_launch.host_args("claude", permissions=perms)
    quoted = " ".join(f"'{a}'" if " " in a else a for a in args)
    return f"vid-a-dream-of-waking master ? \u276f claude {quoted}\n\n"


def test_claude_trust_matches_below_echoed_launch_line_with_delete_rule() -> None:
    echoed = _echoed_claude_launch()
    assert "--delete" in echoed
    screen = f"{echoed}{CLAUDE_TRUST_NO_FIRST}Enter to confirm · Esc to cancel\n"
    assert herdr_launch.is_folder_trust_prompt(screen, "claude")
    assert herdr_trust.trust_keys(screen) == ("down", "enter")
    run = FakeHerdr(start_code="agent_not_ready", read_out=screen)
    launched = herdr_launch.start_agent(run, LaunchOptions("dream", "claude", "w:p1"))
    assert launched.ready
    assert launched.trust_approved
    unsafe = f"{echoed}{CLAUDE_TRUST_NO_FIRST}This will delete files\n"
    assert not herdr_launch.is_folder_trust_prompt(unsafe, "claude")


def test_start_agent_approves_agy_folder_trust_and_waits_for_idle() -> None:
    start, ok_t = herdr_launch.start_agent, LaunchResult(True, False, True, "")
    run = FakeHerdr(start_code="agent_not_ready", read_out=AGY_TRUST)
    opts = LaunchOptions("ar-c072-route", "agy", "wR1:p1", use_default_agy_model=True)
    assert start(run, opts) == ok_t
    assert run.verbs() == ["agent start", "agent read", "agent send-keys", "agent wait"]
    assert run.calls[1] == ["agent", "read", "ar-c072-route", "--source", "visible"]
    assert run.calls[2] == ["agent", "send-keys", "ar-c072-route", "enter"]
    assert run.calls[3] == ["agent", "wait", "ar-c072-route", *_WAIT_IDLE_DONE]
    c_run = FakeHerdr(start_code="agent_not_ready", read_out=CLAUDE_TRUST_NO_FIRST)
    assert start(c_run, LaunchOptions("ao-claude", "claude", "wR1:p2")) == ok_t
    assert c_run.calls[2] == ["agent", "send-keys", "ao-claude", "down", "enter"]


def test_start_agent_sends_y_for_yn_trust_and_handles_agy_ready_banner() -> None:
    start = herdr_launch.start_agent
    yn_run = FakeHerdr("agent_not_ready", read_out="Trust this folder? [y/N]:")
    assert start(yn_run, LaunchOptions("ao-w1", "agy", "w1:p1")) == LaunchResult(
        True, False, True
    )
    assert yn_run.calls[2] == ["agent", "send-keys", "ao-w1", "y", "enter"]
    banner = (
        "Antigravity CLI 1.5.27\nAuto mode: edits & safe commands auto-approved\n> "
    )
    ready_run = FakeHerdr("agent_not_ready", read_out=banner, idle_agent=True)
    assert start(ready_run, LaunchOptions("ao-w2", "agy", "w1:p2")) == LaunchResult(
        True
    )
    assert ["agent", "send-keys", "ao-w2", "enter"] not in ready_run.calls
    wait_run = FakeHerdr("agent_not_ready", read_out=banner)
    assert start(wait_run, LaunchOptions("ao-w3", "agy", "w1:p3")).ready is True
    assert wait_run.calls[-1] == ["agent", "wait", "ao-w3", *_WAIT_IDLE_DONE]


def test_start_agent_refuses_to_auto_approve_hooks_or_timeout() -> None:
    start, wait = herdr_launch.start_agent, LaunchResult(False, True, False)
    h_run = FakeHerdr("agent_not_ready", read_out=HOOKS_PROMPT)
    assert start(h_run, LaunchOptions("ar-1-route", "agy", "w1:p1")) == wait
    assert h_run.verbs() == ["agent start", "agent read"]
    perm = PermSpec("bypass", "route")
    for code in ("agent_not_ready", "agent_wait_timeout"):
        c_run = FakeHerdr(code, read_out=CODEX_HOOK_REVIEW)
        opts = LaunchOptions(
            "ovr-ap", "codex", "w1:p2", _CODEX_MODEL, True, False, perm
        )
        assert start(c_run, opts) == wait
        assert c_run.verbs() == ["agent start", "agent read"]
        assert {"--no-daemon", "--yolo"} <= set(c_run.calls[0])
        assert "--dangerously-bypass-hook-trust" not in c_run.calls[0]
    slow = FakeHerdr("agent_not_ready", read_out=AGY_TRUST, wait_rc=1)
    assert start(slow, LaunchOptions("ar-1-route", "agy", "w1:p1")) == LaunchResult(
        False, True, True
    )
    c_run = FakeHerdr("agent_not_ready", read_out=AGY_CONSENT)
    c_res = start(c_run, LaunchOptions("ao-agy", "agy", "w1:p4"))
    assert (c_res.ready, c_res.waiting_on_prompt) == (False, False)
    assert c_res.error_code == herdr_launch.AGY_CONSENT_ERROR
    assert c_run.verbs() == ["agent start", "agent read"]


def test_spawn_route_approves_folder_trust_and_sends_brief_with_title(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "demo"
    repo.mkdir()
    runner = FakeHerdr(start_code="agent_not_ready", read_out=AGY_TRUST)
    spec = route_spawn.RouteSpec(
        "r-20261207-1545-c072",
        "Run names & overseer",
        "Add human-readable run titles",
        repo,
        "agy",
    )
    res = route_spawn.spawn_route(runner, spec)
    assert (res.error, res.trust_approved, res.waiting_on_prompt, res.prompt_error) == (
        "",
        True,
        False,
        "",
    )
    prompt_text = next(c[3] for c in runner.calls if c[:2] == ["agent", "prompt"])
    needles = (
        "Run names & overseer",
        "Add human-readable",
        "ask_question",
        "AskUserQuestion",
    )
    assert all(n in prompt_text for n in needles)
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
    assert (
        "waiting on a startup prompt" in lines[0],
        "retry the route command" in lines[1],
    ) == (True, True)


def test_spawn_route_reuses_existing_live_route_in_project_workspace(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "demo"
    repo.mkdir()
    live = [{"name": "ar-aaaa-route", "workspace_id": "wR9", "pane_id": "wR9:p1"}]
    runner = FakeHerdr(existing_ws="wR9", live_agents=live)
    spec = route_spawn.RouteSpec(
        "r-20261209-0730-bbbb", "Follow-up work", "Ship follow-up", repo, "agy"
    )
    res = route_spawn.spawn_route(runner, spec)
    assert (res.reused, res.name, res.pane) == (True, "ar-aaaa-route", "wR9:p1")
    skip = (["tab", "create"], ["agent", "start"], ["agent", "prompt"])
    assert not any(c[:2] in skip for c in runner.calls)
    msg = route_spawn.format_route_lines(spec, res)[0]
    assert (res.prompt_error, "reused existing route session" in msg) == ("", True)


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
    fail_start = empty_new_pane = False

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
    assert (live, closed()) == (
        oversee.OverseeResult("running", "wH2", "wH2:p7", False, label="demo:ovr"),
        ["wH2:p6", "wH2:p5"],
    )
    fail_start = True
    spec = rotate_herdr.RelaunchSpec("wH2", "/tmp", None, "agy", False, "bypass")
    with pytest.raises(oversee.OverseeError, match="boom"):
        _ = oversee_herdr.relaunch_in_workspace(spec, fake_herdr)
    assert "wH2:p8" in closed()


def test_oversee_approves_folder_trust_and_handles_non_trust_prompt() -> None:
    def run_oversee(runner: FakeHerdr, kind: str = "agy") -> oversee.OverseeResult:
        opts = oversee.OverseeOptions(kind=kind, cwd="/tmp/projects")
        env = {"HERDR_SOCKET_PATH": "/tmp/herdr.sock"}
        return oversee.ensure_oversee(
            opts, environ=env, runner=runner, move_fn=lambda _w, _s: None
        )

    trust_run = FakeHerdr(start_code="agent_not_ready", read_out=AGY_TRUST)
    res = run_oversee(trust_run)
    assert (res.trust_approved, res.waiting_on_prompt) == (True, False)
    assert any(c[:2] == ["agent", "prompt"] for c in trust_run.calls)
    hooks_run = FakeHerdr(start_code="agent_not_ready", read_out=HOOKS_PROMPT)
    h_res = run_oversee(hooks_run)
    assert (h_res.waiting_on_prompt, h_res.trust_approved) == (True, False)
    assert not any(c[:2] == ["agent", "prompt"] for c in hooks_run.calls)
    c_hooks = FakeHerdr(start_code="agent_not_ready", read_out=CODEX_HOOK_REVIEW)
    c_res = run_oversee(c_hooks, kind="codex")
    assert (c_res.waiting_on_prompt, c_res.trust_approved) == (True, False)
    assert not any(
        c[:2] in (["agent", "send-keys"], ["agent", "prompt"]) for c in c_hooks.calls
    )
    c_start = next(c for c in c_hooks.calls if c[:2] == ["agent", "start"])
    assert c_start[c_start.index("--") :] == [
        "--",
        "--no-daemon",
        "--yolo",
        *_CODEX_MODEL,
    ]


_NEON = ["--model", "gemini-4-neon-low"]
_AGY_OPERATOR = [
    "--sandbox",
    "--add-dir",
    str(Path.home() / ".local/share/agent-practices"),
    "--add-dir",
    str(Path.home() / ".local/state/agent-ops"),
]
_SKIP = "--dangerously-skip-permissions"
_PM = "--permission-mode"
_ASK = "--ask-for-approval"
_ND = "--no-daemon"
_CODEX_AUTO = [_ND, _ASK, "never", "--sandbox", "workspace-write"]
_CODEX_MODEL = ("-m", "gpt-6.2-sol", "-c", "model_reasoning_effort=medium")


@pytest.mark.parametrize(
    ("kind", "level", "role", "extra", "expected_prefix"),
    [
        ("agy", "bypass", "route", (), [*_NEON, *_AGY_OPERATOR, _SKIP, "--settings"]),
        (
            "agy",
            "auto",
            "oversee",
            (),
            [*_NEON, *_AGY_OPERATOR, "--mode", "auto", "--settings"],
        ),
        ("agy", "prompt", "route", (), _NEON),
        ("claude", "bypass", "build", (), [_SKIP, "--disallowedTools"]),
        ("claude", "auto", "build", (), [_PM, "auto", "--allowedTools"]),
        ("claude", "accept-edits", "build", (), [_PM, "acceptEdits", "--allowedTools"]),
        ("codex", "bypass", "build", (), [_ND, "--yolo"]),
        ("codex", "bypass", "route", _CODEX_MODEL, [_ND, "--yolo", *_CODEX_MODEL]),
        ("codex", "bypass", "oversee", (), [_ND, "--yolo"]),
        ("codex", "auto", "build", (), _CODEX_AUTO),
        ("codex", "auto", "oversee", (), [_ND, "--approve-for-me"]),
        ("grok", "bypass", "build", (), ["--always-approve"]),
        ("grok", "auto", "build", (), [_PM, "auto", "--allow"]),
        ("codex", "auto", "build", (_ASK, "on-request"), [_ND, _ASK, "on-request"]),
        (
            "agy",
            "auto",
            "route",
            ("--mode", "plan"),
            [*_NEON, *_AGY_OPERATOR, "--mode", "plan"],
        ),
    ],
)
def test_host_args_maps_permissions_and_preserves_explicit_overrides(
    kind: str, level: str, role: str, extra: tuple[str, ...], expected_prefix: list[str]
) -> None:
    got = herdr_launch.host_args(
        kind, extra, use_default_agy_model=True, permissions=PermSpec(level, role)
    )
    assert got[: len(expected_prefix)] == expected_prefix
    assert "--dangerously-bypass-hook-trust" not in got


_REPO_TRUST = (
    " Trust this repository?\n\n /home/u/Work/app\n Opened from /mnt/o/dispatch-d-1\n\n"
    " \u276f No, continue without its permissions\n   Yes, I trust this repository\n\n"
    " enter to confirm · esc to cancel\n"
)


@pytest.mark.parametrize("start_code", ["agent_not_ready", ""])
def test_start_agent_declines_repository_trust(start_code: str) -> None:
    run = FakeHerdr(start_code=start_code, read_out=_REPO_TRUST, after_keys_out="> ")
    opts = LaunchOptions("ao-claude", "claude", "w:p1")
    launched = start_agent_verified(run, opts)
    assert (launched.ready, launched.error, launched.trust_approved) == (
        True,
        "",
        False,
    )
    sent = [c for c in run.calls if c[:2] == ["agent", "send-keys"]]
    assert sent == [["agent", "send-keys", "ao-claude", "enter"]]


@pytest.mark.parametrize(
    ("screen", "after", "keys"),
    [
        (_REPO_TRUST.replace("\u276f No", "  No"), "> ", 0),
        (_REPO_TRUST, _REPO_TRUST, 1),
    ],
)
def test_start_agent_blocks_repository_trust_it_cannot_decline(
    screen: str, after: str, keys: int
) -> None:
    run = FakeHerdr(start_code="agent_not_ready", read_out=screen, after_keys_out=after)
    launched = start_agent_verified(run, LaunchOptions("ao-claude", "claude", "w:p1"))
    assert not launched.ready
    assert "Trust this repository" in launched.error
    assert run.verbs().count("agent send-keys") == keys
