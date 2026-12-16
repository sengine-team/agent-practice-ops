"""Resolve the integration branch and check whether a dispatch can land."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import briefs
from agent_ops.dispatch_worktree_store import INTEGRATION_BLOCKER_PREFIX, worker_reports

if TYPE_CHECKING:
    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree_store import DispatchWorktree, IntegrateResult

CONFIG_KEY = "agent-ops.integrationBranch"
_BRANCH_DECLARATION = re.compile(
    r"\bintegration branch(?: is |:\s*(?:\*\*\s*)?)`([^`\s]+)`", re.IGNORECASE
)
_GATE_PASS = re.compile(r"\A(?!.*gate: fail).*gate: pass", re.IGNORECASE | re.DOTALL)
_COMMIT_SHA = re.compile(r"(?i)(?<![0-9a-f])commit:\s*([0-9a-f]{40,64})(?![0-9a-f])")
_NO_REPORT = briefs.Brief("", "", "", "", "decision", 0.0, resolved=0.0)


def _brief_rank(
    rec: DispatchWorktree, brief: briefs.Brief
) -> tuple[bool, bool, bool, float]:
    """Open blockers, then open decisions, then info briefs. Newest ``created`` breaks a tie.

    A resolved blocker or decision stays behind every info brief, including one filed
    by another division. It no longer ties with a gate pass.
    """
    open_hold = brief.severity != "info" and brief.resolved is None
    later_kind = brief.severity != "blocker" if open_hold else brief.severity != "info"
    return (not open_hold, later_kind, brief.division != rec.division, -brief.created)


def _deciding_brief(rec: DispatchWorktree, state_dir: Path | None) -> briefs.Brief:
    """The brief that decides the merge: an open hold sorts ahead of a gate pass."""
    return min(
        (b for b in worker_reports(state_dir) if b.run_id == rec.dispatch_id),
        key=lambda brief: _brief_rank(rec, brief),
        default=_NO_REPORT,
    )


def gate_readiness(
    rec: DispatchWorktree, state_dir: Path | None
) -> IntegrateResult | None:
    """Hold the merge until an ``info`` brief says ``gate: pass`` and no hold is open.

    An open ``decision`` or ``blocker`` brief for the run sorts first and holds it.
    """
    head = _deciding_brief(rec, state_dir)
    if head.severity == "info" and _GATE_PASS.search(f"{head.title}\n{head.summary}"):
        return None
    held = head.severity != "info" and head.resolved is None
    why = f"open {head.severity} brief" if held else "no 'gate: pass' info brief"
    return rec.result(
        "pending", f"waiting for worker gate brief ({why})", brief_id=head.id
    )


def commit_refusal(
    rec: DispatchWorktree, oid: str, state_dir: Path | None
) -> IntegrateResult | None:
    """Refuse a merge unless the deciding gate brief names ``oid`` in full.

    A short hash is not a record of the tip. The newest gate brief wins, so a
    later brief can name the tip the worker actually committed.
    """
    head = _deciding_brief(rec, state_dir)
    text = f"{head.title}\n{head.summary}"
    if head.severity != "info" or _GATE_PASS.search(text) is None:
        return None
    recorded = _COMMIT_SHA.findall(text)
    if oid.lower() in {item.lower() for item in recorded}:
        return None
    if recorded:
        detail = (
            f"gate brief {head.id} records commit {', '.join(recorded)}"
            f" but branch tip is {oid}"
        )
    else:
        detail = f"gate brief {head.id} records no commit SHA"
    return rec.result("pending", detail, brief_id=head.id)


def _profile_base(source: str) -> str:
    try:
        base: object = tomllib.loads(source).get("base")
    except tomllib.TOMLDecodeError as err:
        raise ValueError(f"Invalid `agent-verify.toml`. {err}") from err
    if not isinstance(base, str) or not base.strip():
        raise ValueError("Set `base` to the integration branch in `agent-verify.toml`.")
    return base


def _conventional_branches(repo: str, git: Runner) -> set[str]:
    refs = git(
        [
            "-C",
            repo,
            "for-each-ref",
            "--format=%(refname:lstrip=2)",
            "refs/heads/main",
            "refs/heads/master",
        ]
    )
    if refs.returncode != 0:
        raise ValueError("Could not list local integration branches.")
    return {"main", "master"}.intersection(refs.stdout.splitlines())


def _declared_branches(repo: str, ref: str, git: Runner) -> set[str]:
    profile = git(["-C", repo, "show", f"{ref}:agent-verify.toml"])
    if profile.returncode == 0:
        return {_profile_base(profile.stdout)}
    agents = git(["-C", repo, "show", f"{ref}:AGENTS.md"])
    return {match[1] for match in _BRANCH_DECLARATION.finditer(agents.stdout)}


def _configured_branch(repo: str, git: Runner) -> str | None:
    """Read the uncommitted local declaration, for forks whose `master` tracks upstream."""
    found = git(["-C", repo, "config", "--local", "--get", CONFIG_KEY])
    branch = found.stdout.strip()
    if found.returncode == 1:
        return None
    ref = git(["-C", repo, "rev-parse", "--verify", "-q", f"refs/heads/{branch}"])
    if found.returncode or not branch or ref.returncode:
        raise ValueError(
            f"Set git config `{CONFIG_KEY}` to a local branch, not `{branch}`."
        )
    return branch


def integration_branch(repo: str, git: Runner) -> str:
    """Prefer local git config, then declarations on established branches, then HEAD."""
    if (configured := _configured_branch(repo, git)) is not None:
        return configured
    defaults = _conventional_branches(repo, git)
    branches = {
        target
        for default in sorted(defaults)
        for target in _declared_branches(repo, f"refs/heads/{default}", git)
    }
    if not branches:
        head = _declared_branches(repo, "HEAD", git)
        # A declaration found only on a feature branch cannot override a local default.
        branches = defaults | head
    if len(branches) != 1:
        raise ValueError(
            "Commit a single integration branch declaration in `agent-verify.toml` "
            "or `AGENTS.md` on the local `main` or `master` branch if present, "
            f"or set it with `git config {CONFIG_KEY} <branch>`."
        )
    return branches.pop()


def defer_integration(
    rec: DispatchWorktree, detail: str, summary: str, state_dir: Path | None
) -> IntegrateResult:
    brief = briefs.add_brief(
        briefs.BriefInput(
            division=rec.division,
            title=f"{INTEGRATION_BLOCKER_PREFIX}{Path(rec.repo).name}",
            summary=summary,
            severity="blocker",
            repo=Path(rec.repo).name,
            run_id=rec.dispatch_id,
        ),
        state_dir=state_dir,
        reuse_open=True,
    )
    return rec.result("deferred", detail, brief_id=brief.id)


def check_checkout(
    rec: DispatchWorktree, target: str, git_run: Runner, state_dir: Path | None
) -> IntegrateResult | None:
    head = git_run(["-C", rec.repo, "symbolic-ref", "-q", "HEAD"])
    branch = head.stdout.strip().removeprefix("refs/heads/")
    if head.returncode == 0 and head.stdout.strip() == f"refs/heads/{target}":
        return None
    current = f"on `{branch}`" if branch else "detached or unavailable"
    return defer_integration(
        rec,
        "integration branch is not checked out",
        f"The primary checkout is {current}. Check out the integration branch `{target}` to retry.",
        state_dir,
    )


def _main_readiness(
    rec: DispatchWorktree, git_run: Runner, state_dir: Path | None
) -> IntegrateResult | None:
    main = git_run(["-C", rec.repo, "status", "--porcelain", "--untracked-files=no"])
    if main.returncode != 0:
        return rec.result("deferred", "cannot read main repo status")
    if not main.stdout.strip():
        return None
    return defer_integration(
        rec,
        "main repo dirty",
        f"Tracked changes in the main checkout at `{rec.repo}` are blocking "
        "dispatch integration. Review them with `git status`. Integration "
        "will retry once the checkout is clean.",
        state_dir,
    )


def merge_readiness(
    rec: DispatchWorktree, target: str, git_run: Runner, state_dir: Path | None
) -> IntegrateResult | None:
    blocked = _main_readiness(rec, git_run, state_dir)
    if blocked is not None:
        return blocked
    base = git_run(
        [
            "-C",
            rec.repo,
            "merge-base",
            "--is-ancestor",
            rec.base_commit,
            f"refs/heads/{target}",
        ]
    )
    if base.returncode != 0:
        return defer_integration(
            rec,
            "dispatch base is not verified on the integration branch",
            f"Could not verify dispatch base `{rec.base_commit}` on integration branch `{target}`. "
            "Review the worker commits and integrate them manually if the base has diverged.",
            state_dir,
        )
    return check_checkout(rec, target, git_run, state_dir)
