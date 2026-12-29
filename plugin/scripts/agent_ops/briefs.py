"""Deterministic per-division brief store rolled up by ``agent-ops garden``."""

from __future__ import annotations

import hashlib
import logging
import subprocess
import time
from collections import Counter
from contextlib import contextmanager
from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.brief_records import SEVERITIES as SEVERITIES
from agent_ops.brief_records import Brief as Brief
from agent_ops.brief_records import BriefInput as BriefInput
from agent_ops.brief_records import Severity as Severity
from agent_ops.brief_records import WorkEvidence as WorkEvidence
from agent_ops.brief_records import brief_from_json as brief_from_json
from agent_ops.brief_records import parse_severity as parse_severity
from agent_ops.brief_records import stop_summary
from agent_ops.divisions import file_lock as file_lock
from agent_ops.divisions import find_division as find_division
from agent_ops.divisions import load_divisions as load_divisions
from agent_ops.divisions_match import descendant_names
from agent_ops.sidecars import (
    readonly_dispatch_reason as readonly_dispatch_reason,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Mapping
    from pathlib import Path

    from agent_ops.divisions import Division


from agent_ops.brief_evidence import archived_briefs as archived_briefs
from agent_ops.brief_evidence import canonical_handoffs as canonical_handoffs
from agent_ops.brief_evidence import pending_handoff as pending_handoff
from agent_ops.brief_evidence import unreadable_archives as unreadable_archives
from agent_ops.brief_evidence import work_evidence as work_evidence
from agent_ops.brief_store import add_brief as add_brief
from agent_ops.brief_store import briefs_dir as briefs_dir
from agent_ops.brief_store import division_file as _division_file
from agent_ops.brief_store import list_briefs as list_briefs
from agent_ops.brief_store import read_briefs_for_write as _read_briefs
from agent_ops.brief_store import save_briefs as _save_briefs
from agent_ops.brief_store import wake_brief as wake_brief

log = logging.getLogger(__name__)


def report_unreadable(exc: divisions.StateReadError) -> None:
    """Keep one open blocker per state file that was left unchanged.

    Call it outside every brief file lock: it takes the oversee queue's lock.
    """
    log.error("%s", exc)
    title = f"Unreadable state file {exc.path.parent.name}/{exc.path.name}"
    message = (
        f"{exc} Repair the file from its contents or a backup. Move it aside only "
        "if it cannot be repaired, because that discards every record in it."
    )
    item = BriefInput(divisions.OVERSEE_DIVISION, title, message, "blocker")
    try:
        if not any(b.title == title for b in list_briefs(divisions.OVERSEE_DIVISION)):
            _ = add_brief(item)
    except (divisions.StateReadError, OSError, ValueError) as failed:
        log.error("Could not file a blocker brief: %s", failed)
        alert_once(exc.path, f"{title}. {message}")


StateReadError = divisions.StateReadError


def alert_once(damaged: Path, message: str, key: str = "") -> None:
    """Show a desktop alert once for one damage, so a tick does not repeat it.

    For when the brief store itself cannot be used. The damage is remembered by
    the file's path and modification time; a file with no readable time is
    alerted once until it has one.
    """
    try:
        stamp = str(damaged.lstat().st_mtime_ns)
    except OSError:
        stamp = "unknown"
    name = hashlib.sha256(f"{damaged}|{key}".encode(errors="surrogatepass")).hexdigest()
    marker = divisions.state_path() / "alerts" / name[:16]
    try:
        if marker.read_text(encoding="utf-8") == stamp:
            return
    except (OSError, UnicodeError):
        pass  # not alerted yet, or the marker cannot say
    try:
        _ = subprocess.run(["notify-send", "agent-ops", message], check=True, timeout=5)
        marker.parent.mkdir(parents=True, exist_ok=True)
        divisions.atomic_write(marker, stamp)
    except (OSError, subprocess.SubprocessError) as exc:
        log.error("Could not alert the operator: %s", exc)


@contextmanager
def skipping_unreadable() -> Generator[None]:
    """Skip one item of a sweep whose state file cannot be read, and report it."""
    try:
        yield
    except divisions.StateReadError as exc:
        report_unreadable(exc)


def require_readable(division: str, state_dir: Path | None = None) -> None:
    """Raise before an action starts if it could not file its brief afterwards."""
    _ = _read_briefs(_division_file(division, state_dir))


def file_or_escalate(
    division: str, title: str, file: Callable[[], object], summary: str
) -> bool:
    """File a brief about work already done, or hand it to oversee if its queue is bad.

    False means neither queue has it.
    """
    try:
        _ = file()
    except divisions.StateReadError as exc:
        report_unreadable(exc)
        note = BriefInput(
            divisions.OVERSEE_DIVISION, title, f"[{division}] {summary}", "blocker"
        )
        try:
            _ = add_brief(note, reuse_open=True)
        except (divisions.StateReadError, OSError, ValueError):
            alert_once(exc.path, f"{title}. {summary}", title)
            return False
    return True


def find_info_brief(key: str, division: str | None) -> Brief | None:
    found = list_briefs(division, include_resolved=True)
    return next((b for b in found if (b.id, b.severity) == (key, "info")), None)


def auto_brief_on_stop(
    environ: Mapping[str, str], *, now: float | None = None
) -> Brief | None:
    """File an idempotent notice when a dispatch ends a turn without a result."""
    dispatch_id = environ.get("AGENT_OPS_DISPATCH_ID", "").strip()
    division = (
        environ.get("AGENT_OPS_DIVISION", "").strip()
        or environ.get("AGENT_RUNS_DIVISION", "").strip()
    )
    if not dispatch_id or not division:
        return None
    target = _division_file(division)
    with divisions.file_lock(target):
        existing = _read_briefs(target)
        if any(b.run_id == dispatch_id for b in existing):
            return None
        moment = time.time() if now is None else now
        repo = environ.get("AGENT_OPS_REPO", "").strip()
        created = Brief(
            id=divisions.make_id("b", moment),
            division=division,
            title=f"Dispatched worker ended a turn ({repo or dispatch_id})",
            summary=stop_summary(dispatch_id),
            severity="info",
            created=moment,
            repo=repo,
            run_id=dispatch_id,
        )
        _save_briefs(target, (*existing, created))
    return created


def resolve_brief(
    brief_id: str,
    *,
    now: float | None = None,
    state_dir: Path | None = None,
    merged_into: str | None = None,
) -> Brief | None:
    """Mark ``brief_id`` resolved in its division store and return it."""
    folder = briefs_dir(state_dir)
    moment = time.time() if now is None else now
    bad: divisions.StateReadError | None = None
    for path in sorted(folder.glob("*.json")):
        with divisions.file_lock(path):
            try:
                items = _read_briefs(path)
            except divisions.StateReadError as exc:
                bad = exc
                continue
            for idx, brief in enumerate(items):
                if brief.id != brief_id:
                    continue
                updated = (
                    replace(brief, resolved=moment, merged_into=merged_into)
                    if merged_into is not None
                    else replace(brief, resolved=moment)
                )
                items[idx] = updated
                _save_briefs(path, items)
                return updated
    if bad is not None:
        raise bad
    return None


def work_counter(
    loaded: Mapping[str, Division], state_dir: Path | None = None
) -> Callable[[str], dict[str, object]]:
    evidence = work_evidence(state_dir)
    ledger = list_briefs(include_resolved=True, state_dir=state_dir)

    def counts(name: str) -> dict[str, object]:
        scope = set(descendant_names(name, loaded))
        items = {b.id: evidence.classify(b) for b in ledger if b.division in scope}
        pending = {hid for div, hid in evidence.handoffs if div in scope}
        totals = Counter(items.values())
        return {
            "open_briefs": totals["open"],
            "review_briefs": totals["review"],
            "linked_briefs": totals["linked"],
            "unfinished_handoffs": len(pending),
            "open_work": totals["open"] + len(pending),
            "incomplete": evidence.incomplete,
        }

    return counts


def merged_dispatches(state_dir: Path | None = None) -> dict[tuple[str, str], str]:
    """A duplicate dispatch, even a repeated success, needs individual review."""
    found: dict[str, tuple[str, str, str] | None] = {}
    ledger = briefs_dir(state_dir).parent / "dispatch-worktrees.json"
    for row in divisions.read_json_list(ledger):
        did = row.get("dispatch_id")
        division, repo = row.get("division"), row.get("repo")
        if not isinstance(did, str) or not did:
            continue
        if (
            did in found
            or row.get("status") != "merged"
            or not isinstance(division, str)
            or not isinstance(repo, str)
        ):
            found[did] = None
        else:
            found[did] = (division, did, repo)
    return {(item[0], item[1]): item[2] for item in found.values() if item is not None}
