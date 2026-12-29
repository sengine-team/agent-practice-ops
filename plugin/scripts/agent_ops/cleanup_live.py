"""Live Herdr pane/agent and active run/dispatch discovery for cleanup."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import cleanup_events, cleanup_state
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops import dispatch_worktree
    from agent_ops.commands import Runner

_LAUNCH_GRACE_SECS = 120.0


@dataclass(frozen=True)
class HerdrSnapshot:
    """Pre-fetched Herdr pane and agent rows shared across clean and cleanup."""

    panes: Sequence[JsonObject] | None
    agents: Sequence[JsonObject] | None


@dataclass(frozen=True)
class LiveHerdr:
    """Live pane cwds, pane IDs, and agent names reported by Herdr."""

    cwds: tuple[Path, ...]
    pane_ids: frozenset[str]
    agents: frozenset[str]


def _str_val(row: JsonObject, key: str) -> str:
    val = row.get(key)
    return val.strip() if isinstance(val, str) else ""


def _safe_resolve(raw: str) -> Path | None:
    try:
        return Path(raw).resolve()
    except OSError:
        return None


def _herdr_list(
    herdr: Runner, args: Sequence[str], key: str
) -> list[JsonObject] | None:
    try:
        res = herdr(args)
    except OSError:
        return None
    if res.returncode != 0:
        return None
    parsed = loads_object(res.stdout)
    result = parsed.get("result") if parsed is not None else None
    rows = result.get(key) if isinstance(result, JsonObject) else None
    return (
        [row for row in rows if isinstance(row, JsonObject)] if is_list(rows) else None
    )


def live_herdr_from_rows(
    panes: Sequence[JsonObject] | None,
    agents: Sequence[JsonObject] | None,
    closed_panes: frozenset[str],
) -> LiveHerdr | None:
    """Build live pane/agent sets from pre-fetched Herdr rows, or None if unavailable."""
    if panes is None or agents is None:
        return None
    rows = [r for r in (*panes, *agents) if _str_val(r, "pane_id") not in closed_panes]
    pane_ids = frozenset(pid for r in rows if (pid := _str_val(r, "pane_id")))
    names = frozenset(who for r in rows if (who := _str_val(r, "name")))
    cwds = tuple(
        dict.fromkeys(
            resolved
            for r in rows
            for key in ("cwd", "foreground_cwd")
            if (raw := _str_val(r, key))
            and (resolved := _safe_resolve(raw)) is not None
        )
    )
    return LiveHerdr(cwds, pane_ids, names)


def live_herdr(herdr: Runner, closed_panes: frozenset[str]) -> LiveHerdr | None:
    """Query Herdr for live panes and agents, excluding panes closed this sweep."""
    panes = _herdr_list(herdr, ("pane", "list"), "panes")
    agents = _herdr_list(herdr, ("agent", "list"), "agents")
    return live_herdr_from_rows(panes, agents, closed_panes)


def load_dispatch_launches(
    state_dir: Path, allowed_machines: frozenset[str] | None = None
) -> tuple[dict[str, str], dict[str, str]]:
    """Map pane IDs and agent names from ``dispatches/*.json`` to dispatch IDs.

    With ``allowed_machines``, only records whose ``machine`` is in it map panes.
    """
    by_pane: dict[str, str] = {}
    by_agent: dict[str, str] = {}
    for path in sorted((state_dir / "dispatches").glob("*.json")):
        try:
            row = loads_object(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError):
            continue
        if row is None or not (did := _str_val(row, "dispatch_id")):
            continue
        allowed = (
            allowed_machines is None or _str_val(row, "machine") in allowed_machines
        )
        if allowed and (pane := _str_val(row, "pane")):
            by_pane[pane] = did
        if agent := _str_val(row, "agent"):
            by_agent[agent] = did
    return by_pane, by_agent


def live_run_ids(state: Path) -> frozenset[str]:
    """Return run directory names whose ``run.json`` is missing or still active."""
    folder = state / "runs"
    if not folder.is_dir():
        return frozenset()
    return frozenset(
        entry.name
        for entry in folder.iterdir()
        if entry.is_dir()
        and not entry.is_symlink()
        and cleanup_state.run_is_live(entry)
    )


def active_dispatch_ids(
    records: Sequence[dispatch_worktree.DispatchWorktree],
    state: Path,
    live: LiveHerdr,
    moment: float,
    *,
    superseded_merged_ids: frozenset[str] = frozenset(),
) -> frozenset[str]:
    """Return dispatch IDs with an open brief, live pane or agent, or launch grace.

    ``live`` must be read before this call reads the briefs. A pane-only close
    needs an open brief, so a pane missing from ``live`` still finds its brief here.
    """
    by_pane, _ = load_dispatch_launches(state)
    keep = {did for pane, did in by_pane.items() if pane in live.pane_ids}
    briefed = cleanup_events.waiting_dispatch_ids(state) - superseded_merged_ids
    return briefed | frozenset(
        rec.dispatch_id
        for rec in records
        if rec.status in ("active", "conflict")
        and (
            (rec.agent and rec.agent in live.agents)
            or rec.dispatch_id in keep
            or (moment - rec.created_at) < _LAUNCH_GRACE_SECS
        )
    )
