"""Land-and-push protection decisions, origin verification, and push-hold state."""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.commands import Runner, make_runner
from agent_ops.verification_link_store import state_root

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from agent_ops.jsontypes import JsonObject

_HOLDS_FILE = "push-holds.json"
_DEFAULT_TARGETS = frozenset({"master", "main"})


@dataclass(frozen=True)
class OriginCheck:
    """Result of verifying that a landed commit is reachable on the remote."""

    on_origin: bool
    origin_sha: str = ""
    detail: str = ""


@dataclass(frozen=True)
class PushHold:
    """Open push hold blocking further merges to a target until a push succeeds."""

    repo: str
    target: str
    commit: str
    detail: str
    brief_id: str = ""
    remote: str = "origin"
    retry: bool = True

    @property
    def key(self) -> tuple[str, str, str]:
        return self.repo, self.remote, self.target


def _git(git: Runner, repo: str | Path, *args: str) -> tuple[bool, str, str]:
    res = git(["-C", str(repo), *args])
    return res.returncode == 0, res.stdout.strip(), res.stderr.strip()


def should_push(
    repo: str | Path,
    target_branch: str,
    git: Runner | None = None,
    *,
    remote: str = "origin",
) -> bool:
    """Return True when a deterministic land onto ``target_branch`` must be pushed."""
    target = target_branch.strip()
    if not target or target.startswith(("run/", "dispatch/")):
        return False
    git_run = make_runner("git") if git is None else git
    has_remote, _, _ = _git(git_run, repo, "remote", "get-url", remote)
    if not has_remote:
        return False
    has_ref, _, _ = _git(
        git_run, repo, "rev-parse", "--verify", "-q", f"refs/remotes/{remote}/{target}"
    )
    if has_ref or target in _DEFAULT_TARGETS:
        return True
    ok_head, head_ref, _ = _git(
        git_run, repo, "symbolic-ref", "-q", f"refs/remotes/{remote}/HEAD"
    )
    return ok_head and head_ref == f"refs/remotes/{remote}/{target}"


def verify_on_origin(
    repo: str | Path,
    target_branch: str,
    commit: str,
    git: Runner | None = None,
    *,
    remote: str = "origin",
) -> OriginCheck:
    """Fetch ``remote/target_branch`` and verify ``commit`` is an ancestor of it."""
    git_run = make_runner("git") if git is None else git
    remote_ref = f"refs/remotes/{remote}/{target_branch}"
    refspec = f"+refs/heads/{target_branch}:{remote_ref}"
    fetched, out, err = _git(git_run, repo, "fetch", "--", remote, refspec)
    if not fetched:
        why = err or out or "git fetch failed"
        return OriginCheck(False, "", f"Fetch {remote}/{target_branch} failed: {why}")
    ok_sha, origin_sha, _ = _git(
        git_run, repo, "rev-parse", "--verify", "-q", remote_ref
    )
    if not ok_sha or not origin_sha:
        return OriginCheck(
            False, "", f"Remote ref `{remote}/{target_branch}` not found."
        )
    ok_anc, _, _ = _git(
        git_run, repo, "merge-base", "--is-ancestor", commit, origin_sha
    )
    if not ok_anc:
        return OriginCheck(
            False,
            origin_sha,
            f"Commit {commit[:12]} is not on `{remote}/{target_branch}` ({origin_sha[:12]}).",
        )
    return OriginCheck(True, origin_sha)


def publish_tip(
    repo: str, remote: str, target: str, commit: str, git: Runner
) -> OriginCheck:
    """Push only the selected commit and verify it against the selected remote."""
    if not commit:
        return OriginCheck(False, detail="Cannot resolve publication commit")
    pushed, out, err = _git(
        git, repo, "push", "--", remote, f"{commit}:refs/heads/{target}"
    )
    if not pushed:
        return OriginCheck(False, detail=err or out or "git push failed")
    return verify_on_origin(repo, target, commit, git, remote=remote)


