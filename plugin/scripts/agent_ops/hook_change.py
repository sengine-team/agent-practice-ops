"""Grant one reviewed project hook change, and use the grant up when it merges.

The route exists only for repositories listed in ``hook-change.toml``, which is
absent by default. Its records stop mistakes and unreviewed changes. A process
running as the same user can forge them.
"""

from __future__ import annotations

import json
import time
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import divisions, divisions_match
from agent_ops.hook_change_files import HookChangeError
from agent_ops.hook_change_judge import change_for, judge, protected
from agent_ops.hook_change_review import check_review
from agent_ops.jsontypes import is_list

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import Runner
    from agent_ops.hook_change_judge import Change
    from agent_ops.jsontypes import JsonObject

GRANTS = "hook-change-grants.json"
_HOME_HOOKS = (".claude/settings.json", ".codex/hooks.json", ".grok/hooks")


def listed(repo: str) -> bool:
    """Whether the owner's config lets this repository use the route."""
    path = divisions.config_path().parent / "hook-change.toml"
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    try:
        repos = tomllib.loads(text).get("repos", [])
    except tomllib.TOMLDecodeError as exc:
        raise HookChangeError(f"{path} is not valid TOML") from exc
    if not is_list(repos):
        raise HookChangeError(f"{path}: repos must be a list")
    return Path(repo).resolve() in {Path(str(r)).expanduser().resolve() for r in repos}


def check_scope(repo: str) -> str:
    """Return the owning division, or refuse the repository."""
    root = Path(repo).resolve()
    if not listed(repo):
        raise HookChangeError(f"{root} is not listed in hook-change.toml")
    division = divisions_match.resolve_division(root, divisions.load_divisions())
    if division.standalone:
        raise HookChangeError(f"{root} belongs to no division")
    home = Path.home().resolve()
    reached = [(home / name).resolve() for name in _HOME_HOOKS]
    if root == home or any(path.is_relative_to(root) for path in reached):
        raise HookChangeError("user-wide hook files stay with the owner")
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
    division = check_scope(change.repo)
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
        if not listed(where[1]):
            return ""
        change = change_for(git, where, diff)
        if not protected(git, change, diff[0]):
            return ""
        with divisions.file_lock(state / GRANTS):
            _verify(git, change, diff[0], state)
            if use:
                _use_up(change, state)
    except (HookChangeError, OSError, ValueError) as exc:
        return f"hook change refused: {exc}"
    return ""
