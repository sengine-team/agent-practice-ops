"""Replay Git history and completed-turn evidence through Garden."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    divisions,
    garden,
    garden_escalate,
    garden_loop_health,
    garden_recurrence_batch,
    garden_repos,
    handoffs,
    token_usage,
)
from agent_ops.commands import CommandResult, make_runner

if TYPE_CHECKING:
    from collections.abc import Sequence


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


def test_summary_refiles_only_when_finding_paths_change() -> None:
    def finding(path: str, commits: int) -> str:
        revs = ", ".join(f"{revision:040x}" for revision in range(commits))
        return f"Class-Level Architecture Finding [media] '/repo' '{path}' | commits {revs}"

    _ = garden_escalate.escalate(
        "agent-practice", [finding("path:a.py", 3)], now=100, exec_fn=_exec
    )
    _ = garden_escalate.escalate(
        "agent-practice", [finding("path:a.py", 4)], now=7300, exec_fn=_exec
    )
    assert len(handoffs.list_handoffs("media")) == 1
    _ = garden_escalate.escalate(
        "agent-practice",
        [finding("path:a.py", 4), finding("path:b.py", 3)],
        now=14500,
        exec_fn=_exec,
    )
    assert len(handoffs.list_handoffs("media")) == 2


def test_repair_scan_skips_upstream_sidecar_repos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "upstream"
    repo.mkdir()
    _git(repo, "init", "-q")
    for index in range(3):
        _change(repo, "fix: retry a", "a.py", str(index))
    owner = divisions.Division("media", repos=(repo,))
    monkeypatch.setattr(divisions, "load_divisions", lambda: {"media": owner})
    opts = garden.GardenOptions(division="media", repos=(repo,), dry_run=True)
    base = garden.run_garden(opts, now=100, exec_fn=_exec)
    assert any(line.startswith("Class-Level") for line in base.findings)
    config = tmp_path / "config" / "agent-ops" / "config.toml"
    config.parent.mkdir(parents=True)
    _ = config.write_text(f'[sidecars.upstream]\nrepo = "{repo}"\n', encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    skipped = garden.run_garden(opts, now=200, exec_fn=_exec)
    assert not any(line.startswith("Class-Level") for line in skipped.findings)


@pytest.mark.parametrize("mode", ["registered", "explicit", "linked", "canonical"])
def test_recurrence_exclusions_leave_other_repo_checks_in_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    upstream, owned, mixed = (
        tmp_path / name for name in ("upstream", "owned", "mixed")
    )
    for repo in (upstream, owned, mixed):
        repo.mkdir()
        _git(repo, "init", "-q")
        for index in range(3):
            _change(repo, "fix: retry", f"{repo.name}.py", str(index))
    _git(
        mixed,
        "commit",
        "--amend",
        "--no-edit",
        "--author=Upstream <upstream@example.invalid>",
    )

    candidate = upstream
    if mode in {"linked", "canonical"}:
        candidate = tmp_path / "linked"
        _git(upstream, "worktree", "add", "--detach", str(candidate))
    _ = (candidate / "agent-practice-sprawl.toml").write_text("", encoding="utf-8")
    excluded = upstream if mode == "canonical" else candidate
    repos = (candidate, owned, mixed)
    config = tmp_path / "config" / "agent-ops" / "config.toml"
    config.parent.mkdir(parents=True)
    _ = config.write_text(
        f'[garden]\nrecurrence_excluded_paths = ["{excluded}"]\n', encoding="utf-8"
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(
        divisions,
        "load_divisions",
        lambda: {"media": divisions.Division("media", repos=repos)},
    )
    history: list[Path | None] = []
    sprawl: list[Path | None] = []

    def record(argv: Sequence[str], cwd: Path | None) -> CommandResult:
        if (
            argv[0] == "git"
            and "log" in argv
            and any(
                arg.startswith("--format=") and "Garden-Failure" in arg for arg in argv
            )
        ):
            history.append(cwd)
        if argv[0] == "agent-practice-sprawl":
            sprawl.append(cwd)
        return _exec(argv, cwd)

    opts = garden.GardenOptions(
        division="media", repos=() if mode == "registered" else repos, dry_run=True
    )
    report = garden.run_garden(opts, now=100, exec_fn=record)
    assert set(history) == {owned, mixed}
    assert candidate in sprawl
    findings = [line for line in report.findings if line.startswith("Class-Level")]
    assert len(findings) == 2
    assert any("path:owned.py" in line for line in findings)
    assert any("path:mixed.py" in line for line in findings)


@pytest.mark.parametrize(
    "invalid", ['"not an array"', '["{repo}", "relative"]', "[42]", "["]
)
def test_invalid_recurrence_exclusions_report_coverage_and_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, invalid: str
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    for index in range(3):
        _change(repo, "fix: retry", "a.py", str(index))
    config = tmp_path / "config" / "agent-ops" / "config.toml"
    config.parent.mkdir(parents=True)
    _ = config.write_text(
        f"[garden]\nrecurrence_excluded_paths = {invalid.format(repo=repo)}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(
        divisions,
        "load_divisions",
        lambda: {"media": divisions.Division("media", repos=(repo,))},
    )
    opts = garden.GardenOptions(division="media", repos=(repo,), dry_run=True)
    report = garden.run_garden(opts, now=100, exec_fn=_exec)
    assert "[media] Recurrence exclusions unavailable" in report.markdown
    assert any(line.startswith("Class-Level") for line in report.findings)


def test_recurrence_scan_stays_bounded_on_large_history(tmp_path: Path) -> None:
    from agent_ops import garden_loop_health_recurrence as rec
    from agent_ops import garden_recurrence_batch

    repo = tmp_path / "big"
    (repo / ".git").mkdir(parents=True)
    calls: list[tuple[str, ...]] = []
    records = [
        f"\0{index:040x}\0fix: churn\0\0\0shared.py\0mod-{index % 100}.py\0"
        for index in range(20_000)
    ]

    def git(args: Sequence[str]) -> tuple[int, str]:
        calls.append(tuple(args))
        if args[0] == "rev-parse":
            return 0, "false\n"
        assert f"--max-count={rec.HISTORY_LIMIT}" in args
        return 0, "".join(records[: rec.HISTORY_LIMIT])

    findings, notes = rec.scan_recurrence(repo, (), git)
    assert len(findings) == rec.FINDINGS_PER_REPO
    assert any("smaller repair classes omitted" in note for note in notes)
    assert any("limited to the last" in note for note in notes)
    top = findings[0]
    assert "'path:shared.py'" in top
    assert top.count(", ") == rec.SHOWN_REVISIONS
    assert top.endswith(f"+{rec.HISTORY_LIMIT - rec.SHOWN_REVISIONS} more")
    line = f"Class-Level Architecture Finding [media] {top}"
    assert garden_recurrence_batch._rank(line)[0] == -rec.HISTORY_LIMIT  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize("class_count", [0, 2])
def test_recurrence_scan_omits_dropped_note_below_limit(
    tmp_path: Path, class_count: int
) -> None:
    from agent_ops import garden_loop_health_recurrence as rec

    repo = tmp_path / f"small-{class_count}"
    (repo / ".git").mkdir(parents=True)
    records = [
        f"\0{index:040x}\0fix: churn\0\0\0mod-{cls}.py\0"
        for cls in range(class_count)
        for index in range(cls * 3, cls * 3 + 3)
    ]

    def git(args: Sequence[str]) -> tuple[int, str]:
        if args[0] == "rev-parse":
            return 0, "false\n"
        return 0, "".join(records)

    findings, notes = rec.scan_recurrence(repo, (), git)
    assert len(findings) == class_count
    assert not any("smaller repair classes omitted" in note for note in notes)


def test_queue_review_same_path_new_commits_same_id() -> None:
    def review(commits: str) -> list[str]:
        line = (
            f"{garden_repos.REPAIR_PREFIX}ap] '/repo' 'path:a.py' | commits {commits}"
        )
        entry = garden_escalate.Entry(line, line, 1, 100)
        assert garden_recurrence_batch.queue_reviews([entry], set(), 100, _ap) == []
        return [item.id for item in handoffs.list_handoffs("ap")]

    first = review("1111111, 2222222")
    assert len(first) == 1
    assert review("1111111, 2222222, 3333333") == first


def _ap(_line: str) -> str:
    return "ap"
