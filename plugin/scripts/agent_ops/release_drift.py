"""Apply the read-only release drift check to dispatch and the nightly run."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from agent_ops import paths, release_inspect
from agent_ops import release_receipts as receipts
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Sequence

# Ledger reads and live probes fail this way; neither may stop other hosts.
_FAILURES = (OSError, ValueError, KeyError)


def _rows(names: Sequence[str]) -> list[JsonObject]:
    """One drift row per named host, or none before any release exists."""
    state = paths.state_dir() / "releases"
    events = receipts.snapshot(state)
    if not (commit := release_inspect.current_release(events)):
        return []
    store = release_inspect.default_store()
    rows: list[JsonObject] = []
    for name in names:
        try:
            rows += release_inspect.live_rows(
                state, store, events=events, commit=commit, names=(name,)
            )
        except _FAILURES:
            rows.append(JsonObject(host=name, verdict="unreachable", expected=commit))
    return rows


def dispatch_refusal(names: Sequence[str]) -> str:
    """Why the release host among ``names`` must not be offered, else ``""``."""
    try:
        known = receipts.profiles()
        found = [name for name in names if name in known][:1]
        rows = _rows(found) if found else []
    except _FAILURES as exc:
        rows = []
        why = f"release drift check failed: {exc}"
    else:
        why = "".join(
            f"release drift: {row['host']} is {row['verdict']}"
            for row in rows
            if row["verdict"] != "current"
        )
    if why:
        print(f"agent-ops: not offering {names[0]}: {why}", file=sys.stderr)
    return why


def nightly_alerts() -> list[tuple[str, str]]:
    """Return ``(title, summary)`` for each drifted or missing release host."""
    try:
        rows = _rows(tuple(receipts.profiles()))
    except _FAILURES as exc:
        print(f"agent-ops: release drift check failed: {exc}", file=sys.stderr)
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
