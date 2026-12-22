"""Start a worker session for one unit of a parallel run, in herdr.

``spawn`` first finds the herdr workspace of the repo, so a herdr that is
down leaves nothing behind. It then makes the unit's worktree
``<repo>/.worktrees/run-<run>-<unit>`` on branch ``run/<run>/<unit>``,
started from the run's integration branch, or reuses the ones an earlier
worker of the unit left when no live claim holds them (a blocked unit put
back with ``units unblock``). It opens a tab in the worktree (or makes the
workspace) with ``AGENT_RUNS_RUN_ID`` and ``AGENT_RUNS_UNIT`` set through
``herdr tab create --env``, starts the agent in that tab's pane, and sends
it the unit's brief as its first prompt. It does not claim the unit: the new
session claims it on its first hook call.

Nothing is undone when a step fails. The error says what exists, and the
owner decides what to remove.
"""

from __future__ import annotations

import re
import shlex
import time
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from agent_ops import (
    claims,
    herdr_launch,
    herdr_verify,
    ledger,
    pane_tmp,
    runs,
    sprawl_approvals,
    units,
    wake,
    worker_models,
    worker_slots,
)
from agent_ops.dispatch_lock import tick_lock
from agent_ops.integration import (
    IntegrationError,
    ensure_integration,
    exclude_worktrees,
    merged_units,
    unit_branch,
    unit_worktree,
)
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import CommandResult, Runner

Kind = Literal["claude", "codex", "grok", "agy"]
KINDS: tuple[Kind, ...] = ("claude", "codex", "grok", "agy")
AGENT_NAME_MAX = 32
AGENT_NOT_READY = herdr_launch.AGENT_NOT_READY
_AGENT_NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}")


class SpawnError(RuntimeError):
    """The worker could not be started; the message says what exists now."""


class SpawnPending(SpawnError):
    """A worker was already spawned for the unit and has not claimed it yet."""


@dataclass(frozen=True)
class SpawnResult:
    """What ``spawn`` set up."""

    unit: str
    kind: Kind
    agent: str
    workspace: str
    pane: str
    worktree: Path
    branch: str
    new_workspace: bool  # the workspace was made for this spawn
    reused_worktree: bool  # the worktree was there already
    prompt_error: str = ""  # why the brief was not sent; empty when it was
    waiting_on_prompt: bool = False  # herdr said agent_not_ready: a startup prompt
    fallback: str = ""  # why another host was started in place of Codex


def parse_kind(text: str) -> Kind | None:
    for kind in KINDS:
        if kind == text:
            return kind
    return None


def agent_name(run_id: str, unit: str) -> str:
    """``ar-<last 4 hex digits of the run id>-<unit>``, at most 32 characters."""
    digits = re.sub(r"[^0-9a-f]", "", run_id.lower())[-4:]
    name = f"ar-{digits}-{unit}" if digits else f"ar-{unit}"
    return name[:AGENT_NAME_MAX]


# ---------------------------------------------------------------- herdr JSON


def _items(value: object) -> list[object]:
    return value if is_list(value) else []


def _field(item: object, key: str) -> str:
    if isinstance(item, JsonObject):
        found = item.get(key)
        if isinstance(found, str):
            return found
    return ""


def _result(done: CommandResult, what: str) -> JsonObject:
    """The ``result`` object of a herdr reply, or a SpawnError."""
    if done.returncode != 0:
        raise SpawnError(f"{what} failed ({done.returncode}): {done.stderr.strip()}")
    raw = loads_object(done.stdout)
    if raw is None:
        raise SpawnError(f"{what} gave no JSON object")
    found = raw.get("result")
    if not isinstance(found, JsonObject):
        raise SpawnError(f"{what} gave no result object")
    return found


def _created(done: CommandResult, what: str) -> tuple[str, str]:
    """``(workspace id, pane id)`` of a ``tab create`` or ``workspace create``
    reply: ``.result.root_pane.pane_id`` and its ``workspace_id``."""
    root = _result(done, what).get("root_pane")
    pane = _field(root, "pane_id")
    if not pane:
        raise SpawnError(f"{what} gave no root_pane.pane_id")
    return _field(root, "workspace_id"), pane


