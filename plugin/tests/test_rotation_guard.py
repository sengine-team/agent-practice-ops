"""Regression tests: leaders keep unfinished work through rotation."""

from __future__ import annotations

import contextlib
import json
import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    cli,
    codex_fallback,
    divisions,
    handoffs,
    hook,
    oversee,
    oversee_herdr,
    oversee_host,
    oversee_sessions,
    prompt_snapshot,
    prompts,
    quota_desks,
    rotate,
    rotate_herdr,
    rotation_stop,
    wake,
)
from agent_ops.codex_hook_gate import HookCheck
from agent_ops.commands import CommandResult
from agent_ops.oversee_target import (
    OverseeError,
    OverseeTarget,
    division_target,
    general_target,
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from agent_ops.commands import Runner

HOUR = 3600.0
type _Req = tuple[str, str]


def _herdr(
    leader_status: str,
    *,
    workers: Sequence[dict[str, str]] = (),
    calls: list[list[str]] | None = None,
) -> Runner:
    leader = {
        "name": "ovr-ap",
        "agent": "claude",
        "agent_status": leader_status,
        "state_change_seq": 5,
        "workspace_id": "wH2",
        "pane_id": "wH2:p7",
    }
    data: dict[tuple[str, ...], object] = {
        ("workspace", "list"): {
            "workspaces": [
                {"workspace_id": "wH2", "label": "ap:ovr", "agent_status": "idle"},
                {"workspace_id": "wA1", "label": "ap:ao", "agent_status": "working"},
            ]
        },
        ("agent", "list"): {"agents": [leader, *workers]},
        ("pane", "list"): {
            "panes": [{"workspace_id": "wH2", "pane_id": "wH2:p7", "tab_id": "t7"}]
        },
        ("tab", "list"): {"tabs": [{"tab_id": "t7", "label": "ap:ovr"}]},
        ("tab", "create"): {"root_pane": {"pane_id": "wH2:p9"}},
    }

    def run(args: Sequence[str]) -> CommandResult:
        if calls is not None:
            calls.append(list(args))
        return CommandResult(
            0, json.dumps({"result": data.get(tuple(args[:2]), {})}), ""
        )

    return run


def _divs(repo: Path | None = None) -> dict[str, divisions.Division]:
    spec: dict[str, object] = {"short": "ap"}
    if repo is not None:
        spec["repos"] = [str(repo)]
    return divisions.parse_divisions({"agent-practice": spec})


def _idle_for(seconds: float, key: str = "idle:5") -> None:
    now = time.time()
    oversee_sessions.record_session_start("ap:ovr", "wH2:p7", now=now - 3 * HOUR)
    _ = oversee_sessions.idle_seconds("ap:ovr", key, resting=True, now=now - seconds)


def _no_relaunch(_d: object, _w: object, _k: object, _req: _Req) -> tuple[str, str]:
    raise AssertionError("rotation must not relaunch here")


def _deliver_handoff() -> str:
    item = handoffs.add_handoff(handoffs.HandoffInput("agent-practice", "T", "M"))
    _ = handoffs.update_handoff(item.id, lambda h: replace(h, delivered=time.time()))
    return item.id


def _rot(
    runner: Runner,
    *,
    force: bool = False,
    divs: dict[str, divisions.Division] | None = None,
) -> list[str]:
    return rotate.run_rotation(
        runner, divs or _divs(), "ap", rotate.Rotation(_no_relaunch, force=force)
    )


def test_rotation_skips_idle_division_leader_without_sleeping() -> None:
    _idle_for(3 * HOUR, key="working:4")
    assert _rot(_herdr("idle")) == ["skipped ap:ovr (idle)"]
    _idle_for(90 * 60)
    assert _rot(_herdr("idle")) == ["skipped ap:ovr (idle)"]
    _idle_for(2 * HOUR + 60)
    calls: list[list[str]] = []
    assert _rot(_herdr("idle", calls=calls)) == ["skipped ap:ovr (idle)"]
    assert not any(c[:2] == ["tab", "create"] for c in calls)


def test_leader_with_delivered_handoff_queues_one_nudge_and_stays() -> None:
    hid, calls = _deliver_handoff(), []
    _idle_for(3 * HOUR)
    runner = _herdr("idle", calls=calls)
    out = _rot(runner)
    assert (len(out), out[0].startswith("queued nudge ap:ovr (Idle >= 2h")) == (1, True)
    assert not any(c[:2] == ["agent", "prompt"] for c in calls)
    assert oversee_sessions.session_info("ap:ovr")[1]
    assert wake.pointer_mark("agent-practice").exists()
    inbox = handoffs.list_handoffs(inbox=True)
    notices = [x for x in inbox if x.message.startswith("Prepare a handoff note")]
    assert len(notices) == 1
    assert _rot(runner)[0].startswith("held ap:ovr")
    assert len(handoffs.list_handoffs(inbox=True)) == len(notices)
    assert _rot(runner, force=True)[0].startswith("held ap:ovr")
    _ = handoffs.mark_done(hid)
    assert _rot(runner) == ["skipped ap:ovr (idle)"]
    assert not any(c[:2] == ["tab", "create"] for c in calls)


def test_busy_leader_rotates_once_it_writes_a_handoff_note() -> None:
    _ = _deliver_handoff()
    _idle_for(3 * HOUR)
    hp = prompts.handoff_path("ovr-ap")
    hp.parent.mkdir(parents=True, exist_ok=True)
    _ = hp.write_text("Open: h-1\n## Session-local state\n- monitor: tail x\n")
    seen: list[str] = []

    def rel(_d: object, _w: object, kind: str, _req: _Req) -> tuple[str, str]:
        seen.append(kind)
        return kind, "wH2:p8"

    out = rotate.run_rotation(_herdr("idle"), _divs(), "ap", rotate.Rotation(rel))
    assert (out, seen) == (["rotated ap:ovr -> claude (wH2:p8)"], ["claude"])


@pytest.mark.parametrize(
    ("nudged", "expected"),
    [(False, "skipped ap:ovr (done)"), (True, "rotated ap:ovr -> claude (wH2:p8)")],
)
def test_fresh_leader_with_handoff_note_rotates_only_after_nudge(
    *, nudged: bool, expected: str
) -> None:
    divs = _divs()
    _ = _deliver_handoff()
    oversee_sessions.record_session_start("ap:ovr", "wH2:p7", now=time.time() - 124)
    if nudged:
        oversee_sessions.mark_nudged("ap:ovr")
    _ = _write_note(division_target(divs["agent-practice"], divs))

    def relaunch(_d: object, _w: object, kind: str, _rk: _Req) -> tuple[str, str]:
        return kind, "wH2:p8"

    out = rotate.run_rotation(_herdr("done"), divs, "ap", rotate.Rotation(relaunch))
    assert out == [expected]


def test_failed_rotation_keeps_old_leader_and_waits_before_retrying() -> None:
    _idle_for(0)
    oversee_sessions.mark_nudged("ap:ovr")
    hp = prompts.handoff_path("ovr-ap")
    hp.parent.mkdir(parents=True, exist_ok=True)
    _ = hp.write_text("note\n")
    attempts: list[str] = []

    def stuck(_d: object, _w: object, kind: str, _rk: _Req) -> tuple[str, str]:
        attempts.append(kind)
        raise RuntimeError("new codex session stopped on a startup screen")

    calls: list[list[str]] = []
    runner = _herdr("idle", calls=calls)
    out = rotate.run_rotation(runner, _divs(), "ap", rotate.Rotation(stuck))
    assert out == ["failed ap:ovr: new codex session stopped on a startup screen"]
    assert not any(c[:2] == ["pane", "close"] for c in calls)
    assert hp.is_file()
    again = rotate.run_rotation(runner, _divs(), "ap", rotate.Rotation(stuck))
    assert again == ["waiting ap:ovr (rotation failed 0m ago)"]
    assert len(attempts) == 1


def test_prompt_restores_recently_archived_note_and_session_state() -> None:
    hp = prompts.handoff_path("ovr-ap")
    hp.parent.mkdir(parents=True, exist_ok=True)
    _ = hp.write_text("Carry on.\n## Session-local state\n- monitor: tail log\n")
    out = prompt_snapshot.render_oversee_prompt("ovr-ap", "Base")
    assert "Carry on." in out
    assert "Restart everything listed under Session-local state" in out
    archived = prompts.archive_handoff("ovr-ap")
    assert archived is not None
    out = prompt_snapshot.render_oversee_prompt("ovr-ap", "Base")
    assert ("Carry on." in out, f"restored from {archived}" in out) == (True, True)
    old = archived.with_name(f"handoff-ovr-ap-{int(time.time() - 2 * HOUR)}.md")
    _ = archived.rename(old)
    out = prompt_snapshot.render_oversee_prompt("ovr-ap", "Base")
    assert "Prior handoff (handoff-ovr-ap.md): none" in out


CODEX_HOOK_REVIEW = (
    "Hooks need review\n5 hooks are new or changed.\n"
    "> 1. Trust all and continue\n  2. Continue without trusting (hooks won't run)\n"
)
CODEX_FOLDER_TRUST = (
    "Folder access\nTrust this folder? Codex can read, edit, and run files here\n"
    "\u203a 1. Trust and continue\n  2. Back\n"
)


class _Launcher:
    """Herdr stand-in for one leader launch; its screen changes once keys are sent."""

    def __init__(self, screen: str, *, after_keys: str = "", not_ready: bool = False):
        self.screen, self.after_keys, self.not_ready = screen, after_keys, not_ready
        self.calls: list[list[str]] = []

    def __call__(self, args: Sequence[str]) -> CommandResult:
        cmd = list(args)
        self.calls.append(cmd)
        verb = " ".join(cmd[:2])
        if verb == "agent send-keys":
            self.screen = self.after_keys
        if verb == "agent start" and self.not_ready:
            err = {"error": {"code": "agent_not_ready", "message": "startup"}}
            return CommandResult(1, json.dumps(err), "")
        if verb == "agent read":
            return CommandResult(0, self.screen, "")
        if verb == "tab create":
            root = {"root_pane": {"workspace_id": "wH2", "pane_id": "wH2:p2"}}
            return CommandResult(0, json.dumps({"result": root}), "")
        return CommandResult(0, '{"result": {}}', "")

    def sent(self, verb: str) -> bool:
        return any(" ".join(c[:2]) == verb for c in self.calls)


def _demo_target() -> OverseeTarget:
    divs = divisions.parse_divisions({"demo": {"short": "demo"}})
    return division_target(divs["demo"], divs)


def _write_note(target: OverseeTarget) -> Path:
    note = prompts.handoff_path(target.agent_name)
    note.parent.mkdir(parents=True, exist_ok=True)
    _ = note.write_text("Open work: h-1\n", "utf-8")
    return note


def _relaunch_spec(target: OverseeTarget, kind: str) -> rotate_herdr.RelaunchSpec:
    return rotate_herdr.RelaunchSpec("wH2", "/tmp", target, "", False, "bypass", kind)


def test_rotation_aborts_when_started_session_shows_hook_review() -> None:
    target = _demo_target()
    note, stuck = _write_note(target), _Launcher(CODEX_HOOK_REVIEW)
    spec = replace(_relaunch_spec(target, "codex"), configured_kind="codex")
    with pytest.raises(OverseeError, match="startup screen") as err:
        _ = oversee_herdr.relaunch_in_workspace(spec, stuck)
    assert "; screen: ..." in str(err.value)
    assert "Trust all" in str(err.value)
    start = next(c for c in stuck.calls if c[:2] == ["agent", "start"])
    assert (
        start[start.index("--kind") + 1],
        ["pane", "close", "wH2:p2"] in stuck.calls,
    ) == ("codex", True)
    assert (stuck.sent("agent prompt"), note.is_file()) == (False, True)
    assert oversee_sessions.session_info(target.workspace_label) == (None, False)


def test_rotation_switches_to_agy_neon_low_and_archives_note_after_prompt() -> None:
    target = _demo_target()
    note, ok = _write_note(target), _Launcher("Antigravity\n> ")
    got = oversee_herdr.relaunch_in_workspace(_relaunch_spec(target, "claude"), ok)
    assert (got, note.exists()) == (("agy", "wH2:p2"), False)
    start = next(c for c in ok.calls if c[:2] == ["agent", "start"])
    assert (start[start.index("--kind") + 1], start[start.index("--model") + 1]) == (
        "agy",
        "gemini-4-neon-low",
    )
    verbs = [" ".join(c[:2]) for c in ok.calls]
    assert verbs.index("agent read") < verbs.index("agent prompt")
    prompt_file = prompts.prompts_dir() / f"{target.agent_name}.md"
    assert "Open work: h-1" in prompt_file.read_text("utf-8")
    assert oversee_sessions.session_info(target.workspace_label)[0] is not None


@pytest.mark.parametrize(
    ("general", "previous", "pin", "want_kind", "want_model"),
    [
        (True, "grok", "", "agy", "gemini-4-neon-low"),
        (True, "codex", "", "agy", "gemini-4-neon-low"),
        (False, "grok", "", "agy", "gemini-4-neon-low"),
        (False, "claude", "", "agy", "gemini-4-neon-low"),
        (False, "agy", "", "agy", "gemini-4-neon-low"),
        (False, "codex", "configured", "agy", "gemini-4-neon-low"),
        (True, "codex", "explicit", "claude", None),
        (True, "codex", "override", "agy", "gemini-4-neon-low"),
        (False, "claude", "model", "agy", "gemini-4-neon-high"),
        (True, "claude", "explicit-model", "claude", "claude-opus-5-5"),
    ],
)
def test_rotation_respects_pins_and_excludes_grok(
    monkeypatch: pytest.MonkeyPatch,
    general: bool,
    previous: str,
    pin: str,
    want_kind: str,
    want_model: str | None,
) -> None:
    asked: list[list[str]] = []

    def quota(args: Sequence[str]) -> CommandResult:
        asked.append(list(args))
        return CommandResult(0, '{"kind":"grok","model":"grok-4.7"}', "")

    monkeypatch.setattr(quota_desks, "make_runner", lambda _name: quota)
    pinned = ("grok", ()) if pin == "override" else None
    monkeypatch.setattr(oversee_host, "active_override", lambda _role: pinned)
    target = general_target() if general else _demo_target()
    spec = _relaunch_spec(target, previous)
    if pin in {"configured", "explicit"}:
        spec = replace(
            spec, **{f"{pin}_kind": want_kind if pin == "explicit" else "grok"}
        )
    elif pin == "model":
        spec = replace(spec, explicit_model="gemini-4-neon-high")
    elif pin == "explicit-model":
        spec = replace(spec, explicit_kind="claude", explicit_model="claude-opus-5-5")
    runner = _Launcher("> ")
    with contextlib.suppress(OverseeError):
        _ = oversee_herdr.relaunch_in_workspace(spec, runner)
    start = next(c for c in runner.calls if c[:2] == ["agent", "start"])
    assert start[start.index("--kind") + 1] == want_kind
    if want_model is not None:
        assert start[start.index("--model") + 1] == want_model
    assert bool(asked) == (pin in {"", "configured", "override"})


def test_fresh_desks_use_neon_low_when_quota_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import quota_select as qs

    low, high = "gemini-4-neon-low", "gemini-4-neon-high"
    assert [qs.OVERSEE_AGY_MODEL, qs.DIVISION_AGY_MODEL, qs.WORKER_AGY_MODEL] == [
        "gemini-4-neon-low",
        "gemini-4-neon-low",
        "gemini-4-neon-low",
    ]
    monkeypatch.setattr(quota_desks.shutil, "which", lambda _name: None)
    assert qs.pick_oversee("oversee") == (
        "agy",
        ("--model", low),
    )
    assert qs.pick_oversee("route", "grok")[0] == "agy"
    divs = divisions.parse_divisions({"pdomain": {"short": "pd", "cwd": str(tmp_path)}})
    env = {"HERDR_SOCKET_PATH": "/tmp/h", "GROK_SESSION_ID": "g-1"}
    ws_out = json.dumps(
        {"result": {"root_pane": {"workspace_id": "w1", "pane_id": "w1:p1"}}}
    )
    o = oversee.OverseeOptions
    for opts, want in (
        (o(cwd=str(tmp_path)), ("agy", low)),
        (o(division="pd"), ("agy", low)),
        (o(division="pd", model=high), ("agy", high)),
    ):
        calls: list[list[str]] = []

        def fake(args: Sequence[str], log: list[list[str]] = calls) -> CommandResult:
            log.append(list(args))
            if args[:2] == ["agent", "read"]:
                return CommandResult(0, "╭───╮\n│ \u276f │\n╰───╯", "")
            out = ws_out if args[:2] == ["workspace", "create"] else '{"result":{}}'
            return CommandResult(0, out, "")

        _ = oversee.ensure_oversee(
            opts, environ=env, runner=fake, move_fn=lambda _w, _s: None, configured=divs
        )
        s = next(c for c in calls if c[:2] == ["agent", "start"])
        assert (s[s.index("--kind") + 1], s[s.index("--model") + 1]) == want


def test_folder_trust_then_hook_review_is_not_reported_ready() -> None:
    target = _demo_target()
    note = _write_note(target)
    runner = _Launcher(CODEX_FOLDER_TRUST, after_keys=CODEX_HOOK_REVIEW, not_ready=True)
    spec = oversee_herdr.LaunchTarget("wH2", "wH2:p2", "codex", "bypass", target)
    launched = oversee_herdr.launch_agent(spec, runner)
    assert (launched.trust_approved, launched.waiting_on_prompt) == (True, True)
    assert not runner.sent("agent prompt")
    assert note.is_file()


class _RotationHerdr(_Launcher):
    def __init__(
        self, screen: str = "Claude Code\n> ", *, reject_prompt: bool = False
    ) -> None:
        super().__init__(screen)
        self.reject_prompt = reject_prompt
        self.agents = {"wH2:p7": "ovr-ap"}

    def __call__(self, args: Sequence[str]) -> CommandResult:
        res = super().__call__(args)
        match list(args):
            case ["workspace", "list"]:
                return _herdr("idle")(args)
            case ["agent", "list"]:
                rows = [
                    {
                        "workspace_id": "wH2",
                        "pane_id": pane,
                        "name": name,
                        "agent_status": "idle",
                    }
                    for pane, name in self.agents.items()
                ]
                return CommandResult(0, json.dumps({"result": {"agents": rows}}))
            case ["agent", "start", name, *rest]:
                if name in self.agents.values():
                    err = {"error": {"code": "agent_name_taken"}}
                    return CommandResult(1, json.dumps(err))
                self.agents[rest[rest.index("--pane") + 1]] = name
            case ["agent", "rename", target, name]:
                pane = next((p for p, n in self.agents.items() if n == target), target)
                self.agents[pane] = "" if name == "--clear" else name
            case ["pane", "close", pane]:
                _ = self.agents.pop(pane, None)
            case ["agent", "prompt", name, _]:
                if self.reject_prompt or name not in self.agents.values():
                    return CommandResult(1, "", "prompt rejected")
        return res


def test_rotation_leaves_one_canonical_leader_for_wake() -> None:
    divs = _divs()
    target = division_target(divs["agent-practice"], divs)
    _idle_for(0)
    oversee_sessions.mark_nudged("ap:ovr")
    _ = _write_note(target)
    herdr = _RotationHerdr()

    def relaunch(_d: object, _w: object, _k: str, _rk: _Req) -> tuple[str, str]:
        return oversee_herdr.relaunch_in_workspace(
            _relaunch_spec(target, "claude"), herdr
        )

    def runner(args: Sequence[str]) -> CommandResult:
        hit = tuple(args[:2]) in {("pane", "list"), ("tab", "list")}
        return _herdr("idle")(args) if hit else herdr(args)

    out = rotate.run_rotation(runner, divs, "ap", rotate.Rotation(relaunch))
    assert (out, herdr.agents) == (
        ["rotated ap:ovr -> agy (wH2:p2)"],
        {"wH2:p2": "ovr-ap"},
    )
    call_count = len(herdr.calls)
    assert (
        wake.wake_agent("ovr-ap", "New work").outcome,
        herdr.calls[call_count:],
    ) == ("queued", [])


@pytest.mark.parametrize(
    ("screen", "kind", "error"),
    [
        (CODEX_HOOK_REVIEW, "codex", "startup screen"),
        ("Claude Code\n> ", "claude", "prompt rejected"),
    ],
)
def test_failed_replacement_keeps_canonical_leader_and_session(
    screen: str, kind: str, error: str
) -> None:
    _idle_for(1)
    divs = _divs()
    target = division_target(divs["agent-practice"], divs)
    note, herdr = _write_note(target), _RotationHerdr(screen, reject_prompt=True)
    spec = replace(_relaunch_spec(target, kind), configured_kind=kind)
    with pytest.raises(OverseeError, match=error):
        _ = oversee_herdr.relaunch_in_workspace(spec, herdr)
    age, _ = oversee_sessions.session_info("ap:ovr")
    assert (herdr.agents, note.is_file()) == ({"wH2:p7": "ovr-ap"}, True)
    assert (age or 0) >= 3 * HOUR


def test_working_leader_context_nudge_queues_a_receipt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _idle_for(0)
    monkeypatch.setattr(rotate.context_usage, "read_context_tokens", lambda _d: 200_000)
    calls: list[list[str]] = []
    out = rotate.run_rotation(
        _herdr("working", calls=calls),
        _divs(),
        "ap",
        rotate.Rotation(_no_relaunch),
    )
    assert out[0].startswith("queued nudge ap:ovr (Context usage")
    assert not any(c[:2] == ["agent", "prompt"] for c in calls)
    assert oversee_sessions.session_info("ap:ovr")[1]


@pytest.mark.parametrize("installed", [True, False])
def test_leader_stop_queues_detached_division_rotation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, installed: bool
) -> None:
    command = tmp_path / "agent-ops"
    if installed:
        _ = command.write_text("#!/bin/sh\n")
        command.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path))
    divs = _divs()
    monkeypatch.setattr(divisions, "load_divisions", lambda: divs)
    monkeypatch.delenv("AGENT_RUNS_NO_TICK")
    calls: list[tuple[list[str], dict[str, object]]] = []
    monkeypatch.setattr("subprocess.Popen", lambda a, **k: calls.append((a, k)))
    _idle_for(0)
    target = division_target(divs["agent-practice"], divs)
    assert "only when nudged" in target.brief
    assert "when large or nudged" not in target.brief
    note = _write_note(target)
    env = {
        "AGENT_RUNS_MODE": "route",
        "AGENT_OPS_DIVISION": "agent-practice",
        "HERDR_PANE_ID": "wH2:p7",
    }

    def stop() -> str:
        return hook.handle(
            "claude", "Stop", {"session_id": "leader"}, environ=env, now=time.time()
        )

    assert (stop(), calls) == ("", [])
    oversee_sessions.mark_nudged("ap:ovr")
    paused = divisions.state_path() / "paused-divisions.json"
    divisions.write_json_list(paused, [{"division": "agent-practice", "since": 1.0}])
    assert (stop(), calls) == ("", [])
    assert _rot(_herdr("idle"), divs=divs) == ["skipped ap:ovr (paused)"]
    assert rotate.run_handoff_rotation(
        _herdr("done"), divs, "ap", rotate.HandoffRotation("wH2:p7"), _no_relaunch
    ) == ["skipped ap:ovr (paused)"]
    paused.unlink()
    assert stop() == ""
    [(argv, kwargs)] = calls
    bundled = Path(rotation_stop.__file__).resolve().parents[1] / "agent-ops"
    assert argv[0] == str(command if installed else bundled)
    assert argv[1:] == ["oversee", "ap", "--rotate", "--handoff-pane", "wH2:p7"]
    assert kwargs["start_new_session"] is True
    env["HERDR_PANE_ID"] = "wH2:p8"
    assert (stop(), len(calls)) == ("", 1)
    env["HERDR_PANE_ID"] = "wH2:p7"
    note.unlink()
    assert (stop(), len(calls)) == ("", 1)


