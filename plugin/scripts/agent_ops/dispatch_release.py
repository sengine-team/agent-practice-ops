"""Dispatcher-scoped grants for ``agent-ops dispatch --mode release`` workers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.commands import Runner, make_runner
from agent_ops.jsontypes import is_list
from agent_ops.release_auth import (
    RELEASE_AUTH_ENV,
    PushGrant,
    ReleaseGrants,
    TagGrant,
)
from agent_ops.verification_release import require_full

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence
    from pathlib import Path


def _check_ref(git: Runner, ref: str, what: str) -> None:
    done = git(["check-ref-format", "--allow-onelevel", ref])
    if done.returncode != 0 or ref.startswith(("-", "+")) or ":" in ref:
        raise ValueError(f"invalid {what}: {ref!r}")


def _resolve_tag(git: Runner, repo: Path, raw: str) -> TagGrant:
    name, sep, commit = raw.rpartition("@")
    if not sep or not name or not commit:
        raise ValueError(f"--allow-tag needs <name>@<commit>, got {raw!r}")
    _check_ref(git, f"refs/tags/{name}", "tag name")
    done = git(
        ["-C", str(repo), "rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}"]
    )
    full = done.stdout.strip().lower()
    if done.returncode != 0 or not full:
        raise ValueError(f"commit {commit!r} not found in {repo.name}")
    return TagGrant(name, full)


def _resolve_push(git: Runner, repo: Path, remote: str, ref: str) -> PushGrant:
    if (
        remote.startswith("-")
        or git(["-C", str(repo), "remote", "get-url", remote]).returncode != 0
    ):
        raise ValueError(f"remote {remote!r} not configured in {repo.name}")
    _check_ref(git, ref, "push ref")
    return PushGrant(remote, ref)


def _push_commit(run: Runner, repo: Path, ref: str, tags: Sequence[TagGrant]) -> str:
    for tag in tags:
        if ref in {tag.name, f"refs/tags/{tag.name}"} and tag.commit:
            return tag.commit
    lookup = run(
        ["-C", str(repo), "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"]
    )
    return lookup.stdout.strip() if not lookup.returncode else ""


def resolve_grants(
    repo: Path,
    tags: Sequence[str],
    pushes: Sequence[tuple[str, str]],
    *,
    git: Runner | None = None,
) -> ReleaseGrants:
    """Validate ``--allow-tag`` and ``--allow-push`` against ``repo`` and pin full commits."""
    if not tags and not pushes:
        raise ValueError(
            "--mode release needs at least one --allow-tag or --allow-push"
        )
    run = make_runner("git") if git is None else git
    resolved = tuple(_resolve_tag(run, repo, raw) for raw in tags)
    for tag in resolved:
        _ = require_full(repo, tag.commit, run)
    pinned: list[PushGrant] = []
    for remote, ref in pushes:
        grant = _resolve_push(run, repo, remote, ref)
        commit = _push_commit(run, repo, ref, resolved)
        if require_full(repo, commit or "HEAD", run):
            if not commit:
                raise ValueError(f"Cannot pin push ref {ref}")
            grant = PushGrant(remote, ref, commit)
        pinned.append(grant)
    return ReleaseGrants(resolved, tuple(pinned))


def release_env(grants: ReleaseGrants | None) -> tuple[tuple[str, str], ...]:
    """Return the worker env pair that carries the grants to the isolation guard."""
    return () if grants is None else ((RELEASE_AUTH_ENV, grants.to_env()),)


def release_note(grants: ReleaseGrants) -> str:
    """Render release-worker instructions naming the exact allowed commands."""
    allowed = [f"`git tag -a {t.name} {t.commit} -m {t.name}`" for t in grants.tags]
    allowed += [f"`git push {p.remote} {p.ref}`" for p in grants.pushes]
    return (
        " Release worker: follow the release-and-deploy skill. The isolation guard allows only "
        f"these release commands, run from the repo without `cd`: {'; '.join(allowed)}. "
        "It blocks every other tag write and push, force-push, `--tags`, `gh release`, "
        "package publish, sudo and pkexec. Do not edit product code; if the release needs "
        "a change, stop and file a blocker brief."
    )


def add_release_flags(cmd: argparse.ArgumentParser) -> None:
    """Register ``--allow-tag`` and ``--allow-push`` on ``agent-ops dispatch``."""
    _ = cmd.add_argument(
        "--allow-tag",
        action="append",
        default=[],
        metavar="NAME@COMMIT",
        help="release mode: tag the worker may create",
    )
    _ = cmd.add_argument(
        "--allow-push",
        action="append",
        nargs=2,
        default=[],
        metavar=("REMOTE", "REF"),
        help="release mode: ref the worker may push",
    )


@dataclass(frozen=True)
class ReleaseFlags:
    """The ``--allow-tag`` and ``--allow-push`` values a dispatcher passed."""

    tags: tuple[str, ...] = ()
    pushes: tuple[tuple[str, str], ...] = ()


NO_RELEASE = ReleaseFlags()


def flags_from_args(args: argparse.Namespace) -> ReleaseFlags:
    """Read ``--allow-tag`` and ``--allow-push`` values from parsed CLI args."""
    raw_tags: object = getattr(args, "allow_tag", None)
    raw_pushes: object = getattr(args, "allow_push", None)
    tags = tuple(str(v) for v in raw_tags) if is_list(raw_tags) else ()
    rows = [r for r in raw_pushes if is_list(r)] if is_list(raw_pushes) else []
    pushes = tuple((str(r[0]), str(r[1])) for r in rows if len(r) == 2)
    return ReleaseFlags(tags, pushes)


def perm_role(mode: str) -> str:
    """Host permission role for a dispatch mode."""
    if mode in ("investigate", "review"):
        return "research"
    return "release" if mode == "release" else "build"


def grants_for(mode: str, repo: Path, flags: ReleaseFlags) -> ReleaseGrants | None:
    """Resolve grants for ``--mode release``; refuse grant flags in any other mode."""
    if mode == "release":
        return resolve_grants(repo, flags.tags, flags.pushes)
    if flags.tags or flags.pushes:
        raise ValueError("--allow-tag and --allow-push need --mode release")
    return None
