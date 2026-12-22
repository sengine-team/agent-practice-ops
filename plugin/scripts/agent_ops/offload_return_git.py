"""Fetch a remote dispatch branch and hand it to the normal dispatch merge."""

from __future__ import annotations

import re
import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import briefs, dispatch_worktree
from agent_ops.commands import make_runner
from agent_ops.offload_return_receipts import copy_receipts

if TYPE_CHECKING:
    from agent_ops.brief_records import Brief
    from agent_ops.commands import CommandResult, Runner
    from agent_ops.offload_return import RemoteDispatch

PEER_SSH = "peer-ssh"
GIT_SSH_ENV = {"GIT_SSH_COMMAND": PEER_SSH, "GIT_SSH_VARIANT": "ssh"}
"""Fetch over this machine's master to the host; the host never connects back."""
_GATE_PASS = re.compile(r"\A(?!.*gate: fail).*gate: pass", re.IGNORECASE | re.DOTALL)
_GATE_SHA = re.compile(r"(?i)(?<![0-9a-f])commit:\s*([0-9a-f]{40,64})(?![0-9a-f])")


def gate_passed(report: Brief) -> bool:
    """True for an ``info`` brief that says ``gate: pass``, as the dispatch prompt asks."""
    text = f"{report.title}\n{report.summary}"
    return report.severity == "info" and bool(_GATE_PASS.search(text))


def _gate_commit(report: Brief | None) -> str:
    if report is None or not gate_passed(report):
        return ""
    found = _GATE_SHA.search(f"{report.title}\n{report.summary}")
    return found.group(1).lower() if found else ""


def _last(done: CommandResult, fallback: str) -> str:
    lines = done.stderr.strip().splitlines()
    return lines[-1] if lines else fallback


def return_branch(
    rec: RemoteDispatch,
    git: Runner | None,
    state_dir: Path | None,
    *,
    ssh: Runner | None = None,
    report: Brief | None = None,
) -> tuple[RemoteDispatch, str]:
    """Fetch a branch for integration, or save it for manual review after a blocker.

    A tip already in HEAD counts as merged only when it advanced past the recorded
    base, or, for a legacy record with no base, when the gate brief names that tip.
    """
    from agent_ops import merge_holds

    merge_holds.require_pickup(rec.dispatch_id)
    blocked = report is not None and report.severity == "blocker"
    run = make_runner("git", seconds=120.0, env=GIT_SSH_ENV) if git is None else git
    tip, base, err = _fetch(rec, run)
    if err:
        return rec, err
    if not base:
        return _wrong_base(rec, (tip, base), state_dir)
    gate = _gate_commit(report)
    merged = _merged(rec, tip, gate, run)
    if merged or tip == base:
        status, why = (
            ("merged", "already merged") if merged else ("returned", "no commits")
        )
        dispatch_worktree.finish_records(rec.dispatch_id, status, state_dir)
        done = replace(rec, status="returned", base_commit=base, detail=why)
        said = f"is {why} at {tip[:7]}" if merged else "returned no commits"
        return done, f"Remote dispatch {rec.dispatch_id} on {rec.host} {said}."
    if report is not None and not blocked and gate != tip:
        err = f"Waiting for a gate brief naming dispatch/{rec.dispatch_id} at {tip}."
    elif ssh is not None:
        err = copy_receipts(rec, tip, run, ssh)
    if err:
        return rec, err
    if blocked:
        return _save_blocked(rec, run, tip, base, state_dir)
    with dispatch_worktree.dispatch_lock(Path(rec.repo), state_dir):
        return _track_worktree(rec, run, tip, base, state_dir=state_dir)


def _track_worktree(
    rec: RemoteDispatch, run: Runner, tip: str, base: str, *, state_dir: Path | None
) -> tuple[RemoteDispatch, str]:
    branch = f"dispatch/{rec.dispatch_id}"
    path = Path(rec.repo) / ".worktrees" / f"dispatch-{rec.dispatch_id}"
    if not path.is_dir():
        added = run(["-C", rec.repo, "worktree", "add", "-b", branch, str(path), tip])
        if added.returncode != 0:
            why = _last(added, "git worktree add failed")
            return rec, f"Could not check out returned {branch} at {path}: {why}"
    head = run(["-C", str(path), "rev-parse", "HEAD"])
    current = run(["-C", str(path), "symbolic-ref", "-q", "HEAD"])
    if (
        head.returncode
        or current.returncode
        or head.stdout.strip() != tip
        or current.stdout.strip() != f"refs/heads/{branch}"
    ):
        return (
            rec,
            f"Expected {branch} at {tip} in {path}. Existing checkout left intact.",
        )
    tracked = dispatch_worktree.DispatchWorktree(
        rec.dispatch_id,
        rec.division,
        rec.repo,
        str(path),
        branch,
        base,
        rec.agent,
        time.time(),
        scope=rec.scope,
        design=rec.design,
    )
    dispatch_worktree.upsert_record(tracked, state_dir)
    done = replace(rec, status="returned", base_commit=base, detail=tip)
    return (
        done,
        f"Returned {branch} ({tip[:7]}) from {rec.host}; integration merges it next.",
    )


