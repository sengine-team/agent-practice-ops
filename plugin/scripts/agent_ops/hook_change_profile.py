"""Read a new checker and profile, and name every way they enforce less."""

from __future__ import annotations

import re
import tomllib
from typing import TYPE_CHECKING

from agent_ops.hook_change_files import CHECKER, PROFILE, HookChangeError, is_table
from agent_ops.jsontypes import is_list

if TYPE_CHECKING:
    from collections.abc import Mapping


def _profile(text: str) -> dict[str, object]:
    try:
        return dict(tomllib.loads(text))
    except tomllib.TOMLDecodeError as exc:
        raise HookChangeError(f"{PROFILE} is not valid TOML: {exc}") from exc


def profile_branch(text: str) -> str:
    branch = _profile(text).get("base")
    if not isinstance(branch, str) or not re.fullmatch(r"[\w./-]+", branch):
        raise HookChangeError(f"{PROFILE} names no usable base branch")
    return branch


def _section(profile: Mapping[str, object], name: str) -> Mapping[str, object]:
    value = profile.get(name)
    return value if is_table(value) else {}


def _strings(value: object) -> set[str]:
    return {str(item) for item in value} if is_list(value) else set()


def profile_weakenings(base: str, tip: str) -> list[str]:
    """Plain names for every way the new profile enforces less."""
    old, new = _profile(base), _profile(tip)
    if old.get("base") != new.get("base"):
        raise HookChangeError(f"{PROFILE} may not change its base branch")
    found: list[str] = []
    if old.get("mode") == "enforce" and new.get("mode") != "enforce":
        found.append(f"mode goes from enforce to {new.get('mode')}")
    was, now = _section(old, "deny"), _section(new, "deny")
    if was.get("outside_venv") is True and now.get("outside_venv") is not True:
        found.append("outside_venv is turned off")
    gone = _strings(was.get("hook_paths")) - _strings(now.get("hook_paths"))
    found.extend(f"hook path {path} is no longer protected" for path in sorted(gone))
    before, after = _section(old, "inner"), _section(new, "inner")
    if before.get("python") != after.get("python"):
        found.append(f"the check recipe changes to {after.get('python')}")
    gone = _strings(before.get("paths")) - _strings(after.get("paths"))
    found.extend(f"{path} is no longer type checked" for path in sorted(gone))
    if before.get("timeout_seconds") != after.get("timeout_seconds"):
        found.append(f"the check timeout changes to {after.get('timeout_seconds')}")
    return found


def check_checker(text: str) -> None:
    try:
        _ = compile(text, CHECKER, "exec", dont_inherit=True)
    except (SyntaxError, ValueError) as exc:
        raise HookChangeError(f"{CHECKER} does not compile: {exc}") from exc
