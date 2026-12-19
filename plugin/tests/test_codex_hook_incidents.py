from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from agent_ops import briefs, codex_hook_incidents, divisions, oversee_sessions
from agent_ops.codex_hook_evidence import read_events
from agent_ops.codex_hook_incidents import resume_command
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

WORKER = "8c36d3d5-31cf-4ce7-9f38-4b219f21d5d8"
SESSION = "8c36d3d5-31cf-4ce7-9f38-4b219f21d5d7"
ERROR = "• Hook failed\n  └ plugin contents changed; hook approval required\n"
PLACEHOLDER = "Ask Codex to do anything"
RESTING = f"\u203a {PLACEHOLDER}\n\nGPT-6.2-Sol medium · /some project\n← for agents · ? for shortcuts"


class Herdr:
    def __init__(self) -> None:
        self.screen = "> first turn\n"
        self.pid = 123
        self.available = True
        self.status = "working"
        self.argv = ["codex", "--no-daemon"]
        self.unreadable = ""
        self.reads: list[str] = []
        self.label = "oversee"

    def __call__(self, args: Sequence[str]) -> CommandResult:
        match list(args):
            case ["workspace", "list"]:
                if not self.available:
                    return CommandResult(1)
                data = {"workspaces": [{"workspace_id": "w1", "label": self.label}]}
            case ["agent", "list"]:
                data = {
                    "agents": [
                        {
                            "pane_id": f"w1:{pane}",
                            "workspace_id": workspace,
                            "terminal_id": pane,
                            "agent": agent,
                            "agent_status": status,
                            "agent_session": {
                                "value": WORKER if pane == "p3" else SESSION
                            },
                            "cwd": "/some project",
                        }
                        for pane, workspace, agent, status in (
                            ("p1", "w1", "codex", self.status),
                            ("p2", "w1", "claude", "idle"),
                            ("p3", "workers", "codex", "idle"),
                            ("p4", "w1", "codex", "exited"),
                        )
                    ]
                }
            case ["pane", "read", pane, *_]:
                self.reads.append(pane)
                if pane == self.unreadable:
                    return CommandResult(124)
                return CommandResult(0, self.screen if pane == "w1:p1" else "")
            case ["pane", "process-info", "--pane", _]:
                data = {
                    "process_info": {
                        "foreground_process_group_id": self.pid,
                        "foreground_processes": [{"name": "codex", "argv": self.argv}],
                    }
                }
            case _:
                raise AssertionError(args)
        return CommandResult(0, json.dumps({"result": data}))


def test_reports_exact_new_errors_once_per_process_and_generation(
    tmp_path: Path,
) -> None:
    herdr = Herdr()

    def tick(generation: str) -> list[briefs.Brief]:
        assert codex_hook_incidents.scan(
            herdr, {}, tmp_path, codex_hook_incidents.Scan(generation), now=120
        )
        return briefs.list_briefs(state_dir=tmp_path, include_resolved=True)

    herdr.screen += "• Hook failed\n  └ plugin contents changed; review required\n"
    assert tick("a") == []
    assert set(herdr.reads) == {"w1:p1", "w1:p3"}

    herdr.screen += ERROR * 2
    (first,) = tick("a")
    assert "w1:p1" in first.title
    assert SESSION in first.summary
    assert "Plugin unknown" in first.summary
    assert "generation a" in first.summary
    assert "codex-hook-incidents --resume-pane PANE" in first.summary
    assert tick("a") == [first]
    assert tick("b") == [first]

    herdr.screen += "> new turn\n" + ERROR
    assert len(tick("b")) == 2
    herdr.available = False
    assert not codex_hook_incidents.scan(
        herdr, {}, tmp_path, codex_hook_incidents.Scan("b"), now=240
    )
    herdr.available = True
    assert len(tick("b")) == 2

    herdr.pid = 456
    herdr.screen = "> after resume\n" + ERROR
    assert len(tick("b")) == 3


def test_resolved_incident_stays_deduplicated_after_scroll(tmp_path: Path) -> None:
    herdr = Herdr()
    herdr.screen += ERROR
    assert codex_hook_incidents.scan(
        herdr, {}, tmp_path, codex_hook_incidents.Scan(""), now=120
    )
    (brief,) = briefs.list_briefs(state_dir=tmp_path)
    assert briefs.resolve_brief(brief.id, state_dir=tmp_path) is not None
    herdr.screen = "no errors in this snapshot"
    assert codex_hook_incidents.scan(
        herdr, {}, tmp_path, codex_hook_incidents.Scan(""), now=240
    )
    herdr.screen = "> later turn\n" + ERROR
    assert codex_hook_incidents.scan(
        herdr, {}, tmp_path, codex_hook_incidents.Scan(""), now=360
    )
    assert briefs.list_briefs(state_dir=tmp_path) == []
    assert len(briefs.list_briefs(state_dir=tmp_path, include_resolved=True)) == 1


