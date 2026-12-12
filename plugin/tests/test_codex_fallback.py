"""Starting another host in place of a Codex session that would stop at hook review."""

from __future__ import annotations

import json
import stat
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import briefs, codex_fallback, herdr_verify
from agent_ops.codex_fallback import check_pane as real_check_pane
from agent_ops.codex_hook_gate import HookCheck
from agent_ops.commands import CommandResult
from agent_ops.herdr_launch import LaunchOptions
from agent_ops.quota_select import DIVISION_AGY_MODEL
from agent_ops.route_spawn import RouteSpawnResult, RouteSpec, format_route_lines

if TYPE_CHECKING:
    from collections.abc import Sequence

HOOK_SCREEN = (
    "Hooks need review\n2 hooks are new or changed.\n> 1. Trust all and continue\n"
)
UNTRUSTED = HookCheck(untrusted=("x@y:hooks/hooks.json:stop:0:0",))


class Herdr:
    """Herdr stand-in: a Codex start shows the hook dialog when ``stuck`` is set."""

    def __init__(self, cwd: Path, *, stuck: bool = False) -> None:
        self.cwd, self.stuck = cwd, stuck
        self.calls: list[list[str]] = []
        self.kind, self.tabs = "", 0

    def __call__(self, args: Sequence[str]) -> CommandResult:
        cmd = list(args)
        self.calls.append(cmd)
        if cmd[:2] == ["agent", "start"]:
            self.kind = cmd[cmd.index("--kind") + 1]
        if cmd[:2] == ["pane", "get"]:
            pane = {"pane": {"cwd": str(self.cwd), "pane_id": cmd[2]}}
            return CommandResult(0, json.dumps({"result": pane}), "")
        if cmd[:2] == ["tab", "create"]:
            self.tabs += 1
            pane = f"w1:p{4 + self.tabs}"
            root = {"root_pane": {"workspace_id": "w1", "pane_id": pane}}
            return CommandResult(0, json.dumps({"result": root}), "")
        if cmd[:2] == ["agent", "read"]:
            if self.kind == "grok":
                return CommandResult(0, "╭───╮\n│ \u276f │\n╰───╯", "")
            screen = HOOK_SCREEN if self.stuck and self.kind == "codex" else "> "
            return CommandResult(0, screen, "")
        return CommandResult(0, '{"result": {}}', "")

    def starts(self) -> list[tuple[str, str]]:
        found = [c for c in self.calls if c[:2] == ["agent", "start"]]
        return [(c[c.index("--kind") + 1], c[c.index("--pane") + 1]) for c in found]


@pytest.fixture
def division(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("AGENT_OPS_DIVISION", "demo")
    return "demo"


def _real_check_pane(monkeypatch: pytest.MonkeyPatch, check: HookCheck) -> None:
    """Undo the suite's always-trusted stub and answer ``check`` for every folder."""
    monkeypatch.setattr(
        codex_fallback,
        "check_pane",
        lambda runner, pane: (check, codex_fallback.pane_cwd(runner, pane) or Path()),
    )


def _quota_pick(monkeypatch: pytest.MonkeyPatch, folder: Path, pick: str) -> Path:
    """Put a quota picker on PATH that picks ``pick`` and ranks the rest after it."""
    order = [pick, *(k for k in ("codex", "grok", "agy", "claude") if k != pick)]
    scores = [
        {"agent": k, "value": 9.0 - i, "skipped": None} for i, k in enumerate(order)
    ]
    reply = json.dumps({"kind": pick, "model": None, "effort": None, "scores": scores})
    log = folder / "quota-calls"
    script = folder / "bin" / "agent-practice-quota-select"
    script.parent.mkdir()
    _ = script.write_text(f"#!/bin/sh\necho \"$@\" >> {log}\necho '{reply}'\n")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{script.parent}:/usr/bin:/bin")
    return log


def _opts(kind: str = "codex") -> LaunchOptions:
    return LaunchOptions("w-1", kind, "w1:p1", ("--model", "gpt"), permissions="bypass")


def test_untrusted_hooks_start_claude_and_file_one_brief(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, division: str
) -> None:
    _real_check_pane(monkeypatch, UNTRUSTED)
    herdr = Herdr(tmp_path)
    launched = herdr_verify.start_agent_verified(herdr, _opts())
    assert herdr.starts() == [("claude", "w1:p1")]
    start = next(c for c in herdr.calls if c[:2] == ["agent", "start"])
    assert "gpt" not in start
    assert launched.kind == "claude"
    assert "started claude instead" in launched.fallback
    filed = briefs.list_briefs(division)
    assert len(filed) == 1
    assert filed[0].severity == "decision"
    assert UNTRUSTED.untrusted[0] in filed[0].summary
    assert "reinstall the plugin" in filed[0].summary
    assert filed[0].id in launched.fallback


def test_repeated_launches_reuse_the_open_brief(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, division: str
) -> None:
    _real_check_pane(monkeypatch, UNTRUSTED)
    first = herdr_verify.start_agent_verified(Herdr(tmp_path), _opts())
    second = herdr_verify.start_agent_verified(Herdr(tmp_path), _opts())
    assert len(briefs.list_briefs(division)) == 1
    assert first.fallback == second.fallback
    other = HookCheck(untrusted=("z@y:hooks/hooks.json:stop:0:0",))
    _real_check_pane(monkeypatch, other)
    _ = herdr_verify.start_agent_verified(Herdr(tmp_path), _opts())
    assert len(briefs.list_briefs(division)) == 2


def test_unreachable_app_server_also_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, division: str
) -> None:
    _real_check_pane(monkeypatch, HookCheck(error="could not list Codex hooks: gone"))
    launched = herdr_verify.start_agent_verified(Herdr(tmp_path), _opts())
    assert launched.kind == "claude"
    assert "could not list" in briefs.list_briefs(division)[0].summary


