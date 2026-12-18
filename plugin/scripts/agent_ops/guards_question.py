"""Guard 1: an owner question needs a qualified, owner-tier decision record."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Protocol, cast

from agent_ops import authority, decision_records, divisions, guards_base
from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:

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
QUESTION_TOOLS: Mapping[str, str] = {"claude": "AskUserQuestion"}
UNCOVERED_HOSTS = ("agy", "codex", "grok")
ID_PREFIX = "agent-ops-decision:"
_ID_RE = re.compile(re.escape(ID_PREFIX) + r"([A-Za-z0-9][\w.-]*)")
_WORKER = (
    "Dispatched workers do not ask the owner: file a decision brief; "
    "the lead asks the owner."
)
_QUALIFY = (
    "agent-ops decisions qualify {id} --basis reserved-action "
    "--disposition owner-required --class <owner-tier class> ..."
)


def _hidden_ids(tool_input: Mapping[str, object]) -> list[str]:
    meta = tool_input.get("metadata")
    if not isinstance(meta, Mapping):
        return []
    source = cast("Mapping[str, object]", meta).get("source")
    return _ID_RE.findall(source) if isinstance(source, str) else []


def _owner_tier(cls: object) -> str:
    """Empty when ``cls`` names an owner-tier class, else why not."""
    table = authority.load_table()
    grant = table.get(cls) if isinstance(cls, str) else None
    if grant is None:
        return f"provenance class {cls!r} is not in approval-authority.toml"
    if grant.tier != "owner":
        return (
            f"class {grant.id} is {grant.tier} tier; the lead decides it, not the owner"
        )
    return ""


def _decisions() -> list[JsonObject]:
    """The decision store, read strictly: an unreadable store raises."""
    path = decision_records.path_for_decisions()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    raw: object = json.loads(text, object_pairs_hook=JsonObject)
    if not is_list(raw):
        msg = f"{path} is not a JSON list"
        raise ValueError(msg)
    return [r for r in raw if isinstance(r, JsonObject)]


def _row_refusal(ident: str) -> str:
    row = next((r for r in _decisions() if r.get("id") == ident), None)
    if row is None:
        return f"no decision record {ident}"
    if not decision_records.open_question(row) or not decision_records.eligible(row):
        why = decision_records.question_refusal(row) or (
            decision_records.answer_gate_refusal(row.get("provenance"))
        )
        return f"decision {ident} is not an open owner question: {why}"
    prov = row.get("provenance")
    if not decision_records.has_provenance(prov):
        return f"decision {ident} is not qualified; run `{_QUALIFY.format(id=ident)}`"
    owner = prov.get("disposition") == "owner-required"
    if not (owner or prov.get("basis") == "owner-choice"):
        return (
            f"decision {ident} is not owner-required; run "
            f"`{_QUALIFY.format(id=ident)}` if an owner-tier class covers it"
        )
    return _owner_tier(prov.get("class"))


def _check(role: str, tool_input: Mapping[str, object]) -> tuple[str, str]:
    if role == "worker":
        return "worker", _WORKER
    ids = _hidden_ids(tool_input)
    if len(ids) != 1:
        found = "no" if not ids else f"{len(ids)}"
        return "decision-id", (
            f"Owner question carries {found} decision IDs; put exactly one as "
            f'`metadata.source = "{ID_PREFIX}<id>"`, never in a visible field.'
        )
    try:
        why = _row_refusal(ids[0])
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
    if QUESTION_TOOLS.get(host) != tool:
        return ""
    role = guards_base.role_of(environ)
    if role == "exempt":
        return ""
    code, reason = _check(role, tool_input)
    fields: dict[str, object] = {
        "division": guards_base.division_of(environ) or divisions.OVERSEE_DIVISION,
        "role": role,
        "host": host,
        "session": environ.get("AGENT_OPS_DISPATCH_ID", "")
        or environ.get("CLAUDE_SESSION_ID", ""),
    }
    return guards_base.decide(GUARD, code, reason, fields)


def owner_question(host: str, environ: Mapping[str, str], call: HookInput) -> str:
    """The hook's PreToolUse entry: refuse an unqualified owner question."""
    return owner_question_reason(host, environ, call.tool, call.tool_input)
