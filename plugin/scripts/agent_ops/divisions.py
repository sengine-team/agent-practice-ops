"""Division definitions, TOML parsing, and short Herdr workspace labels."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, TypeGuard

from agent_ops.division_identity import GENERAL_WORKER_LABEL as GENERAL_WORKER_LABEL
from agent_ops.division_identity import (
    GENERAL_WORKER_TAB_PREFIX as GENERAL_WORKER_TAB_PREFIX,
)
from agent_ops.division_identity import (
    URGENT_LOGIN_WORKSPACE as URGENT_LOGIN_WORKSPACE,
)
from agent_ops.division_identity import Division as Division
from agent_ops.division_identity import agent_name as agent_name
from agent_ops.division_identity import desk_tag as desk_tag
from agent_ops.division_identity import (
    interactive_slug_from_label as interactive_slug_from_label,
)
from agent_ops.division_identity import interactive_tab_label as interactive_tab_label
from agent_ops.division_identity import is_interactive_label as is_interactive_label
from agent_ops.division_identity import is_worker_workspace as is_worker_workspace
from agent_ops.division_identity import (
    leader_workspace_labels as leader_workspace_labels,
)
from agent_ops.division_identity import normalize_slug as normalize_slug
from agent_ops.division_identity import suffix_from_agent as suffix_from_agent
from agent_ops.division_identity import worker_tab_slug as worker_tab_slug
from agent_ops.division_identity import worker_workspace_label as worker_workspace_label
from agent_ops.division_identity import (
    worker_workspace_labels as worker_workspace_labels,
)
from agent_ops.division_identity import workspace_label as workspace_label
from agent_ops.division_identity import workspace_tab_label as workspace_tab_label
from agent_ops.division_panes import dispatch_records as dispatch_records
from agent_ops.division_panes import observe_working_runs as observe_working_runs
from agent_ops.division_panes import pane_agent_name as pane_agent_name
from agent_ops.division_panes import working_runs as working_runs
from agent_ops.divisions_desk import standing_desk_reason as standing_desk_reason
from agent_ops.divisions_io import OVERSEE_DIVISION as OVERSEE_DIVISION
from agent_ops.divisions_io import StateReadError as StateReadError
from agent_ops.divisions_io import atomic_write as atomic_write
from agent_ops.divisions_io import file_lock as file_lock
from agent_ops.divisions_io import is_oversee_workspace as is_oversee_workspace
from agent_ops.divisions_io import live_agents as live_agents
from agent_ops.divisions_io import live_workspace_label as live_workspace_label
from agent_ops.divisions_io import make_id as make_id
from agent_ops.divisions_io import oversee_desk as oversee_desk
from agent_ops.divisions_io import patch_json_list as patch_json_list
from agent_ops.divisions_io import read_json_lines as read_json_lines
from agent_ops.divisions_io import read_json_list as read_json_list
from agent_ops.divisions_io import read_json_list_strict as read_json_list_strict
from agent_ops.divisions_io import write_json_list as write_json_list
from agent_ops.sidecars import is_chat_session as is_chat_session
from agent_ops.sidecars import require_orchestrator as require_orchestrator
from agent_ops.sidecars import xdg_path as xdg_path
from agent_ops.state_reads import deferred_unreadable as deferred_unreadable
from agent_ops.state_reads import read_json_object_strict as read_json_object_strict
from agent_ops.state_reads import rows_to_save as rows_to_save

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.commands import Runner


def config_path() -> Path:
    return xdg_path("XDG_CONFIG_HOME", (".config",)) / "config.toml"


def state_path() -> Path:
    return xdg_path("XDG_STATE_HOME", (".local", "state"))


def _str_tuple(raw: object) -> tuple[str, ...]:
    from agent_ops.jsontypes import is_list

    if not is_list(raw):
        return ()
    return tuple(item.strip() for item in raw if isinstance(item, str) and item.strip())


def _path_tuple(raw: object) -> tuple[Path, ...]:
    return tuple(Path(item).expanduser() for item in _str_tuple(raw))


def _opt_str(raw: object) -> str:
    return raw.strip() if isinstance(raw, str) else ""


def _parse_one(name: str, entry: Mapping[str, object]) -> Division:
    cwd_raw = _opt_str(entry.get("cwd"))
    return Division(
        name=name,
        short=_opt_str(entry.get("short")),
        description=_opt_str(entry.get("description")),
        parent=_opt_str(entry.get("parent")) or None,
        cwd=Path(cwd_raw).expanduser() if cwd_raw else None,
        repos=_path_tuple(entry.get("repos")),
        repo_prefixes=_str_tuple(entry.get("repo_prefixes")),
        repo_globs=_str_tuple(entry.get("repo_globs")),
        remote_prefixes=_str_tuple(entry.get("remote_prefixes")),
        kind=_opt_str(entry.get("kind")) or None,
        remotes=_str_tuple(entry.get("remotes")),
        excluded_repos=_str_tuple(entry.get("excluded_repos")),
        workspace_prefix=_opt_str(entry.get("workspace_prefix")),
    )


def _is_str_dict(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def parse_divisions(raw: object) -> dict[str, Division]:
    """Parse the ``[divisions]`` table from ``config.toml``."""
    if not _is_str_dict(raw):
        return {}
    found: dict[str, Division] = {}
    for key, value in raw.items():
        if key.strip() and _is_str_dict(value):
            found[key.strip()] = _parse_one(key.strip(), value)
    return found


def load_divisions(target: Path | None = None) -> dict[str, Division]:
    """Load the divisions declared in the user's configuration."""
    from agent_ops.divisions_io import read_divisions_config

    return parse_divisions(read_divisions_config(target or config_path()))


