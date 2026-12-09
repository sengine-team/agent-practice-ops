"""CLI parsers and handlers for ``agent-ops divisions`` and ``agent-ops brief``."""

from __future__ import annotations

import json
import os
import sys
from typing import TYPE_CHECKING, Protocol

from agent_ops import briefs, clean, divisions, divisions_match
from agent_ops.clean import cmd_clean_args as cmd_clean_args
from agent_ops.commands import make_runner
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    import argparse


class _SubParsers(Protocol):
    def add_parser(self, name: str, *, help: str = ...) -> argparse.ArgumentParser: ...


def _out(text: str) -> None:
    _ = sys.stdout.write(f"{text}\n")


def _err(text: str) -> None:
    _ = sys.stderr.write(f"agent-ops: {text}\n")


def register_commands(sub: _SubParsers) -> None:
    """Register ``divisions``, ``brief``, and ``clean`` subcommands on ``sub``."""
    configure_divisions_parser(
        sub.add_parser("divisions", help="list configured divisions and their status")
    )
    configure_brief_parser(
        sub.add_parser(
            "brief", help="file, list, or resolve division briefs for garden"
        )
    )
    clean.configure_clean_parser(
        sub.add_parser(
            "clean", help="close finished worker panes and prune stale session files"
        )
    )


def configure_divisions_parser(cmd: argparse.ArgumentParser) -> None:
    """Register ``agent-ops divisions`` arguments."""
    _ = cmd.add_argument(
        "--json",
        dest="json_out",
        action="store_true",
        help="emit machine-readable JSON",
    )


def configure_brief_parser(cmd: argparse.ArgumentParser) -> None:
    """Register ``agent-ops brief`` subcommands."""
    sub = cmd.add_subparsers(dest="brief_command", required=True)
    add_cmd = sub.add_parser(
        "add", help="file a deterministic brief for garden roll-up"
    )
    _ = add_cmd.add_argument(
        "--division", default="", help="division name (default: AGENT_RUNS_DIVISION)"
    )
    _ = add_cmd.add_argument("--title", required=True, help="short brief title")
    _ = add_cmd.add_argument("--summary", required=True, help="1-2 line summary")
    _ = add_cmd.add_argument(
        "--severity",
        choices=briefs.SEVERITIES,
        default="decision",
        help="info, decision, or blocker (default: decision)",
    )
    _ = add_cmd.add_argument("--repo", default="", help="optional repo name or path")
    _ = add_cmd.add_argument("--run", dest="run_id", default="", help="optional run id")

    list_cmd = sub.add_parser("list", help="list open (or all) division briefs")
    _ = list_cmd.add_argument("--division", default="", help="filter to one division")
    _ = list_cmd.add_argument(
        "--all", dest="include_resolved", action="store_true", help="include resolved"
    )
    _ = list_cmd.add_argument(
        "--json", dest="json_out", action="store_true", help="emit JSON"
    )

    res_cmd = sub.add_parser("resolve", help="mark a brief resolved")
    _ = res_cmd.add_argument("id", help="brief id (e.g. b-20261209-0755-a1b2)")


def _live_agents() -> dict[str, tuple[str, str]]:
    res = make_runner("herdr")(["agent", "list"])
    if res.returncode != 0:
        return {}
    parsed = loads_object(res.stdout)
    result = parsed.get("result") if parsed is not None else None
    rows = result.get("agents") if isinstance(result, JsonObject) else None
    if not is_list(rows):
        return {}
    live: dict[str, tuple[str, str]] = {}
    for row in rows:
        if not isinstance(row, JsonObject):
            continue
        name, ws_id, pane = row.get("name"), row.get("workspace_id"), row.get("pane_id")
        if isinstance(name, str) and isinstance(ws_id, str) and isinstance(pane, str):
            live[name] = (ws_id, pane)
    return live


