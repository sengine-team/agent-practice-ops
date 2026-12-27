"""Target specifications and standing briefs for general and division oversee desks."""

from __future__ import annotations

import json
import socket
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import divisions, divisions_match
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_ops.commands import CommandResult, Runner
    from agent_ops.rotate_policy import Leader, RotationState

WORKSPACE_LABEL = divisions.workspace_label(None)
LEGACY_WORKSPACE_LABEL = "oversee-runs"
AGENT_NAME = divisions.agent_name(None)
LEGACY_AGENT_NAME = "oversee-runs"
_SOCKET_TIMEOUT_S = 5.0
PROC_ROOT = Path("/proc")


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
    res = herdr(args, runner)
    parsed = loads_object(res.stdout)
    if parsed is None:
        raise OverseeError(f"herdr {' '.join(args[:2])} returned unreadable JSON")
    return parsed


def find_socket(environ: Mapping[str, str], runner: Runner) -> str:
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
    "Leads + independent experts execute expert-recommended new modules, module splits of any size, routine verified integration, "
    "and normal git pushes directly without batching or owner escalation. Reserve owner approval for creative direction, "
    "non-preapproved installs, external releases, spend, destructive actions, and external communications. "
    "Oversee checks the division's evidence and records it with `agent-ops decisions qualify` "
    "before a dialog or decision brief can become an owner question. "
    f"{divisions.OWNER_QUESTION_ROUTE}"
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
    "On sandboxed agy desks, pass `BypassSandbox=true` on the first try for `agent-ops` commands "
    "(`dispatch`, `dispatch-batch`, `integrate`, `clean`, `handoff ack --dispatched`, `handoff deliver`) "
    "and `herdr` commands so they do not fail inside the read-only sandbox before retrying. "
    "Never use in-session cron, loop, or schedule tools on standing oversee or division desks; use `agent-ops handoff add --after` or systemd timers instead. "
    "Carry unresolved decision IDs, answers, routing receipts, and knowledge references in the rotation handoff."
)

