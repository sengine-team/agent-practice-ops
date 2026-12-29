"""Owner chats keyed by subject, each in a ``chat-int-<subject>`` tab of ``chat``."""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import divisions, divisions_match, interactive, interactive_store
from agent_ops.dispatch_worker import (
    DispatchOptions,
    dispatch_worker,
    validate_build_metadata,
)
from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_ops.commands import Runner

WORKSPACE = "chat"
WORKSPACES = (WORKSPACE, divisions.URGENT_LOGIN_WORKSPACE)
ENV_SUBJECT = "AGENT_OPS_CHAT_SUBJECT"
MODES = ("investigate", "review", "build")
_DEAD = frozenset({"exited", "stopped"})


@dataclass(frozen=True)
class Subject:
    """One row of ``chat-subjects.json``."""

    subject: str
    title: str
    repos: tuple[str, ...] = ()
    division: str = ""
    created: float = 0.0
    last_opened: float = 0.0
    pane_id: str = ""
    agent: str = ""
    handoff_path: str = ""


@dataclass(frozen=True)
class Opened:
    """Outcome of ``open_chat``: the row, whether it reused a live tab, and an error."""

    row: Subject | None
    reused: bool = False
    error: str = ""


def subjects_file(state_dir: Path | None = None) -> Path:
    return interactive_store.resolve_state_dir(state_dir) / "chat-subjects.json"


def chat_folder(state_dir: Path | None = None, *, division: str = "") -> Path:
    """The working folder for chats with no repo or several repos."""
    return interactive_store.resolve_state_dir(state_dir) / WORKSPACE / division


def text_of(path: Path) -> str:
    """The stripped text of ``path``, or empty when it cannot be read."""
    try:
        return path.read_text("utf-8").strip()
    except OSError:
        return ""


def _num(raw: object) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return 0.0
    return float(raw)


def _decode(row: JsonObject) -> Subject | None:
    keys = ("subject", "title", "division", "pane_id", "agent", "handoff_path")
    sub, title, div, pane, agent, hp = (
        interactive_store.str_field(row, k) for k in keys
    )
    raw = row.get("repos")
    repos = tuple(r for r in raw if isinstance(r, str)) if is_list(raw) else ()
    t0, t1 = _num(row.get("created")), _num(row.get("last_opened"))
    return (
        Subject(sub, title or sub, repos, div, t0, t1, pane, agent, hp) if sub else None
    )


def load_subjects(state_dir: Path | None = None) -> list[Subject]:
    """Read every subject row; a missing or unreadable file reads as empty."""
    try:
        raw: object = json.loads(
            subjects_file(state_dir).read_text("utf-8"), object_pairs_hook=JsonObject
        )
    except (OSError, ValueError):
        return []
    rows = raw if is_list(raw) else []
    return [s for r in rows if isinstance(r, JsonObject) and (s := _decode(r))]


def save_subject(row: Subject, *, state_dir: Path | None = None) -> None:
    """Upsert ``row`` by subject under the file lock."""
    path = subjects_file(state_dir)
    with divisions.file_lock(path):
        kept: list[dict[str, object]] = [
            dict(old)
            for old in divisions.read_json_list_strict(path)
            if old.get("subject") != row.subject
        ]
        body = [*kept, asdict(row)]
        divisions.atomic_write(path, json.dumps(body, indent=2) + "\n")


def bind_division(
    repos: Sequence[Path], explicit: str, known: Mapping[str, divisions.Division]
) -> str:
    """Bind to ``explicit``, else to the one division owning every repo, else none."""
    if explicit:
        return explicit
    names = {divisions_match.resolve_division(r, known).name for r in repos}
    return names.pop() if len(names) == 1 else ""


def live_panes(herdr: Runner) -> dict[str, JsonObject] | None:
    """Map pane id to its live agent row, or None when Herdr cannot list agents."""
    rows = interactive_store.herdr_rows(herdr, ["agent", "list"], "agents")
    if rows is None:
        return None
    get = interactive_store.str_field
    ok = (r for r in rows if get(r, "agent_status").lower() not in _DEAD)
    return {pid: r for r in ok if (pid := get(r, "pane_id"))}


def archive_handoff(row: Subject, now: float) -> str:
    """Move a non-empty handoff file to ``prompts/archive/``; return its new path."""
    src = Path(row.handoff_path)
    if not text_of(src):
        return ""
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    dest = src.parent / "archive" / f"{src.stem}-{stamp}.md"
    dest.parent.mkdir(parents=True, exist_ok=True)
    return str(src.replace(dest))


def chat_task(row: Subject, task: str, archived: str) -> str:
    """The first prompt: the owner's topic and where results go."""
    div = row.division or "oversee"
    first = (
        f"First read {archived}, the last chat's unfinished state. " if archived else ""
    )
    repos = ("", f"Repos: {', '.join(row.repos)}. ")[bool(row.repos)]
    target = {"oversee": "the oversee desk"}.get(
        div, f"the {div} division's overseer (not general oversee)"
    )
    return (
        f"{first}Owner chat session (not a normal worker) about {row.title} "
        f"(division: {div}). {repos}"
        f"{task.strip()} Answers stay in this tab. Route owner orders, approvals, "
        f'or work to {target} with `agent-ops handoff add {div} "<title>" "<message>"` '
        "(allowed from owner chat; delivers and wakes when idle, never interrupts a busy desk). "
        f"Use `agent-ops brief add --division {div}` only for passive ledger notes "
        "(does not wake a desk)"
    )


def open_chat(
    row: Subject,
    opts: DispatchOptions,
    herdr: Runner,
    *,
    state_dir: Path | None = None,
    workspace: str = WORKSPACE,
) -> Opened:
    """Reuse the subject's live tab, or launch a new interactive agent in ``workspace``."""
    if opts.mode not in MODES:
        return Opened(None, error=f"chat mode must be one of {', '.join(MODES)}")
    if opts.mode == "build" and len(row.repos) != 1:
        return Opened(None, error="chat build mode requires exactly one --repo")
    live = live_panes(herdr)
    if live is None:
        return Opened(None, error="Herdr could not list agents; not opening a chat")
    now = time.time()
    here = ("", interactive.find_workspace_id(herdr, workspace))
    agent = live.get(row.pane_id, JsonObject())
    if (
        row.pane_id in live
        and interactive_store.str_field(agent, "workspace_id") in here
    ):
        save_subject(replace(row, last_opened=now), state_dir=state_dir)
        return Opened(row, reused=True)
    if len(row.repos) == 1:
        repo = Path(row.repos[0])
    else:
        repo = chat_folder(state_dir, division=row.division)
        repo.mkdir(parents=True, exist_ok=True)
    error, base = validate_build_metadata(opts, repo)
    if not error:
        archived = archive_handoff(row, now)
        hp = interactive.handoff_path(row.subject, state_dir=state_dir, kind=workspace)
        row = replace(row, handoff_path=str(hp))
        sent = replace(
            opts,
            repo=str(repo),
            design_base=base,
            task=chat_task(row, opts.task, archived),
            interactive=True,
            name=row.subject,
            division=row.division or "oversee",
            workspace=workspace,
            extra_env=((ENV_SUBJECT, row.subject),),
        )
        res = dispatch_worker(sent, runner=herdr)
        if not res.error:
            done = replace(row, last_opened=now, pane_id=res.pane, agent=res.agent)
            save_subject(done, state_dir=state_dir)
            return Opened(done)
        error = res.error
    return Opened(row, error=error)
