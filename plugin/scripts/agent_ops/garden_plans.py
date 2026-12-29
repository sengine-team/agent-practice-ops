"""Nightly re-verify of `implemented` plans for ``agent_ops.garden``."""

from __future__ import annotations

import time
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from agent_ops import briefs, divisions, divisions_match, garden, garden_report
from agent_ops.verification_cli import due_today, reverify, stamp_done, verify_live

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping
    from pathlib import Path

    from agent_ops.divisions import Division
    from agent_ops.garden_report import GardenOptions
    from agent_ops.verification_cli import VerifyRequest


def _same_key(old: briefs.Brief, new: briefs.Brief) -> briefs.Brief | None:
    if old.resolved is not None or (old.title, old.repo) != (new.title, new.repo):
        return None
    return replace(old, summary=new.summary, severity=new.severity)


def reverify_plans(
    repos: Iterable[Path],
    loaded: Mapping[str, Division],
    *,
    now: float,
    verify: Callable[[VerifyRequest], dict[str, object]] = verify_live,
) -> list[str]:
    """Once a day per repo, file or update one keyed blocker per non-shipped unit.

    A repo counts as done for the day only when every plan verified without
    error. Updating an open blocker does not wake the desk again.
    """
    day = datetime.fromtimestamp(now, tz=UTC).strftime("%Y-%m-%d")
    lines: list[str] = []
    for repo in due_today(repos, day):
        owner = divisions_match.resolve_division(repo, loaded).name
        with briefs.skipping_unreadable():
            lines += _verify_one(repo, owner, verify, day=day, now=now)
    return lines


def _verify_one(
    repo: Path,
    owner: str,
    verify: Callable[[VerifyRequest], dict[str, object]],
    *,
    day: str,
    now: float,
) -> list[str]:
    lines: list[str] = []
    open_titles = {(b.title, b.repo) for b in briefs.list_briefs(owner)}
    findings = reverify(repo, verify)
    for found in findings:
        notify = (found.title, str(repo)) not in open_titles
        item = briefs.BriefInput(
            owner, found.title, found.summary, "blocker", str(repo), notify=notify
        )
        brief = briefs.add_brief(item, now=now, merge_open=_same_key)
        lines.append(f"plan-verify: {found.title} ({brief.id})")
    if not any(f.verdict.startswith("error:") for f in findings):
        stamp_done([repo], day)
    return lines


def for_garden(opts: GardenOptions, *, now: float | None = None) -> list[str]:
    """Re-verify the repos this garden run scanned. The caller skips a dry run."""
    moment = time.time() if now is None else now
    loaded = divisions.load_divisions()
    _, repos = garden_report.scope_repos(
        opts.division, loaded, opts.repos, garden.default_repos(moment)
    )
    return reverify_plans(repos, loaded, now=moment)
