"""Replay Git history and completed-turn evidence through Garden."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    briefs,
    divisions,
    garden,
    garden_escalate,
    garden_loop_health,
    handoffs,
    token_usage,
)
from agent_ops.commands import CommandResult, make_runner

if TYPE_CHECKING:
    from collections.abc import Sequence

    import pytest


def _git(repo: Path, *args: str) -> str:
    env = {
        "GIT_AUTHOR_DATE": "2004-01-01T00:00:00Z",
        "GIT_COMMITTER_DATE": "2004-01-01T00:00:00Z",
    }
    result = make_runner("git", env={**os.environ, **env})(
        [
            "-C",
            str(repo),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            *args,
        ]
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _change(repo: Path, message: str, file: str, value: str) -> str:
    (repo / file).write_text(value, encoding="utf-8")
    _git(repo, "add", file)
    _git(repo, "commit", "-qm", message)
    return _git(repo, "rev-parse", "HEAD")


def _exec(argv: Sequence[str], cwd: Path | None) -> CommandResult:
    if argv[0] == "git":
        return make_runner("git", cwd=cwd)(argv[1:])
    return CommandResult(0)


def test_nonpractice_repair_replay_and_class_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "plain"
    repo.mkdir()
    _git(repo, "init", "-q")
    owner = divisions.Division("media", repos=(repo,))
    monkeypatch.setattr(divisions, "load_divisions", lambda: {"media": owner})
    for index in range(3):
        _change(repo, "fix: retry a", "a.py", str(index))
        _change(
            repo,
            "repair b\n\nGarden-Failure: read-timeout\nGarden-Incident: b-1",
            "b.py",
            str(index),
        )
    refactor = _change(repo, "Refactor a retry lifecycle", "a.py", "new structure")
    _git(repo, "commit", "--allow-empty", "-qm", "fix: empty")
    opts = garden.GardenOptions(division="media", repos=(repo,), dry_run=True)
    base = garden.run_garden(opts, now=100, exec_fn=_exec)
    findings = [line for line in base.findings if line.startswith("Class-Level")]
    assert len(findings) == 2
    assert any("path:a.py" in line for line in findings)
    assert any(
        "failure:read-timeout" in line and line.count("b-1") == 1 for line in findings
    )

    review = briefs.add_brief(
        briefs.BriefInput(
            "media",
            "Garden structural refactor review",
            json.dumps(
                {
                    "class": "path:a.py",
                    "commit": refactor,
                    "evidence": "The retry lifecycle now owns each attempt.",
                }
            ),
            "decision",
            str(repo),
            notify=False,
        ),
        now=101,
    )
    _ = briefs.resolve_brief(review.id, now=102)
    report = garden.run_garden(opts, now=103, exec_fn=_exec)
    assert not any("path:a.py" in line for line in report.findings)
    assert any("failure:read-timeout" in line for line in report.findings)
    assert "prior repairs" in report.markdown
    assert review.id in report.markdown


def test_architecture_findings_queue_one_ranked_summary_per_division() -> None:
    owners = ("media", "practice")
    findings = [
        f"Class-Level Architecture Finding [{owner}] '/repo' 'path:module-{index:02}.py'"
        f" | commits {', '.join(f'{revision:040x}' for revision in range(index + 3))}"
        for owner in owners
        for index in range(24)
    ]
    _ = garden_escalate.escalate("agent-practice", findings, now=100, exec_fn=_exec)
    for owner in owners:
        (summary,) = handoffs.list_handoffs(owner)
        assert summary.title == "Class-Level Architecture Findings (24)"
        preview, _, digest = summary.message.partition("Full digest: ")
        assert preview.splitlines()[:5] == [
            f"- '/repo' 'path:module-{index:02}.py' ({index + 3} fix commits)"
            for index in range(23, 18, -1)
        ]
        assert preview.count("- '/repo'") == 5
        rows = Path(digest).read_text(encoding="utf-8").splitlines()[2:]
        assert set(rows) == {f"- {line}" for line in findings if f"[{owner}]" in line}

    _ = garden_escalate.escalate(
        "agent-practice", list(reversed(findings)), now=7300, exec_fn=_exec
    )
    assert all(len(handoffs.list_handoffs(owner)) == 1 for owner in owners)


def test_turns_exclude_unknowns_and_deduplicate_replay() -> None:
    turn = garden_loop_health.Turn
    rows = [
        turn("read", "desk", "desk", 1, "evidence", "", ""),
        *(
            turn(str(i), "desk", "desk", i, "no-op", "incident", "")
            for i in range(2, 5)
        ),
        *(
            turn(str(i), "worker", "worker", i, "check-failed", "incident", "pytest-a")
            for i in range(2, 5)
        ),
        turn("unconfirmed", "worker", "worker", 6, "unknown", "", ""),
        turn("future", "worker", "worker", 25, "merge", "", ""),
    ]
    report = garden_loop_health.scan_turns([*rows, *rows], ["unobserved"], (0, 20))
    assert len(report.candidates) == 2
    assert "eligible=4, productive=1, no-op=1, thrash=2" in report.lines[0]
    assert "ratio=75.0%" in report.lines[0]
    assert "ratio=unknown" in report.lines[1]
    assert "excluded=1" in report.lines[2]
    later = garden_loop_health.scan_turns(rows, ["unobserved"], (10, 20))
    assert later.candidates == report.candidates
    assert all("ratio=unknown" in line for line in later.lines)
    progress = turn("repaired", "worker", "worker", 7, "merge", "", "")
    assert (
        len(garden_loop_health.scan_turns([*rows, progress], [], (0, 20)).candidates)
        == 1
    )


def test_turn_review_replay_uses_one_receipt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    owner = divisions.Division("media", repos=(tmp_path,))
    monkeypatch.setattr(divisions, "load_divisions", lambda: {"media": owner})
    for index in range(3):
        _ = briefs.add_brief(
            briefs.BriefInput(
                "media",
                "Garden turn evidence",
                json.dumps(
                    {
                        "id": f"turn-{index}",
                        "role": "desk",
                        "subject": "media",
                        "ended": index + 1,
                        "outcome": "no-op",
                        "episode": "blocked-intake",
                    }
                ),
                "info",
                notify=False,
            ),
            now=index + 1,
        )
    report = garden.run_garden(
        garden.GardenOptions(division="media", repos=(tmp_path,), dry_run=True),
        now=10,
        exec_fn=_exec,
    )
    assert "Git checkout unavailable" in report.markdown
    assert sum(line.startswith("Garden turn review") for line in report.findings) == 1
    for index in range(10):
        _ = garden_escalate.escalate(
            "agent-practice", report.findings, now=100 + 7200 * index, exec_fn=_exec
        )
    queued = [
        item
        for item in handoffs.list_handoffs("media")
        if item.title == "Garden turn review"
    ]
    assert len(queued) == 1


def test_native_codex_turns_require_completion_and_positive_outcomes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    desk_path, worker_path = tmp_path / "desk.jsonl", tmp_path / "build.jsonl"
    desk = token_usage.SessionRecord(
        "desk",
        "codex",
        "",
        str(desk_path),
        "media",
        "",
        "",
        "",
        "route",
        "desk",
        10,
        0,
        0,
        token_usage.TokenBuckets(),
    )
    worker = token_usage.SessionRecord(
        "build",
        "codex",
        "",
        str(worker_path),
        "media",
        "",
        "d-build",
        "",
        "build",
        "build",
        10,
        0,
        0,
        token_usage.TokenBuckets(),
    )

    def line(kind: str, **fields: object) -> str:
        return json.dumps({"payload": {"type": kind, **fields}})

    desk_lines: list[str] = []
    worker_lines: list[str] = []
    for index in range(3):
        turn_id = str(index)
        start = line("task_started", turn_id=turn_id)
        done = line(
            "task_complete",
            turn_id=turn_id,
            completed_at=index + 1,
            last_agent_message="No ready work.",
        )
        desk_lines.extend(
            (
                start,
                line("user_message", message="Agent Ops ready-work check [fp]"),
                done,
            )
        )
        worker_lines.extend(
            (
                start,
                line(
                    "function_call",
                    name="exec_command",
                    call_id="c",
                    arguments=json.dumps({"cmd": "just test"}),
                ),
                line(
                    "function_call_output",
                    call_id="c",
                    output="Process exited with code 1\nFinal output:\nfailed",
                ),
                done,
            )
        )
    desk_lines.extend(
        (
            line("task_started", turn_id="read"),
            line("user_message", message="Agent Ops ready-work check [fp]"),
            json.dumps(
                {
                    "timestamp": "1970-01-01T00:00:04Z",
                    "payload": {
                        "type": "task_complete",
                        "turn_id": "read",
                        "last_agent_message": "New evidence from the source review.",
                    },
                }
            ),
            line("task_started", turn_id="gap"),
            '{"__agent_ops_gap__":true}',
            line(
                "task_complete",
                turn_id="gap",
                completed_at=5,
                last_agent_message="No ready work.",
            ),
        )
    )
    source = {str(desk_path): desk_lines, str(worker_path): worker_lines}
    rows = garden_loop_health.native_turns([desk, worker], source.__getitem__)["media"]
    report = garden_loop_health.scan_turns(rows, (), (0, 10))
    assert len(rows) == 7
    assert len(report.candidates) == 2
    assert any(row.outcome == "unknown" for row in rows)
    assert sum(row.outcome == "check-failed" for row in rows) == 3

    for path in (desk_path, worker_path):
        _ = path.write_text("\n".join(source[str(path)]) + "\n", encoding="utf-8")
    usage = token_usage.build_report(
        [desk, worker], since="24h", policy=token_usage.UsagePolicy()
    )
    monkeypatch.setattr(token_usage, "usage_for_garden", lambda _scope: usage)
    owner = divisions.Division("media")
    monkeypatch.setattr(divisions, "load_divisions", lambda: {"media": owner})
    digest = garden.run_garden(
        garden.GardenOptions(division="media", dry_run=True), now=10, exec_fn=_exec
    )
    assert (
        sum(line.startswith("Garden turn review [media]") for line in digest.findings)
        == 2
    )
