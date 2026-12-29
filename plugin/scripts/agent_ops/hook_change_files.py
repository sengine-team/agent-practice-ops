"""Judge the content of a project hook change. Nothing here reads Agent Ops state.

A grant covers ``GRANTABLE`` only. In the two settings files, only the
agent-verify hook groups may differ, and after the change each required group is
exactly the one the registering skill gives.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, TypeGuard, cast

from agent_ops.jsontypes import is_list

if TYPE_CHECKING:
    from collections.abc import Mapping

CHECKER = "agent_verify/check.py"
PROFILE = "agent-verify.toml"
CLAUDE = ".claude/settings.json"
CODEX = ".codex/hooks.json"
GRANTABLE = (CHECKER, PROFILE, CLAUDE, CODEX)
_EVENTS = ("PreToolUse", "Stop", "SubagentStop")
_MATCHER = "Bash|Edit|Write|write|search_replace|apply_patch"
# Hook and permission files, and the folders themselves, that no grant covers.
_HOOK_SOURCE = re.compile(
    r"/(\.claude|\.codex|\.grok|agent_verify)$"
    r"|/\.(claude|codex|grok)/hooks(/|$)"
    r"|/\.claude/settings[^/]*$"
    r"|/\.codex/config\.toml$"
    r"|/hooks\.json$"
)
# Any launcher of the checker, so that an older agent-verify group can be replaced.
_LAUNCHER = re.compile(
    r"""bash -c '(cd "\$\{CLAUDE_PROJECT_DIR:\?\}" && )?cd "\$\(git rev-parse """
    r"""--show-toplevel\)" && python3 -c "import subprocess,sys; """
    r"""src=subprocess\.check_output\(\[\\"git\\",\\"show\\","""
    r"""\\"[\w./-]+:agent_verify/check\.py\\"\]\); exec\(compile\(src,"""
    r"""\\"[\w./-]+:agent_verify/check\.py\\",\\"exec\\"\), """
    r"""\{\\"__name__\\":\\"__main__\\"\}\)"'"""
)


class HookChangeError(ValueError):
    """The change cannot be granted."""


def is_table(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def other_source(path: str) -> bool:
    """Whether ``path``, in any case, is a hook file that no grant covers."""
    if path in GRANTABLE:
        return False
    folded = path.casefold()
    return folded in GRANTABLE or _HOOK_SOURCE.search(f"/{folded}") is not None


def command_for(path: str, branch: str) -> str:
    """The one command a settings file may run for the checker."""
    anchor = 'cd "${CLAUDE_PROJECT_DIR:?}" && ' if path == CLAUDE else ""
    spec = f'\\"{branch}:agent_verify/check.py\\"'
    return (
        f"""bash -c '{anchor}cd "$(git rev-parse --show-toplevel)" && python3 -c """
        f""""import subprocess,sys; src=subprocess.check_output([\\"git\\",\\"show\\","""
        f"""{spec}]); exec(compile(src,{spec},\\"exec\\"), """
        """{\\"__name__\\":\\"__main__\\"})"'"""
    )


def required_group(path: str, event: str, branch: str) -> dict[str, object]:
    hook: dict[str, object] = {"type": "command", "command": command_for(path, branch)}
    if event != "PreToolUse":
        return {"hooks": [{**hook, "timeout": 150}]}
    hook |= {"timeout": 10, "failClosed": True}
    if path == CLAUDE:
        hook["onFailure"] = "block"
    return {"matcher": _MATCHER, "hooks": [hook]}


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise HookChangeError("a JSON object repeats a key")
    return found


def _document(text: str) -> dict[str, object]:
    try:
        value = cast("object", json.loads(text, object_pairs_hook=_unique))
    except json.JSONDecodeError as exc:
        raise HookChangeError(f"not valid JSON: {exc}") from exc
    if not is_table(value):
        raise HookChangeError("not a JSON object")
    return dict(value)


def _is_verify(group: object) -> bool:
    hooks = group.get("hooks") if is_table(group) else None
    if not is_list(hooks) or not hooks:
        return False
    return all(
        is_table(h) and _LAUNCHER.fullmatch(str(h.get("command", ""))) for h in hooks
    )


def _exact(value: object) -> str:
    # Text, so that ``true`` differs from ``1`` and ``10.0`` from ``10``.
    return json.dumps(value, sort_keys=True)


def _other_groups(
    event: str, groups: object, remove: Mapping[str, str]
) -> list[object]:
    if not is_list(groups):
        raise HookChangeError(f"hooks.{event} is not a list")
    others = list(groups)
    if not remove:
        return [g for g in others if not (event in _EVENTS and _is_verify(g))]
    if event in remove:
        found = [g for g in others if _exact(g) == remove[event]]
        if len(found) != 1:
            raise HookChangeError(f"{event} needs the required group exactly once")
        others.remove(found[0])
    return others


def _rest(document: dict[str, object], remove: Mapping[str, str]) -> str:
    """``document`` without its agent-verify groups. ``remove`` empty means any."""
    hooks = document.get("hooks", {})
    if not is_table(hooks):
        raise HookChangeError("hooks is not an object")
    if missing := [event for event in remove if event not in hooks]:
        raise HookChangeError(f"{missing[0]} needs the required group exactly once")
    kept = {e: _other_groups(e, groups, remove) for e, groups in hooks.items()}
    return _exact({**document, "hooks": {e: g for e, g in kept.items() if g}})


def check_settings(path: str, base: str | None, tip: str, branch: str) -> None:
    """Refuse a settings change that goes beyond the agent-verify groups."""
    required = {e: _exact(required_group(path, e, branch)) for e in _EVENTS}
    before = _rest(_document(base) if base is not None else {}, {})
    if _rest(_document(tip), required) != before:
        raise HookChangeError(f"{path} changes more than the agent-verify hooks")
