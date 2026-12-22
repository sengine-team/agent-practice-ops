"""The uncommitted setting that keeps a repository's landings off its remotes."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from agent_ops.commands import CommandResult
from agent_ops.verification_cli import verification_push

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import Runner

LOCAL_ONLY_KEY = "agent-ops.localOnly"
_QUERY = ("config", "--local", "--includes")
_BOOL_WORDS = frozenset({"true", "yes", "on", "1", "false", "no", "off", "0", ""})
_UNSET, _BAD_VALUE = 1, 128

type PublicationMode = Literal["allowed", "local-only", "unknown"]


def publication_mode(repo: str, git: Runner) -> PublicationMode:
    """Read whether the local Git config permits managed publication.

    A bad value is confirmed by reading it back untyped, because Git's
    messages are translated. A read that fails any other way is ``unknown``:
    callers must neither publish nor treat the repository as local-only.
    """
    typed = git(["-C", repo, *_QUERY, "--type=bool", "--get", LOCAL_ONLY_KEY])
    if typed.returncode == _UNSET:
        return "allowed"
    if typed.returncode == 0:
        modes: dict[str, PublicationMode] = {"true": "local-only", "false": "allowed"}
        return modes.get(typed.stdout.strip(), "unknown")
    if typed.returncode != _BAD_VALUE:
        return "unknown"
    raw = git(["-C", repo, *_QUERY, "--get", LOCAL_ONLY_KEY])
    bad = raw.returncode == 0 and raw.stdout.strip().lower() not in _BOOL_WORDS
    return "local-only" if bad else "unknown"


def landing_git(git: Runner, *, local_only: bool) -> Runner:
    """``git``, reading the setting as true for a one-off local-only landing."""

    def forced(args: Sequence[str]) -> CommandResult:
        if LOCAL_ONLY_KEY in args:
            return CommandResult(0, "true\n")
        return git(args)

    return forced if local_only else git


def unreadable(repo: str) -> str:
    """The error shown while publication is ``unknown``."""
    return f"Cannot read `{LOCAL_ONLY_KEY}` in {repo}; nothing was pushed or skipped."


def should_push(repo: str, target: str, git: Runner, *, remote: str) -> bool:
    """Whether a landing on ``target`` goes on to the publication step.

    The push policy decides first. An unreadable setting on a branch it pushes
    goes on, so that ``publish`` reports it and the push is held instead of
    skipped silently.
    """
    return (
        verification_push.should_push(repo, target, git, remote=remote)
        and publication_mode(repo, git) != "local-only"
    )


def publish(
    repo: str, remote: str, target: str, commit: str, *, git: Runner
) -> verification_push.OriginCheck:
    """Push ``commit`` only when the setting can be read and allows it."""
    if publication_mode(repo, git) != "allowed":
        return verification_push.OriginCheck(False, detail=unreadable(repo))
    return verification_push.publish_tip(repo, remote, target, commit, git)