def test_trusted_hooks_start_codex(tmp_path: Path) -> None:
    herdr = Herdr(tmp_path)
    launched = herdr_verify.start_agent_verified(herdr, _opts())
    assert herdr.starts() == [("codex", "w1:p1")]
    assert (launched.kind, launched.fallback, launched.ready) == ("codex", "", True)


def test_hook_dialog_after_the_check_closes_the_pane_and_starts_claude(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, division: str
) -> None:
    _real_check_pane(monkeypatch, HookCheck())
    herdr = Herdr(tmp_path, stuck=True)
    opened: list[str] = []

    def reopen(cwd: str) -> tuple[str, str, str]:
        opened.append(cwd)
        return "w1", "w1:p2", ""

    launched = herdr_verify.start_agent_verified(herdr, _opts(), reopen)
    assert opened == [str(tmp_path)]
    assert herdr.starts() == [("codex", "w1:p1"), ("claude", "w1:p2")]
    assert ["pane", "close", "w1:p1"] in herdr.calls
    assert (launched.kind, launched.pane, launched.workspace) == (
        "claude",
        "w1:p2",
        "w1",
    )
    assert launched.ready
    assert "after the check passed" in briefs.list_briefs(division)[0].summary


def test_hook_dialog_without_a_reopen_is_reported_waiting(tmp_path: Path) -> None:
    herdr = Herdr(tmp_path, stuck=True)
    launched = herdr_verify.start_agent_verified(herdr, _opts())
    assert launched.waiting_on_prompt
    assert not launched.fallback
    assert ["pane", "close", "w1:p1"] not in herdr.calls


def test_reopen_failure_keeps_the_waiting_codex_result(tmp_path: Path) -> None:
    herdr = Herdr(tmp_path, stuck=True)
    launched = herdr_verify.start_agent_verified(
        herdr, _opts(), lambda _c: ("", "", "")
    )
    assert launched.waiting_on_prompt
    assert herdr.starts() == [("codex", "w1:p1")]


def test_claude_launches_skip_the_hook_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _real_check_pane(monkeypatch, UNTRUSTED)
    herdr = Herdr(tmp_path)
    launched = herdr_verify.start_agent_verified(herdr, _opts("claude"))
    assert herdr.starts() == [("claude", "w1:p1")]
    assert not launched.fallback


def test_untrusted_hooks_start_the_best_ranked_host_other_than_codex(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, division: str
) -> None:
    calls = _quota_pick(monkeypatch, tmp_path, "codex")
    _real_check_pane(monkeypatch, UNTRUSTED)
    herdr = Herdr(tmp_path)
    launched = herdr_verify.start_agent_verified(
        herdr, _opts(), None, ("review", "", True)
    )
    assert herdr.starts() == [("grok", "w1:p1")]
    assert launched.kind == "grok"
    assert "started grok instead" in launched.fallback
    assert "started grok in its place" in briefs.list_briefs(division)[0].summary
    assert calls.read_text().split() == ["pick", "--task", "review"]


def test_a_non_codex_pick_starts_as_picked_with_its_role_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, division: str
) -> None:
    _ = _quota_pick(monkeypatch, tmp_path, "agy")
    _real_check_pane(monkeypatch, UNTRUSTED)
    herdr = Herdr(tmp_path)
    launched = herdr_verify.start_agent_verified(
        herdr, _opts(), None, ("oversee", "route", True)
    )
    start = next(c for c in herdr.calls if c[:2] == ["agent", "start"])
    assert launched.kind == "agy"
    assert DIVISION_AGY_MODEL in start
    assert len(briefs.list_briefs(division)) == 1


def test_route_lines_report_the_fallback(tmp_path: Path) -> None:
    spec = RouteSpec("r-1", "T", "", tmp_path, "codex")
    res = RouteSpawnResult(
        "d:ovr", "w1", "w1:p2", "b", fallback="Codex not started", kind="grok"
    )
    lines = format_route_lines(spec, res)
    assert "(grok)" in lines[0]
    assert lines[1] == "Codex not started"


