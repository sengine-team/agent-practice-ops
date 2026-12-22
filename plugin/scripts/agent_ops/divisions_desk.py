"""Say whether a Herdr pane belongs to a standing desk or a worker."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops.commands import make_runner
from agent_ops.division_identity import is_worker_workspace
from agent_ops.division_panes import pane_agent_name
from agent_ops.divisions_io import (
    OVERSEE_DIVISION,
    decode_live_agents,
    is_oversee_workspace,
    live_workspace_label,
)
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.commands import Runner

_DESK_LOOKUP_TIMEOUT_S = 1.0


def standing_desk_reason(
    environ: Mapping[str, str], herdr: Runner | None = None
) -> str:
    """Why the caller's live Herdr pane is a leader, oversee or worker pane.

    Herdr can restore a desk without its launch environment, so the pane itself
    is asked. A lookup that fails inside Herdr counts as a reason.
    """
    pane = environ.get("HERDR_PANE_ID", "").strip()
    inside = environ.get("HERDR_ENV") == "1" or environ.get("HERDR_WORKSPACE_ID")
    if not (inside or pane):
        return ""
    failed = "the Herdr desk lookup failed"
    if not pane:
        return failed
    run = herdr or make_runner("herdr", seconds=_DESK_LOOKUP_TIMEOUT_S)
    workspace = _pane_workspace(run, pane)
    label = live_workspace_label(run, workspace) if workspace else None
    agents = decode_live_agents(run(["agent", "list"]))
    if not isinstance(label, str) or agents is None:
        return failed
    name = pane_agent_name(agents, pane, workspace)
    if (
        is_oversee_workspace(label)
        or is_worker_workspace(label)
        or name in (OVERSEE_DIVISION, "oversee-runs")
        or name.startswith("ovr-")
    ):
        return f"pane {pane} in workspace {label!r} is a desk or worker pane"
    return ""


def _pane_workspace(run: Runner, pane: str) -> str:
    reply = run(["pane", "get", pane])
    node: object = loads_object(reply.stdout) if reply.returncode == 0 else None
    for key in ("result", "pane", "workspace_id"):
        node = node.get(key) if isinstance(node, JsonObject) else None
    return node if isinstance(node, str) else ""
