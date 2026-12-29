"""Messages Garden need not count or send again, and the division notices it routes."""

from __future__ import annotations

from contextlib import suppress
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    divisions,
    garden_division_findings,
    garden_escalation_evidence,
    garden_report,
    paths,
    wake,
)
from agent_ops.commands import make_runner
from agent_ops.dispatch_worktree import load_worktrees

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_ops.commands import Runner
    from agent_ops.garden_report import GardenOptions
    from agent_ops.garden_scan import GardenScope


def _nothing_to_commit(worktree: Path, git: Runner) -> bool:
    """True for a checkout with no visible changes.

    A removed worktree needs proof, which ``obsolete_decision_receipts`` checks.
    """
    if not (worktree / ".git").exists():
        return False
    found = git(
        ["-C", str(worktree), "status", "--porcelain", "--untracked-files=normal"]
    )
    return found.returncode == 0 and not found.stdout.strip()


def obsolete_receipts(state_dir: Path) -> set[str]:
    """Cleared decision dialogs, and commit reminders with nothing left to commit.

    A reminder closes only when the dispatch is recorded ``merged`` and its
    worktree is gone or clean.
    """
    git = make_runner("git")
    merged = {
        wake.receipt_id(f"dispatch:{rec.dispatch_id}", "", f"clean:{rec.dispatch_id}")
        for rec in load_worktrees(state_dir)
        if rec.status == "merged" and _nothing_to_commit(Path(rec.worktree), git)
    }
    return wake.obsolete_decision_receipts(state_dir) | merged


class Notices:
    """Which recipient has been told about which unpushed repository."""

    def __init__(self, unpushed: Mapping[str, str | None]) -> None:
        self._path: Path = paths.state_dir() / "garden" / "unpushed-told"
        # Clones may share a row. A clean repository has none and starts over.
        self._rows: set[tuple[str | None, str]] = {
            (row, key) for key, row in unpushed.items()
        }
        clean = {key for row, key in self._rows if row is None}
        text = ""
        with suppress(FileNotFoundError):
            text = self._path.read_text(encoding="utf-8")
        # One "recipient<tab>repository" per line.
        self._told: set[str] = {
            line for line in text.splitlines() if line.partition("\t")[2] not in clean
        }
        self.record("", [])

    def untold(self, who: str, lines: Sequence[str]) -> list[str]:
        """The lines, without the unpushed rows ``who`` has already had."""
        new = {row for row, key in self._rows if f"{who}\t{key}" not in self._told}
        had = dict(self._rows).keys() - new
        return [x for x in lines if x not in had]

    def fresh(self, who: str, lines: Sequence[str]) -> set[str]:
        """The unpushed rows in ``lines`` that ``who`` has not had."""
        had = {row for row, key in self._rows if f"{who}\t{key}" in self._told}
        return {row for row, _ in self._rows if row is not None and row in lines} - had

    def record(self, who: str, lines: Sequence[str]) -> None:
        """Remember that ``who`` has had these lines."""
        self._told |= {f"{who}\t{key}" for row, key in self._rows if row in lines}
        text = "".join(f"{line}\n" for line in sorted(self._told))
        divisions.atomic_write(self._path, text)


def notify_division(
    div: divisions.Division,
    items: list[str],
    moment: float,
    report: Path,
    generation: int = 0,
) -> bool | None:
    """Queue the notice: False when that failed, None when it was queued before.

    ``generation`` makes each sent notice's key new, so the same text after a
    fall and a second rise is still sent, while a retry reuses its key.
    """
    sig = "\n".join(sorted(set(items)))
    digest = sha256(sig.encode()).hexdigest()[:12]
    key = f"garden-div:{div.name}:{generation}:{digest}"
    body = route_body(items, report)
    if wake.has_notice(div.name, body, key):
        return None
    opts = wake.WakeOptions(key=key, now=moment, pointer=True)
    res = wake.wake_agent(divisions.agent_name(div), body, division=div.name, opts=opts)
    # add_handoff starts the division's sleeping desk for the new inbox item.
    return res.outcome == "queued"


MAX_ROUTED_FINDINGS = 10


def route_body(items: list[str], report: Path) -> str:
    """Carry the findings themselves, so the lead can act without opening the digest."""
    shown = [f"- {line}" for line in items[:MAX_ROUTED_FINDINGS]]
    if len(items) > MAX_ROUTED_FINDINGS:
        shown.append(f"- ... {len(items) - MAX_ROUTED_FINDINGS:,} more in the digest")
    return "\n".join(
        [
            f"Garden: {len(items)} new finding(s) for this division:",
            *shown,
            f"Digest: {report}",
        ]
    )


def notify_divisions(
    cfg: GardenOptions,
    report_path: Path,
    scope: GardenScope,
    by_div: dict[str, list[str]],
    notices: Notices,
) -> bool:
    target_div, loaded = scope.target, scope.loaded
    # Without --notify, an explicit output (such as --escalate) routes nothing.
    explicit = cfg.output is not None and (target_div is None or not cfg.notify)
    if not loaded or explicit:
        return False
    held = wake.paused_divisions()
    targets = [target_div] if target_div is not None else list(loaded.values())
    notified = False
    for div in targets:
        if div.name in held:
            continue
        raw = (
            garden_report.scoped_findings(div, by_div, loaded)
            if target_div is not None
            else by_div.get(div.name, [])
        )
        div_report = (
            report_path
            if target_div is not None
            else paths.state_dir() / "garden" / "divisions" / f"{div.name}.md"
        )
        if tell_division(div, raw, scope=scope, report=div_report, notices=notices):
            notified = True
    return notified


def tell_division(
    div: divisions.Division,
    raw: list[str],
    *,
    scope: GardenScope,
    report: Path,
    notices: Notices,
) -> bool:
    """Queue what ``div`` has not had yet, and remember it once queued."""
    notifiable = list(filter(garden_escalation_evidence.notifiable, raw))
    observed = garden_division_findings.Observed()
    untold = notices.untold(div.name, notifiable)
    with observed.locked():
        # An unpushed row the recipient has not had is news even if seen before.
        items = observed.news(div.name, untold, notices.fresh(div.name, untold))
        if not items:
            observed.record(div.name, notifiable, told=True, now=scope.now)
            return False
        gen = observed.generation(div.name)
        sent = notify_division(div, items, scope.now, report, gen)
        if sent is not False:
            notices.record(div.name, untold)
        observed.record(div.name, notifiable, told=sent is not False, now=scope.now)
    return sent is True
