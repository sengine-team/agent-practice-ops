"""Division commands."""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING, Protocol

from agent_ops import brief_list_view, briefs, divisions, divisions_match
from agent_ops.commands import make_runner
from agent_ops.jsontypes import is_list

if TYPE_CHECKING:
    import argparse
    from pathlib import Path


class _SubParsers(Protocol):
    def add_parser(self, name: str, *, help: str = ...) -> argparse.ArgumentParser: ...


def out(text: str) -> None:
    _ = sys.stdout.write(f"{text}\n")


def register_commands(sub: _SubParsers) -> argparse.ArgumentParser:
    """Register ``divisions`` and ``brief`` subcommands on ``sub``."""
    div_cmd = sub.add_parser("divisions", help="list configured divisions and status")
    configure_divisions_parser(div_cmd)
    configure_brief_parser(sub.add_parser("brief", help="manage division briefs"))
    return div_cmd


def configure_divisions_parser(cmd: argparse.ArgumentParser) -> None:
    """Register ``agent-ops divisions`` arguments."""
    _ = cmd.add_argument("--json", dest="json_out", action="store_true")


def configure_brief_parser(cmd: argparse.ArgumentParser) -> None:
    """Register ``agent-ops brief`` subcommands."""
    sub = cmd.add_subparsers(dest="brief_command", required=True)
    add_cmd = sub.add_parser("add", help="file a brief for garden roll-up")
    _ = add_cmd.add_argument("--division", default="", help="division name")
    _ = add_cmd.add_argument(
        "--key", default="", help="intake-proposed:<original graph ID>"
    )
    _ = add_cmd.add_argument(
        "--source-division", default="", help="owning Intake division"
    )
    _ = add_cmd.add_argument(
        "--backfill",
        action="store_true",
        help="reserve one of five open proposal slots per division",
    )
    _ = add_cmd.add_argument("--title", required=True, help="short brief title")
    _ = add_cmd.add_argument("--summary", required=True, help="1-2 line summary")
    _ = add_cmd.add_argument(
        "--severity", choices=briefs.SEVERITIES, default="decision"
    )
    _ = add_cmd.add_argument("--repo", default="", help="optional repo name or path")
    _ = add_cmd.add_argument("--run", dest="run_id", default="", help="optional run id")
    _ = add_cmd.add_argument(
        "--no-dedupe",
        action="store_true",
        help="file a new brief even when an open one has the same cause",
    )

    work = add_cmd.add_mutually_exclusive_group()
    _ = work.add_argument("--work", choices=("action", "history"), default="")
    _ = work.add_argument("--handoff-id", default="")
    list_cmd = sub.add_parser("list", help="list open (or all) division briefs")
    brief_list_view.configure_brief_list_parser(list_cmd)

    preview = sub.add_parser(
        "reconcile",
        help="preview or apply safe brief dispositions across divisions",
    )
    _ = preview.add_argument("--division", default="")
    _ = preview.add_argument(
        "--apply",
        action="store_true",
        help="promote routine [info | review] briefs to history",
    )
    _ = preview.add_argument("--json", action="store_true", dest="json_out")
    for flag, default in (("--limit", 25), ("--offset", 0)):
        _ = preview.add_argument(
            flag, type=brief_list_view.list_format.non_negative_int, default=default
        )

    audit = sub.add_parser(
        "audit", help="inspect related work and verify merged receipts on local master"
    )
    _ = audit.add_argument("--division", required=True)
    write = audit.add_mutually_exclusive_group()
    _ = write.add_argument(
        "--apply", metavar="PREVIEW_DIGEST", help="mark verified receipts as history"
    )
    _ = write.add_argument(
        "--undo", metavar="RECEIPT", help="reverse unchanged history markings"
    )
    res_cmd = sub.add_parser("resolve", help="mark a brief resolved")
    _ = res_cmd.add_argument("id", help="brief id (e.g. b-20261209-0755-a1b2)")


def _division_rows(*, json_out: bool) -> list[dict[str, object]]:
    loaded = divisions.load_divisions()
    herdr = make_runner("herdr")
    agents = divisions.live_agents(herdr)
    live: dict[str, str] = {}
    for agent in agents:
        name, ws, pane = (
            agent.get("name"),
            agent.get("workspace_id"),
            agent.get("pane_id"),
        )
        if isinstance(name, str) and isinstance(ws, str) and isinstance(pane, str):
            live[name] = f"live ({ws}/{pane})"
    counts = briefs.work_counter(loaded)
    rows: list[dict[str, object]] = [
        {
            "name": div.name,
            "short": div.tag,
            "workspace": divisions.workspace_label(div),
            "parent": div.parent,
            "description": div.description,
            "repos": [str(p) for p in divisions_match.division_repos(div, loaded)],
            **counts(div.name),
            "status": live.get(divisions.agent_name(div), "stopped"),
        }
        for div in loaded.values()
        if not json_out or div.name != divisions.OVERSEE_DIVISION
    ]
    if json_out:
        desk = divisions.oversee_desk(herdr, agents)
        ovr = divisions.OVERSEE_DIVISION
        rows.append(
            {
                "name": ovr,
                "short": ovr,
                "workspace": divisions.workspace_label(None),
                "parent": None,
                "description": "General Staff",
                "repos": [],
                **counts(ovr),
                "status": f"live ({desk.workspace}/{desk.pane})" if desk else "stopped",
            }
        )
    return rows


def _promote(path: Path, wanted: set[str]) -> list[str]:
    with divisions.file_lock(path):
        rows = divisions.read_json_list_strict(path)
        changed = [
            str(row["id"])
            for row in rows
            if str(row.get("id", "")) in wanted
            and "work" not in row
            and row.get("resolved") is None
            and row.__setitem__("work", "history") is None
        ]
        if changed:
            divisions.write_json_list(path, rows)
    return changed


def apply_reconcile(
    ledger: list[briefs.Brief], evidence: briefs.WorkEvidence, *, json_out: bool
) -> int:
    """Promote routine [info | review] briefs to history across divisions."""
    promoted: dict[str, list[str]] = {}
    root = divisions.state_path() / "briefs"
    for div, ids in brief_list_view.reconcile_apply_ids(ledger, evidence).items():
        path = root / f"{div}.json"
        if not path.is_file():
            continue
        wanted = set(ids)
        try:
            if changed := _promote(path, wanted):
                promoted[div] = changed
        except divisions.StateReadError as exc:
            briefs.report_unreadable(exc)  # the queue lock is released here
    out(brief_list_view.format_reconcile_apply(promoted, evidence, json_out=json_out))
    return 0


def cmd_divisions(*, json_out: bool = False) -> int:
    """List configured divisions, hierarchy, matched repos, and live status."""
    rows = _division_rows(json_out=json_out)
    if json_out:
        out(json.dumps({"divisions": rows}, indent=2))
        return 0
    if not rows:
        out("No divisions configured in ~/.config/agent-ops/config.toml.")
    for row in rows:
        parent = f" (under {row['parent']})" if row["parent"] else ""
        repo_list = row["repos"]
        count = len(repo_list) if is_list(repo_list) else 0
        out(
            f"{row['workspace']}  {row['name']}{parent} — "
            f"{count} repo(s), {row['open_briefs']} open brief(s), {row['review_briefs']} for review, {row['status']}"
        )
        if row["description"]:
            out(f"  {row['description']}")
    return 0