def test_leader_rotation_with_untrusted_hooks_reports_claude(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, division: str
) -> None:
    from agent_ops import divisions, oversee_herdr, rotate_herdr
    from agent_ops.oversee_target import division_target

    monkeypatch.setattr(oversee_herdr, "pick_oversee", lambda *_a, **_k: ("codex", ()))
    _real_check_pane(monkeypatch, UNTRUSTED)
    divs = divisions.parse_divisions({"demo": {"short": "demo"}})
    target = division_target(divs["demo"], divs)
    spec = rotate_herdr.RelaunchSpec(
        "wH2", str(tmp_path), target, "", False, "bypass", "codex"
    )
    herdr = Herdr(tmp_path)
    kind, _pane = oversee_herdr.relaunch_in_workspace(spec, herdr)
    assert [k for k, _ in herdr.starts()] == ["claude"]
    assert kind.startswith("claude (Codex not started")
    assert len(briefs.list_briefs(division)) == 1


def test_leader_rotation_replaces_a_stuck_codex_pane_with_the_picked_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, division: str
) -> None:
    from agent_ops import divisions, oversee_herdr, rotate_herdr
    from agent_ops.oversee_target import division_target

    _ = _quota_pick(monkeypatch, tmp_path, "codex")
    monkeypatch.setattr(oversee_herdr, "pick_oversee", lambda *_a, **_k: ("codex", ()))
    _real_check_pane(monkeypatch, HookCheck())
    divs = divisions.parse_divisions({"demo": {"short": "demo"}})
    target = division_target(divs["demo"], divs)
    spec = rotate_herdr.RelaunchSpec(
        "w1", str(tmp_path), target, "", False, "bypass", "codex"
    )
    herdr = Herdr(tmp_path, stuck=True)
    kind, pane = oversee_herdr.relaunch_in_workspace(spec, herdr)
    assert herdr.starts() == [("codex", "w1:p5"), ("grok", "w1:p6")]
    assert ["pane", "close", "w1:p5"] in herdr.calls
    assert pane == "w1:p6"
    assert kind.startswith("grok (Codex not started")
    tagged = [c[-1] for c in herdr.calls if c[1:2] == ["report-metadata"]]
    assert tagged == ["w1", "w1:p6"]
    assert "after the check passed" in briefs.list_briefs(division)[0].summary


def test_failed_rotation_closes_the_replacement_pane_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, division: str
) -> None:
    from agent_ops import divisions, oversee_herdr, rotate_herdr
    from agent_ops.oversee import OverseeError
    from agent_ops.oversee_target import division_target

    monkeypatch.setattr(oversee_herdr, "pick_oversee", lambda *_a, **_k: ("codex", ()))
    _real_check_pane(monkeypatch, HookCheck())
    divs = divisions.parse_divisions({"demo": {"short": "demo"}})
    spec = rotate_herdr.RelaunchSpec(
        "w1", str(tmp_path), division_target(divs["demo"], divs), "", False, "bypass"
    )

    class Refusing(Herdr):
        def __call__(self, args: Sequence[str]) -> CommandResult:
            if list(args[:2]) == ["agent", "start"] and "claude" in args:
                self.calls.append(list(args))
                return CommandResult(1, "", "no claude")
            return super().__call__(args)

    herdr = Refusing(tmp_path, stuck=True)
    with pytest.raises(OverseeError):
        _ = oversee_herdr.relaunch_in_workspace(spec, herdr)
    assert ["pane", "close", "w1:p6"] in herdr.calls
    assert len(briefs.list_briefs(division)) == 1


def test_unknown_pane_folder_fails_the_check_instead_of_guessing() -> None:
    check, _ = real_check_pane(lambda _a: CommandResult(1, "", "no pane"), "w1:p9")
    assert not check.ok
    assert codex_fallback.NO_FOLDER in check.error


def test_project_hook_keys_in_different_worktrees_share_one_brief(
    tmp_path: Path, division: str
) -> None:
    def keys(folder: Path) -> HookCheck:
        return HookCheck(untrusted=(f"{folder}/.codex/hooks.json:stop:0:0",))

    one, two = tmp_path / "wt-1", tmp_path / "wt-2"
    assert codex_fallback.file_brief(keys(one), one) == codex_fallback.file_brief(
        keys(two), two
    )
    assert len(briefs.list_briefs(division)) == 1


def test_errors_of_one_kind_share_one_brief(tmp_path: Path, division: str) -> None:
    for detail in ("gone", "timed out"):
        _ = codex_fallback.file_brief(
            HookCheck(error=f"could not list Codex hooks: {detail}"), tmp_path
        )
    assert len(briefs.list_briefs(division)) == 1


def test_note_says_when_the_fallback_did_not_start(
    tmp_path: Path, division: str
) -> None:
    note = codex_fallback.file_brief(UNTRUSTED, tmp_path, kind="agy", started=False)
    assert "agy did not start either" in note
    assert "agy" not in briefs.list_briefs(division)[0].title
