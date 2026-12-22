"""Guard 1: an owner question needs a qualified, owner-tier decision record."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Protocol, cast

if TYPE_CHECKING:
    from agent_ops import guards_base
    from agent_ops.jsontypes import JsonObject

    class HookInput(Protocol):
        """The two PreToolUse fields the guard reads."""

        @property
        def tool(self) -> str: ...
        @property
        def tool_input(self) -> Mapping[str, object]: ...


GUARD = "owner_question"
# Host question tools the guard covers. A host joins only after its harness
# proves PreToolUse fires for the tool, the deny is honored, and a hidden
# field carries the decision ID (docs/features/determinism-guards.md).
QUESTION_TOOLS: Mapping[str, str] = {
    "claude": "AskUserQuestion",
    "codex": "request_user_input",
}
UNCOVERED_HOSTS = ("agy", "codex", "grok")
_ROUTED = {
    "codex": {
        "request_user_input_async",
        "functions.request_user_input_async",
        "message_user.request_user_input",
        "message_user__request_user_input",
    },
    "grok": {"ask_user_question"},
    "agy": {"ask_question"},
}
_ROUTE = (
    "Direct question metadata is unavailable. Use agent-ops decisions next, then "
    "agent-ops decisions route-question ID REVISION with staff_choice_revision or revision_id to request an authorized presenter. "
    "Leave the decision pending if no presenter is available."
)
# Preserve the Grok worker mode independently from managed presenter routing.
WORKER_ONLY_TOOLS: Mapping[str, str] = {"grok": "ask_user_question"}
HOST_MODES: Mapping[str, tuple[str, guards_base.GuardMode]] = {
    "codex": ("owner_question_codex", "observe"),
    "grok": ("owner_question_grok", "observe"),
}
_ID_FIELDS: Mapping[str, str] = {
    "claude": "metadata.source",
    "codex": "questions[].id",
}
ID_PREFIX = "agent-ops-decision:"
_ID_RE = re.compile(re.escape(ID_PREFIX) + r"([A-Za-z0-9][\w.-]*)")
_WORKER = (
    "Dispatched workers do not ask the owner: file a decision brief; "
    "the lead asks the owner."
)


def _hidden_ids(host: str, tool_input: Mapping[str, object]) -> list[str]:
    if host == "codex":
        questions = tool_input.get("questions")
        from agent_ops.jsontypes import is_list

        if not is_list(questions) or len(questions) != 1:
            return []
        item = questions[0]
        if not isinstance(item, Mapping):
            return []
        ident = cast("Mapping[str, object]", item).get("id")
        if isinstance(ident, str) and (match := _ID_RE.fullmatch(ident)):
            return [match[1]]
        return []
    meta = tool_input.get("metadata")
    if not isinstance(meta, Mapping):
        return []
    source = cast("Mapping[str, object]", meta).get("source")
    return _ID_RE.findall(source) if isinstance(source, str) else []


def _decisions() -> list[JsonObject]:
    """The decision store, read strictly: an unreadable store raises."""
    from agent_ops import decision_records

    path = decision_records.path_for_decisions()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    from agent_ops.jsontypes import JsonObject, is_list

    raw: object = json.loads(text, object_pairs_hook=JsonObject)
    if not is_list(raw):
        msg = f"{path} is not a JSON list"
        raise ValueError(msg)
    return [r for r in raw if isinstance(r, JsonObject)]


def _owner_tier_refusal(ident: str) -> str:

    rows = _decisions()
    if sum(r.get("active") is True for r in rows) > 1:
        return "multiple active decision records"
    row = next((r for r in rows if r.get("id") == ident), None)
    if row is None:
        return f"no decision record {ident}"
    from agent_ops import decision_choices, decision_records

    if decision_choices.stale(row):
        return "decision choices are stale"
    return decision_records.presentation_refusal(row, ident, active=True)


def _check(host: str, role: str, tool_input: Mapping[str, object]) -> tuple[str, str]:
    if role == "worker":
        return "worker", _WORKER
    ids = _hidden_ids(host, tool_input)
    if host == "codex" and not ids:
        return (
            "decision-id",
            f"Owner question carries no decision IDs in questions[].id. {_ROUTE}",
        )
    if len(ids) != 1:
        found = "no" if not ids else f"{len(ids)}"
        field = _ID_FIELDS.get(host, "metadata.source")
        return "decision-id", (
            f"Owner question carries {found} decision IDs; put exactly one as "
            f'`{field} = "{ID_PREFIX}<id>"`, never in a visible field.'
        )
    try:
        why = _owner_tier_refusal(ids[0])
    except (OSError, UnicodeError, ValueError) as exc:
        return "error", f"Owner question guard could not read its stores: {exc}"
    return ("qualification", f"Owner question refused: {why}.") if why else ("", "")


def owner_question_reason(
    host: str,
    environ: Mapping[str, str],
    tool: str,
    tool_input: Mapping[str, object],
) -> str:
    """Why a PreToolUse owner question must be refused, or empty to allow it."""
    worker_only = WORKER_ONLY_TOOLS.get(host) == tool
    routed = tool in _ROUTED.get(host, set())
    if not routed and QUESTION_TOOLS.get(host) != tool:
        return ""
    from agent_ops import guards_base

    role = guards_base.role_of(environ)
    if role == "exempt":
        return ""
    from agent_ops import divisions

    mode_key = HOST_MODES.get(host)
    if routed and not (worker_only and role == "worker"):
        mode_key = ("owner_question_route", "observe")
        code, reason = ("worker", _WORKER) if role == "worker" else ("route", _ROUTE)
    else:
        code, reason = _check(host, role, tool_input)
    fields: dict[str, object] = {
        "division": guards_base.division_of(environ) or divisions.OVERSEE_DIVISION,
        "role": role,
        "host": host,
        "session": environ.get("AGENT_OPS_DISPATCH_ID", "")
        or environ.get("CLAUDE_SESSION_ID", ""),
    }
    return guards_base.decide(GUARD, code, reason, fields, mode_key)


def owner_question(host: str, environ: Mapping[str, str], call: HookInput) -> str:
    """The hook's PreToolUse entry: refuse an unqualified owner question."""
    return owner_question_reason(host, environ, call.tool, call.tool_input)