@pytest.mark.parametrize("valid_provider", [True, False])
def test_codex_hook_bundle_uses_only_the_managed_launcher(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, valid_provider: bool
) -> None:
    bin_dir, path_dir, data = tmp_path / "bin", tmp_path / "path", tmp_path / "data"
    for d in (bin_dir, path_dir):
        d.mkdir()
    path_command = path_dir / "agent-ops"
    path_command.touch()
    path_command.chmod(0o700)
    provider = data / "agent-practices/host-providers/agent-practice-ops" / ("a" * 40)
    launcher = provider / "plugin/scripts/agent-ops" if valid_provider else path_command
    if valid_provider:
        launcher.parent.mkdir(parents=True)
        launcher.touch()
        launcher.chmod(0o700)
    (bin_dir / "agent-ops").symlink_to(launcher)
    bundle_module = tmp_path / "bundle/plugin/scripts/agent_ops/rotation_stop.py"
    monkeypatch.setattr(rotation_stop, "__file__", str(bundle_module))
    for k, v in (
        ("AGENT_RUNS_HOOK_HOST", "codex"),
        ("AGENT_RUNS_BIN_DIR", str(bin_dir)),
        ("XDG_DATA_HOME", str(data)),
        ("PATH", str(path_dir)),
    ):
        monkeypatch.setenv(k, v)
    calls: list[list[str]] = []
    monkeypatch.setattr("subprocess.Popen", lambda a, **_k: calls.append(a))
    rotation_stop.launch_detached(["tick", "run-id", "--wake"])
    assert calls == (
        [[str(launcher), "tick", "run-id", "--wake"]] if valid_provider else []
    )


