"""Dispatch merge readiness."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import briefs, clean_caches
from agent_ops.dispatch_worktree_churn import diff_paths
from agent_ops.dispatch_worktree_store import state_root, worker_reports
from agent_ops.jsontypes import is_list, loads_object

if TYPE_CHECKING:
    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree_store import DispatchWorktree, IntegrateResult


_GATE_PASS = re.compile(r"\A(?!.*gate: fail).*gate: pass", re.IGNORECASE | re.DOTALL)

_COMMIT_SHA = re.compile(r"(?i)(?<![0-9a-f])commit:\s*([0-9a-f]{40,64})(?![0-9a-f])")

_NO_REPORT = briefs.Brief("", "", "", "", "decision", 0.0, resolved=0.0)


def write_scope_error(
    rec: DispatchWorktree, target: str, oid: str, git: Runner, state_dir: Path | None
) -> str:
    """Compare both sides of renames against the original dispatch claim."""
    allowed = rec.write_paths
    if not allowed:
        # Returned offloads may have only the launch record. Older records had no claim.
        path = state_root(state_dir) / "dispatches" / f"{rec.dispatch_id}.json"
        try:
            launch = loads_object(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return ""
        except (OSError, UnicodeError) as exc:
            return f"Cannot verify declared write paths: {exc}"
        raw = launch.get("write_paths", []) if launch is not None else None
        if not is_list(raw) or not all(isinstance(p, str) and p for p in raw):
            return "Cannot verify declared write paths."
        allowed = tuple(str(p) for p in raw)
    if not allowed:
        return ""
    paths = diff_paths(rec.repo, target, oid, git)
    if paths is None:
        return "Cannot compare dispatch diff against declared write paths."
    extra = sorted(set(paths).difference(allowed))
    return f"Files outside declared --write-path scope: {extra!r}" if extra else ""


def _brief_rank(
    rec: DispatchWorktree, brief: briefs.Brief
) -> tuple[bool, bool, bool, float]:
    """Open blockers, then open decisions, then info briefs. Newest ``created`` breaks a tie.

    A resolved blocker or decision stays behind every info brief, including one filed
    by another division. It no longer ties with a gate pass.
    """
    open_hold = brief.severity != "info" and brief.resolved is None
    later_kind = brief.severity != "blocker" if open_hold else brief.severity != "info"
    return (not open_hold, later_kind, brief.division != rec.division, -brief.created)


def _deciding_brief(
    rec: DispatchWorktree, state_dir: Path | None, ignored: frozenset[str]
) -> briefs.Brief:
    """The brief that decides the merge: an open hold sorts ahead of a gate pass."""
    return min(
        (
            b
            for b in worker_reports(state_dir)
            if b.run_id == rec.dispatch_id and b.id not in ignored
        ),
        key=lambda brief: _brief_rank(rec, brief),
        default=_NO_REPORT,
    )


def gate_readiness(
    rec: DispatchWorktree,
    state_dir: Path | None,
    *,
    ignored: frozenset[str] = frozenset(),
) -> IntegrateResult | None:
    """Hold the merge until an ``info`` brief says ``gate: pass`` and no hold is open.

    An open ``decision`` or ``blocker`` brief for the run sorts first and holds it.
    """
    head = _deciding_brief(rec, state_dir, ignored)
    if head.severity == "info" and _GATE_PASS.search(f"{head.title}\n{head.summary}"):
        return None
    held = head.severity != "info" and head.resolved is None
    why = f"open {head.severity} brief" if held else "no 'gate: pass' info brief"
    return rec.result(
        "pending", f"waiting for worker gate brief ({why})", brief_id=head.id
    )


def commit_refusal(
    rec: DispatchWorktree, oid: str, state_dir: Path | None
) -> IntegrateResult | None:
    """Refuse a merge unless the deciding gate brief names ``oid`` in full.

    A short hash is not a record of the tip. The newest gate brief wins, so a
    later brief can name the tip the worker actually committed.
    """
    head = _deciding_brief(rec, state_dir, frozenset())
    text = f"{head.title}\n{head.summary}"
    if head.severity != "info" or _GATE_PASS.search(text) is None:
        return None
    recorded = _COMMIT_SHA.findall(text)
    if oid.lower() in {item.lower() for item in recorded}:
        return None
    if recorded:
        detail = (
            f"gate brief {head.id} records commit {', '.join(recorded)}"
            f" but branch tip is {oid}"
        )
    else:
        detail = f"gate brief {head.id} records no commit SHA"
    return rec.result("pending", detail, brief_id=head.id)


# Caches by name, but a person can write into them, so a removal says so.
_SHARED_FOLDERS = frozenset({".cache", "build", "coverage", "dist", "target"})
_NAMES = 5


def _shown(name: str) -> str:
    """A file name that cannot add lines, escapes or a ``gate:`` verdict."""
    return repr(name).replace(":", "\\x3a")


def _listing(names: list[str]) -> str:
    more = f" and {len(names) - _NAMES} more" if len(names) > _NAMES else ""
    return ", ".join(map(_shown, names[:_NAMES])) + more


def _shared_top(name: str) -> str:
    parts = name.split("/")
    for depth, part in enumerate(parts[:-1]):
        if part in _SHARED_FOLDERS:
            return "/".join(parts[: depth + 1]) + "/"
    return name if name.endswith(".coverage") else ""


def scan_ignored(tree: Path, git_run: Runner) -> tuple[str, str]:
    """Why removal would destroy an unsaved ignored file (else empty), and the
    shared folders whose ignored files would go with the tree."""
    if not tree.is_dir():
        return "", ""
    listed = git_run(["-C", str(tree), "ls-files", "-oi", "--exclude-standard", "-z"])
    if listed.returncode != 0:
        return (
            f"its ignored files could not be listed (git exit {listed.returncode})",
            "",
        )
    is_cache = clean_caches.checker(tree)
    unsaved, dropped = list[str](), set[str]()
    for name in filter(None, listed.stdout.split("\0")):
        if is_cache(Path(name)):
            dropped.add(_shared_top(name))
        else:
            unsaved.append(name)
    why = (
        f"removal would delete {len(unsaved)} ignored file(s), including "
        f"{_listing(unsaved)}"
        if unsaved
        else ""
    )
    return why, _listing(sorted(dropped - {""}))
