"""Resolve the integration branch and check whether a dispatch can land."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import briefs, local_publication
from agent_ops.verification_cli import verification_push

if TYPE_CHECKING:
    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree_store import DispatchWorktree

from agent_ops.dispatch_merge_readiness import commit_refusal as commit_refusal
from agent_ops.dispatch_merge_readiness import gate_readiness as gate_readiness
from agent_ops.dispatch_merge_readiness import write_scope_error as write_scope_error

CONFIG_KEY = "agent-ops.integrationBranch"
_BRANCH_DECLARATION = re.compile(
    r"\bintegration branch(?: is |:\s*(?:\*\*\s*)?)`([^`\s]+)`", re.IGNORECASE
)


def _profile_base(source: str) -> str:
    try:
        base: object = tomllib.loads(source).get("base")
    except tomllib.TOMLDecodeError as err:
        raise ValueError(f"Invalid `agent-verify.toml`. {err}") from err
    if not isinstance(base, str) or not base.strip():
        raise ValueError("Set `base` to the integration branch in `agent-verify.toml`.")
    return base


def _conventional_branches(repo: str, git: Runner) -> set[str]:
    args = ["-C", repo, "for-each-ref", "--format=%(refname:lstrip=2)"]
    refs = git([*args, "refs/heads/main", "refs/heads/master"])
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


def _resolve_failure(hold: verification_push.PushHold, state_dir: Path | None) -> None:
    """Resolve only the push blocker created for this exact destination."""
    if not hold.brief_id:
        return
    title = f"Push failed for {Path(hold.repo).name} `{hold.remote}/{hold.target}`"
    for item in briefs.list_briefs(state_dir=state_dir):
        if (item.id, item.repo, item.severity, item.title) == (
            hold.brief_id,
            hold.repo,
            "blocker",
            title,
        ):
            _ = briefs.resolve_brief(item.id, state_dir=state_dir)
            return


def _retry_publication(
    hold: verification_push.PushHold,
    git: Runner,
    state_dir: Path | None,
) -> bool:
    """Publish only the recorded tip, never later local work."""
    repo, target, remote = hold.repo, hold.target, hold.remote
    tip = git(["-C", repo, "rev-parse", "--verify", "-q", f"refs/heads/{target}"])
    if tip.returncode or not hold.retry or tip.stdout.strip() != hold.commit:
        return False
    if (
        verification_push.push_hold(repo, target, remote=remote, state_dir=state_dir)
        != hold
    ):
        return False
    checked = verification_push.publish_tip(repo, remote, target, hold.commit, git)
    return checked.on_origin and verification_push.clear_push_hold(
        repo, target, remote=remote, expected=hold, state_dir=state_dir
    )


def push_hold_detail(
    repo: str,
    target: str,
    git_run: Runner,
    *,
    remote: str = "origin",
    state_dir: Path | None = None,
) -> tuple[str, str] | None:
    """Return ``(detail, brief_id)`` when ``target`` has an active push hold."""
    if (mode := local_publication.publication_mode(repo, git_run)) != "allowed":
        return (
            None if mode == "local-only" else (local_publication.unreadable(repo), "")
        )
    for destination in dict.fromkeys(("origin", remote)):
        held = verification_push.push_hold(
            repo, target, remote=destination, state_dir=state_dir
        )
        if held is None:
            continue
        if verification_push.active_push_hold(
            repo, target, git_run, remote=destination, state_dir=state_dir
        ) is not None and not (
            destination == remote and _retry_publication(held, git_run, state_dir)
        ):
            return (
                f"Push hold on `{destination}/{target}`: {held.detail}",
                held.brief_id,
            )
        _resolve_failure(held, state_dir)
    return None


def publication_error(
    repo: str, target: str, commit: str, git_run: Runner, *, remote: str
) -> str:
    """Return the verification failure detail, empty on success."""
    return verification_push.verify_on_origin(
        repo, target, commit, git_run, remote=remote
    ).detail


def should_push_target(
    repo: str, target: str, git_run: Runner, *, remote: str = "origin"
) -> bool:
    """Return True when ``target`` must be pushed to ``remote`` after landing."""
    return local_publication.should_push(repo, target, git_run, remote=remote)


def push_landed_target(
    rec: DispatchWorktree,
    destination: str | tuple[str, str],
    git_run: Runner,
    *,
    remote: str = "origin",
    state_dir: Path | None = None,
) -> tuple[bool, str, str]:
    """Push ``target`` to ``remote`` and verify origin; on failure file a blocker and hold."""
    target, expected = (
        (destination, "") if isinstance(destination, str) else destination
    )
    held = verification_push.push_hold(
        rec.repo, target, remote=remote, state_dir=state_dir
    )
    landed = expected
    if not landed:
        tip = git_run(
            ["-C", rec.repo, "rev-parse", "--verify", "-q", f"refs/heads/{target}"]
        )
        landed = tip.stdout.strip()
    if held and (not held.retry or held.commit != landed):
        return False, held.detail, held.brief_id
    checked = local_publication.publish(rec.repo, remote, target, landed, git=git_run)
    if checked.on_origin:
        if held and verification_push.clear_push_hold(
            rec.repo, target, remote=remote, expected=held, state_dir=state_dir
        ):
            _resolve_failure(held, state_dir)
        return True, "", ""
    why = checked.detail
    detail = f"Merged `{rec.branch}` into `{target}`, but push failed: {why}"
    if held:
        return False, detail, held.brief_id
    # Raises first: a blocker whose hold cannot be saved would be filed every call.
    _ = verification_push.all_holds(state_dir=state_dir)
    brief = briefs.add_brief(
        briefs.BriefInput(
            rec.division,
            f"Push failed for {Path(rec.repo).name} `{remote}/{target}`",
            detail,
            "blocker",
            str(Path(rec.repo).resolve()),
            rec.dispatch_id,
        ),
        state_dir=state_dir,
    )
    hold = verification_push.PushHold(rec.repo, target, landed, why, brief.id, remote)
    _ = verification_push.record_push_hold(hold, state_dir=state_dir)
    return False, detail, brief.id