@pytest.mark.parametrize("replaced", [False, True])
def test_stop_rotation_checks_current_pane_under_lock(
    monkeypatch: pytest.MonkeyPatch, *, replaced: bool
) -> None:
    divs = _divs()
    oversee_sessions.record_session_start("ap:ovr", "wH2:p7", now=time.time() - 1)
    note = _write_note(division_target(divs["agent-practice"], divs))
    locked = False
    file_lock = divisions.file_lock
    calls: list[list[str]] = []
    attempts: list[str] = []

    @contextlib.contextmanager
    def rotation_lock(path: Path) -> Iterator[None]:
        nonlocal locked
        if path.name != "oversee-ovr-ap":
            with file_lock(path):
                yield
            return
        locked = True
        if replaced:
            oversee_sessions.record_session_start(
                "ap:ovr", "wH2:p8", now=note.stat().st_mtime + 1
            )
        yield
        locked = False

    def relaunch(_div: object, _ws: object, kind: str, _req: _Req) -> tuple[str, str]:
        assert locked
        attempts.append(kind)
        return kind, "wH2:p8"

    herdr = _herdr("done", calls=calls)

    def runner(args: Sequence[str]) -> CommandResult:
        result = herdr(args)
        if len(calls) == 1:
            return CommandResult(1, '{"error": {"code": "timeout"}}')
        return result

    monkeypatch.setattr(divisions, "file_lock", rotation_lock)
    lines = rotate.run_handoff_rotation(
        runner, divs, "ap", rotate.HandoffRotation("wH2:p7"), relaunch
    )
    assert calls[0][:3] == ["agent", "wait", "wH2:p7"]
    assert calls[1] == calls[0]
    if replaced:
        assert lines == ["skipped ap:ovr (handoff no longer ready)"]
        assert attempts == []
    else:
        assert lines == ["rotated ap:ovr -> claude (wH2:p8)"]
        assert attempts == ["claude"]


