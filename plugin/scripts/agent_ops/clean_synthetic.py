"""Close quiet worker panes past their wait limit, filing a receipt when none came."""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from agent_ops import briefs, clean_wait, dirty_report
from agent_ops.commands import make_runner

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops.clean_hold import HoldContext, HoldVerdict
    from agent_ops.clean_idle_store import IdleEntry
    from agent_ops.commands import Runner

type IndexGit = Callable[[str], Runner]
type Queued = tuple[Dispatch, str, IdleEntry]
RECEIPT_GRACE, ORPHAN_RECEIPT_GRACE, MISSING_RECEIPT = (
    "2h",
    "45m",
    "missing completion receipt",
)
_IDENT = (
    *("-c", "user.name=agent-ops clean", "-c", "user.email=agent-ops@localhost"),
    *("-c", "commit.gpgsign=false"),
)


class Dispatch(Protocol):
    """The dispatch worktree fields a synthetic receipt names."""

    @property
    def dispatch_id(self) -> str: ...
    @property
    def worktree(self) -> str: ...
    @property
    def branch(self) -> str: ...
    @property
    def division(self) -> str: ...


def _index_git(index: str) -> Runner:
    return make_runner("git", env={"GIT_INDEX_FILE": index})


def _commit(hold: HoldContext, wt: str, tree: str, parents: list[str], msg: str) -> str:
    ps = [x for p in parents for x in ("-p", p)]
    made = hold.git([*_IDENT, "-C", wt, "commit-tree", tree, *ps, "-m", msg])
    return made.stdout.strip() if made.returncode == 0 else ""


def _snapshot_trees(hold: HoldContext, wt: str) -> tuple[str, str]:
    """Return ``(index tree, worktree tree)`` from a copy of the real index."""
    idx = hold.git(
        ["-C", wt, "rev-parse", "--path-format=absolute", "--git-path", "index"]
    )
    if idx.returncode != 0:
        return "", ""
    with tempfile.TemporaryDirectory(prefix="ao-wip-") as tmp:
        copy = Path(tmp) / "index"
        try:
            _ = shutil.copyfile(idx.stdout.strip(), copy)
        except OSError:
            return "", ""
        ig = (hold.index_git or _index_git)(str(copy))
        staged = ig(["-C", wt, "write-tree"])
        added = ig(["-C", wt, "add", "-A"])
        full = ig(["-C", wt, "write-tree"])
    ok = all(r.returncode == 0 for r in (staged, added, full))
    return (staged.stdout.strip(), full.stdout.strip()) if ok else ("", "")


def archive_wip(hold: HoldContext, worktree: str, did: str) -> str:
    """Snapshot staged and unstaged work under ``refs/archive/dispatch/<did>/``.

    ``index`` holds exactly the staged bytes and ``wip`` the worktree bytes on top of
    them. A copy of the index is used, so the worktree, its index and its branch are
    untouched. Returns the ref prefix, or empty on failure.
    """
    head = hold.git(["-C", worktree, "rev-parse", "--verify", "HEAD"])
    staged, full = _snapshot_trees(hold, worktree) if head.returncode == 0 else ("", "")
    if not (staged and full):
        return ""
    msg = f"agent-ops clean: %s of {did} (no completion receipt)"
    i_sha = _commit(hold, worktree, staged, [head.stdout.strip()], msg % "staged work")
    w_sha = i_sha and _commit(hold, worktree, full, [i_sha], msg % "worktree")
    pfx = f"refs/archive/dispatch/{did}"
    refs = ((f"{pfx}/index", i_sha), (f"{pfx}/wip", w_sha)) if w_sha else ()
    ok = [
        hold.git(["-C", worktree, "update-ref", r, v]).returncode == 0 for r, v in refs
    ]
    return pfx if ok and all(ok) else ""


def _is_dirty(hold: HoldContext, wt: str) -> bool:
    st = hold.git(["-C", wt, "status", "--porcelain", "--untracked-files=normal"])
    return st.returncode != 0 or bool(dirty_report.no_pycache(st.stdout).strip())