# ------------------------------------------------------------------- git


def _git(git: Runner, repo: Path, *args: str) -> CommandResult:
    return git(["-C", str(repo), *args])


def _branch_exists(git: Runner, repo: Path, branch: str) -> bool:
    ref = f"refs/heads/{branch}"
    return _git(git, repo, "rev-parse", "--verify", "-q", ref).returncode == 0


# ----------------------------------------------------------------- workspace


def project_workspace_label(project: str | Path) -> str:
    """Per-division ``<short>:ao`` Herdr workspace label for automated workers."""
    if isinstance(project, Path):
        return herdr_launch.worker_workspaces_for_repo(project)[0]
    tag = project.strip().lstrip("-")
    return f"{tag}:ao" if tag else "ao"


def _find_workspace(main: Path, herdr: Runner) -> str | None:
    """The per-division ``<short>:ao`` herdr workspace, or None."""
    wanted = herdr_launch.worker_workspaces_for_repo(main)
    listed = _result(herdr(["workspace", "list"]), "herdr workspace list")
    found = {
        _field(item, "label"): workspace
        for item in reversed(_items(listed.get("workspaces")))
        if (workspace := _field(item, "workspace_id"))
    }
    return next((found[label] for label in wanted if label in found), None)


def _tag_workspace(herdr: Runner, workspace: str, project: str, run_id: str) -> None:
    """Best-effort herdr metadata tags on the per-project managed workspace."""
    _ = herdr(
        [
            *("workspace", "report-metadata", "--source", "agent-ops"),
            *("--token", "managed=agent-ops"),
            *("--token", f"project={project}"),
            *("--token", f"run={run_id}"),
            workspace,
        ]
    )


def _tag_pane(herdr: Runner, pane: str, run_id: str, row: units.Unit) -> None:
    """Best-effort herdr metadata tags on a spawned worker pane."""
    _ = herdr(
        [
            *("pane", "report-metadata", "--source", "agent-ops"),
            *("--title", f"{row.id} ({row.mode}/{row.tier})"),
            *("--token", "managed=agent-ops"),
            *("--token", f"run={run_id}"),
            *("--token", f"unit={row.id}"),
            *("--token", f"mode={row.mode}"),
            *("--token", f"tier={row.tier}"),
            pane,
        ]
    )


def _env_args(run_id: str, unit: str, main: Path, worktree: Path) -> list[str]:
    pairs = (
        ("AGENT_RUNS_RUN_ID", run_id),
        ("AGENT_RUNS_UNIT", unit),
        *sprawl_approvals.env_pairs(main, worktree),
    )
    return [arg for key, value in pairs for arg in ("--env", f"{key}={value}")]


def _label_args(label: str) -> list[str]:
    """`--label <value>` as two arguments; none when the value could read as an option."""
    return [] if label.startswith("-") else ["--label", label]


# --------------------------------------------------------------------- spawn


def _refuse_reason(repo: Path, run_id: str, unit: str, now: float) -> str | None:
    refused = claims.why_not(repo, run_id, unit, now)
    if refused is None:
        return None
    return claims.refusal_text(run_id, unit, refused)


type Existing = Literal["none", "branch", "worktree"]


def _existing(git: Runner, repo: Path, worktree: Path, branch: str) -> Existing:
    """What an earlier worker of the unit left: its worktree on its branch,
    the branch alone, or nothing. Raises when the worktree path holds
    something else."""
    if not worktree.exists():
        return "branch" if _branch_exists(git, repo, branch) else "none"
    top = _git(git, worktree, "rev-parse", "--show-toplevel")
    head = _git(git, worktree, "symbolic-ref", "-q", "HEAD")
    ours = (
        top.returncode == 0
        and Path(top.stdout.strip()).resolve() == worktree.resolve()
        and head.returncode == 0
        and head.stdout.strip() == f"refs/heads/{branch}"
    )
    if not ours:
        raise SpawnError(
            f"{worktree} already exists but is not a worktree on branch {branch}. "
            "Remove it, or pick another unit."
        )
    return "worktree"


