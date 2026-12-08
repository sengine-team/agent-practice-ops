"""Host-level Herdr, systemd, and WalkyTalky helpers for ``agent_runs.garden``."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_runs.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from agent_runs.commands import CommandResult

type ExecFn = Callable[[Sequence[str], Path | None], CommandResult]


def scan_herdr_agents(run: ExecFn) -> list[str]:
    """Flag live Herdr agents stuck in ``blocked`` status."""
    res = run(["herdr", "agent", "list"], None)
    if res.returncode != 0:
        return []
    parsed = loads_object(res.stdout)
    result = parsed.get("result") if parsed is not None else None
    rows = result.get("agents") if isinstance(result, JsonObject) else None
    if not is_list(rows):
        return []
    items: list[str] = []
    for row in rows:
        if not isinstance(row, JsonObject) or row.get("agent_status") != "blocked":
            continue
        label = (
            row.get("name") or row.get("display_agent") or row.get("agent") or "agent"
        )
        pane = row.get("pane_id") or "?"
        items.append(f"herdr: blocked agent {label} ({pane})")
    return items


def scan_systemd_failed(run: ExecFn) -> list[str]:
    """Flag any failed ``systemd --user`` units."""
    res = run(["systemctl", "--user", "--failed", "--no-legend", "--plain"], None)
    if res.returncode != 0:
        return []
    return [
        f"systemd: failed user unit {parts[0]}"
        for line in res.stdout.splitlines()
        if (parts := line.split())
    ]


def notify_oversee(summary: str, run: ExecFn) -> bool:
    """Send one WalkyTalky alert to the live ``oversee-runs`` session."""
    who = run(["collie", "walky", "who", "--json"], None)
    if who.returncode != 0:
        return False
    parsed = loads_object(who.stdout)
    entries = parsed.get("entries") if parsed is not None else None
    if not is_list(entries):
        return False
    for item in entries:
        if isinstance(item, JsonObject) and item.get("agent_name") == "oversee-runs":
            addr = item.get("address")
            if isinstance(addr, str) and addr:
                sent = run(
                    [
                        "collie",
                        "walky",
                        "send",
                        addr,
                        "--subject",
                        "garden-digest",
                        summary,
                    ],
                    None,
                )
                return sent.returncode == 0
    return False