def _archive(hold: HoldContext, rec: Dispatch, pid: str) -> tuple[str, str]:
    """Archive WIP before closing; return ``(what was saved, error)``."""
    if not _is_dirty(hold, rec.worktree):
        return "The worktree had no uncommitted work.", ""
    pfx = archive_wip(hold, rec.worktree, rec.dispatch_id)
    if not pfx:
        return "", f"{pid}: could not archive uncommitted work in {rec.worktree}"
    return (
        f"Staged work archived at {pfx}/index and the full worktree at {pfx}/wip; "
        "the worktree still holds it."
    ), ""


def file_receipt(hold: HoldContext, pid: str, *, retained: bool = False) -> str:
    """File the queued ``blocker`` receipt for a quiet pane; return its ID."""
    rec, wip, _ = hold.receipts.pop(pid)
    did = rec.dispatch_id
    action = "kept open" if retained else "closed"
    summary = (
        f"Worker pane {pid} for dispatch {did} finished and stayed quiet past "
        f"{RECEIPT_GRACE} without a completion brief, so agent-ops clean {action} the "
        f"pane and filed this receipt. No gate result was reported. Branch "
        f"{rec.branch}, worktree {rec.worktree}. {wip} Review the branch, then "
        "redispatch, merge after verifying, or discard it, and resolve this brief."
    )
    title = f"clean: no completion receipt from {did}"
    item = briefs.BriefInput(rec.division, title, summary, "blocker", run_id=did)
    filed: list[str] = []

    def file() -> None:
        brief = briefs.add_brief(item, state_dir=hold.state_dir, reuse_open=True)
        _ = briefs.wake_brief(brief, state_dir=hold.state_dir)
        filed.append(brief.id)

    _ = briefs.file_or_escalate(rec.division, title, file, summary)
    return filed[0] if filed else "filed with oversee"


def after_close(hold: HoldContext, pid: str, reason: str) -> str:
    """Close reason for a pane that just closed, filing its queued receipt first."""
    if pid not in hold.receipts:
        return reason
    return reason.replace(
        "synthetic receipt after close", f"synthetic receipt {file_receipt(hold, pid)}"
    )


def retry_entry(hold: HoldContext, pid: str) -> IdleEntry | None:
    """Keep the quiet clock of a pane whose close failed after its receipt queued."""
    queued = hold.receipts.pop(pid, None)
    return queued[2] if queued else None


def _receipt_verdict(
    hold: HoldContext, rec: Dispatch, pid: str, entry: IdleEntry
) -> HoldVerdict:
    from agent_ops.clean_hold import HoldVerdict

    wip, err = ("", "") if hold.dry_run else _archive(hold, rec, pid)
    if err:
        return HoldVerdict(True, MISSING_RECEIPT, error=err)
    hold.filed.add(rec.dispatch_id)
    hold.receipts[pid] = (rec, wip, entry)
    note = f"{MISSING_RECEIPT} past {RECEIPT_GRACE}; synthetic receipt after close"
    return HoldVerdict(False, MISSING_RECEIPT, expired=(note, ""))


def expire(
    hold: HoldContext, rec: Dispatch | None, pid: str, entry: IdleEntry, reason: str
) -> HoldVerdict | None:
    """Verdict for a held pane past its limit: a missing receipt or a long wait."""
    from agent_ops.clean_hold import HoldVerdict

    if reason == MISSING_RECEIPT:
        # The remote dirty probe only covers recognizable worktree paths.
        # Keep missing-receipt panes until the remote worker reports completion.
        if entry.pane_id != pid:
            return None
        if rec is not None and entry.quiet_since <= hold.receipt_cutoff:
            return _receipt_verdict(hold, rec, pid, entry)
        if rec is None and entry.quiet_since <= hold.orphan_receipt_cutoff:
            note = f"{MISSING_RECEIPT} past {ORPHAN_RECEIPT_GRACE}"
            return HoldVerdict(False, MISSING_RECEIPT, expired=(note, ""))
    if reason.startswith(clean_wait.WAITING) and entry.since <= hold.wait_cutoff:
        note = f"{reason}; held past the {clean_wait.WAIT_EXPIRY} limit"
        return HoldVerdict(False, reason, expired=(note, rec.division if rec else ""))
    return None