def _holds_path(state_dir: Path | None) -> Path:
    root = state_root() if state_dir is None else state_dir
    return root / "verification" / _HOLDS_FILE


def _norm_repo(repo: str | Path) -> str:
    return str(Path(repo).resolve())


def _from_row(row: Mapping[str, object]) -> PushHold | None:
    # A legacy record has no trustworthy destination for automatic publication.
    fields = (
        row.get("repo"),
        row.get("target"),
        row.get("commit"),
        row.get("detail"),
        row.get("brief_id", ""),
        row.get("remote", "origin"),
    )
    match fields:
        case str(repo), str(target), str(commit), str(detail), str(brief_id), str(
            remote
        ):
            return PushHold(
                repo,
                target,
                commit,
                detail,
                brief_id,
                remote,
                "remote" in row and row.get("retry") is True,
            )
        case _:
            return None


def _read_holds(
    path: Path,
    read: Callable[[Path], list[JsonObject]] = divisions.read_json_list,
) -> dict[tuple[str, str, str], PushHold]:
    return {
        hold.key: hold for row in read(path) if (hold := _from_row(row)) is not None
    }


def push_hold(
    repo: str | Path,
    target_branch: str,
    *,
    remote: str = "origin",
    state_dir: Path | None = None,
) -> PushHold | None:
    """Look up a single repository, remote and branch."""
    key = (_norm_repo(repo), remote, target_branch)
    return _read_holds(_holds_path(state_dir)).get(key)


def record_push_hold(
    hold: PushHold,
    *,
    state_dir: Path | None = None,
) -> PushHold:
    """Replace only a matching publication destination."""
    path = _holds_path(state_dir)
    stored = replace(hold, repo=_norm_repo(hold.repo))
    with divisions.file_lock(path):
        holds = _read_holds(path, divisions.read_json_list_strict)
        holds[stored.key] = stored
        divisions.write_json_list(path, [asdict(h) for h in holds.values()])
    return stored


def clear_push_hold(
    repo: str | Path,
    target_branch: str,
    *,
    remote: str = "origin",
    expected: PushHold | None = None,
    state_dir: Path | None = None,
) -> bool:
    """Clear only the verified destination and optional exact record."""
    path = _holds_path(state_dir)
    key = (_norm_repo(repo), remote, target_branch)
    with divisions.file_lock(path):
        holds = _read_holds(path, divisions.read_json_list_strict)
        current = holds.pop(key, None)
        if current is None or expected not in (None, current):
            return False
        divisions.write_json_list(path, [asdict(h) for h in holds.values()])
    return True


def all_holds(*, state_dir: Path | None = None) -> tuple[PushHold, ...]:
    """Return every recorded push hold; raise if the store cannot be read."""
    path = _holds_path(state_dir)
    return tuple(_read_holds(path, divisions.read_json_list_strict).values())


def active_push_hold(
    repo: str | Path,
    target_branch: str,
    git: Runner | None = None,
    *,
    remote: str = "origin",
    state_dir: Path | None = None,
) -> PushHold | None:
    """Verify local and held commits before lifting the matching destination hold."""
    hold = push_hold(repo, target_branch, remote=remote, state_dir=state_dir)
    if hold is None:
        return None
    git_run = make_runner("git") if git is None else git
    ok, tip, _ = _git(
        git_run, repo, "rev-parse", "--verify", "-q", f"refs/heads/{target_branch}"
    )
    if not ok or not tip:
        return hold
    checked = verify_on_origin(repo, target_branch, tip, git_run, remote=remote)
    if not checked.on_origin and (
        not checked.origin_sha
        or not _git(
            git_run,
            repo,
            "merge-base",
            "--is-ancestor",
            hold.commit,
            checked.origin_sha,
        )[0]
    ):
        return hold
    cleared = clear_push_hold(
        repo, target_branch, remote=remote, expected=hold, state_dir=state_dir
    )
    return None if cleared else hold