def _pending_spawn(repo: Path, run_id: str, unit: str, now: float) -> float | None:
    """When a worker was spawned for the unit and has not claimed it yet, the
    time of that spawn; else None. A spawn older than a claim's lease no
    longer counts: that worker never claimed."""
    folder = units.units_dir(repo, run_id)
    if folder is None:
        return None
    spawned = resolved = 0.0
    for entry in ledger.read(folder):
        if entry.fields.get("unit") != unit:
            continue
        if entry.kind in ("spawn", "spawn-resumed"):
            spawned = max(spawned, entry.time)
        elif entry.kind in ("claim", "takeover", "release"):
            resolved = max(resolved, entry.time)
    if spawned > resolved and now - spawned < claims.TTL_S:
        return spawned
    return None


def _make_worktree(
    repo: Path, run_id: str, unit: str, worktree: Path, git: Runner, have: Existing
) -> None:
    """Make the unit's worktree: on its existing branch, or on a new branch
    from the integration tip. Nothing to make when the worktree is there."""
    if have == "worktree":
        return
    exclude_worktrees(repo)
    branch = unit_branch(run_id, unit)
    if have == "branch":
        made = _git(git, repo, "worktree", "add", str(worktree), branch)
    else:
        try:
            integration = ensure_integration(repo, run_id, git)
        except IntegrationError as exc:
            raise SpawnError(str(exc)) from exc
        made = _git(
            git, repo, "worktree", "add", "-b", branch, str(worktree), integration.tip
        )
    if made.returncode != 0:
        raise SpawnError(f"git worktree add failed: {made.stderr.strip()}")


def _partial(what: str, worktree: Path, branch: str, **ids: str) -> str:
    """The text of a failure after the worktree exists."""
    made = ", ".join(f"{key} {value}" for key, value in ids.items() if value)
    return (
        f"{what}. Left in place: worktree {worktree}, branch {branch}"
        + (f", herdr {made}" if made else "")
        + ". Nothing was removed; the owner decides what to clean up."
    )


def command_path() -> Path:
    """The ``agent-ops`` command beside this package, as an absolute path."""
    return Path(__file__).resolve().parents[1] / "agent-ops"


def brief(run_id: str, unit: units.Unit, worktree: Path, branch: str) -> str:
    """The first prompt a worker gets: its unit, where it works, and how it
    finishes or winds down."""
    command = shlex.quote(str(command_path()))
    if unit.mode in ("consult", "research", "review"):
        return (
            f"You are running read-only `{unit.mode}` unit {unit.id} ({unit.title}) "
            f"of agent-ops run {run_id} in {worktree}. Do not edit repository files "
            "or run mutating git commands; hooks deny them. When finished, run "
            f"`{command} units done {unit.id}` (or `{command} consult record <unit> "
            "--verdict approve|block` for a consult ruling). If told the run is "
            f"draining, run `{command} release` and stop."
        )
    if unit.mode == "intake":
        return (
            f"You are running `intake` unit {unit.id} ({unit.title}) of agent-ops "
            f"run {run_id} in {worktree}. Groom backlog items, open questions, and "
            "newly discovered scope under the project's intake/backlog docs only; "
            "hooks deny product code, `docs/adr/`, and releases/publishes. When finished "
            f"and committed, run `{command} units done {unit.id}`."
        )
    modules = ", ".join(unit.modules) or "none"
    return (
        f"You are the worker for unit {unit.id} ({unit.title}) of agent-ops "
        f"run {run_id}. Work only in this worktree, {worktree}, on branch "
        f"{branch}, and change only the unit's modules ({modules}) and their "
        "tests; the hook denies writes anywhere else. If you need something "
        f"outside them, run `{command} need <what>` and go on. Before running "
        "heavy build, test, or `just ci` commands when parallel builds may be "
        "active, run `wait-for-cpu` (if installed on PATH). "
        "After committing, run `agent-ops verify --base <unit-base> --candidate HEAD --run` using the actual starting commit. "
        "Report tier, commits, commands and result. Hold on failure. When the unit "
        f"is finished and committed, run `{command} units done {unit.id}` "
        "here; it runs the unit's check and marks the unit done only if it "
        "passes. If you are told the run is draining, commit your work as WIP "
        f"on your branch, run `{command} release`, then stop."
    )


@dataclass(frozen=True)
class _Slot:
    repo: Path
    run_id: str
    unit: str
    worktree: Path
    now: float