@pytest.mark.parametrize("late_dialog", [False, True])
def test_explicit_codex_rotation_reports_hook_blocker(
    monkeypatch: pytest.MonkeyPatch, *, late_dialog: bool
) -> None:
    target = _demo_target()
    note = _write_note(target)
    monkeypatch.setattr(oversee_host, "active_override", lambda _role: ("claude", ()))
    untrusted = HookCheck(untrusted=("x@y:hooks/hooks.json:stop:0:0",))
    check = HookCheck() if late_dialog else untrusted
    monkeypatch.setattr(codex_fallback, "check_pane", lambda *_: (check, note.parent))
    spec = replace(_relaunch_spec(target, "grok"), explicit_kind="codex")
    herdr = _Launcher(CODEX_HOOK_REVIEW if late_dialog else "> ")

    message = "Codex startup blocked" if late_dialog else "Codex hooks need review"
    with pytest.raises(OverseeError, match=message):
        _ = oversee_herdr.relaunch_in_workspace(spec, herdr)

    starts = [
        c[c.index("--kind") + 1] for c in herdr.calls if c[:2] == ["agent", "start"]
    ]
    assert starts == (["codex"] if late_dialog else [])
    assert [c for c in herdr.calls if c[:2] == ["pane", "close"]] == [
        ["pane", "close", "wH2:p2"]
    ]
    assert (herdr.sent("agent rename"), note.is_file()) == (False, True)


