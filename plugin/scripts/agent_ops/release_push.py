"""Release push."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.release_auth import ReleaseGrants
    from agent_ops.release_guard import (
        GitCall,
    )


_PUSH_MSG = (
    "Release worker may push only the granted refs, as "
    "`git push <remote> <ref>` with no options and never forced."
)


def push_allowed(args: Sequence[str], grants: ReleaseGrants) -> bool:
    """True when ``git push <remote> <ref>...`` names only granted refs, with no options."""
    if len(args) < 2 or any(a.startswith(("-", "+")) for a in args):
        return False
    granted = {(p.remote, p.ref) for p in grants.pushes}
    return all((args[0], ref) in granted for ref in args[1:])


@dataclass(frozen=True)
class ReleaseCall:
    """A shell call from a ``--mode release`` worker, with the repo it is bound to."""

    command: str
    cwd: str
    repo_root: Path
    grants: ReleaseGrants


def outside_repo(git: GitCall, call: ReleaseCall) -> bool:
    where = Path(call.cwd)
    dirs = [where, *(where / d for d in git.chdirs)]
    inside = all(d.resolve().is_relative_to(call.repo_root) for d in dirs)
    return git.other_globals or not inside


def push_reason(git: GitCall, call: ReleaseCall) -> str:
    if not push_allowed(git.args, call.grants):
        return _PUSH_MSG
    for grant in call.grants.pushes:
        if grant.commit and grant.remote == git.args[0] and grant.ref in git.args[1:]:
            from agent_ops.commands import make_runner
            from agent_ops.verification_release import require_full

            run = make_runner("git")
            ref = f"{grant.ref}^{{commit}}"
            resolved = run(["-C", str(call.repo_root), "rev-parse", "--verify", ref])
            if resolved.returncode or resolved.stdout.strip() != grant.commit:
                return "Release ref changed since approval"
            try:
                if not require_full(call.repo_root, grant.commit, run):
                    return "Release verification policy changed"
            except (ValueError, OSError) as exc:
                return str(exc)
    return ""