def _slot(
    slot: _Slot,
    action: str,
    *,
    generation: str = "",
    pane: str = "",
    herdr: Runner | None = None,
) -> str:
    try:
        identity = ""
        if generation and herdr and pane:
            info = _result(
                herdr(["pane", "process-info", "--pane", pane]), "pane process-info"
            ).get("process_info")
            if isinstance(info, JsonObject) and info.get("pane_id") == pane:
                pid = info.get("foreground_process_group_id")
                if isinstance(pid, int) and pid > 1:
                    identity = worker_slots.process_identity(pid)
            if not identity:
                raise ValueError("missing pane process evidence")
        request = worker_slots.SlotRequest(
            slot.repo, slot.run_id, slot.unit, str(slot.worktree), slot.now
        )
        return worker_slots.transition(
            request,
            action,
            generation=generation,
            pane=pane,
            identity=identity,
        )
    except (OSError, ValueError) as exc:
        raise SpawnError(f"Worker admission held for {slot.unit}: {exc}") from exc


def _check_launch(
    launched: herdr_verify.VerifiedLaunch,
    herdr: Runner,
    slot: _Slot,
    branch: str,
    location: tuple[str, str],
) -> None:
    workspace, pane = location
    if launched.error:
        if launched.error_code == herdr_verify.CODEX_STARTUP_BLOCKED:
            herdr_launch.close_superseded_panes(herdr, [pane])
            raise SpawnError(
                f"{launched.error}. Retry in worktree {slot.worktree} on {branch}."
            )
        raise SpawnError(
            _partial(
                launched.error, slot.worktree, branch, workspace=workspace, pane=pane
            )
        )


def spawn(
    repo: Path,
    run_id: str,
    unit: str,
    kind: Kind,
    herdr: Runner,
    git: Runner,
    *,
    now: float | None = None,
    extra_args: Sequence[str] = (),
    permissions: str | herdr_launch.PermSpec = herdr_launch.DEFAULT_PERMISSIONS,
    allow_claimed: bool = True,
    allow_host_fallback: bool = True,
) -> SpawnResult:
    """Start a worker for ``unit``; raises ``SpawnError`` when it cannot.

    ``herdr`` and ``git`` take the argument list without the program name.
    A brief that could not be sent is not an error: the worker is running,
    and ``prompt_error`` says why, so the caller can send it by hand.
    """
    moment = time.time() if now is None else now
    name = _checked_name(run_id, unit)
    worktree = unit_worktree(repo, run_id, unit)
    branch, have = _plan_worktree(
        repo, run_id, unit, worktree, git, moment, allow_claimed=allow_claimed
    )
    row = _approved_unit(run_id, unit)
    _check_consult_gate(repo, run_id, row)
    main = units.main_checkout(repo)
    workspace = _find_workspace(main, herdr)  # before anything is made
    _make_worktree(repo, run_id, unit, worktree, git, have)
    slot = _Slot(repo, run_id, unit, worktree, moment)
    generation = _slot(slot, "launch")
    try:
        workspace, pane, created = _open_pane(
            herdr, workspace, worktree, main, run_id, unit, generation
        )
    except SpawnError as exc:
        raise SpawnError(_partial(str(exc), worktree, branch)) from exc
    _tag_workspace(herdr, workspace, main.name, run_id)
    _tag_pane(herdr, pane, run_id, row)

    def reopen(_cwd: str) -> tuple[str, str, bool]:
        try:
            opened = _open_pane(
                herdr, workspace, worktree, main, run_id, unit, generation
            )
        except SpawnError:
            return "", "", False
        _tag_pane(herdr, opened[1], run_id, row)
        return opened

    perms = herdr_launch.as_perm_spec(permissions, default_role=row.mode)
    opts = herdr_launch.LaunchOptions(
        name,
        kind,
        pane,
        tuple(extra_args),
        approve_trust=True,
        permissions=perms,
        allow_host_fallback=allow_host_fallback and not generation,
    )
    launched = herdr_verify.start_agent_verified(
        herdr, opts, reopen, (row.mode, "", True)
    )
    _check_launch(launched, herdr, slot, branch, (workspace, pane))
    waiting, name = launched.waiting_on_prompt, launched.name or name
    workspace, pane = herdr_verify.where(launched, workspace, pane)
    kind = parse_kind(launched.kind) or kind
    # A host startup prompt (folder trust, hooks review) blocks the agent; only
    # the owner answers it, so the brief waits for `spawn --resume`.
    _ = _slot(
        slot,
        "waiting" if waiting else "prompt",
        generation=generation,
        pane=pane,
        herdr=herdr,
    )
    prompt_error = (
        ""
        if waiting
        else herdr_verify.prompt_dispatch(
            herdr, name, brief(run_id, row, worktree, branch), kind
        )
    )
    folder = units.units_dir(repo, run_id)
    if folder is not None:
        ledger.append(
            folder,
            "spawn",
            moment,
            unit=unit,
            model=launched.model,
            **({"generation": generation} if generation else {}),
            agent_kind=kind,  # `kind` is the ledger entry's own field
            agent=name,
            pane=pane,
            workspace=workspace,
            worktree=str(worktree),
            branch=branch,
            prompted=not prompt_error and not waiting,
        )
    if generation and not waiting and not prompt_error:
        _ = _slot(
            slot,
            "active",
            generation=generation,
            pane=pane,
        )
    return SpawnResult(
        unit,
        kind,
        name,
        workspace,
        pane,
        worktree,
        branch,
        created,
        have == "worktree",
        prompt_error,
        waiting,
        launched.fallback,
    )