def test_attributes_structured_worker_incident(tmp_path: Path) -> None:
    log = tmp_path / "events.jsonl"
    hook = {
        "id": "stop:2",
        "eventName": "stop",
        "source": "plugin",
        "sourcePath": "/codex/plugins/cache/other-local/other/1.0/hooks/hooks.json",
        "status": "failed",
        "statusMessage": None,
        "entries": [
            {"kind": "error", "text": "plugin contents changed; hook approval required"}
        ],
    }
    log.write_text(
        json.dumps(
            {
                "method": "hook/completed",
                "params": {"threadId": WORKER, "run": hook},
            }
        )
        + "\n"
    )
    herdr = Herdr()
    herdr.unreadable = "w1:p1"
    assert not codex_hook_incidents.scan(
        herdr, {}, tmp_path, codex_hook_incidents.Scan("", read_events(log)), now=120
    )
    (brief,) = briefs.list_briefs(state_dir=tmp_path)
    assert brief.title.endswith("w1:p3")
    assert "other@other-local" in brief.summary


def test_resume_requires_idle_empty_composer() -> None:
    herdr = Herdr()
    with pytest.raises(ValueError, match="no idle Codex"):
        resume_command(herdr, "w1:p1")
    herdr.status = "idle"
    for draft in ("unsent draft", "\ncontinuation of the draft"):
        herdr.screen = f"\u2500\n\u203a {draft}\n\u2500"
        with pytest.raises(ValueError, match="draft"):
            resume_command(herdr, "w1:p1")
    herdr.argv += ["--yolo", "-m", "gpt-6.2-sol", "resume", "--all", WORKER]
    herdr.argv += ["-c", 'model_reasoning_effort="medium"', "--", "--worktree"]
    for screen in (f"─\n\u203a {PLACEHOLDER}\n─", "─\noutput\n─\n\u203a\n─"):
        herdr.screen = screen
        assert (
            resume_command(herdr, "w1:p1")
            == f"cd -- '/some project' && codex --no-daemon --yolo -m gpt-6.2-sol "
            f"-c 'model_reasoning_effort=\"medium\"' resume {SESSION}"
        )


def test_resume_dividerless_composer() -> None:
    herdr = Herdr()
    herdr.status = "done"
    for screen in (
        RESTING.replace(PLACEHOLDER, "unsent draft"),
        "─\n\u203a\n─\n" + RESTING.replace(PLACEHOLDER, "unsent draft"),
        RESTING.replace("\n\n", "\ncontinued draft\n\n"),
        "• 1 background terminal running\n" + RESTING,
        "• Queued follow-up inputs\n" + RESTING,
        RESTING.replace("← for agents · ? for shortcuts", "unrecognized footer"),
        RESTING.replace("GPT-6.2-Sol medium · /some project", "unrecognized status"),
    ):
        herdr.screen = screen
        with pytest.raises(ValueError, match="draft, active work or an unrecognized"):
            resume_command(herdr, "w1:p1")
    herdr.argv += ["-", "--model=gpt-6.2-sol"]
    for warning in ("", "    ⚠ 1 warning · f2 to view"):
        herdr.screen = RESTING + warning
        command = resume_command(herdr, "w1:p1")
        assert command.endswith(f"--model=gpt-6.2-sol resume {SESSION}")
    herdr.argv.append("--worktree")
    with pytest.raises(ValueError, match="unsupported option"):
        resume_command(herdr, "w1:p1")


def test_scan_ignores_old_process_errors_in_resumed_pane(tmp_path: Path) -> None:
    herdr = Herdr()
    herdr.pid = 456
    herdr.screen += ERROR + ">_ OpenAI Codex (v0.175.0)\n> resumed turn\n"
    scan = codex_hook_incidents.Scan("b")

    assert codex_hook_incidents.scan(herdr, {}, tmp_path, scan, now=120)
    assert briefs.list_briefs(state_dir=tmp_path) == []

    herdr.screen += "> later turn\n" + ERROR
    assert codex_hook_incidents.scan(herdr, {}, tmp_path, scan, now=240)
    (brief,) = briefs.list_briefs(state_dir=tmp_path)
    assert "Process group 456" in brief.summary


@pytest.mark.parametrize(
    ("label", "config", "command"),
    [
        ("oversee", {}, "agent-ops oversee --rotate --handoff-pane w1:p1"),
        (
            "ap:ovr",
            {"agent-practice": divisions.Division("agent-practice", short="ap")},
            "agent-ops oversee ap --rotate --handoff-pane w1:p1",
        ),
    ],
)
def test_standing_desk_incident_requests_checkpointed_rotation(
    tmp_path: Path, label: str, config: dict[str, divisions.Division], command: str
) -> None:
    herdr = Herdr()
    herdr.label = label
    herdr.screen += ERROR
    oversee_sessions.record_session_start(label, "w1:p1", now=100)
    assert not oversee_sessions.rotation_requested(label, "w1:p1")
    assert codex_hook_incidents.scan(
        herdr, config, tmp_path, codex_hook_incidents.Scan(""), now=120
    )
    (brief,) = briefs.list_briefs(state_dir=tmp_path)
    assert command in brief.summary
    assert "--force" not in brief.summary
    assert "--resume-pane" not in brief.summary
    assert oversee_sessions.rotation_requested(label, "w1:p1")


def test_unrecorded_desk_pane_keeps_resume_recovery(tmp_path: Path) -> None:
    herdr = Herdr()
    herdr.screen += ERROR
    oversee_sessions.record_session_start("oversee", "w1:other", now=100)
    assert codex_hook_incidents.scan(
        herdr, {}, tmp_path, codex_hook_incidents.Scan(""), now=120
    )
    (brief,) = briefs.list_briefs(state_dir=tmp_path)
    assert "--resume-pane PANE" in brief.summary
    assert not oversee_sessions.rotation_requested("oversee", "w1:other")
