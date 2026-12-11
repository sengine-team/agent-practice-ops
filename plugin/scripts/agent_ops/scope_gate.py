"""The gates of a run with units (plan 2b): drain, plan approval, claims and scope.

``hook`` calls these once a session is bound to a run that has units. Each
returns the host reply that denies the call, or an empty string to allow it.

- ``drain_reply``: while the run drains, a worker may only save its work,
  release its claim and stop.
- ``plan_step``: until the owner confirms a revised plan, writes outside
  ``docs/`` and ``.superpowers/`` and ``git commit`` are denied.
- ``claim_step``: a session claims ``AGENT_RUNS_UNIT`` on its first call,
  then stays inside its unit's modules; a session with no claim stays out of
  claimed worktrees and the integrator's paths.

Git work runs in ``prefetch``, before the hook takes the session and run
locks, so no git subprocess runs while a lock every session shares is held.
"""

from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, final

from agent_ops import claims, integration, ledger, mode_gate, modules, paths, units
from agent_ops.decide import Decision, PlanCall, plan_gate
from agent_ops.fleet import DRAIN_TEXT
from agent_ops.gates import common_dir, git_root
from agent_ops.hosts import (
    POST_EVENTS,
    HookInput,
    agent_ops_command,
    allowed_while_held,
    commits,
    config_restore,
    drain_chain,
    is_owner_prompt,
    is_read,
    names_store,
    plan_text,
    release_command,
    render,
    restores,
    save_command,
    shell_paths,
    write_paths,
)
from agent_ops.integrate import INTEGRATOR_LINE, integrator_refusal
from agent_ops.runs import env_run_id, load_run, load_session, log_event
from agent_ops.units import (
    record_approval,
    store_dir,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_ops.claims import Claim, Refusal
    from agent_ops.declare import Run
    from agent_ops.modules import ModuleMap
    from agent_ops.runs import SessionState
    from agent_ops.units import Approval, PlanState, Unit

UNIT_ENV = "AGENT_RUNS_UNIT"

_UNSAFE = re.compile(r"[;&|<>`#\n\r]|\$\(")
_INTEGRATOR = re.compile(rf"{INTEGRATOR_LINE} (r-\d{{8}}-\d{{4}}-[0-9a-f]{{4}}):")


def is_agent_ops(command: str, subcommand: str) -> bool:
    """Whether a shell command is itself ``agent-ops <subcommand> ...``,
    with nothing chained, piped or substituted around it."""
    if _UNSAFE.search(command):
        return False
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    return (
        len(words) >= 2
        and Path(words[0]).name == "agent-ops"
        and words[1] == subcommand
    )


# ----------------------------------------------------------------- draining


def drain_reply(
    call: HookInput, session: SessionState, run: Run, mine: Claim | None
) -> str | None:
    """A worker's answer while the run drains; None for any other session.

    A worker is a session that holds a claim or last held one. It may read,
    write its report, run ``agent-ops release`` and ``git add``/``git
    commit`` in its own worktree (past the plan gate's commit rule), and a
    chain of those joined by ``;``, ``&&``, ``||`` or newlines; all else is
    denied with ``DRAIN_TEXT``. After its release it may only read
    and write its report, and is told to stop.
    """
    if mine is None and not session.held_unit:
        return None
    if mine is not None:
        session.held_unit = mine.unit
    if call.name != "PreToolUse":
        return ""
    if allowed_while_held(call, [run.report]):
        return ""
    if mine is None:
        return _deny(
            call,
            f"Run {run.id} is draining and this session no longer holds unit "
            f"{session.held_unit}. Write what you finished to {run.report} if "
            "you have not, then stop.",
        )
    if call.is_shell:
        if release_command(call.command):
            return ""
        tree = Path(mine.worktree).resolve()
        here = Path(call.cwd).resolve()
        in_tree = here.is_relative_to(tree)
        if save_command(call.command) and in_tree:
            return ""
        if drain_chain(call.command, may_save=in_tree):
            return ""
    return _deny(call, DRAIN_TEXT)


# ------------------------------------------------------------ plan approval


def _repo_relative(path: str, cwd: str) -> str:
    """A written path relative to its repo root, symlinks resolved; empty
    when it is in no repo."""
    target = (Path(cwd) / path).resolve()
    root = git_root(str(target.parent))
    if not root:
        return ""
    try:
        return target.relative_to(root).as_posix()
    except ValueError:
        return ""


def _stores(repo: Path) -> tuple[Path, ...]:
    """The folders only agent-ops writes: its state folder, and the units
    folder in the repo's git common dir."""
    found = [paths.state_dir().resolve()]
    store = store_dir(repo)
    if store is not None:
        found.append(store)
    return tuple(found)


def _inside(path: str, cwd: str, stores: Sequence[Path]) -> bool:
    target = (Path(cwd) / path).resolve()
    return any(target.is_relative_to(store) for store in stores)


def _owner_plan_prompt(
    call: HookInput,
    session: SessionState,
    state: PlanState,
    run: Run,
    now: float,
) -> None:
    """Record an owner's confirmation of a revised plan."""
    if (
        not state.confirmable
        or state.units is None
        or session.pending_plan_sha != state.units.plan_sha
    ):
        return
    repo = Path(run.units_repo or "")
    approved = record_approval(
        repo, run.id, call.prompt or "", now, expected=state.units
    )
    if approved:
        session.pending_plan_sha = ""


def plan_step(
    call: HookInput,
    session_id: str,
    session: SessionState,
    run: Run,
    now: float,
    state: PlanState,
) -> str:
    """The approval gate in a run with units (plan 2b).

    Every call compares the plan and ``units.json`` with the approval. A
    changed plan holds writes and keeps the approved fingerprint for comparison.
    A PreToolUse write outside ``docs/`` and
    ``.superpowers/``, or a ``git commit``, is denied until the plan holds.
    Other shell commands are not inspected before approval (ruling R13),
    except that no tool call may write the agent-ops stores, at any time.
    """
    if run.units_repo is None:
        return ""
    if call.name == "UserPromptSubmit":
        if is_owner_prompt(call.host, call, session.cron_prompts):
            _owner_plan_prompt(call, session, state, run, now)
        return ""
    if call.name != "PreToolUse":
        return ""
    report = os.path.normpath(run.report)
    written = [
        path
        for path in write_paths(call)
        if os.path.normpath(Path(call.cwd) / path) != report
    ]
    stores = _stores(Path(run.units_repo))
    targets = tuple(_repo_relative(path, call.cwd) for path in written)
    commit = call.is_shell and commits(call.command)
    store = any(_inside(path, call.cwd, stores) for path in written) or (
        call.is_shell
        and names_store(call.command, [str(s) for s in stores], run.report, call.cwd)
    )
    decision = plan_gate(PlanCall(state.held, targets, commit, store))
    if decision.action == "allow":
        return ""
    log_event("plan-gate", run=run.id, session=session_id, tool=call.tool)
    text = plan_text(run.id, decision.reason)
    return render(call.host, Decision("deny", reason=text), "PreToolUse")


# ------------------------------------------------------- claims and scope


@dataclass(frozen=True)
class Fetched:
    """Git answers gathered before the session and run locks are taken, so
    no git subprocess runs while a lock every session shares is held.

    ``claim`` is the session's claim as read then. ``wanted`` says the call
    needed its worktree's changes since the claim's base, and ``changed``
    holds them, or None when git failed. ``snapshot`` is the session's
    ``out_of_scope`` as read then: under the lock, ``changed`` replaces it
    only if no other call of the session changed it meanwhile. ``tree``,
    ``branch`` and ``base`` describe the worktree for a first claim of
    ``AGENT_RUNS_UNIT``.
    """

    claim: Claim | None = None
    wanted: bool = False
    changed: list[str] | None = None
    snapshot: tuple[str, ...] = ()
    tree: str = ""
    branch: str = ""
    base: str | None = None
    integrator_of: str = ""  # a run this session may now be integrator of
    renewal_run: str = ""
    merged: frozenset[str] | None = None
    config_changed: list[str] | None = None


@dataclass(frozen=True)
class _SharedConfig:
    run: Run
    approval: Approval
    integrator: bool


def _units_run(run_id: str | None) -> Run | None:
    run = load_run(run_id) if run_id is not None else None
    if run is None or run.units_repo is None or run.status == "ended":
        return None
    return run


def _integrator_of(call: HookInput, session_id: str) -> str:
    """R12 for hosts with no session variable, such as Grok: the run whose
    integrator this session became by running ``agent-ops integrate``.

    The command must be the call's whole shell command, its output must
    carry the ``Integrator for run <id>:`` line, the session must be bound
    to that run, and ``integrator_refusal`` must allow it. Empty otherwise.
    Unlocked; the caller sets the field under the run lock.
    """
    if call.name not in POST_EVENTS or not call.is_shell:
        return ""
    if not is_agent_ops(call.command, "integrate"):
        return ""
    found = next(
        (m for m in map(_INTEGRATOR.match, call.output.splitlines()) if m), None
    )
    if found is None:
        return ""
    saved = load_session(session_id)
    run = _units_run(found.group(1))
    if saved is None or run is None or run.units_repo is None:
        return ""
    if saved.run_id != run.id or run.integrator_session == session_id:
        return ""
    refused = integrator_refusal(
        Path(run.units_repo), run.id, run.integrator_session, session_id
    )
    if refused is not None:
        log_event("integrator-refused", run=run.id, session=session_id, why=refused)
        return ""
    return run.id


def prefetch(
    call: HookInput, session_id: str, environ: Mapping[str, str], now: float
) -> Fetched:
    """Run the call's git work, unlocked and within the call's git budget."""
    found = _prefetch_claim(call, session_id, environ, now)
    integrator = _integrator_of(call, session_id)
    return replace(found, integrator_of=integrator) if integrator else found


def _call_cwd(call: HookInput) -> str:
    """The shell's selected directory, falling back to the hook directory."""
    selected = call.tool_input.get("workdir", call.tool_input.get("cwd", ""))
    if not isinstance(selected, str) or not selected:
        return call.cwd
    try:
        path = Path(selected)
        return str(path if path.is_absolute() else Path(call.cwd) / path)
    except (OSError, RuntimeError, ValueError):
        return call.cwd


def _prefetch_config_changes(call: HookInput, repo: Path) -> list[str] | None:
    """Changed tracked paths after a shell call, before the hook takes locks."""
    if call.name not in POST_EVENTS or not call.is_shell:
        return None
    tree = git_root(_call_cwd(call))
    if not tree or not _same_repo(Path(tree), repo):
        return None
    return claims.scope_changes(repo, tree, "HEAD")


def record_integrator(session_id: str, run: Run, fetched: Fetched) -> None:
    """Under the run lock: record the session ``_integrator_of`` allowed,
    unless another session became integrator meanwhile."""
    if fetched.integrator_of != run.id:
        return
    if run.integrator_session not in (None, session_id):
        log_event(
            "integrator-refused",
            run=run.id,
            session=session_id,
            why=f"session {run.integrator_session} is the integrator",
        )
        return
    if run.integrator_session is None:
        run.integrator_session = session_id
        log_event("integrator", run=run.id, session=session_id, previous=None)


def _prefetch_claim(
    call: HookInput, session_id: str, environ: Mapping[str, str], now: float
) -> Fetched:
    saved = load_session(session_id)
    run_id = saved.run_id if saved is not None else None
    run = _units_run(run_id or env_run_id(environ))
    if run is None or run.units_repo is None:
        return Fetched()
    repo = Path(run.units_repo)
    mine = claims.held_by(repo, run.id, session_id)
    if mine is None:
        return _prefetch_unclaimed(call, saved, run, repo, environ)
    fetched = _prefetch_held(call, saved, mine, repo)
    if not claims.renew_due(mine, now):
        return fetched
    merged = integration.merged_units(repo, run.id)
    return replace(fetched, renewal_run=run.id, merged=merged)


def _prefetch_held(
    call: HookInput, saved: SessionState | None, mine: Claim, repo: Path
) -> Fetched:
    pending = saved is not None and bool(saved.out_of_scope)
    wanted = (call.name in POST_EVENTS and call.is_shell) or (
        call.name == "PreToolUse" and pending
    )
    return Fetched(
        wanted=wanted,
        snapshot=tuple(saved.out_of_scope) if wanted and saved is not None else (),
        claim=mine,
        changed=claims.scope_changes(repo, mine.worktree, mine.base)
        if wanted
        else None,
    )


def _prefetch_unclaimed(
    call: HookInput,
    saved: SessionState | None,
    run: Run,
    repo: Path,
    environ: Mapping[str, str],
) -> Fetched:
    """The git answers a first claim will need, or none if it cannot apply."""
    changed = _prefetch_config_changes(call, repo)
    unit = environ.get(UNIT_ENV, "").strip()
    if not unit or env_run_id(environ) != run.id:
        return Fetched(config_changed=changed)
    if saved is not None and saved.held_unit:
        return Fetched(config_changed=changed)
    tree = git_root(call.cwd)
    if not tree or not _same_repo(Path(tree), repo):
        return Fetched(config_changed=changed)
    return Fetched(
        tree=tree,
        branch=claims.current_branch(tree),
        base=claims.branch_base(tree, run.id),
        merged=integration.merged_units(repo, run.id),
        config_changed=changed,
    )


def renew(
    session_id: str, run: Run | None, now: float, fetched: Fetched
) -> Claim | None:
    """Renew before hook rules answer so paused workers keep unmerged claims."""
    if run is None or run.units_repo is None or run.status == "ended":
        return None
    repo = Path(run.units_repo)
    mine = claims.held_by(repo, run.id, session_id)
    if mine is not None and fetched.renewal_run == run.id and fetched.claim == mine:
        merged = fetched.merged
        assert merged is not None
        _ = claims.renew(repo, run.id, mine.unit, session_id, now, merged=merged)
    return mine


def _deny(call: HookInput, text: str) -> str:
    return render(call.host, Decision("deny", reason=text), "PreToolUse")


def _same_repo(target: Path, repo: Path) -> bool:
    """Whether a path is in some worktree of ``repo``. Starts no git
    subprocess, so it is safe under the locks."""
    root = git_root(str(target))
    store = store_dir(repo)  # cached by prefetch
    if not root or store is None:
        return False
    return common_dir(Path(root)) == store.parent


def _first_claim(
    call: HookInput,
    session_id: str,
    session: SessionState,
    run: Run,
    now: float,
    environ: Mapping[str, str],
    fetched: Fetched,
) -> tuple[Claim | None, str]:
    """Claim ``AGENT_RUNS_UNIT`` for a session that never held a claim
    (ruling R7). Returns the claim, or the deny for a refused claim.

    A refused claim denies each PreToolUse except reads and ``agent-ops``
    commands.
    """
    unit = environ.get(UNIT_ENV, "").strip()
    repo = Path(run.units_repo or "")
    if (
        run.status == "draining"
        or session.held_unit
        or not unit
        or env_run_id(environ) != run.id
    ):
        return None, ""
    if not fetched.tree or fetched.base is None:
        return None, ""
    merged = fetched.merged if fetched.merged is not None else frozenset[str]()
    try:
        got = claims.claim(
            repo,
            run.id,
            unit,
            session_id,
            fetched.tree,
            fetched.branch,
            now,
            base=fetched.base,
            merged=merged,
        )
    except ValueError:
        got = "unknown"  # not a unit id at all
    if not isinstance(got, str):
        return got, ""
    log_event("claim-refused", run=run.id, session=session_id, unit=unit, reason=got)
    return None, _refusal_deny(call, run, unit, got)


def _refusal_deny(call: HookInput, run: Run, unit: str, reason: Refusal) -> str:
    """The deny for the worker's assigned unit, or an empty reply for allowed calls."""
    if call.name != "PreToolUse" or is_read(call):
        return ""
    if call.is_shell and agent_ops_command(call.command):
        return ""
    return _deny(call, claims.refusal_text(run.id, unit, reason))


def _lost_reply(
    call: HookInput, session_id: str, session: SessionState, run: Run
) -> str:
    """A session whose claim is gone may only read, restore files, write its
    report, or run ``agent-ops``: it is no longer in a claimed unit."""
    if call.name != "PreToolUse" or allowed_while_held(call, [run.report]):
        return ""
    if call.is_shell and (agent_ops_command(call.command) or restores(call.command)):
        return ""
    unit = session.held_unit
    holder = claims.holder_of(Path(run.units_repo or ""), run.id, unit)
    how = (
        f"its claim expired and session {holder} took it over"
        if holder and holder != session_id
        else "its claim was released"
    )
    return _deny(
        call,
        f"Run {run.id}: this session no longer holds unit {unit}: {how}. Claim "
        "a unit again with `agent-ops claim [unit]`, or write what you "
        f"finished to {run.report} and stop.",
    )


@final
class _Scope:
    """What one hook call needs to judge paths for a claimed unit. The
    module map is read at most once per call."""

    def __init__(
        self, run: Run, session_id: str, mine: Claim, unit: Unit, approval: Approval
    ) -> None:
        self.run: Run = run
        self.session_id: str = session_id
        self.mine: Claim = mine
        self.unit: Unit = unit
        self.shared: list[str] = approval.units.integrator_paths
        self.tree: Path = Path(mine.worktree).resolve()
        self.integrator: bool = session_id == run.integrator_session
        grants = (
            approval.units.integrator_config_writes
            if self.integrator
            else unit.config_writes
        )
        self.config_guard = claims.config_guard_for(Path(run.units_repo or ""), grants)
        self._map: ModuleMap | None = None
        scopes = claims.file_scopes(Path(run.units_repo or ""), run.id, approval)
        self.files: frozenset[str] | None = (
            scopes[unit.id] if scopes is not None else None
        )

    def modules(self) -> ModuleMap:
        if self._map is None:
            self._map = modules.load_modules(Path(self.run.units_repo or ""))
            if not self._map.available:
                log_event(
                    "scope-unavailable",
                    run=self.run.id,
                    session=self.session_id,
                    reason=self._map.reason,
                )
        return self._map

    def allowed(self, rel: str) -> bool:
        if self.config_guard.denies(rel):
            return False
        if claims.scope_exempt(rel, self.tree, self.run.report):
            return True
        if self.files is not None:
            return claims.in_scope(
                rel, self.unit, self.files, self.shared, self.integrator
            )
        found = self.modules()
        if not found.available:  # Module lookup fails open (ruling R2).
            return self.integrator or not claims.integrator_path(rel, self.shared)
        return claims.in_scope(rel, self.unit, found, self.shared, self.integrator)

    def config_refusal(self, call: HookInput, dirty: Sequence[str]) -> str:
        """Check each protected target against the grant and its owning worktree."""
        repo = Path(self.run.units_repo or "")
        for root, path in _repo_targets(call, repo):
            if self.config_guard.denies(path):
                if self.restoring(call, dirty) and root == self.tree:
                    continue
                return _config_text(self.run, path, integrator=self.integrator)
            if path in self.config_guard.grants and (
                root != self.tree or not self.allowed(path)
            ):
                return claims.outside_scope_text(self.unit, self.files)
        return ""

    def restoring(self, call: HookInput, dirty: Sequence[str]) -> bool:
        return (
            call.is_shell
            and Path(_call_cwd(call)).resolve() == self.tree
            and config_restore(call.command, self.mine.base, dirty)
        )

    def outside(self, changed: Sequence[str] | None) -> list[str] | None:
        """The changed paths outside the unit; None when there is no fresh
        answer, so the caller keeps what it knew before."""
        if changed is None:
            return None
        return [rel for rel in changed if not self.allowed(rel)]

    def dirty_text(self, found: Sequence[str]) -> str:
        protected = [path for path in found if self.config_guard.denies(path)]
        if protected:
            return (
                _config_text(self.run, protected[0], integrator=self.integrator)
                + " Restore the protected file before going on."
            )
        return (
            f"Unit {self.unit.id} changed paths outside its scope "
            f"({claims.scope_label(self.unit, self.files)}): {', '.join(found)}. Restore each "
            f"one before going on: `git checkout {self.mine.base} -- <path>` for "
            "a file that existed when the branch started. For a new file, "
            "unstage it with `git rm --cached <path>`, or use `git restore "
            "--staged --worktree -- <path>`. Note what you need in the ledger "
            "with `agent-ops need`, or ask the integrator."
        )


def _written(call: HookInput, report: str) -> list[Path]:
    targets = [(Path(call.cwd) / path).resolve() for path in write_paths(call)]
    report_path = Path(report).resolve() if report else None
    return [target for target in targets if target != report_path]


def _repo_targets(call: HookInput, repo: Path) -> list[tuple[Path, str]]:
    """Return literal tool or shell targets with their owning worktree."""
    words = list(write_paths(call))
    if call.is_shell:
        words.extend(shell_paths(call.command))
    here = Path(_call_cwd(call))
    found: list[tuple[Path, str]] = []
    for word in words:
        for item in _word_targets(word, here, repo):
            if item not in found:
                found.append(item)
    return found


def _word_targets(word: str, here: Path, repo: Path) -> list[tuple[Path, str]]:
    """Resolve a literal word before and after following its symlinks."""
    try:
        raw = Path(word)
        target = raw if raw.is_absolute() else here / raw
        candidates = (Path(os.path.normpath(str(target))), target.resolve())
    except (OSError, RuntimeError, ValueError):
        return []
    return [item for target in candidates if (item := _target_item(target, repo))]


def _target_item(target: Path, repo: Path) -> tuple[Path, str] | None:
    root = git_root(str(target.parent))
    if not root or not _same_repo(Path(root), repo):
        return None
    try:
        return Path(root).resolve(), target.relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        return None


def _repo_paths(call: HookInput, repo: Path) -> list[str]:
    return [path for _, path in _repo_targets(call, repo)]


def _config_text(run: Run, path: str, *, integrator: bool) -> str:
    grant = "Integrator config writes" if integrator else "the unit's config_writes"
    return f"Run {run.id}: protected configuration {path} requires exact approval in {grant}."


def _dirty_scope_reply(
    call: HookInput, session: SessionState, scope: _Scope, changed: list[str] | None
) -> str:
    """Keep a worker on its cleanup path after an out-of-scope shell write."""
    if session.out_of_scope:
        found = scope.outside(changed)
        if found is not None:
            session.out_of_scope = found
        settles = is_read(call) or (
            call.is_shell
            and (restores(call.command) or agent_ops_command(call.command))
        )
        if session.out_of_scope and not settles:
            return _deny(call, scope.dirty_text(session.out_of_scope))
    return ""


def _scope_reply(
    call: HookInput, session: SessionState, scope: _Scope, changed: list[str] | None
) -> str:
    """PreToolUse in a claimed worktree: enforce scope and config grants."""
    dirty = _dirty_scope_reply(call, session, scope, changed)
    if dirty:
        return dirty
    refusal = scope.config_refusal(call, session.out_of_scope)
    if refusal:
        return _deny(call, refusal)
    repo = Path(scope.run.units_repo or "")
    for target in _written(call, scope.run.report):
        if target.is_relative_to(scope.tree):
            if scope.allowed(target.relative_to(scope.tree).as_posix()):
                continue
        elif not _same_repo(target, repo):
            continue
        return _deny(call, claims.outside_scope_text(scope.unit, scope.files))
    return ""


def _shared_restore(call: HookInput, dirty: Sequence[str]) -> bool:
    if not call.is_shell or not dirty:
        return False
    here = Path(_call_cwd(call)).resolve()
    relative = [
        str(path.relative_to(here))
        for entry in dirty
        if (path := Path(entry)).is_relative_to(here)
    ]
    return config_restore(call.command, "HEAD", relative)


def _shared_config_reply(
    call: HookInput,
    session: SessionState,
    config: _SharedConfig,
    fetched: Fetched,
) -> str:
    """Record and enforce an unclaimed session's protected config hold."""
    repo = Path(config.run.units_repo or "")
    grants = config.approval.units.integrator_config_writes if config.integrator else []
    guard = claims.config_guard_for(repo, grants)
    if (
        call.name in POST_EVENTS
        and call.is_shell
        and fetched.config_changed is not None
    ):
        root = Path(git_root(_call_cwd(call))).resolve()
        session.out_of_scope = [
            str(root / path) for path in fetched.config_changed if guard.denies(path)
        ]
    if call.name != "PreToolUse":
        return ""
    denied = [path for path in _repo_paths(call, repo) if guard.denies(path)]
    held = session.out_of_scope or denied
    if held and not _shared_restore(call, session.out_of_scope):
        return _config_text(config.run, held[0], integrator=config.integrator)
    return ""


def _shared_reply(
    call: HookInput,
    session_id: str,
    run: Run,
    shared: Sequence[str],
    now: float,
) -> str:
    """A session with no claim may not write in a worktree another session
    holds a live claim on, and only the integrator writes the integrator's
    paths, in any worktree of the repo. The integrator itself is exempt."""
    integrator = session_id == run.integrator_session
    if call.name != "PreToolUse":
        return ""
    if integrator:
        return ""
    repo = Path(run.units_repo or "")
    targets = _written(call, run.report)
    if not targets:
        return ""
    held = claims.live_claims(repo, run.id, now)
    for target in targets:
        owner = next(
            (c for c in held if target.is_relative_to(Path(c.worktree).resolve())),
            None,
        )
        if owner is not None:
            return _deny(
                call,
                f"{target} is in the worktree of unit {owner.unit}, which session "
                f"{owner.holder} holds. Only that session writes there.",
            )
        root = git_root(str(target))
        if not root or not _same_repo(target, repo):
            continue
        rel = target.relative_to(Path(root).resolve()).as_posix()
        if claims.integrator_path(rel, shared):
            return _deny(
                call,
                f"{rel} belongs to the integrator of run {run.id}. Note what you "
                "need in the ledger with `agent-ops need`, or ask the integrator.",
            )
    return ""


def _check_mode_pre(
    call: HookInput,
    session_id: str,
    session: SessionState,
    run: Run,
    unit: Unit | None = None,
) -> str:
    if unit is None and session_id == run.integrator_session:
        return ""
    return mode_gate.mode_pre_reply(
        call, mode_gate.effective_mode(session_id, session, run, unit), run
    )


def _invalid_scope(call: HookInput, run: Run, exc: claims.FileScopeError) -> str:
    if call.name == "PreToolUse" and not allowed_while_held(call, [run.report]):
        return _deny(call, f"Run {run.id}: invalid named-file scope. {exc}")
    return ""


def _scope_step(
    call: HookInput, session: SessionState, scope: _Scope, changed: list[str] | None
) -> str:
    if call.name in POST_EVENTS and call.is_shell:
        _note_out_of_scope(session, scope, changed)
    if call.name != "PreToolUse":
        return ""
    return _check_mode_pre(
        call, scope.session_id, session, scope.run, scope.unit
    ) or _scope_reply(call, session, scope, changed)


def _blocked_reply(
    call: HookInput, session: SessionState, run: Run, state: PlanState, unit: str
) -> str:
    """Tell the holder of a blocked unit, once per block, why the integrator
    blocked it and how to bring it back."""
    rows = state.units.units if state.units is not None else []
    if not any(row.id == unit and row.status == "blocked" for row in rows):
        return ""
    folder = units.units_dir(Path(run.units_repo or ""), run.id)
    if folder is None:
        return ""
    latest = None
    for entry in ledger.read(folder):
        if entry.kind == ledger.BLOCKED and entry.fields.get("unit") == unit:
            latest = entry
    if latest is None or latest.time <= session.blocked_told:
        return ""
    session.blocked_told = latest.time
    why = latest.fields.get("text")
    return _deny(
        call,
        f"Run {run.id}: the integrator blocked unit {unit}: "
        f"{why if isinstance(why, str) and why else 'see agent-ops status'}. Fix "
        "it on this branch and commit, run `agent-ops units unblock "
        f"{unit}`, then `agent-ops units done {unit}` again.",
    )


def claim_step(
    call: HookInput,
    session_id: str,
    session: SessionState,
    run: Run,
    now: float,
    state: PlanState,
    environ: Mapping[str, str],
    fetched: Fetched,
    mine: Claim | None,
) -> str:
    """Claims and the scope gate, once the plan is approved.

    Always enforced in a run with units (ruling R6). ``mine`` is the
    session's claim, already renewed by ``renew``. After a shell call the
    claim's worktree is compared with its base, and paths changed outside
    the unit deny the next call until they are restored. A session whose
    claim is gone is denied all but reads, restores and ``agent-ops``.
    """
    approval = state.approval
    if run.units_repo is None:
        return ""
    if state.held or approval is None:
        return _check_mode_pre(call, session_id, session, run)
    mine, reply = _session_claim(
        call, session_id, session, run, now, environ, fetched, mine
    )
    if reply is not None:
        return reply
    if mine is None:
        integrator = session_id == run.integrator_session
        config_reply = _shared_config_reply(
            call, session, _SharedConfig(run, approval, integrator), fetched
        )
        if config_reply:
            return _deny(call, config_reply)
        return _check_mode_pre(call, session_id, session, run) or _shared_reply(
            call, session_id, run, approval.units.integrator_paths, now
        )
    session.held_unit = mine.unit
    unit = next((u for u in approval.units.units if u.id == mine.unit), None)
    if unit is None:
        return ""
    if call.name == "PreToolUse":
        told = _blocked_reply(call, session, run, state, unit.id)
        if told:
            return told
    try:
        scope = _Scope(run, session_id, mine, unit, approval)
    except claims.FileScopeError as exc:
        return _invalid_scope(call, run, exc)
    return _scope_step(
        call, session, scope, _fresh_changes(session, run, mine, fetched)
    )


def _session_claim(
    call: HookInput,
    session_id: str,
    session: SessionState,
    run: Run,
    now: float,
    environ: Mapping[str, str],
    fetched: Fetched,
    mine: Claim | None,
) -> tuple[Claim | None, str | None]:
    """The session's claim, taking its first one if it has none, and the
    reply that ends the step; None when the step goes on."""
    if mine is not None:
        return mine, None
    if session.held_unit:
        return None, _lost_reply(call, session_id, session, run)
    mine, reply = _first_claim(call, session_id, session, run, now, environ, fetched)
    return mine, reply or None


def _fresh_changes(
    session: SessionState, run: Run, mine: Claim, fetched: Fetched
) -> list[str] | None:
    """The prefetched changed paths, when they are still this claim's and
    still current; None otherwise."""
    seen = fetched.claim
    same = seen is not None and (seen.unit, seen.worktree, seen.base) == (
        mine.unit,
        mine.worktree,
        mine.base,
    )
    if same and fetched.wanted and fetched.changed is None:
        log_event("scope-git-failed", run=run.id, worktree=mine.worktree)
    # A newer call of this session may have changed out_of_scope since the
    # prefetch; then its answer wins over this stale one.
    fresh = same and fetched.snapshot == tuple(session.out_of_scope)
    return fetched.changed if fresh else None


def _note_out_of_scope(
    session: SessionState, scope: _Scope, changed: list[str] | None
) -> None:
    """After a shell call, keep the paths changed outside the unit."""
    found = scope.outside(changed)
    if found is not None:
        session.out_of_scope = found
    if found:
        log_event(
            "out-of-scope",
            run=scope.run.id,
            session=scope.session_id,
            unit=scope.unit.id,
            paths=found,
        )
