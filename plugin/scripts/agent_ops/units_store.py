"""Git store locations and persisted file loaders for parallel run units."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import paths
from agent_ops.gitrun import run_git
from agent_ops.runs import atomic_write, file_lock
from agent_ops.units_codec import (
    Approval,
    Units,
    number_field,
    sha_of,
    text_field,
    units_dict,
    units_from,
    units_json,
)

if TYPE_CHECKING:
    from agent_ops.jsontypes import JsonObject

UNITS_FILE, APPROVAL_FILE, DONE_FILE = "units.json", "approval.json", "done.json"
STORE = "agent-ops"  # the folder in the git common dir


def _git(cwd: Path, *args: str) -> str | None:
    found = run_git(str(cwd), *args)
    if found is None:
        return None
    return found.strip() or None


def git_toplevel(folder: Path) -> Path | None:
    """The working tree that holds ``folder``, or None outside git."""
    found = _git(folder, "rev-parse", "--show-toplevel")
    return Path(found) if found is not None else None


# One hook call is one process, so this keeps each answer for one call.
_STORES: dict[Path, Path] = {}


def store_dir(repo: Path) -> Path | None:
    """``<git common dir>/agent-ops``, or None when git can't say."""
    known = _STORES.get(repo)
    if known is not None:
        return known
    found = _git(repo, "rev-parse", "--git-common-dir")
    if found is None:
        return None
    common = Path(found)
    if not common.is_absolute():
        common = repo / common
    store = common.resolve() / STORE
    _STORES[repo] = store
    return store


def main_checkout(repo: Path) -> Path:
    """The folder that holds the repo's ``.git``; ``repo`` when git can't say,
    or when the common dir is not a ``.git`` folder (a bare repo)."""
    store = store_dir(repo)
    common = store.parent if store is not None else None
    if common is not None and common.name == ".git":
        return common.parent
    return repo


def units_dir(repo: Path, run_id: str) -> Path | None:
    """``<git common dir>/agent-ops/<run_id>``, or None when git can't say."""
    store = store_dir(repo)
    return store / run_id if store is not None else None


def units_path(repo: Path, run_id: str) -> Path | None:
    folder = units_dir(repo, run_id)
    return folder / UNITS_FILE if folder is not None else None


def approval_path(run_id: str) -> Path:
    return paths.run_dir(run_id) / APPROVAL_FILE


def done_path(run_id: str) -> Path:
    return paths.run_dir(run_id) / DONE_FILE


def load_object(path: Path) -> JsonObject | None:
    try:
        text = path.read_text()
    except (OSError, UnicodeError):
        return None
    from agent_ops.jsontypes import loads_object

    return loads_object(text)


def units_at(path: Path | None) -> Units | None:
    data = load_object(path) if path is not None else None
    if data is None:
        return None
    try:
        return units_from(data)
    except ValueError:
        return None


def load_units(repo: Path, run_id: str) -> Units | None:
    """A run's ``units.json``, or None when missing or malformed."""
    return units_at(units_path(repo, run_id))


def save_units(repo: Path, run_id: str, units: Units) -> None:
    path = units_path(repo, run_id)
    if path is None:
        raise ValueError(f"{repo} is not a git repo")
    with file_lock(path):
        atomic_write(path, units_json(units))


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def approval_exists(run_id: str) -> bool:
    """Whether anything is at the approval path, usable or not."""
    return os.path.lexists(approval_path(run_id))


# Ledger kinds that mean the run had an approval, whatever is at its path now.
APPROVED, LOST = "plan-approved", "approval-lost"


def approval_recorded(repo: Path, run_id: str) -> bool:
    """Whether the run was ever approved, by anything that outlives the file."""
    from agent_ops import ledger

    folder = units_dir(repo, run_id)
    entries = [] if folder is None else ledger.read(folder)
    return (
        approval_exists(run_id)
        or any(entry.kind in (APPROVED, LOST) for entry in entries)
        or _approval_logged(run_id)
    )


def _approval_logged(run_id: str) -> bool:
    """The event log's record, which is all that older approvals left."""
    from agent_ops.jsontypes import loads_object

    try:
        with paths.events_file().open(encoding="utf-8", errors="replace") as log:
            return any(
                (row := loads_object(line)) is not None
                and row.get("kind") == APPROVED
                and row.get("run") == run_id
                for line in log
                if run_id in line
            )
    except FileNotFoundError:
        return False
    except OSError:
        return True  # it may hold the record, so only the owner may approve


def run_started(repo: Path, run_id: str) -> bool:
    """Whether anything shows the run is past its first ``units init``."""
    from agent_ops import ledger

    folder = units_dir(repo, run_id)
    current = load_units(repo, run_id)
    return (
        approval_recorded(repo, run_id)
        or os.path.lexists(done_path(run_id))
        or (folder is not None and bool(ledger.read(folder)))
        or (folder is not None and any((folder / "claims").glob("*.json")))
        or (current is not None and any(u.status != "todo" for u in current.units))
    )


def load_approval(run_id: str) -> Approval | None:
    """The recorded approval, or None when there is none or it is unreadable."""
    data = load_object(approval_path(run_id))
    approved = data.get("units") if data is not None else None
    from agent_ops.jsontypes import JsonObject

    if data is None or not isinstance(approved, JsonObject):
        return None
    ack = data.get("skeleton_ack")
    source = _optional_str(data.get("plan_source"))
    try:
        approval = Approval(
            time=number_field(data, "time"),
            plan_sha=text_field(data, "plan_sha"),
            prompt=text_field(data, "prompt"),
            units=units_from(approved),
            units_sha=text_field(data, "units_sha"),
            skeleton_ack=None if ack is None else number_field(data, "skeleton_ack"),
            plan_source=source,
            approval_commit=_optional_str(data.get("approval_commit")) or "",
        )
    except ValueError:
        return None
    stored = hashlib.sha256(json.dumps(approved, sort_keys=True).encode()).hexdigest()
    if approval.units_sha not in (sha_of(approval.units), stored):
        return None  # an approved copy edited by hand is no approval
    if (
        source is not None
        and hashlib.sha256(source.encode(errors="surrogatepass")).hexdigest()
        != approval.plan_sha
    ):
        approval.plan_source = None
    return approval


def save_approval(run_id: str, approval: Approval) -> None:
    payload = {
        "time": approval.time,
        "plan_sha": approval.plan_sha,
        "prompt": approval.prompt,
        "units": units_dict(approval.units),
        "units_sha": approval.units_sha,
        "skeleton_ack": approval.skeleton_ack,
        "plan_source": approval.plan_source,
        "approval_commit": approval.approval_commit,
    }
    atomic_write(approval_path(run_id), json.dumps(payload, indent=1))


def load_done(run_id: str, approval: Approval | None) -> frozenset[str]:
    """The units whose approved check passed under ``units done``.

    A record counts only when the check it ran is the unit's check in the
    approved copy, so a record from an earlier plan or init never does.
    """
    data = load_object(done_path(run_id))
    if data is None or approval is None:
        return frozenset()
    checks = {unit.id: unit.check for unit in approval.units.units}
    from agent_ops.jsontypes import JsonObject

    return frozenset(
        key
        for key, value in data.items()
        if isinstance(value, JsonObject)
        and key in checks
        and value.get("check") == checks[key]
    )
