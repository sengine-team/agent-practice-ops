"""CLI parsers and handlers for ``agent-ops divisions`` and ``agent-ops brief``."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import replace
from typing import TYPE_CHECKING, Protocol

from agent_ops import brief_list_view, briefs, desk_hook, divisions, divisions_match
from agent_ops.brief_records import filter_briefs
from agent_ops.briefs import list_briefs as list_briefs
from agent_ops.commands import make_runner
from agent_ops.divisions_git import brief_repo
from agent_ops.jsontypes import is_list

if TYPE_CHECKING:
    import argparse


class _SubParsers(Protocol):
    def add_parser(self, name: str, *, help: str = ...) -> argparse.ArgumentParser: ...


def _out(text: str) -> None:
    _ = sys.stdout.write(f"{text}\n")


def _err(text: str) -> None:
    _ = sys.stderr.write(f"agent-ops: {text}\n")


def register_commands(sub: _SubParsers) -> argparse.ArgumentParser:
    """Register ``divisions`` and ``brief`` subcommands on ``sub``."""
    div_cmd = sub.add_parser("divisions", help="list configured divisions and status")
    configure_divisions_parser(div_cmd)
    configure_brief_parser(sub.add_parser("brief", help="manage division briefs"))
    return div_cmd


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
    brief_list_view.configure_brief_list_parser(list_cmd)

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
    rows: list[dict[str, object]] = [
        {
            "name": div.name,
            "short": div.tag,
            "workspace": divisions.workspace_label(div),
            "parent": div.parent,
            "description": div.description,
            "repos": [
                str(path) for path in divisions_match.division_repos(div, loaded)
            ],
            "open_briefs": len(list_briefs(div.name, divisions=loaded)),
            "status": live.get(divisions.agent_name(div), "stopped"),
        }
        for div in loaded.values()
        if not json_out or div.name != divisions.OVERSEE_DIVISION
    ]
    if json_out:
        desk = divisions.oversee_desk(herdr, agents)
        rows.append(
            {
                "name": divisions.OVERSEE_DIVISION,
                "short": divisions.OVERSEE_DIVISION,
                "workspace": divisions.workspace_label(None),
                "parent": None,
                "description": "General Staff",
                "repos": [],
                "open_briefs": len(list_briefs(divisions.OVERSEE_DIVISION)),
                "status": f"live ({desk.workspace}/{desk.pane})" if desk else "stopped",
            }
        )
    return rows


def cmd_divisions(*, json_out: bool = False) -> int:
    """List configured divisions, hierarchy, matched repos, and live status."""
    rows = _division_rows(json_out=json_out)
    if json_out:
        _out(json.dumps({"divisions": rows}, indent=2))
        return 0
    if not rows:
        _out("No divisions configured in ~/.config/agent-ops/config.toml.")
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
        replace(item, division=canonical, repo=brief_repo(item.repo, loaded)), now=now
    )
    div = created.division
    if created.severity != "info" or created.is_worker_result:
        tag = f"[{created.severity}] {created.run_id or '-'}"
        _ = desk_hook.wake(div, f"brief {created.id} {tag}: {created.title}")
    _out(f"Recorded {created.id} [{div} | {created.severity}]: {created.title}")
    if divisions.is_chat_session(os.environ):
        _out(
            f"Note: brief add is ledger-only and does not wake {div}; "
            f'route owner orders with: agent-ops handoff add {div} "<title>" "<message>"'
        )
    return 0


def cmd_brief_list(
    division: str,
    *,
    status: str = "",
    severities: frozenset[str] = frozenset(),
    view: brief_list_view.list_format.ListView = brief_list_view.list_format.DEFAULT_VIEW,
    filters: tuple[bool, bool] = (False, False),
) -> int:
    """List briefs with deterministic context filtering before applying a safety cap."""
    for_oversee, _include_heartbeats = filters
    loaded = divisions.load_divisions()
    target = brief_list_view.resolve_scope(
        division, bypass_env=for_oversee or view.show_all, loaded=loaded
    )
    selected = status or ("all" if view.show_all else "open")
    raw_items = filter_briefs(
        list_briefs(target, include_resolved=selected != "open", divisions=loaded),
        selected,
        severities,
    )
    policy = brief_list_view.list_format.build_brief_policy(
        selected,
        show_all=view.show_all,
        filters=filters,
        target_none=target is None,
        has_explicit_filter=bool(status or severities),
    )
    for line in brief_list_view.render_brief_list(raw_items, policy, view):
        _out(line)
    return 0


def cmd_brief_resolve(brief_id: str, now: float) -> int:
    """Mark one brief resolved."""
    updated = briefs.resolve_brief(brief_id, now=now)
    if updated is None:
        _err(f"No brief {brief_id}.")
        return 1
    _out(f"Resolved {updated.id} [{updated.division}]: {updated.title}")
    if updated.severity != "info":
        _out(
            "Next time use `agent-ops decisions close ID --class CLASS --evidence REF`."
        )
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
        status=str(args.status or ""),
        severities=args.severity or frozenset(),
        view=brief_list_view.list_format.view_from_brief_args(args),
        filters=(
            bool(getattr(args, "for_oversee", False)),
            bool(getattr(args, "include_heartbeats", False)),
        ),
    )