_GENERAL_BRIEF = (
    "You are the standing General Staff (`oversee`) secretary and router. Read the oversee skill. "
    "Orchestrate only. Delegate all code edits and heavy investigations through the hierarchy. "
    'Decompose requests by division (`agent-ops divisions`), queue handoffs with `agent-ops handoff add <short> "<title>" "<instructions>" [--repo <repo>]`, '
    "and wake sleeping division leaders immediately with `agent-ops handoff deliver`. "
    "Use `agent-ops dispatch REPO TASK --mode investigate --oversee-scope cross-division|triage|approval-evidence` only for General Staff-scoped read-only checks in `oversee:ao`. "
    "Route single-division investigations and builds to `<short>:ovr`; dispatch directly without `--oversee-scope` only for ungrouped repositories. "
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
    workspace_label: str
    agent_name: str
    brief: str
    legacy_labels: tuple[str, ...] = ()
    legacy_agents: tuple[str, ...] = ()
    env: tuple[tuple[str, str], ...] = ()
    pin_top: bool = False
    session_label: str = ""


def leader_env(target: OverseeTarget) -> tuple[tuple[str, str], ...]:
    """Return the identity contract every freshly opened leader pane receives."""
    values = dict(target.env)
    values["AGENT_RUNS_MODE"] = "route"
    if division := values.get("AGENT_OPS_DIVISION"):
        values["AGENT_RUNS_DIVISION"] = division
    return tuple(values.items())


def foreground(stdout: str) -> list[JsonObject]:
    node: object = loads_object(stdout)
    for key in ("result", "process_info", "foreground_processes"):
        node = node.get(key) if isinstance(node, JsonObject) else None
    return [p for p in node if isinstance(p, JsonObject)] if is_list(node) else []


def route_env(pid: object) -> bool:
    try:
        raw = b"\0" + (PROC_ROOT / str(pid) / "environ").read_bytes()
    except OSError:
        return True
    return b"\0AGENT_RUNS_MODE=route\0" in raw


_REQUIRED_FLAG = {"agy": "--settings", "codex": "--no-daemon"}


def leader_degraded(runner: Runner, pane_id: str, kind: str = "agy") -> bool:
    """True when the ``kind`` leader in ``pane_id`` runs without its launch flags.

    Herdr restores agy desks as a bare ``agy --conversation ID`` and Codex desks
    as ``codex resume ID``, dropping the launch flag every Agent Ops launch sets
    (``--settings`` / ``--no-daemon``) and route identity. Unknown state reads
    as not degraded.
    """
    flag = _REQUIRED_FLAG.get(kind, "")
    res = runner(["pane", "process-info", "--pane", pane_id])
    for proc in foreground(res.stdout):
        argv = proc.get("argv")
        if flag and is_list(argv) and argv and Path(str(argv[0])).name == kind:
            return flag not in argv or not route_env(proc.get("pid"))
    return False


def lost_launch_flags(runner: Runner, leader: Leader, state: RotationState) -> str:
    """Say why a resting leader relaunches with its flags, or return empty."""
    can_drop = state.handoff_ready or not state.busy
    resting = can_drop and leader.status in {"idle", "done"}
    lost = resting and leader_degraded(runner, leader.pane_id, leader.kind)
    return f" ({leader.kind} launch flags missing)" if lost else ""


def general_target() -> OverseeTarget:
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
        f"Orchestrate only. Delegate all code edits and heavy investigations to workers via `agent-ops dispatch` into `{divisions.worker_workspace_label(div)}`. "
        f"If `agent-ops dispatch` fails, NEVER fall back to native host subagents — record a blocker brief (`agent-ops brief add --division {div.name} --severity blocker ...`) and stop only the refused task. Continue every independent assignment in this turn. {_OWNER_Q} {_QUEUE_LOOP} "
        f"Write context handoffs to `~/.local/state/agent-ops/prompts/handoff-{divisions.agent_name(div)}.md` only when nudged, listing monitors and watches under `## Session-local state`.\n\n"
        "While the division is on, pick up pending handoffs, ready backlog and authorized garden fixes. "
        "When multiple handoffs, reviews, or tasks in separate repos or files are ready, dispatch them in parallel "
        "in the same turn as RAM and quota allow. Serialize only tasks that edit the same files "
        "or depend on an unmerged prerequisite. "
        "Use agent-ops dispatch-batch with a JSON array of argument arrays on stdin. Collect every result, including refusals. "
        "Repeat --write-path for each exact file in a bounded build. Keep authority and dependency references. "
        "Use handoff add --live-host HOST for each rollout target. Record merged, installed and verified evidence per host before closure. "
        "For each plan, dispatch all ready units with no file conflicts in parallel. "
        "Name the exact plan path and unit ID in each task, using `docs/plans/<file>.md#<unit>`. "
        "After each landing, verify the landed units and dispatch newly ready units. "
        "Keep the plan open and continue until verification shows every unit shipped, "
        "or surface the specific hold that prevents progress. A parked queue brief "
        "requires a cited active dispatch in a separate worktree. "
        "Keep checking for ready work until none remains or the division is paused. "
        "Respect existing holds. Use a time-boxed batch only if the owner requests one. "
        "Act on the Startup Snapshot below IMMEDIATELY on turn 1 whenever pending handoffs, open blockers/decisions, or a prior handoff with unfinished work exist "
        "(inspect via `agent-ops handoff list` / `agent-ops brief list`, dispatch workers, or ask the owner a genuine open decision) — do NOT stop at `Next: Standing by.`. "
        "Only reply in this 5-line `Standing by.` format when the queue is completely empty:\n"
        f"- **{divisions.workspace_label(div)}** ready (`{div.name}`, {len(repos)} repos)\n- Handoff: <absorbed | none>\n- Briefs: <count + top title | none>\n"
        "- Pending handoffs: <count + top title | none>\n- Next: Standing by."
    )


def division_target(
    div: divisions.Division, all_divs: Mapping[str, divisions.Division]
) -> OverseeTarget:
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