def _checked_name(run_id: str, unit: str) -> str:
    """The herdr agent name for the unit, once the unit id and the name are
    both valid."""
    if units.UNIT_ID.fullmatch(unit) is None:
        raise SpawnError(f"unit id {unit!r} must match {units.UNIT_ID_RULE}")
    name = agent_name(run_id, unit)
    if _AGENT_NAME.fullmatch(name) is None:
        raise SpawnError(f"cannot make a herdr agent name from {name!r}")
    return name


def _plan_worktree(
    repo: Path,
    run_id: str,
    unit: str,
    worktree: Path,
    git: Runner,
    now: float,
    *,
    allow_claimed: bool,
) -> tuple[str, Existing]:
    """Find the unit's branch and worktree, allowing live respawns only on request."""
    branch = unit_branch(run_id, unit)
    if allow_claimed:
        held = next(
            (c for c in claims.live_claims(repo, run_id, now) if c.unit == unit), None
        )
        if (
            held is not None
            and held.machine == "main"
            and Path(held.worktree) == worktree
        ):
            return held.branch, "worktree"
    reason = _refuse_reason(repo, run_id, unit, now)
    if reason is not None:
        raise SpawnError(reason)
    pending = _pending_spawn(repo, run_id, unit, now)
    if pending is not None:
        raise SpawnPending(
            f"A worker was spawned for unit {unit} {round(now - pending)} s "
            "ago and has not claimed it yet. Wait for it to start; after "
            f"{claims.TTL_S} s with no claim, spawn again."
        )
    return branch, _existing(git, repo, worktree, branch)


def _open_pane(
    herdr: Runner,
    workspace: str | None,
    worktree: Path,
    main: Path,
    run_id: str,
    unit: str,
    generation: str = "",
) -> tuple[str, str, bool]:
    """``(workspace id, pane id, made the workspace)``: a new tab in the
    repo's workspace, or a new workspace when it has none."""
    tmpdir = pane_tmp.allocate(f"{run_id}-{unit}")
    common = [
        "--no-focus",
        *_env_args(run_id, unit, main, worktree),
        *pane_tmp.env_flags(tmpdir),
        *(["--env", f"{worker_slots.TOKEN}={generation}"] if generation else []),
    ]
    ws_label = project_workspace_label(main)
    try:
        if workspace is None:
            head = ["workspace", "create", "--cwd", str(worktree)]
            made = herdr([*head, *_label_args(ws_label), *common])
            workspace, pane = _created(made, "herdr workspace create")
            tab_label, created = ws_label, True
        else:
            tab_label = herdr_launch.workspace_tab_label(ws_label, unit)
            head = ["tab", "create", "--workspace", workspace, "--cwd", str(worktree)]
            made = herdr([*head, "--label", tab_label, *common])
            _, pane = _created(made, "herdr tab create")
            created = False
    except Exception:
        pane_tmp.release_unused(tmpdir)
        raise
    herdr_launch.label_pane(herdr, made.stdout, pane, tab_label, rename_tab=created)
    pane_tmp.register(pane, tmpdir)
    return workspace, pane, created


