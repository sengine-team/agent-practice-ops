"""Exercise Intake's ready contract at the measured backlog size with synthetic data."""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    briefs,
    division_status_cli,
    divisions,
    garden,
    garden_proposals,
    garden_report,
    sidecars,
)
from agent_ops.commands import COMMAND_TIMEOUT, CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence

    import pytest

TODAY = date(2026, 12, 21)


def _row(key: str, filed: str = "2026-12-14") -> dict[str, str]:
    return {
        "id": key,
        "kind": "request",
        "location": "books:docs/issues/a.md:10",
        "doc_title": "Title\n## [link](x)",
        "request_state": "Proposed (2026-12-14)",
        "filing_date": filed,
    }


def test_ages_states_and_owner_answers(tmp_path: Path) -> None:
    rows = [
        dict(_row("seven"), request_state=" proposed: pending"),
        _row("six", "2026-12-15"),
        _row("unknown"),
        _row("invalid", "invalid"),
        _row("future", "2027-01-01"),
        dict(_row("old", "2026-11-20"), request_state="Proposed(2026-11-20)"),
        _row("answered"),
    ]
    del rows[2]["filing_date"]
    rows.extend(
        dict(_row(state), request_state=state)
        for state in ("Deferred", "Accepted", "Rejected")
    )
    response = CommandResult(0, json.dumps({"proposed_requests": rows}))
    result = garden_proposals.scan(tmp_path, TODAY, lambda *_: response)
    groups = garden_proposals.group(
        [(tmp_path, {"books"}, "books", result)], {"answered"}, None
    )
    summaries, text = garden_proposals.render(
        groups, TODAY.isoformat(), tmp_path / "a b.md"
    )
    assert "2 aged 7+ days, 3 unknown age" in summaries["books"]
    assert "a%20b.md" in summaries["books"]
    assert text.index("old —") < text.index("seven —") < text.index("future —")
    assert "answered" not in text
    assert "six —" not in text
    assert "Deferred" not in text
    assert "\n## [link]" not in text
    assert r"\[link\]" in text
    assert "docs/issues" in text


def test_142_checkout_replay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sizes = {"data-engine": 125, "scans": 5, "homelab": 8, "agent-practice": 1}
    errors = {
        "data-engine": "data-engine",
        "sample-mesh": "image-generation",
        "sample-mesh-pose-joint-repair": "image-generation",
    }
    owners = {
        f"{name}-{i}": name for name, size in sizes.items() for i in range(size)
    } | errors
    repos = tuple(tmp_path / name for name in owners)
    for repo in repos:
        (repo / ".git").mkdir(parents=True)
    loaded = divisions.parse_divisions(
        {
            div: {
                "short": div,
                "repos": [
                    str(tmp_path / n) for n, owner in owners.items() if owner == div
                ],
            }
            for div in set(owners.values())
        }
    )
    alias = tmp_path / "upstream"
    monkeypatch.setattr(
        sidecars,
        "load_sidecars",
        lambda: {"copy": sidecars.Sidecar("copy", alias, repos[0])},
    )
    calls: list[str] = []

    def run(argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        assert 0 < COMMAND_TIMEOUT.get() <= 15
        name = Path(argv[argv.index("--repo") + 1]).name
        calls.append(name)
        if name in errors:
            return CommandResult(1, "", "unclosed fence")
        rows = [_row(name)]
        if name == repos[0].name:
            rows.extend(_row(f"new-{i}", "2026-12-20") for i in range(34))
        return CommandResult(0, json.dumps({"proposed_requests": rows}))

    for _ in range(2):
        scans = garden_report.scan_grouped(
            (*repos, alias),
            loaded,
            lambda repo: garden_proposals.scan(repo, TODAY, run),
        )
        groups = garden_proposals.group(scans, set(), frozenset(loaded))
        summaries, text = garden_proposals.render(
            groups, TODAY.isoformat(), tmp_path / "full.md"
        )
        assert {name: len(groups[name].items) for name in sizes} == sizes
        assert text.count("days —") == 139
        assert text.count("unclosed fence") == 3
        assert "1 unavailable (incomplete)" in summaries["data-engine"]
        assert "2 unavailable (incomplete)" in summaries["image-generation"]
        assert sorted(calls) == sorted(owners)
        calls.clear()
    assert not (divisions.state_path() / "briefs").exists()


def test_division_preview_keeps_backlog_and_age(tmp_path: Path) -> None:
    digest = tmp_path / "report.md"
    assert division_status_cli.parse_garden_file(digest, 10) == ("missing", [], True)
    digest.write_text("- first\n- second\n- Proposed backlog — books: 1 aged 7+ days\n")
    os.utime(digest, (1, 1))
    status, rows, bad = division_status_cli.parse_garden_file(digest, 10**9)
    assert bad
    assert "stale" in status
    assert rows[0].startswith("Proposed backlog")
    assert rows[1] == "first"


def test_persisted_proposals_follow_decision_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "books"
    (repo / ".git").mkdir(parents=True)
    loaded = divisions.parse_divisions({"books": {"short": "b", "repos": [str(repo)]}})
    monkeypatch.setattr(divisions, "load_divisions", lambda: loaded)
    monkeypatch.setattr(garden, "default_repos", lambda _: (repo,))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))

    def run(argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        if "ready" in argv:
            return CommandResult(0, json.dumps({"proposed_requests": [_row("book-1")]}))
        return CommandResult(0)

    def sweep() -> str:
        result = garden.run_garden(
            garden.GardenOptions(repos=(repo,)), now=1797897600, exec_fn=run
        )
        assert all("Proposed backlog" not in row for row in result.findings)
        return (result.report_path.parent / "divisions/books.md").read_text()

    assert "1 aged 7+ days" in sweep()
    question = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice",
            "Title",
            "Choose",
            repo=str(repo),
            key="intake-proposed:book-1",
            source_division="books",
            backfill=True,
        )
    )
    assert briefs.resolve_brief(question.id)
    assert "Proposed backlog" not in sweep()
    (divisions.state_path() / "briefs/agent-practice.json").write_text("{")
    assert "decision history unavailable" in sweep()
