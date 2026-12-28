"""Role, tool, and shell-command classifiers for determinism audit rules."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from agent_ops.garden_determinism_parse import SessionActivity, TurnActivity
    from agent_ops.garden_determinism_types import SessionLike

type Role = Literal["overseer", "worker"]
type PatternKind = Literal[
    "info-only-completion-wake",
    "short-readonly-survey",
    "mechanical-brief-turns",
    "mechanical-branch-delete-turns",
    "mechanical-sprawl-grant-turns",
]
type CmdClass = Literal[
    "mutating",
    "brief",
    "branch-delete",
    "sprawl-grant",
    "readonly",
    "other",
]

SAFE_SURVEY_CLASSES: frozenset[CmdClass] = frozenset({"readonly", "brief"})
NON_MUTATING_CLASSES: frozenset[CmdClass] = frozenset(
    {"readonly", "brief", "branch-delete", "sprawl-grant"}
)
SURVEY_MODES = frozenset({"research", "consult", "review", "garden"})
_OVERSEER_MODES = frozenset({"route", "oversee"})
_WORKER_MODES = frozenset({"build", "research", "review", "consult", "garden", "plan"})
_WRITE_TOOLS = frozenset(
    {
        "apply_patch",
        "create_file",
        "delete_file",
        "edit",
        "edit_file",
        "multi_replace_file_content",
        "multiedit",
        "notebookedit",
        "patch_file",
        "replace_file_content",
        "search_replace",
        "str_replace",
        "strreplace",
        "write",
        "write_file",
    }
)
_OVERSEER_CUE_RE = re.compile(
    r"(?:\bovr-[a-z0-9_-]+\b|unread inbox notice|standing .*oversee|division lead)",
    re.IGNORECASE,
)
_INFO_WAKE_RE = re.compile(
    r"(?:unread inbox notice|gate:\s*pass|outcome\s*=\s*merged|merged cleanly|"
    r"auto-integrated|completion notice|worker\b.*\b(?:merged|finished|done|completed)|"
    r"dispatch\b.*\b(?:merged|finished|completed))",
    re.IGNORECASE,
)
_NOTICE_LIST_RE = re.compile(
    r"inbox notice\(s\)[^(]*\((.*)\)", re.IGNORECASE | re.DOTALL
)
_QUIET_NOTICE_RE = re.compile(
    r"(?:\[info\]|gate:\s*pass|outcome\s*=\s*merged|merged cleanly|auto-integrated)",
    re.IGNORECASE,
)
_UNSEEN_NOTICE_RE = re.compile(r"^\+\d+\s+(?:more|older unread)$", re.IGNORECASE)
_ACTIONABLE_WAKE_RE = re.compile(
    r"(?:\bdecision\b|\bblocker\b|gate:\s*fail|\bconflict\b|\bfailed\b|\bstuck\b|"
    r"owner directive|action required|review needed|sprawl grant)",
    re.IGNORECASE,
)
SURVEY_PROMPT_RE = re.compile(
    r"(?:\bsurvey\b|\binventory\b|\bready[- ]plans?\b|\baudit\b|\bcheck\b|\blist\b|"
    r"\binspect\b|\bstatus\b|\bread-only\b)",
    re.IGNORECASE,
)
_SPLIT_TOKEN_RE = re.compile(
    r"\\.|'[^']*'|\"(?:\\.|[^\"\\])*\"|(&&|\|\||[;|\n])", re.DOTALL
)
_QUOTED_RE = re.compile(r"\\.|'[^']*'|\"(?:\\.|[^\"\\])*\"", re.DOTALL)
_SPRAWL_RE = re.compile(
    r"^(?:\S+/)?(?:agent-ops\s+(?:decisions\s+)?sprawl(?:-grant)?\b|"
    r"agent-practice-sprawl\s+(?:accept|plan-lint)\b)",
    re.IGNORECASE,
)
_BRANCH_DEL_RE = re.compile(
    r"^(?:\S+/)?git\b(?:\s+-(?:C|c)\s+\S+)*\s+"
    r"(?:branch\s+-[dD]\b|worktree\s+(?:remove|prune)\b|update-ref\s+-d\b|push\b[^;&|]*--delete\b)"
)
_BRIEF_RE = re.compile(
    r"^(?:\S+/)?agent-ops\s+(?:brief\s+(?:add|resolve)\b|handoff\s+(?:ack|done)\b)"
)
_MUTATING_RE = re.compile(
    r"^(?:\S+/)?(?:git\b(?:\s+-(?:C|c)\s+\S+)*\s+(?:commit|merge|rebase|cherry-pick|push|apply|checkout|switch|reset|add)\b|"
    r"agent-ops\s+(?:dispatch|run|declare|decide|integrate|handoff\s+add|oversee)\b|"
    r"agent-ops\s+clean(?:up)?\b[^;&|]*--apply\b|"
    r"(?:pytest|just|uv\s+run|cargo|npm|patch)\b|sed\s+-i\b|(?:rm|mv|cp|mkdir)\s+)"
)
_REDIRECT_RE = re.compile(
    r"(?:[0-9]+|&)?(?<!>)>{1,2}(?!>)(?!\s*(?:&[0-9]+|/dev/null)(?:$|[\s;|&<>()]))"
)
_READONLY_HEAD_RE = re.compile(
    r"^(?:ls|find|fd|rg|grep|cat|head|tail|wc|stat|file|jq|pwd|date|echo|printf|"
    r"true|which|test|\[|plocate|env)\b"
)
_READONLY_GIT_RE = re.compile(
    r"^(?:\S+/)?git\b(?:\s+-(?:C|c)\s+\S+)*\s+(?:status|log|diff|show|branch|rev-parse|worktree\s+list|"
    r"for-each-ref|ls-files)\b"
)
_READONLY_OPS_RE = re.compile(
    r"^(?:\S+/)?(?:agent-ops\s+(?:status|divisions|brief\s+(?:list|show)|handoff\s+(?:list|show)|"
    r"decisions\s+(?:list|scan)|usage|fleet|clean\s+--dry-run)|"
    r"herdr\s+(?:agent\s+(?:list|read)|pane\s+list|tab\s+list|workspace\s+list))\b"
)
_ENV_PREFIX_RE = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_]*=\S+\s+)+")
_MECH_ORDER: tuple[tuple[CmdClass, PatternKind], ...] = (
    ("sprawl-grant", "mechanical-sprawl-grant-turns"),
    ("branch-delete", "mechanical-branch-delete-turns"),
    ("brief", "mechanical-brief-turns"),
)


def classify_role(rec: SessionLike, activity: SessionActivity) -> Role:
    """Classify a session binding as an overseer desk or a dispatched worker."""
    mode = rec.mode.strip().lower()
    if mode in _OVERSEER_MODES:
        return "overseer"
    if rec.run_id or rec.unit_id or mode in _WORKER_MODES:
        return "worker"
    if any(_OVERSEER_CUE_RE.search(turn.prompt) for turn in activity.turns[:3]):
        return "overseer"
    return "worker"


def _subcommands(command: str) -> list[str]:
    parts: list[str] = []
    start = 0
    for match in _SPLIT_TOKEN_RE.finditer(command):
        if match.group(1) is None:
            continue
        if cleaned := _ENV_PREFIX_RE.sub("", command[start : match.start()].strip()):
            parts.append(cleaned)
        start = match.end()
    if tail := _ENV_PREFIX_RE.sub("", command[start:].strip()):
        parts.append(tail)
    return parts


def classify_subcommand(sub: str) -> CmdClass:
    """Classify one shell sub-command into mechanical, mutating, or read-only."""
    if _REDIRECT_RE.search(_QUOTED_RE.sub("", sub)):
        return "mutating"
    if _BRANCH_DEL_RE.search(sub):
        return "branch-delete"
    if _MUTATING_RE.search(sub):
        return "mutating"
    if _SPRAWL_RE.search(sub):
        return "sprawl-grant"
    if _BRIEF_RE.search(sub):
        return "brief"
    readonly = (
        _READONLY_HEAD_RE.search(sub),
        _READONLY_GIT_RE.search(sub),
        _READONLY_OPS_RE.search(sub),
    )
    return "readonly" if any(readonly) else "other"


def turn_classes(turn: TurnActivity) -> tuple[bool, set[CmdClass]]:
    """Return ``(has_write_tool, command_classes)`` for one parsed turn."""
    has_write = any(tool.lower() in _WRITE_TOOLS for tool in turn.tools)
    classes: set[CmdClass] = {
        classify_subcommand(sub) for cmd in turn.commands for sub in _subcommands(cmd)
    }
    return has_write, classes


def is_info_wake(turn: TurnActivity, has_write: bool, classes: set[CmdClass]) -> bool:
    """Return True when a turn only acknowledged an info-only completion wake."""
    if has_write or not (classes <= SAFE_SURVEY_CLASSES):
        return False
    if not turn.prompt or turn.prompt_truncated:
        return False
    if _ACTIONABLE_WAKE_RE.search(turn.prompt):
        return False
    if listed := _NOTICE_LIST_RE.search(turn.prompt):
        return _all_quiet_notices(listed.group(1))
    return bool(_INFO_WAKE_RE.search(turn.prompt))


def _all_quiet_notices(listing: str) -> bool:
    """True when every listed notice is an info brief or a merge outcome."""
    parts = [part.strip() for part in listing.split(";") if part.strip()]
    if not parts or any(_UNSEEN_NOTICE_RE.match(part) for part in parts):
        return False
    return all(_QUIET_NOTICE_RE.search(part) for part in parts)


def mechanical_kind(has_write: bool, classes: set[CmdClass]) -> PatternKind | None:
    """Return the most specific mechanical pattern matched by a non-mutating turn."""
    if has_write or not (classes <= NON_MUTATING_CLASSES):
        return None
    for cls, pattern in _MECH_ORDER:
        if cls in classes:
            return pattern
    return None