def find_division(query: str, divisions: Mapping[str, Division]) -> Division | None:
    """Resolve a division by exact name or short acronym (case-insensitive)."""
    needle = query.strip()
    if not (lowered := needle.lower()):
        return None
    if exact := divisions.get(needle):
        return exact
    for div in divisions.values():
        if lowered in (div.name.lower(), div.short.lower()):
            return div
    return next(
        (div for div in divisions.values() if div.workspace_prefix.lower() == lowered),
        None,
    )


def agent_target_name(target: str) -> str:
    """Expand a division workspace label or strip the Herdr name prefix."""
    if (tag := desk_tag(target)) and not any(char in tag for char in ":/\\"):
        return agent_name(find_division(tag, load_divisions()) or tag)
    return target.removeprefix("herdr:")


def find_desk(
    target: str, configured: Mapping[str, Division], *, agent_only: bool = False
) -> Division | None:
    """Match a division name, tag, workspace label or desk agent name."""
    name = desk_tag(target.strip()) or target.strip()
    if name.partition("-")[0] == OVERSEE_DIVISION:
        return None
    div = None if agent_only else find_division(name, configured)
    return div or next(
        (div for div in configured.values() if agent_name(div) == name), None
    )


def lead_owns_pane(pane: str, herdr: Runner) -> bool:
    """Check whether the calling division lead owns a local Herdr pane."""
    caller = os.environ.get("HERDR_PANE_ID", "")
    workspace = os.environ.get("HERDR_WORKSPACE_ID", "")
    if not (pane and caller and workspace):
        return False
    agents = live_agents(herdr)
    caller_name = pane_agent_name(agents, caller, workspace)
    label = live_workspace_label(herdr, workspace)
    division = next(
        (
            div
            for div in load_divisions().values()
            if caller_name == agent_name(div) and label in leader_workspace_labels(div)
        ),
        None,
    )
    from agent_ops.division_panes import division_has_pane

    return division is not None and division_has_pane(
        division, pane, agents, herdr, state_path() / "dispatches"
    )


OWNER_QUESTION_ROUTE = (
    "Check the active qualified owner question with `agent-ops decisions next`. "
    "An authorized Claude presenter uses `AskUserQuestion` with the recommendation first and "
    "`agent-ops-decision:<id>` only in `metadata.source`, never in visible text. "
    "For Antigravity `ask_question`, Grok, or any client without verified hidden metadata, "
    "request a presenter with `agent-ops decisions route-question ID REVISION`. "
    "Use staff_choice_revision or, if absent, revision_id. Leave the decision pending if no presenter is available. "
)
