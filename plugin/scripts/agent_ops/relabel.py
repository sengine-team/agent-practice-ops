"""Execute, format, and expose ``agent-ops relabel`` for managed Herdr tabs."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING

from agent_ops import divisions, interactive
from agent_ops.commands import CommandResult, Runner, make_runner
from agent_ops.jsontypes import JsonObject, is_list, loads_object
from agent_ops.relabel_plan import (
    HerdrSnapshot as HerdrSnapshot,
)
from agent_ops.relabel_plan import (
    RelabelChange as RelabelChange,
)
from agent_ops.relabel_plan import (
    plan_relabel as plan_relabel,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence
    from pathlib import Path


@dataclass(frozen=True)
class RelabelResult:
    changes: tuple[RelabelChange, ...] = ()
    applied: bool = False
    errors: tuple[str, ...] = ()


def _rows(herdr: Runner, args: Sequence[str], key: str) -> list[JsonObject]:
    res = herdr(args)
    parsed = loads_object(res.stdout) if res.returncode == 0 else None
    result = parsed.get("result") if parsed is not None else None
    items = result.get(key) if isinstance(result, JsonObject) else None
    return [r for r in items if isinstance(r, JsonObject)] if is_list(items) else []


def _bind_machine(runner: Runner, machine: str) -> Runner:
    if not machine:
        return runner

    def run(args: Sequence[str]) -> CommandResult:
        return runner(["--machine", machine, *args])

    return run


def run_relabel(
    runner: Runner | None = None,
    *,
    apply: bool = False,
    state_dir: Path | None = None,
    machine: str = "",
) -> RelabelResult:
    """Inspect Herdr and preview or apply tab and pane renames without closing panes."""
    herdr = _bind_machine(make_runner("herdr") if runner is None else runner, machine)
    sessions = () if machine else interactive.load_sessions(state_dir)
    slugs = {s.pane_id: s.slug for s in sessions if s.pane_id and s.slug}
    snapshot = HerdrSnapshot(
        tuple(_rows(herdr, ["workspace", "list"], "workspaces")),
        tuple(_rows(herdr, ["tab", "list"], "tabs")),
        tuple(_rows(herdr, ["pane", "list"], "panes")),
        tuple(_rows(herdr, ["agent", "list"], "agents")),
        slugs,
    )
    changes = plan_relabel(snapshot)
    if not apply:
        return RelabelResult(changes=changes)
    errors: list[str] = []
    for item in changes:
        res = herdr([item.kind, "rename", item.target_id, item.desired])
        if res.returncode != 0:
            detail = (
                res.stderr.strip() or res.stdout.strip() or f"exit {res.returncode}"
            )
            errors.append(f"{item.kind} {item.target_id}: {detail}")
    return RelabelResult(changes=changes, applied=True, errors=tuple(errors))


def configure_relabel_parser(cmd: argparse.ArgumentParser) -> None:
    _ = cmd.add_argument("--apply", action="store_true", help="apply planned renames")
    _ = cmd.add_argument("--dry-run", action="store_true", help="preview renames")
    _ = cmd.add_argument("--machine", default="", help="target a saved Herdr machine")
    _ = cmd.add_argument("--json", dest="json_out", action="store_true", help="JSON")


def format_relabel(res: RelabelResult, *, json_out: bool = False) -> str:
    if json_out:
        payload = {
            "applied": res.applied,
            "changes": [asdict(c) for c in res.changes],
            "errors": list(res.errors),
        }
        return json.dumps(payload, indent=2)
    if not res.changes:
        return "relabel: all managed tabs and panes already match their workspaces."
    verb = "relabelled" if res.applied else "would relabel"
    lines = [
        f"{verb} {c.kind} {c.target_id} ({c.workspace_label}): "
        f"{c.current or '<unset>'!r} -> {c.desired!r}"
        for c in res.changes
    ]
    lines.extend(f"error: {err}" for err in res.errors)
    return "\n".join(lines)


def cmd_relabel_args(args: argparse.Namespace) -> int:
    apply = bool(getattr(args, "apply", False)) and not bool(
        getattr(args, "dry_run", False)
    )
    if apply and (denied := divisions.require_orchestrator(os.environ)) is not None:
        _ = sys.stderr.write(f"agent-ops: {denied}\n")
        return 1
    res = run_relabel(apply=apply, machine=str(getattr(args, "machine", "") or ""))
    out = format_relabel(res, json_out=bool(getattr(args, "json_out", False)))
    _ = sys.stdout.write(f"{out}\n")
    return 1 if res.errors else 0
