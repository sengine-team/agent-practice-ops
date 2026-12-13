"""Target specifications and standing briefs for general and division oversee desks."""

from __future__ import annotations

import json
import socket
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import divisions, divisions_match
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_ops.commands import CommandResult, Runner

WORKSPACE_LABEL = divisions.workspace_label(None)
LEGACY_WORKSPACE_LABEL = "oversee-runs"
AGENT_NAME = divisions.agent_name(None)
LEGACY_AGENT_NAME = "oversee-runs"
_SOCKET_TIMEOUT_S = 5.0


class OverseeError(RuntimeError):
    """Raised when Herdr cannot create, restart, or move an oversee workspace."""


def herdr(args: Sequence[str], runner: Runner) -> CommandResult:
    """Run ``herdr`` and raise ``OverseeError`` on non-zero exit."""
    res = runner(args)
    if res.returncode != 0:
        detail = res.stderr.strip() or res.stdout.strip() or f"exit {res.returncode}"
        raise OverseeError(f"herdr {' '.join(args[:2])} failed: {detail}")
    return res


def herdr_json(args: Sequence[str], runner: Runner) -> JsonObject:
    """Run ``herdr`` and decode its JSON object output."""
    res = herdr(args, runner)
    parsed = loads_object(res.stdout)
    if parsed is None:
        raise OverseeError(f"herdr {' '.join(args[:2])} returned unreadable JSON")
    return parsed


def find_socket(environ: Mapping[str, str], runner: Runner) -> str:
    """Return the active Herdr Unix socket path."""
    env_path = environ.get("HERDR_SOCKET_PATH", "").strip()
    if env_path:
        return env_path
    data = herdr_json(["status", "server", "--json"], runner)
    sock = data.get("socket")
    if isinstance(sock, str) and sock.strip():
        return sock.strip()
    raise OverseeError("Herdr socket path not found; is the Herdr server running?")


def move_workspace(workspace_id: str, insert_index: int, socket_path: str) -> None:
    """Move ``workspace_id`` to ``insert_index`` via Herdr's ``workspace.move`` API."""
    payload = (
        json.dumps(
            {
                "id": "oversee-top" if insert_index == 0 else f"layout-{insert_index}",
                "method": "workspace.move",
                "params": {"workspace_id": workspace_id, "insert_index": insert_index},
            }
        )
        + "\n"
    ).encode()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(_SOCKET_TIMEOUT_S)
            conn.connect(socket_path)
            conn.sendall(payload)
            raw = conn.makefile("r", encoding="utf-8").readline()
    except OSError as exc:
        raise OverseeError(f"Herdr socket move failed: {exc}") from exc
    reply = loads_object(raw)
    if reply is None:
        raise OverseeError("Herdr socket returned an unreadable workspace.move reply")
    err_obj = reply.get("error")
    if isinstance(err_obj, JsonObject):
        raise OverseeError(str(err_obj.get("message") or err_obj))


def move_workspace_to_top(workspace_id: str, socket_path: str) -> None:
    """Move ``workspace_id`` to index 0 via Herdr's ``workspace.move`` socket API."""
    move_workspace(workspace_id, 0, socket_path)


_OWNER_Q = (
    "Consult the owning division's durable decision or project note before asking again. "
    "Reuse exact prior rulings within their original scope. "
    "Before asking the owner, have the owning division expert verify the issue and its approval authority. "
    "Record who checked it, the exact old and new terms, the consequence, verified evidence, "
    "a recommendation, and the remaining owner-only decision. Cite the exact binding rule or owner record "
    "and explain why it covers this action and consequence. Return unsupported and self-authored gates to the lead. "
    "For a claimed approval gate, cite the lead's review of existing authority and evidence-preserving routes. "
    "Return authorized routes to the lead, hold unresolved ones in division review; escalate only what the binding owner basis covers. "
    "Leads decide routine verified integration and reversible work within their remit, including fast-forward "
    "pushes with no CI, release, or deployment impact. Preserve spend, destructive-action, production release, "
    "and external-communication approval requirements. "
    "Oversee checks the division's evidence and records it with `agent-ops decisions qualify` "
    "before a dialog or decision brief can become an owner question. "
    "Ask one prioritized question with the built-in multiple-choice question tool "
    "(`ask_question` in Antigravity / `AskUserQuestion` where available), with the recommendation first. "
    "Coordinate with oversee so only one owner question is active. Keep the turn open while it is pending. "
    "Treat cancellation, timeout, or an empty reply as unresolved."
)