def test_handoff_rotation_discards_saved_grok_pin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    divs = _divs()
    target = division_target(divs["agent-practice"], divs)
    _idle_for(0)
    _ = _write_note(target)
    oversee_sessions.record_rotation_request(
        "ap:ovr", "wH2:p7", "grok", deferred=True, model="grok-4.7"
    )
    herdr = _RotationHerdr("> ")
    monkeypatch.setattr(divisions, "load_divisions", lambda: divs)
    monkeypatch.setattr(oversee, "make_runner", lambda _command: herdr)
    monkeypatch.setattr(oversee_host, "active_override", lambda _role: ("claude", ()))
    assert cli.main(["oversee", "ap", "--rotate", "--handoff-pane", "wH2:p7"]) == 0
    start = next(c for c in herdr.calls if c[:2] == ["agent", "start"])
    assert start[start.index("--kind") + 1] == "claude"


@pytest.mark.parametrize("hook_blocked", [False, True], ids=["ready", "hook-blocked"])
@pytest.mark.parametrize(
    "early",
    [
        pytest.param(False, id="checkpoint-first"),
        pytest.param(True, id="request-first"),
    ],
)
def test_pane_bound_codex_rotation_replay(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *,
    early: bool,
    hook_blocked: bool,
) -> None:
    divs = _divs()
    target = division_target(divs["agent-practice"], divs)
    _idle_for(0)
    herdr = _RotationHerdr(CODEX_HOOK_REVIEW if hook_blocked else "> ")
    monkeypatch.setattr(divisions, "load_divisions", lambda: divs)
    monkeypatch.setattr(oversee, "make_runner", lambda _command: herdr)
    monkeypatch.setattr(oversee_host, "active_override", lambda _role: ("claude", ()))
    command = ["oversee", "ap", "--rotate", "--handoff-pane", "wH2:p7"]
    request = [*command, "--kind", "codex"]
    if early:
        assert cli.main(request) == 1
        assert "deferred ap:ovr -> codex" in capsys.readouterr().err
        sessions = divisions.state_path() / "oversee-sessions.json"
        receipt = json.loads(sessions.read_text())["ap:ovr"]["rotation_request"]
        assert isinstance(receipt["deferred_at"], float)
        assert oversee_sessions.requested_rotation_kind("ap:ovr", "wH2:p7") == "codex"
        assert not oversee_sessions.requested_rotation_kind("ap:ovr", "wH2:p8")
        assert (herdr.agents, herdr.sent("agent start")) == (
            {"wH2:p7": "ovr-ap"},
            False,
        )
        (timer_outcome,) = _rot(_herdr("idle"), force=True, divs=divs)
        assert timer_outcome.startswith("held ap:ovr")

    def stop_and_rotate() -> None:
        stop_args: list[list[str]] = []
        monkeypatch.setattr(rotation_stop, "launch_detached", stop_args.append)
        environ = {
            "AGENT_RUNS_MODE": "route",
            "AGENT_OPS_DIVISION": "agent-practice",
            "HERDR_PANE_ID": "wH2:p7",
        }
        reply = hook.handle(
            "claude", "Stop", {"session_id": "leader"}, environ=environ, now=time.time()
        )
        assert reply == ""
        (queued,) = stop_args
        assert cli.main(queued) == 0

    note = _write_note(target)
    if early:
        stop_and_rotate()
    else:
        assert cli.main(request) == 0
    outcome = capsys.readouterr().out
    starts = [c for c in herdr.calls if c[:2] == ["agent", "start"]]
    assert {c[c.index("--kind") + 1] for c in starts} == {"codex"}
    assert sum(c[:2] == ["tab", "create"] for c in herdr.calls) == 1
    if hook_blocked:
        assert "failed ap:ovr: Codex startup blocked" in outcome
        assert "Hooks need review" in outcome
        assert (herdr.agents, note.is_file()) == ({"wH2:p7": "ovr-ap"}, True)
        assert oversee_sessions.rotate_failure_age("ap:ovr") is not None
        assert not herdr.sent("agent prompt")
        if early:
            oversee_sessions.note_rotate_failure("ap:ovr", now=time.time() - HOUR)
            herdr.screen = "> "
            stop_and_rotate()
            assert "rotated ap:ovr -> codex (wH2:p2)" in capsys.readouterr().out
            assert (herdr.agents, note.exists()) == ({"wH2:p2": "ovr-ap"}, False)
    else:
        assert "rotated ap:ovr -> codex (wH2:p2)" in outcome
        assert (herdr.agents, note.exists()) == ({"wH2:p2": "ovr-ap"}, False)
        assert not oversee_sessions.requested_rotation_kind("ap:ovr", "wH2:p7")
        assert cli.main(command) == 0
        assert sum(c[:2] == ["agent", "prompt"] for c in herdr.calls) == 1


@pytest.mark.parametrize(
    "screen",
    [
        CODEX_HOOK_REVIEW,
        "You've hit your usage limit. Retry at 4:00 AM.",
        "Usage limit reached. Try again at 4:00 AM.",
    ],
)
def test_temporary_override_reports_rotation_blocker_and_keeps_old_leader(
    monkeypatch: pytest.MonkeyPatch, screen: str
) -> None:
    monkeypatch.setattr(
        oversee_host, "active_override", lambda _role: ("codex", ("-m", "gpt-6.2-sol"))
    )
    note = _write_note(_demo_target())
    spec = _relaunch_spec(_demo_target(), "grok")
    herdr = _Launcher(screen)
    with pytest.raises(OverseeError, match="Codex startup blocked") as blocked:
        _ = oversee_herdr.relaunch_in_workspace(spec, herdr)
    assert " ".join(screen.split()) in str(blocked.value)
    (start,) = [c for c in herdr.calls if c[:2] == ["agent", "start"]]
    assert start[start.index("--kind") + 1] == "codex"
    assert [c for c in herdr.calls if c[:2] == ["pane", "close"]] == [
        ["pane", "close", "wH2:p2"]
    ]
    assert not herdr.sent("agent rename")
    assert note.is_file()
