"""Grant one reviewed project hook change, and use the grant up when it merges.

The route exists only for repositories on the account's allow list, which is absent
by default. Its records stop mistakes and unreviewed changes. A process
running as the same user can forge them.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import divisions, divisions_match
from agent_ops.hook_change_files import GRANTABLE, PROFILE, HookChangeError
from agent_ops.hook_change_judge import (
    change_for,
    forbidden,
    hook_files,
    judge,
    profile_hook_paths,
    protected,
)
from agent_ops.hook_change_list import ListError, account_home, listed
from agent_ops.hook_change_review import check_review

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import Runner
    from agent_ops.hook_change_judge import Change
    from agent_ops.jsontypes import JsonObject

GRANTS = "hook-change-grants.json"
_HOME_HOOKS = (".claude/settings.json", ".codex/hooks.json", ".grok/hooks")


def _listable(git: Runner, repo: str, target: str) -> None:
    covered = {*GRANTABLE, "agent_verify", "agent_verify/"}
    if extra := [p for p in profile_hook_paths(git, repo, target) if p not in covered]:
        raise HookChangeError(
            f"{repo} cannot be listed: {PROFILE} protects {', '.join(extra)}, "
            "which no grant covers"
        )


def check_scope(git: Runner, repo: str, target: str) -> str:
    """Return the owning division, or refuse the repository."""
    root = Path(repo).resolve()
    if not listed(git, repo):
        raise HookChangeError(f"{root} is not listed in hook-change.toml")
    division = divisions_match.resolve_division(root, divisions.load_divisions())
    if division.standalone:
        raise HookChangeError(f"{root} belongs to no division")
    home = account_home().resolve()
    reached = [(home / name).resolve() for name in _HOME_HOOKS]
    if root == home or any(path.is_relative_to(root) for path in reached):
        raise HookChangeError("user-wide hook files stay with the owner")
    _listable(git, repo, target)
    return division.name


def _rows(state: Path) -> list[JsonObject]:
    return divisions.read_json_list_strict(state / GRANTS)


def _used(rows: Sequence[JsonObject], change: Change) -> bool:
    return any(
        r.get("used_at") and (r.get("repo"), r.get("tip")) == (change.repo, change.tip)
        for r in rows
    )


_USED = (
    "the grant for this commit is used up. If it did not land, add a new commit, "
    "have it reviewed, and grant that one"
)


def record(row: dict[str, object], change: Change, state: Path) -> None:
    path = state / GRANTS
    with divisions.file_lock(path):
        rows = _rows(state)
        if _used(rows, change):
            raise HookChangeError(_USED)
        divisions.write_json_list(path, [*rows, row])


def _verify(git: Runner, change: Change, target: str, state: Path) -> None:
    division = check_scope(git, change.repo, target)
    rows = _rows(state)
    if _used(rows, change):
        raise HookChangeError(_USED)
    weakens = judge(git, change, target)
    key = (change.repo, change.dispatch, change.base, change.tip)
    fields = ("repo", "dispatch", "base", "tip")
    matching = [r for r in rows if tuple(r.get(f) for f in fields) == key]
    if not matching:
        raise HookChangeError(f"no grant for {change.grant_line}")
    row = matching[-1]
    pair = str(row.get("decision")), str(row.get("expert"))
    review = check_review(change, division, pair, weakens=weakens, state=state)
    if row.get("lead_pane") in {None, "", review.reviewer_pane}:
        raise HookChangeError("the expert is the lead")
    if json.dumps(row.get("weakens")) != json.dumps(weakens):
        raise HookChangeError("the grant does not name what this change weakens")


def _use_up(change: Change, state: Path) -> None:
    rows = _rows(state)
    for row in rows:
        if (row.get("dispatch"), row.get("tip")) == (change.dispatch, change.tip):
            row["used_at"] = time.time()
    divisions.write_json_list(state / GRANTS, rows)


def merge_refusal(
    git: Runner,
    where: tuple[str, str],
    diff: tuple[str, str],
    state_dir: Path | None = None,
    *,
    use: bool = False,
) -> str:
    """Why ``diff`` (target, tip) may not merge, or "". ``where`` is dispatch, repo.

    ``use`` marks the grant used before the caller merges, so that a crash cannot
    leave a grant that still works.
    """
    state = state_dir or divisions.state_path()
    try:
        try:
            if not listed(git, where[1]):
                return ""
        except ListError as exc:
            # The list cannot say which repositories are on it, so no hook file merges.
            if hook_files(git, change_for(git, where, diff), diff[0]):
                raise HookChangeError(
                    f"{exc}; no hook file may merge until it is fixed"
                ) from exc
            return ""
        change = change_for(git, where, diff)
        if other := forbidden(git, change):
            raise HookChangeError(f"no grant covers {', '.join(other)}")
        if not protected(git, change, diff[0]):
            return ""
        with divisions.file_lock(state / GRANTS):
            _verify(git, change, diff[0], state)
            if use:
                _use_up(change, state)
    except (HookChangeError, OSError, ValueError) as exc:
        return f"hook change refused: {exc}"
    return ""
