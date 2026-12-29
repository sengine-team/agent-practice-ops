"""Check who decided and who reviewed, from briefs and dispatch launch records."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import briefs
from agent_ops.hook_change_files import HookChangeError
from agent_ops.jsontypes import loads_object

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_ops.hook_change_judge import Change
    from agent_ops.jsontypes import JsonObject

_MAX_AGE = 24 * 60 * 60


def launch(dispatch: str, state: Path, repo: str, mode: str) -> JsonObject:
    """The launch record of a ``mode`` dispatch for ``repo``."""
    if not dispatch.startswith("d-") or "/" in dispatch:
        raise HookChangeError(f"{dispatch or '(none)'} is not a dispatch")
    path = state / "dispatches" / f"{dispatch}.json"
    row = loads_object(path.read_text(encoding="utf-8"))
    if (
        row is None
        or row.get("dispatch_id") != dispatch
        or row.get("repo") != repo
        or row.get("mode") != mode
        or not row.get("pane")
    ):
        raise HookChangeError(f"{dispatch} is not a recorded {mode} dispatch of {repo}")
    return row


def require_launched_for(reviewer: JsonObject, tip: str) -> None:
    """Refuse a review dispatch whose task does not name this exact commit."""
    if f"hook-change-review:{tip}" not in str(reviewer.get("task", "")).split():
        raise HookChangeError(
            f"the review dispatch was not launched to review {tip}; its task needs "
            f"hook-change-review:{tip}"
        )


def file_verdict(
    change: Change,
    division: str,
    reviewer: str,
    *,
    verdict: str,
    weakens: Sequence[str],
) -> str:
    """File the review brief, recording the dispatch that filed it."""
    item = briefs.BriefInput(
        division,
        f"Hook change review: {verdict}",
        "\n".join([f"hook-change-review: {verdict} {change.tip}", *weakens]),
        "info",
        repo=change.repo,
        run_id=reviewer,
        filed_by=reviewer,
    )
    return briefs.add_brief(item).id


@dataclass(frozen=True)
class Review:
    """Who reviewed and granted, from the two briefs and the launch records."""

    reviewer: str
    reviewer_pane: str


def _named(
    change: Change, pair: tuple[str, str], state: Path
) -> tuple[briefs.Brief, briefs.Brief]:
    rows = briefs.list_briefs(
        include_resolved=True, include_archived=True, state_dir=state
    )
    reject = f"hook-change-review: reject {change.tip}"
    if any(reject in b.summary.splitlines() and b.repo == change.repo for b in rows):
        raise HookChangeError("a review rejected this commit")
    found = {b.id: b for b in rows}
    decision, expert = found.get(pair[0]), found.get(pair[1])
    if decision is None or expert is None:
        raise HookChangeError("a named brief does not exist")
    return decision, expert


def _check_brief(
    brief: briefs.Brief, severity: str, repo: str, lines: Sequence[str]
) -> None:
    have = brief.summary.splitlines()
    if brief.severity != severity or brief.repo != repo:
        raise HookChangeError(f"{brief.id} must be a {severity} brief for the repo")
    if missing := [text for text in lines if text not in have]:
        raise HookChangeError(f"{brief.id} lacks the line {missing[0]}")
    if time.time() - brief.created > _MAX_AGE:
        raise HookChangeError(f"{brief.id} is more than 24 hours old")


def check_review(
    change: Change,
    division: str,
    pair: tuple[str, str],
    *,
    weakens: Sequence[str],
    state: Path,
) -> Review:
    """Check the decision and expert briefs against the launch records."""
    decision, expert = _named(change, pair, state)
    approve = f"hook-change-review: approve {change.tip}"
    _check_brief(decision, "decision", change.repo, (change.grant_line, *weakens))
    _check_brief(expert, "info", change.repo, (approve, *weakens))
    if decision.division != division:
        raise HookChangeError(f"{decision.id} is not from division {division}")
    author = launch(change.dispatch, state, change.repo, "build")
    reviewer = launch(expert.run_id, state, change.repo, "review")
    if expert.filed_by != expert.run_id:
        raise HookChangeError(f"{expert.id} was not filed by the review dispatch")
    if expert.entries:
        raise HookChangeError(f"{expert.id} was refiled; file a new review")
    require_launched_for(reviewer, change.tip)
    if expert.run_id == change.dispatch or reviewer.get("pane") == author.get("pane"):
        raise HookChangeError("the expert is the author")
    if decision.run_id in {change.dispatch, expert.run_id}:
        raise HookChangeError("the decision brief is from the author or the expert")
    return Review(expert.run_id, str(reviewer["pane"]))
