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

import hashlib
import os
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, final

from agent_ops import (
    modules,
    scope_gate_plan,
    scope_gate_prefetch,
    units,
)
from agent_ops.decide import Decision
from agent_ops.gates import git_root
from agent_ops.hosts import (
    POST_EVENTS,
    HookInput,
    agent_ops_command,
    allowed_while_held,
    config_restore,
    is_read,
    render,
    repo_target,
    restore_targets,
    restores,
    shell_paths,
    write_paths,
)
from agent_ops.runs import env_run_id, load_session, log_event
from agent_ops.scope_gate_prefetch import UNIT_ENV, Fetched
from agent_ops.scope_gate_prefetch import call_cwd as _call_cwd
from agent_ops.scope_gate_prefetch import same_repo as _same_repo

drain_reply = scope_gate_plan.drain_reply
is_agent_ops = scope_gate_plan.is_agent_ops
plan_step = scope_gate_plan.plan_step

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_ops import claims
    from agent_ops.claims import Claim, Refusal
    from agent_ops.declare import Run
    from agent_ops.modules import ModuleMap
    from agent_ops.runs import SessionState
    from agent_ops.units import Approval, PlanState, Unit


@dataclass(frozen=True)
class _SharedConfig:
    run: Run
    approval: Approval
    integrator: bool


@dataclass(frozen=True)
class _ClaimStep:
    """The stable inputs shared across one claim-gate decision."""

    session_id: str
    session: SessionState
    run: Run
    now: float
    state: PlanState
    approval: Approval
    environ: Mapping[str, str]
    fetched: Fetched
    repo: Path


def _deny(call: HookInput, text: str) -> str:
    return render(call.host, Decision("deny", reason=text), "PreToolUse")


def _deny_logged(
    call: HookInput,
    text: str,
    scope: _Scope,
    session: SessionState,
    deny: tuple[str, Sequence[str]],
) -> str:
    """Deny, logging one ``hook-deny`` per session and signature for thrash."""
    kind, paths = deny
    raw = "\0".join([kind, *sorted(paths)])
    signature = hashlib.sha256(raw.encode()).hexdigest()[:16]
    folder = units.units_dir(Path(scope.run.units_repo or ""), scope.run.id)
    if folder is not None and session.last_deny_signature != signature:
        from agent_ops import ledger

        ledger.append(
            folder,
            "hook-deny",
            scope.now,
            unit=scope.unit.id,
            session=scope.session_id,
            signature=signature,
            deny_kind=kind,
            paths=sorted(paths),
        )
        session.last_deny_signature = signature
    return _deny(call, text)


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
    from agent_ops import claims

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
            environ=environ,
            run_locked=True,
            active_run=run,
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
    from agent_ops import claims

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
    from agent_ops import claims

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
        self,
        run: Run,
        session_id: str,
        mine: Claim,
        unit: Unit,
        approval: Approval,
        now: float = 0.0,
    ) -> None:
        self.run: Run = run
        self.now: float = now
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
        from agent_ops import claims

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
        from agent_ops import claims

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

    def config_refusal(
        self, call: HookInput, dirty: Sequence[str], head_same: frozenset[str]
    ) -> str:
        """Check each protected target against the grant and its owning worktree."""
        repo = Path(self.run.units_repo or "")
        from agent_ops import claims

        for root, path in _repo_targets(call, repo):
            if self.config_guard.denies(path):
                if self.restoring(call, dirty, head_same) and root == self.tree:
                    continue
                text = _config_text(self.run, path, integrator=self.integrator)
                if restores(call.command):
                    text += self._hook_restore_hint()
                return text
            if path in self.config_guard.grants and (
                root != self.tree or not self.allowed(path)
            ):
                return claims.outside_scope_text(self.unit, self.files)
        return ""

    def restoring(
        self, call: HookInput, dirty: Sequence[str], head_same: frozenset[str]
    ) -> bool:
        """Whether this command puts paths back without writing agent content.

        Out-of-scope paths restore from the claim base. A protected path may
        also restore from HEAD when a git hook dirtied it. HEAD is allowed
        only for paths whose blob already matches the claim base, so the
        command cannot take config from another commit.
        """
        if not call.is_shell or Path(_call_cwd(call)).resolve() != self.tree:
            return False
        if config_restore(call.command, self.mine.base, dirty):
            return True
        targets = restore_targets(call.command, "HEAD", clean=False)
        if targets is None:
            return False
        plain = [repo_target(path) for path in targets]
        if any(path is None for path in plain):
            return False
        names = [path for path in plain if path is not None]
        return set(names) <= head_same and all(
            self.config_guard.denies(path) for path in names
        )

    def _hook_restore_hint(self) -> str:
        return (
            " Discard hook edits with `git checkout HEAD -- <path>`"
            f" or `git checkout {self.mine.base} -- <path>`."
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
                + self._hook_restore_hint()
            )
        from agent_ops import claims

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
            found = session.out_of_scope
            protected = [p for p in found if scope.config_guard.denies(p)]
            deny = ("config", protected) if protected else ("dirty", found)
            return _deny_logged(call, scope.dirty_text(found), scope, session, deny)
    return ""


