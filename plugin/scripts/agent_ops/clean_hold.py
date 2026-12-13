"""Keep active worker panes open while they have running work or lack a receipt."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import clean_receipt, divisions, interactive_store, wake

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops import dispatch_worktree
    from agent_ops.commands import Runner

DEFAULT_NUDGE_GRACE = "30m"
_NUDGED_FILE = "clean-held.json"
_FOOTER_LINES = 12
_BACKGROUND_RE = re.compile(
    r"\b[1-9]\d* (?:shells?|monitors?|local agents?)"
    r"(?=\s*(?:·|\||$|still running\b|running\b))"
    r"|\b[1-9]\d* background (?:tasks?|terminals?|agents?|jobs?|shells?|processes)\b"
    r"|\bwaiting for [1-9]\d* background\b",
    re.IGNORECASE | re.MULTILINE,
)


@dataclass(frozen=True)
class HoldContext:
    """Runners, prompt history, and nudge cutoff for one ``clean`` sweep."""

    herdr: Runner
    git: Runner
    nudged: Mapping[str, str]
    nudge_cutoff: float
    dry_run: bool
    state_dir: Path
    briefed: frozenset[str] = frozenset()


def shows_background_work(visible: str) -> bool:
    """True when a pane's last visible footer lines report a running background task."""
    lines = [line for line in visible.splitlines() if line.strip()]
    return _BACKGROUND_RE.search("\n".join(lines[-_FOOTER_LINES:])) is not None


def pane_shows_background_work(herdr: Runner, pane_id: str) -> bool:
    """Read the pane's visible screen and check its footer for background work."""
    res = herdr(["agent", "read", pane_id, "--source", "visible"])
    return res.returncode == 0 and shows_background_work(res.stdout)


def has_unsaved_work(git: Runner, record: dispatch_worktree.DispatchWorktree) -> bool:
    """True when the worktree has uncommitted changes."""
    return clean_receipt.worktree_is_dirty(git, record.worktree)


def nudge_message(record: dispatch_worktree.DispatchWorktree) -> str:
    """One-line prompt asking an idle worker to commit or file a brief."""
    return (
        f"agent-ops clean: this pane has been idle with uncommitted changes in {record.worktree}. "
        f"Commit and verify your work, then file a brief with `agent-ops brief add --division {record.division} "
        f'--run {record.dispatch_id} --severity info --title "<short>" --summary "<gate result>"`. Use `blocker` if work is blocked.'
    )


def send_nudge(
    hold: HoldContext, pane_id: str, record: dispatch_worktree.DispatchWorktree
) -> str:
    """Queue one durable worker nudge; empty string on success, else the error."""
    opts = wake.WakeOptions(key=f"clean:{record.dispatch_id}", state_dir=hold.state_dir)
    res = wake.wake_agent(
        f"worker-{record.dispatch_id}",
        nudge_message(record),
        division=f"dispatch:{record.dispatch_id}",
        opts=opts,
    )
    return (
        ""
        if res.outcome == "queued"
        else f"{pane_id}: nudge failed: {res.detail or res.outcome}"
    )


@dataclass(frozen=True)
class HoldVerdict:
    """Whether to keep a pane open, why, and the dispatch it was prompted about."""

    held: bool
    reason: str = ""
    prompted_for: str = ""
    prompted_now: bool = False
    error: str = ""


def _has_live_work(herdr: Runner, pane_id: str) -> bool:
    return pane_shows_background_work(
        herdr, pane_id
    ) or clean_receipt.pane_has_live_children(herdr, pane_id)


def _active_worktree_hold(
    hold: HoldContext, record: dispatch_worktree.DispatchWorktree, pane_id: str
) -> tuple[str, dispatch_worktree.DispatchWorktree | None]:
    if _has_live_work(hold.herdr, pane_id):
        return "live background task or child process", None
    if record.dispatch_id not in hold.briefed:
        unsaved = record if has_unsaved_work(hold.git, record) else None
        return "missing completion receipt", unsaved
    return "", None


def _hold_reason(
    hold: HoldContext,
    record: dispatch_worktree.DispatchWorktree | None,
    pane_id: str,
    dispatch_id: str = "",
) -> tuple[str, dispatch_worktree.DispatchWorktree | None]:
    """Return ``(reason, record)``; ``record`` is set only for unsaved dispatch work."""
    if record is not None:
        if record.status != "active" or not Path(record.worktree).is_dir():
            return "", None
        return _active_worktree_hold(hold, record, pane_id)
    if _has_live_work(hold.herdr, pane_id):
        return "live background task or child process", None
    missing = bool(dispatch_id and dispatch_id not in hold.briefed)
    return ("missing completion receipt" if missing else ""), None


def judge(
    hold: HoldContext,
    record: dispatch_worktree.DispatchWorktree | None,
    pane_id: str,
    since: float,
    dispatch_id: str = "",
) -> HoldVerdict:
    """Decide whether a live worker pane stays open; dirty briefed panes close."""
    reason, unsaved = _hold_reason(hold, record, pane_id, dispatch_id)
    if unsaved is None:
        return HoldVerdict(held=bool(reason), reason=reason)
    did = unsaved.dispatch_id
    if hold.nudged.get(pane_id) == did:
        return HoldVerdict(held=True, reason=reason, prompted_for=did)
    if since > hold.nudge_cutoff or hold.dry_run:
        return HoldVerdict(held=True, reason=reason)
    err = send_nudge(hold, pane_id, unsaved)
    return HoldVerdict(True, reason, "" if err else did, not err, err)


@dataclass
class HoldTally:
    """Panes held and prompted during one sweep, and prompt records to keep."""

    held: list[str] = field(default_factory=list)
    reasons: dict[str, str] = field(default_factory=dict)
    prompted: list[str] = field(default_factory=list)
    prompted_for: dict[str, str] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    def hold_pane(self, pane_id: str, reason: str) -> None:
        """Record a pane skipped without running dispatch-nudge logic."""
        self.held.append(pane_id)
        self.reasons[pane_id] = reason

    def add(self, pane_id: str, verdict: HoldVerdict) -> bool:
        """Record ``verdict`` for ``pane_id``; return whether the pane is held."""
        if verdict.error:
            self.errors.append(verdict.error)
        if verdict.prompted_for:
            self.prompted_for[pane_id] = verdict.prompted_for
        if verdict.prompted_now:
            self.prompted.append(pane_id)
        if verdict.held:
            self.hold_pane(pane_id, verdict.reason or "held")
        return verdict.held

    def save(self, state_dir: Path, prev: Mapping[str, str], live: set[str]) -> None:
        """Persist prompt records for panes that still exist, when they changed."""
        merged = {**{p: d for p, d in prev.items() if p in live}, **self.prompted_for}
        if merged != prev:
            save_nudged(state_dir, merged)


def load_nudged(state_dir: Path) -> dict[str, str]:
    """Read ``{pane_id: dispatch_id}`` for workers already prompted once."""
    f = interactive_store.str_field
    return {
        p: d
        for r in divisions.read_json_list(state_dir / _NUDGED_FILE)
        if (p := f(r, "pane_id")) and (d := f(r, "dispatch_id"))
    }


def save_nudged(state_dir: Path, nudged: Mapping[str, str]) -> None:
    """Atomically persist prompted worker panes under a file lock."""
    target = state_dir / _NUDGED_FILE
    payload = [{"pane_id": p, "dispatch_id": d} for p, d in sorted(nudged.items())]
    with divisions.file_lock(target):
        divisions.write_json_list(target, payload)