def _save_blocked(
    rec: RemoteDispatch, run: Runner, tip: str, base: str, state_dir: Path | None
) -> tuple[RemoteDispatch, str]:
    branch = f"offload/{rec.dispatch_id}"
    ref = f"refs/heads/{branch}"
    saved = run(["-C", rec.repo, "update-ref", ref, tip, ""])
    if saved.returncode != 0:
        # A previous attempt may have saved the ref before recording the return.
        existing = run(["-C", rec.repo, "rev-parse", "--verify", ref])
        if existing.returncode != 0 or existing.stdout.strip() != tip:
            why = _last(saved, "git update-ref failed")
            return rec, f"Could not save {branch}: {why}"
    dispatch_worktree.finish_records(rec.dispatch_id, "returned", state_dir)
    done = replace(rec, status="returned", base_commit=base, detail=tip)
    return done, f"Returned {branch} ({tip[:7]}) from {rec.host} for manual review."


def _fetch(rec: RemoteDispatch, run: Runner) -> tuple[str, str, str]:
    """Return ``(tip, base, error)``; an unrelated branch has no base."""
    from agent_ops import merge_holds

    merge_holds.require_pickup(rec.dispatch_id)
    repo, did = rec.repo, rec.dispatch_id
    scratch = f"refs/offload/returns/{did}"
    url = f"{rec.ssh_host}:{rec.remote_path}"
    spec = f"+refs/heads/dispatch/{did}:{scratch}"
    fetched = run(["-C", repo, "fetch", "--no-tags", url, spec])
    if fetched.returncode != 0:
        why = _last(fetched, "git fetch failed")
        return "", "", f"Could not fetch dispatch/{did} from {rec.host}: {why}"
    read = run(["-C", repo, "rev-parse", "--verify", f"{scratch}^{{commit}}"])
    _ = run(["-C", repo, "update-ref", "-d", scratch])
    tip = read.stdout.strip()
    if read.returncode != 0 or not tip:
        why = _last(read, "no commit at the fetched ref")
        return "", "", f"Could not read dispatch/{did} fetched from {rec.host}: {why}"
    base = (
        rec.base_commit or run(["-C", repo, "merge-base", tip, "HEAD"]).stdout.strip()
    )
    ancestor = run(["-C", repo, "merge-base", "--is-ancestor", base or "-", tip or "-"])
    return (tip, base, "") if ancestor.returncode == 0 else (tip, "", "")


def _merged(rec: RemoteDispatch, tip: str, gate_commit: str, run: Runner) -> bool:
    advanced = tip != rec.base_commit if rec.base_commit else tip == gate_commit
    return advanced and _in_head(rec.repo, tip, run)


def _in_head(repo: str, tip: str, run: Runner) -> bool:
    return run(["-C", repo, "merge-base", "--is-ancestor", tip, "HEAD"]).returncode == 0


def _wrong_base(
    rec: RemoteDispatch, found: tuple[str, str], state_dir: Path | None
) -> tuple[RemoteDispatch, str]:
    tip, base = found
    summary = (
        f"Branch dispatch/{rec.dispatch_id} fetched from {rec.host} ({rec.remote_path}) "
        f"at {tip or 'no commit'} does not descend from its base {base or 'unknown'}. "
        "Nothing was merged. Inspect the remote workspace before redispatching."
    )
    brief = briefs.add_brief(
        briefs.BriefInput(
            division=rec.division,
            title=f"Remote dispatch {rec.dispatch_id} returned an unrelated branch",
            summary=summary,
            severity="blocker",
            repo=Path(rec.repo).name,
            run_id=rec.dispatch_id,
        ),
        state_dir=state_dir,
    )
    return replace(rec, status="closed", detail=f"wrong base ({brief.id})"), summary