def _scope_reply(
    call: HookInput,
    session: SessionState,
    scope: _Scope,
    changed: list[str] | None,
    head_same: frozenset[str],
) -> str:
    """PreToolUse in a claimed worktree: enforce scope and config grants."""
    dirty = _dirty_scope_reply(call, session, scope, changed)
    if dirty:
        return dirty
    refusal = scope.config_refusal(call, session.out_of_scope, head_same)
    repo = Path(scope.run.units_repo or "")
    if refusal:
        held = [p for _, p in _repo_targets(call, repo) if scope.config_guard.denies(p)]
        if not held:
            return _deny(call, refusal)
        return _deny_logged(call, refusal, scope, session, ("config", held))
    from agent_ops import claims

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
    from agent_ops import claims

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
    from agent_ops import claims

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
    from agent_ops import mode_gate

    return mode_gate.mode_pre_reply(
        call, mode_gate.effective_mode(session_id, session, run, unit), run
    )


def _invalid_scope(call: HookInput, run: Run, exc: claims.FileScopeError) -> str:
    if call.name == "PreToolUse" and not allowed_while_held(call, [run.report]):
        return _deny(call, f"Run {run.id}: invalid named-file scope. {exc}")
    return ""


def _scope_step(
    call: HookInput,
    session: SessionState,
    scope: _Scope,
    changed: list[str] | None,
    head_same: frozenset[str],
) -> str:
    if call.name in POST_EVENTS and call.is_shell:
        _note_out_of_scope(session, scope, changed)
    if call.name != "PreToolUse":
        return ""
    return _check_mode_pre(
        call, scope.session_id, session, scope.run, scope.unit
    ) or _scope_reply(call, session, scope, changed, head_same)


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
    from agent_ops import ledger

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
    step = _ClaimStep(
        session_id,
        session,
        run,
        now,
        state,
        approval,
        environ,
        fetched,
        Path(run.units_repo),
    )
    if mine is None:
        return _unclaimed_step(call, step)
    return _claimed_step(call, step, mine)


def _unclaimed_step(call: HookInput, step: _ClaimStep) -> str:
    """Enforce shared paths for a session that holds no unit claim."""
    from agent_ops import worker_slots

    if (
        call.name == "PreToolUse"
        and worker_slots.capped(step.state)
        and (step.environ.get(UNIT_ENV) or step.environ.get(worker_slots.TOKEN))
        and not is_read(call)
    ):
        return _deny(call, "Worker reservation or lease missing.")
    config_reply = _shared_config_reply(
        call,
        step.session,
        _SharedConfig(
            step.run,
            step.approval,
            step.session_id == step.run.integrator_session,
        ),
        step.fetched,
    )
    if config_reply:
        return _deny(call, config_reply)
    return _check_mode_pre(
        call, step.session_id, step.session, step.run
    ) or _shared_reply(
        call,
        step.session_id,
        step.run,
        step.approval.units.integrator_paths,
        step.now,
    )