_QUEUE_LOOP = (
    "Write status replies to the owner in plain language. Name the project, what changed, and what happens next. "
    "Keep internal handoff, brief, pane, and task IDs in briefs and handoffs. "
    "Include an ID in a reply only when the owner specifically asks for that record. "
    "After routing work or an owner answer, check open briefs, handoffs, and independent blocked panes "
    "(read the visible pane with `herdr agent read <agent> --source visible`). Apply verified existing "
    "decisions through the owning leads and their normal gates. File an info brief linking the answer "
    "to its decision ID before routing it. For reusable rulings, include the division's durable "
    "reference in the decision record and handoff. Use --knowledge REFERENCE for a Herdr answer. "
    "Reuse the handoff ID on retries and track delivery until "
    "the owning lead acknowledges it. "
    "Continue with independent items while routed work runs and ask the next validated owner decision. "
    "Carry unresolved decision IDs, answers, routing receipts, and knowledge references in the rotation handoff."
)

_GENERAL_BRIEF = (
    "You are the standing General Staff (`oversee`) secretary and router. Read the oversee skill. "
    "ALWAYS execute through the hierarchy — never rg/inspect repo code or perform division work yourself. "
    'Decompose requests by division (`agent-ops divisions`), queue handoffs with `agent-ops handoff add <short> "<title>" "<instructions>" [--repo <repo>]`, '
    "and wake sleeping division leaders immediately with `agent-ops handoff deliver`. "
    "Use `agent-ops dispatch REPO TASK --mode investigate` for read-only follow-up in `oversee:ao`. "
    "Dispatch builds directly only for ungrouped repositories. "
    "Use the Startup Snapshot, `~/.local/state/agent-ops/status/all-divisions.md`, and `garden/latest.md`. Refresh the all-division report with `agent-ops divisions --report --refresh`. "
    f"Use human-readable titles. {_OWNER_Q} {_QUEUE_LOOP} "
    "Run `agent-ops decisions next` on startup to recover the active owner question by ID. "
    "Run `agent-ops decisions scan` to find open decision briefs and dialogs for review. "
    "Wait for the actual owner reply before recording it with `agent-ops decisions answer ID ANSWER`. "
    "On rotation nudge, write open threads directly to the designated handoff path "
    "using a file edit or a standalone `cat` heredoc with a quoted delimiter. "
    "Run any verification in a separate tool call, then stop."
)


@dataclass(frozen=True)
class OverseeTarget:
    """Workspace, agent, environment, and brief metadata for one oversee desk."""

    workspace_label: str
    agent_name: str
    brief: str
    legacy_labels: tuple[str, ...] = ()
    legacy_agents: tuple[str, ...] = ()
    env: tuple[tuple[str, str], ...] = ()
    pin_top: bool = False
    session_label: str = ""


def general_target() -> OverseeTarget:
    """Target specification for the singleton General Staff ``oversee`` desk."""
    return OverseeTarget(
        workspace_label=WORKSPACE_LABEL,
        agent_name=AGENT_NAME,
        brief=_GENERAL_BRIEF,
        legacy_labels=(LEGACY_WORKSPACE_LABEL,),
        legacy_agents=(LEGACY_AGENT_NAME,),
        env=(("AGENT_RUNS_MODE", "route"),),
        pin_top=True,
    )