def cmd_divisions(*, json_out: bool = False) -> int:
    """List configured divisions, hierarchy, matched repos, and live status."""
    loaded = divisions.load_divisions()
    if not loaded:
        _out(
            json.dumps({"divisions": []}, indent=2)
            if json_out
            else "No divisions configured in ~/.config/agent-ops/config.toml."
        )
        return 0
    live = _live_agents()
    rows: list[dict[str, object]] = []
    for div in loaded.values():
        repos = divisions_match.division_repos(div, loaded)
        open_count = len(briefs.list_briefs(div.name, divisions=loaded))
        hit = live.get(divisions.agent_name(div))
        status = f"live ({hit[0]}/{hit[1]})" if hit else "stopped"
        rows.append(
            {
                "name": div.name,
                "short": div.tag,
                "workspace": divisions.workspace_label(div),
                "parent": div.parent,
                "description": div.description,
                "repos": [str(p) for p in repos],
                "open_briefs": open_count,
                "status": status,
            }
        )
    if json_out:
        _out(json.dumps({"divisions": rows}, indent=2))
        return 0
    for row in rows:
        parent = f" (under {row['parent']})" if row["parent"] else ""
        repo_list = row["repos"]
        count = len(repo_list) if is_list(repo_list) else 0
        _out(
            f"{row['workspace']}  {row['name']}{parent} — "
            f"{count} repo(s), {row['open_briefs']} open brief(s), {row['status']}"
        )
        if row["description"]:
            _out(f"  {row['description']}")
    return 0


def cmd_brief_add(item: briefs.BriefInput, now: float) -> int:
    """Add a brief to a division's deterministic store."""
    division = (
        item.division.strip()
        or os.environ.get("AGENT_OPS_DIVISION", "").strip()
        or os.environ.get("AGENT_RUNS_DIVISION", "").strip()
    )
    if not division:
        _err("Missing --division (and AGENT_OPS_DIVISION is not set).")
        return 2
    loaded = divisions.load_divisions()
    matched = divisions.find_division(division, loaded)
    canonical = matched.name if matched is not None else division
    created = briefs.add_brief(
        briefs.BriefInput(
            division=canonical,
            title=item.title,
            summary=item.summary,
            severity=item.severity,
            repo=item.repo,
            run_id=item.run_id,
        ),
        now=now,
    )
    _out(
        f"Recorded {created.id} [{created.division} | {created.severity}]: "
        f"{created.title}"
    )
    return 0


def cmd_brief_list(
    division: str, *, include_resolved: bool = False, json_out: bool = False
) -> int:
    """List briefs across all divisions or one division (including children)."""
    loaded = divisions.load_divisions()
    target: str | None = None
    if division.strip():
        matched = divisions.find_division(division, loaded)
        target = matched.name if matched is not None else division.strip()
    items = briefs.list_briefs(
        target, include_resolved=include_resolved, divisions=loaded
    )
    if json_out:
        _out(json.dumps({"briefs": [b.to_dict() for b in items]}, indent=2))
        return 0
    if not items:
        _out("No open briefs.")
        return 0
    for item in items:
        state = "resolved" if item.resolved is not None else "open"
        _out(
            f"{item.id} [{item.division} | {item.severity} | {state}] "
            f"{item.title} — {item.summary}"
        )
    return 0


def cmd_brief_resolve(brief_id: str, now: float) -> int:
    """Mark one brief resolved."""
    updated = briefs.resolve_brief(brief_id, now=now)
    if updated is None:
        _err(f"No brief {brief_id}.")
        return 1
    _out(f"Resolved {updated.id} [{updated.division}]: {updated.title}")
    return 0


def dispatch_brief(args: argparse.Namespace, moment: float) -> int:
    """Dispatch ``agent-ops brief <add|list|resolve>`` from parsed CLI args."""
    sub = str(getattr(args, "brief_command", "list"))
    if sub == "add":
        return cmd_brief_add(
            briefs.BriefInput(
                division=str(getattr(args, "division", "") or ""),
                title=str(getattr(args, "title", "")),
                summary=str(getattr(args, "summary", "")),
                severity=briefs.parse_severity(
                    str(getattr(args, "severity", "decision"))
                ),
                repo=str(getattr(args, "repo", "")),
                run_id=str(getattr(args, "run_id", "")),
            ),
            moment,
        )
    if sub == "resolve":
        return cmd_brief_resolve(str(getattr(args, "id", "") or ""), moment)
    return cmd_brief_list(
        str(getattr(args, "division", "") or ""),
        include_resolved=bool(getattr(args, "include_resolved", False)),
        json_out=bool(getattr(args, "json_out", False)),
    )
