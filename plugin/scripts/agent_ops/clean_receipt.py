"""Deterministic completion receipts and live child checks for ``agent-ops clean``."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import dispatch_worktree, interactive_store
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    from agent_ops.commands import Runner

_HOST_PROCS = frozenset({"agy", "claude", "codex", "grok", "bash", "sh", "zsh", "fish"})
_COMPLETION_SEVERITIES = frozenset({"info", "blocker"})
_MCP_LAUNCHER_RE = re.compile(
    r"(?:^|/)(?:python[\d.]*|node(?:js)?|bun|deno|uvx?|npx|bwrap|bash|sh|env)$"
)
_NON_MCP_RE = re.compile(
    r"^-[a-z]*c$"
    r"|(?:^|/)(?:basedpyright|cargo|git|jest|just|make|mypy|npm|pytest|ruff|shellcheck|unittest|vitest)$"
    r"|(?:^|/)tests?/"
    r"|(?:^|/)test_[^/]*$"
    r"|[._-]test\.[^/]+$"
)
_MCP_TOKEN_RE = re.compile(
    r"docgraph-host|mcp[-_]server|modelcontextprotocol"
    r"|(?:^|/)mcp(?:\.[^/.]+)?$"
    r"|(?:^|/)(?:[^/]+-mcp|mcp-[^/]+)(?:\.[^/.]+)?$"
    r"|/mcp/"
)
_WT_DID_RE = re.compile(r"(?:^|[/\\])\.worktrees[/\\]dispatch-([^/\\]+)")


def _read_json(path: Path) -> JsonObject | None:
    try:
        return loads_object(path.read_text(encoding="utf-8"))
    except OSError:
        return None


def completion_brief_run_ids(state_dir: Path) -> frozenset[str]:
    """Return dispatch IDs with a manual completion brief (``info`` or ``blocker``)."""
    return frozenset(
        brief.run_id
        for brief in dispatch_worktree.worker_reports(state_dir)
        if brief.severity in _COMPLETION_SEVERITIES
    )


def load_dispatch_launches(
    state_dir: Path, machines: Collection[str] = ()
) -> tuple[dict[str, str], dict[str, str]]:
    """Map pane IDs (scoped to ``machines``) and agent names to dispatch IDs."""
    allowed = set(machines) if machines else {"", "local"}
    by_pane: dict[str, str] = {}
    by_agent: dict[str, str] = {}
    sf = interactive_store.str_field
    for path in sorted((state_dir / "dispatches").glob("*.json")):
        row = _read_json(path)
        if row is None or not (did := sf(row, "dispatch_id")):
            continue
        if sf(row, "machine") in allowed and (pane := sf(row, "pane")):
            by_pane[pane] = did
        if agent := sf(row, "agent"):
            by_agent[agent] = did
    return by_pane, by_agent


def _is_mcp_helper(tokens: list[str]) -> bool:
    launcher = bool(
        _MCP_LAUNCHER_RE.search(tokens[0]) or _MCP_TOKEN_RE.search(tokens[0])
    )
    return (
        launcher
        and not any(map(_NON_MCP_RE.search, tokens))
        and any(map(_MCP_TOKEN_RE.search, tokens))
    )


def _is_live_child_proc(proc: JsonObject, shell_pid: object, pgid: object) -> bool:
    pid = proc.get("pid")
    name = interactive_store.str_field(proc, "name").lower()
    if pid == shell_pid or (pid == pgid and name in _HOST_PROCS):
        return False
    cmdline = interactive_store.str_field(proc, "cmdline").lower()
    raw_argv = proc.get("argv")
    argv = (
        [a.lower() for a in raw_argv if isinstance(a, str)] if is_list(raw_argv) else []
    )
    tokens = argv or cmdline.split()
    return bool(tokens) and not _is_mcp_helper(tokens)


def pane_has_live_children(herdr: Runner, pane_id: str) -> bool:
    """True when ``herdr pane process-info`` reports a non-MCP child command."""
    res = herdr(["pane", "process-info", "--pane", pane_id])
    parsed = loads_object(res.stdout) if res.returncode == 0 else None
    result = parsed.get("result") if parsed else None
    info = result.get("process_info") if isinstance(result, JsonObject) else None
    procs = info.get("foreground_processes") if isinstance(info, JsonObject) else None
    if not isinstance(info, JsonObject) or not is_list(procs):
        return False
    shell_pid, pgid = info.get("shell_pid"), info.get("foreground_process_group_id")
    return any(
        isinstance(proc, JsonObject) and _is_live_child_proc(proc, shell_pid, pgid)
        for proc in procs
    )


def worktree_is_dirty(git: Runner, worktree: str) -> bool:
    """True when a git worktree has uncommitted tracked or untracked changes."""
    dirty = git(["-C", worktree, "status", "--porcelain", "--untracked-files=normal"])
    if dirty.returncode != 0:
        return (Path(worktree) / ".git").exists()
    return bool(dirty.stdout.strip())


def _worktree_dispatch_id(raw_path: str) -> str:
    hit = _WT_DID_RE.search(raw_path)
    return hit.group(1) if hit else ""


def dispatch_id_for_pane(
    by_pane: Mapping[str, str],
    by_agent: Mapping[str, str],
    pane: JsonObject,
    agent: JsonObject | None,
) -> str:
    """Return the dispatch ID associated with a pane from launch records, cwd, or tokens."""
    sf = interactive_store.str_field
    pid = sf(pane, "pane_id")
    who = (sf(agent, "name") if agent is not None else "") or sf(pane, "name")
    if direct := by_pane.get(pid, "") or by_agent.get(who, ""):
        return direct
    tokens = pane.get("tokens")
    if isinstance(tokens, JsonObject) and (tok := sf(tokens, "dispatch")):
        return tok
    for row in (pane, agent):
        if row is None:
            continue
        for key in ("cwd", "foreground_cwd"):
            if did := _worktree_dispatch_id(sf(row, key)):
                return did
    return ""