def division_brief(
    div: divisions.Division, all_divs: Mapping[str, divisions.Division]
) -> str:
    """Build the standing orientation brief for a division leader."""
    repos = divisions_match.division_repos(div, all_divs)
    repo_list = ", ".join(r.name for r in repos[:12]) or str(div.cwd or div.name)
    if len(repos) > 12:
        repo_list = f"{repo_list} (+{len(repos) - 12} more)"
    children = divisions_match.child_divisions(div.name, all_divs)
    child_note = (
        f" Child divisions: {', '.join(f'{c.name} ({divisions.workspace_label(c)})' for c in children)}."
        if children
        else ""
    )
    parent_note = f" Parent division: {div.parent}." if div.parent else ""
    desc_note = f" Remit: {div.description}." if div.description else ""
    return (
        f"You are the standing division leader for `{div.name}` (`{divisions.workspace_label(div)}`).{desc_note}{parent_note}{child_note} Repos ({len(repos)}): {repo_list}. Read the oversee skill. "
        f"Coordinate only — never edit product code; dispatch workers into `{divisions.worker_workspace_label(div)}` via `agent-ops dispatch`. "
        f"If `agent-ops dispatch` fails, NEVER fall back to native host subagents — record a blocker brief (`agent-ops brief add --division {div.name} --severity blocker ...`) and stop. {_OWNER_Q} {_QUEUE_LOOP} "
        f"Write context handoffs to `~/.local/state/agent-ops/prompts/handoff-{divisions.agent_name(div)}.md` when large or nudged, listing monitors and watches under `## Session-local state`.\n\n"
        "Act on the Startup Snapshot below IMMEDIATELY on turn 1 whenever pending handoffs, open blockers/decisions, or a prior handoff with unfinished work exist "
        "(inspect via `agent-ops handoff list` / `agent-ops brief list`, dispatch workers, or ask the owner a genuine open decision) — do NOT stop at `Next: Standing by.`. "
        "Only reply in this 5-line `Standing by.` format when the queue is completely empty:\n"
        f"- **{divisions.workspace_label(div)}** ready (`{div.name}`, {len(repos)} repos)\n- Handoff: <absorbed | none>\n- Briefs: <count + top title | none>\n"
        "- Pending handoffs: <count + top title | none>\n- Next: Standing by."
    )


def division_target(
    div: divisions.Division, all_divs: Mapping[str, divisions.Division]
) -> OverseeTarget:
    """Target specification for a standing division leader workspace."""
    return OverseeTarget(
        workspace_label=divisions.workspace_label(div),
        agent_name=divisions.agent_name(div),
        brief=division_brief(div, all_divs),
        legacy_labels=divisions.leader_workspace_labels(div)[1:],
        session_label=divisions.workspace_label(div.tag),
        env=(
            ("AGENT_OPS_DIVISION", div.name),
            ("AGENT_RUNS_DIVISION", div.name),
            ("AGENT_RUNS_MODE", "route"),
        ),
        pin_top=False,
    )


def clear_lead(reply: str, kind: str, previous: str, margin: float) -> bool:
    """True when a quota-select reply's ``kind`` clearly beats a leader's ``previous`` engine.

    ``previous`` must be skipped (out of quota) or score at least ``margin`` below
    ``kind``. An engine quota-select did not score has no score to beat, so it stays.
    """
    raw = (loads_object(reply) or JsonObject()).get("scores")
    rows = [r for r in raw if isinstance(r, JsonObject)] if is_list(raw) else []
    by_agent = {r.get("agent"): r for r in rows}
    old, new = by_agent.get(previous), by_agent.get(kind)
    if old is None or old.get("skipped") is not None:
        return old is not None
    return new is not None and _value(new) - _value(old) >= margin


def _value(row: JsonObject) -> float:
    value = row.get("value")
    return float(value) if isinstance(value, (int, float)) else 0.0