def _claimed_step(call: HookInput, step: _ClaimStep, mine: Claim) -> str:
    """Apply worker and file-scope checks for the holder of one unit claim."""
    step.session.held_unit = mine.unit
    unit = next((u for u in step.approval.units.units if u.id == mine.unit), None)
    if unit is None:
        return _deny(call, "Claimed unit missing.") if call.name == "PreToolUse" else ""
    pre_reply = _claimed_pre_step(call, step, mine, unit)
    if pre_reply:
        return pre_reply
    from agent_ops import claims

    try:
        scope = _Scope(step.run, step.session_id, mine, unit, step.approval, step.now)
    except claims.FileScopeError as exc:
        return _invalid_scope(call, step.run, exc)
    reply = _scope_step(
        call,
        step.session,
        scope,
        _fresh_changes(step.session, step.run, mine, step.fetched),
        step.fetched.head_matches_base,
    )
    if not reply and _worker_slot_lost(call, step, mine):
        return _deny(call, "Worker reservation or lease is no longer current.")
    return reply


def _claimed_pre_step(
    call: HookInput,
    step: _ClaimStep,
    mine: Claim,
    unit: Unit,
) -> str:
    """Check a claimed worker's admission and blocked state before its call."""
    if call.name != "PreToolUse":
        return ""
    from agent_ops import claims, worker_slots

    if worker_slots.capped(step.state) and not claims.tool_slot(
        step.repo,
        step.run.id,
        mine,
        step.now,
        claims.ToolCheck(step.environ, "", active_run=step.run),
    ):
        return _deny(call, "Worker reservation or lease is no longer current.")
    return _blocked_reply(call, step.session, step.run, step.state, unit.id)


def _worker_slot_lost(
    call: HookInput,
    step: _ClaimStep,
    mine: Claim,
) -> bool:
    """Whether this PreToolUse call lost its reservation after scope checks."""
    from agent_ops import claims

    return call.name == "PreToolUse" and not claims.tool_slot(
        step.repo,
        step.run.id,
        mine,
        step.now,
        claims.ToolCheck(
            step.environ, call.tool_id or call.tool or "unknown", active_run=step.run
        ),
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


def _integrator_of(call: HookInput, session_id: str) -> str:
    """The run whose integrator this session became by running ``agent-ops integrate``."""
    if (
        call.name not in POST_EVENTS
        or not call.is_shell
        or not is_agent_ops(call.command, "integrate")
    ):
        return ""
    from agent_ops.integrate import INTEGRATOR_LINE, integrator_refusal

    line = re.compile(rf"{INTEGRATOR_LINE} (r-\d{{8}}-\d{{4}}-[0-9a-f]{{4}}):")
    found = next((m for m in map(line.match, call.output.splitlines()) if m), None)
    saved = load_session(session_id) if found is not None else None
    run = scope_gate_prefetch.units_run(found.group(1)) if found is not None else None
    if (
        saved is None
        or run is None
        or run.units_repo is None
        or saved.run_id != run.id
        or run.integrator_session == session_id
    ):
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
    found = scope_gate_prefetch.prefetch_claim(call, session_id, environ, now)
    integrator = _integrator_of(call, session_id)
    return replace(found, integrator_of=integrator) if integrator else found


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


def renew(
    session_id: str,
    run: Run | None,
    now: float,
    fetched: Fetched,
    environ: Mapping[str, str] | None = None,
) -> Claim | None:
    """Renew before hook rules answer so paused workers keep unmerged claims."""
    if run is None or run.units_repo is None or run.status == "ended":
        return None
    repo = Path(run.units_repo)
    from agent_ops import claims

    mine = claims.held_by(repo, run.id, session_id)
    if mine is not None and fetched.renewal_run == run.id and fetched.claim != mine:
        raise RenewalDenied
    if mine is not None and fetched.renewal_run == run.id and fetched.claim == mine:
        merged = fetched.merged
        assert merged is not None
        if not claims.renew(
            repo,
            run.id,
            mine.unit,
            session_id,
            now,
            merged=merged,
            environ=environ,
            run_locked=True,
        ):
            raise RenewalDenied
    return mine


class RenewalDenied(ValueError):
    """The current session could not renew its claim."""


def renewal_denied(call: HookInput) -> str:
    return _deny(call, "Worker lease renewal refused. No tool was admitted.")