def _check_consult_gate(repo: Path, run_id: str, row: units.Unit) -> None:
    approval = units.load_approval(run_id)
    if approval is None:
        return
    if units.needs_consult(repo, run_id, row, approval.plan_sha) and not (
        units.consult_satisfied(repo, run_id, row.id, approval.plan_sha)
    ):
        raise SpawnError(
            f"Unit {row.id} requires a recorded consult approval before spawning."
        )


def _approved_unit(run_id: str, unit: str) -> units.Unit:
    """The unit's row in the approved copy, for its brief."""
    approval = units.load_approval(run_id)
    rows = approval.units.units if approval is not None else []
    found = next((row for row in rows if row.id == unit), None)
    if found is None:
        raise SpawnError(f"Run {run_id} has no approved unit {unit}.")
    return found


def describe(result: SpawnResult) -> Sequence[str]:
    """Lines for the owner."""
    lines = [
        f"Spawned {result.kind} agent {result.agent} for unit {result.unit}.",
        f"  worktree {result.worktree} on branch {result.branch}"
        + (" (reused)" if result.reused_worktree else ""),
        f"  herdr workspace {result.workspace}, pane {result.pane}"
        + (" (workspace made for it)" if result.new_workspace else ""),
        *([f"  {result.fallback}"] if result.fallback else []),
    ]
    if result.waiting_on_prompt:
        lines += [
            f"Pane {result.pane} is waiting on a startup prompt that only the "
            "owner can answer (folder trust, hooks review).",
            f"After answering it, run: agent-ops spawn {result.unit} --resume",
        ]
    elif result.prompt_error:
        lines += [
            f"The agent started, but its brief was not sent: {result.prompt_error}.",
            f"Retry with agent-ops spawn {result.unit} --resume.",
        ]
    else:
        lines.append("Its brief was sent; it claims the unit on its first hook call.")
    return lines


def _refuse_taken_unit(repo: Path, run_id: str, unit: str, now: float) -> None:
    """Raise when a resume would brief a worker for a unit that has moved on:
    a live claim on it (its holder is not the one a resume could serve), or
    the unit is done, blocked or merged."""
    refused = claims.why_not(repo, run_id, unit, now)
    if refused in ("taken", "done", "blocked", "unapproved", "unknown"):
        raise SpawnError(
            f"Run {run_id}: unit {unit} cannot be resumed: "
            f"{claims.EXPLAIN[refused]}. Nothing was sent."
        )
    if unit in merged_units(repo, run_id):
        raise SpawnError(f"Unit {unit} is merged already. Nothing was sent.")


@dataclass(frozen=True)
class ResumeResult:
    """What ``spawn --resume`` did."""

    unit: str
    agent: str
    pane: str
    prompt_error: str = ""  # why the brief was not sent; empty when it was


