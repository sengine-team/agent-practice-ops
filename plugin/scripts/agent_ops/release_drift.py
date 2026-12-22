"""Apply the read-only release drift check to dispatch and the nightly run."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from agent_ops import paths, release_fleet
from agent_ops import release_receipts as receipts
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Sequence

# Ledger reads and live probes fail this way; neither may stop other hosts.
_FAILURES = (OSError, ValueError, KeyError)
# Dispatch waits on this probe; the nightly run keeps the longer default.
_DISPATCH_SECONDS = 8.0


def _rows(names: Sequence[str]) -> list[JsonObject]:
    """One drift row per named host, or none before any release exists."""
    state = paths.state_dir() / "releases"
    events = receipts.snapshot(state)
    if not (commit := release_fleet.current_release(events)):
        return []
    store = release_fleet.default_store()
    rows: list[JsonObject] = []
    for name in names:
        try:
            rows += release_fleet.live_rows(
                state, store, events=events, commit=commit, names=(name,)
            )
        except _FAILURES:
            rows.append(JsonObject(host=name, verdict="unreachable", expected=commit))
    return rows


def _listed_rows(names: Sequence[str]) -> list[JsonObject]:
    """The dispatch rows for the first of ``names`` that is a release host."""
    known = receipts.profiles()
    if found := [name for name in names if name in known][:1]:
        limit = release_fleet.PROBE_SECONDS.set(_DISPATCH_SECONDS)
        try:
            return _rows(found)
        finally:
            release_fleet.PROBE_SECONDS.reset(limit)
    if receipts.snapshot(paths.state_dir() / "releases"):
        _warn(f"{names[0]} is in no release_hosts entry; drift not checked")
    return []


def dispatch_refusal(names: Sequence[str]) -> str:
    """Why the release host among ``names`` must not be offered, else ``""``."""
    try:
        why = "".join(
            f"release drift: {row['host']} is {row['verdict']}"
            for row in _listed_rows(names)
            if row["verdict"] != "current"
        )
    except _FAILURES as exc:
        why = f"release drift check failed: {exc}"
    if why:
        _warn(f"not offering {names[0]}: {why}")
    return why


def _warn(text: str) -> None:
    print(f"agent-ops: {text}", file=sys.stderr)


def nightly_alerts() -> list[tuple[str, str]]:
    """Return ``(title, summary)`` for each drifted or missing release host."""
    try:
        rows = _rows(tuple(receipts.profiles()))
    except _FAILURES as exc:
        _warn(f"release drift check failed: {exc}")
        return []
    return [
        (
            f"Release drift: {row['host']} is {row['verdict']}",
            f"Expected release {row['expected']}; live commit "
            f"{row.get('live_commit') or 'none'}. Check `agent-ops release drift`.",
        )
        for row in rows
        if row["verdict"] in ("drifted", "missing")
    ]