def resume(
    target: tuple[Path, str, str],
    herdr: Runner,
    *,
    now: float | None = None,
    verify: bool = False,
) -> ResumeResult:
    """Resume the recorded pane, directly only while tick holds the run lock."""
    repo, run_id, unit = target
    moment = time.time() if now is None else now
    folder = units.units_dir(repo, run_id)
    if folder is None:
        raise _no_spawn_entry(run_id, unit)
    managed = worker_slots.capped(units.plan_state(repo, run_id)) is not None
    with nullcontext(True) if verify or managed else tick_lock(folder) as locked:
        if not locked:
            raise SpawnError(f"Run {run_id} has a tick in progress. Try resume again.")
        fields = _spawn_fields(folder, run_id, unit)
        name = fields.get("agent", "")
        worktree = fields.get("worktree", "")
        branch = fields.get("branch", "")
        pane = fields.get("pane", "")
        generation = fields.get("generation", "")
        _refuse_taken_unit(repo, run_id, unit, moment)
        agent = _check_agent_pane(herdr, name, pane, run_id)
        text = brief(run_id, _approved_unit(run_id, unit), Path(worktree), branch)
        kind = _field(agent, "agent") or fields.get("agent_kind", "")
        if verify and (
            agent.get("agent_status") != "idle"
            or agent.get("focused") is True
            or herdr_verify.startup_screen_blocked(herdr, name, kind)
        ):
            return ResumeResult(unit, name, pane, "Worker is not ready to resume")
        slot = _Slot(repo, run_id, unit, Path(worktree), moment)
        _ = _slot(
            slot,
            "resume",
            generation=generation,
            pane=pane,
            herdr=herdr,
        )
        if verify:
            prompt_error = herdr_verify.prompt_dispatch(
                herdr, name, text, kind, recover=True
            )
        else:
            opts = wake.WakeOptions(
                key=f"resume:{run_id}:{unit}:{pane}", now=moment, herdr=herdr
            )
            prompt_error = wake.send_worker_message(
                name, "Deliver unit resume brief", text, opts
            ).error
        ledger.append(
            folder,
            "spawn-resumed",
            moment,
            unit=unit,
            agent=name,
            pane=pane,
            prompted=not prompt_error,
        )
        if generation and not prompt_error:
            _ = _slot(
                slot,
                "active",
                generation=generation,
                pane=pane,
            )
        return ResumeResult(unit, name, pane, prompt_error)


def _no_spawn_entry(run_id: str, unit: str) -> SpawnError:
    return SpawnError(
        f"Run {run_id} has no spawn entry for unit {unit}. Run agent-ops spawn {unit}."
    )


def _spawn_fields(folder: Path, run_id: str, unit: str) -> dict[str, str]:
    spawned = latest_spawn(folder, unit, origins_only=True)
    if spawned is None:
        raise _no_spawn_entry(run_id, unit)
    fields = {k: v for k, v in spawned.fields.items() if isinstance(v, str)}
    name, worktree, branch = (
        fields.get("agent"),
        fields.get("worktree"),
        fields.get("branch"),
    )
    if not (name and worktree and branch):
        raise SpawnError(
            f"The spawn entry for unit {unit} is missing its agent or paths."
        )
    latest = latest_spawn(folder, unit)
    if latest is not None and latest.fields.get("prompted") is True:
        raise SpawnError(f"The brief for unit {unit} was already sent to agent {name}.")
    return fields


def latest_spawn(
    folder: Path, unit: str, *, origins_only: bool = False
) -> ledger.Entry | None:
    """Latest spawn or resume by ledger order."""
    kinds = ("spawn",) if origins_only else ("spawn", "spawn-resumed")
    for entry in reversed(ledger.read(folder)):
        if entry.kind in kinds and entry.fields.get("unit") == unit:
            return entry
    return None


class MissingWorker(SpawnError):
    """Herdr confirmed that the recorded agent is gone."""


def _check_agent_pane(herdr: Runner, name: str, pane: str, run_id: str) -> JsonObject:
    live = herdr(["agent", "get", name])
    if live.returncode != 0:
        error = (
            MissingWorker
            if herdr_launch.error_code(live) == "agent_not_found"
            else SpawnError
        )
        raise error(
            f"Agent {name} is not live in herdr. Nothing was sent; "
            "the owner decides whether to start the unit again."
        )
    found = _result(live, "herdr agent get").get("agent")
    if not isinstance(found, JsonObject) or not pane or found.get("pane_id") != pane:
        raise SpawnError(
            f"Agent {name} is not in pane {pane or '(none recorded)'}: it may "
            "belong to another run. Nothing was sent."
        )
    saved = runs.load_run(run_id)
    kind = saved.worker_kind if saved else None
    if _field(found, "agent") != "codex" and worker_models.codex_pin_applies(kind):
        raise SpawnError(f"Agent {name} is not Codex. Worker brief held.")
    return found


def describe_resume(result: ResumeResult) -> Sequence[str]:
    """Lines for the owner."""
    if result.prompt_error:
        return [
            f"Agent {result.agent} is live, but its brief was not sent: "
            f"{result.prompt_error}.",
            "Retry the resume command.",
        ]
    return [f"The brief was queued for agent {result.agent} (pane {result.pane})."]
