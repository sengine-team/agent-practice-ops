"""Role-scoped allow/deny rules and per-host CLI permission flags."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

PERMISSION_LEVELS: tuple[str, ...] = ("prompt", "accept-edits", "auto", "bypass")
DEFAULT_PERMISSIONS = "bypass"

_READ_ONLY_ROLES = frozenset({"oversee", "consult", "research", "review"})
_OPERATOR_ROLES = frozenset({"oversee", "route"})
_OPERATOR_ARGS = {
    "agy": (
        ("--sandbox",),
        ("--add-dir", str(Path.home() / ".local/share/agent-practices")),
        ("--add-dir", str(Path.home() / ".local/state/agent-ops")),
    ),
    "grok": (("--no-memory",), ("--no-subagents",)),
}


def operator_args(
    kind: str, permissions: str | PermSpec, extra_args: Sequence[str] = ()
) -> list[str]:
    """Host-specific non-permission CLI flags for standing operator roles."""
    pairs = (
        _OPERATOR_ARGS.get(kind, ())
        if as_perm_spec(permissions).role in _OPERATOR_ROLES
        else ()
    )
    return [arg for pair in pairs if pair[-1] not in extra_args for arg in pair]


_EXPLICIT_PERM_FLAGS = frozenset(
    {
        "--dangerously-skip-permissions",
        "--permission-mode",
        "--mode",
        "--yolo",
        "--approve-for-me",
        "--dangerously-bypass-approvals-and-sandbox",
        "--ask-for-approval",
        "-a",
        "--always-approve",
    }
)
_EXPLICIT_PERM_PREFIXES = ("--permission-mode=", "--mode=", "--ask-for-approval=")

_COMMON_ALLOW: tuple[str, ...] = (
    "agent-ops",
    "collie walky",
    "herdr",
    "agent-practice-docs",
    "docgraph",
    "agent-practice-sprawl",
    "sprawl",
    "knowledge-remember search",
    "git status",
    "git diff",
    "git log",
    "git show",
    "git branch",
    "git rev-parse",
    "git ls-files",
    "git grep",
    "gh pr view",
    "gh pr list",
    "gh pr checks",
    "gh repo view",
    "gh issue list",
    "gh issue view",
    "systemctl --user status",
    "systemctl --user show",
    "journalctl --user",
)
_READ_ONLY_EXTRA: tuple[str, ...] = (
    "just test",
    "just lint",
    "just check",
    "just typecheck",
    "pytest",
    "ruff check",
    "basedpyright",
)
_ROUTE_EXTRA: tuple[str, ...] = (
    "just",
    "uv run",
    "uvx",
    "pytest",
    "ruff",
    "basedpyright",
    "make",
    "mise",
)
_BUILD_EXTRA: tuple[str, ...] = (
    *_ROUTE_EXTRA,
    "wait-for-cpu",
    "git add",
    "git commit",
    "git worktree",
    "git push",
    "shfmt",
    "shellcheck",
    "cargo",
    "npm test",
    "npm run",
    "git checkout",
    "git switch",
)
_ROLE_EXTRAS: dict[str, tuple[str, ...]] = {
    "oversee": (),
    "consult": _READ_ONLY_EXTRA,
    "research": _READ_ONLY_EXTRA,
    "review": _READ_ONLY_EXTRA,
    "route": _ROUTE_EXTRA,
    "plan": _ROUTE_EXTRA,
    "intake": _ROUTE_EXTRA,
    "build": _BUILD_EXTRA,
    "release": (*_BUILD_EXTRA, "git tag"),
}
_TAG_WRITE_DENY: tuple[str, ...] = (
    "git tag -a",
    "git tag -s",
    "git tag -u",
    "git tag -f",
    "git tag -d",
    "git tag -m",
    "git tag --annotate",
    "git tag --sign",
    "git tag --force",
    "git tag --delete",
)
_DEFAULT_DENY: tuple[str, ...] = (
    "git push --force",
    "git push -f",
    "git push --force-with-lease",
    "git push --tags",
    *_TAG_WRITE_DENY,
    "gh release",
    "npm publish",
    "cargo publish",
    "uv publish",
    "twine upload",
    "gem push",
    "sudo",
    "pkexec",
    "rm -rf /",
    "rm -rf ~",
)
_AGY_DENY_FILES: tuple[str, ...] = (
    "read_file(~/.ssh/**)",
    "read_file(.env*)",
    "read_file(*.pem)",
    "read_file(*.key)",
)


@dataclass(frozen=True)
class PermSpec:
    """Resolved permission level, role, and optional extra command rules."""

    level: str = DEFAULT_PERMISSIONS
    role: str = "build"
    allow_commands: tuple[str, ...] = ()
    deny_commands: tuple[str, ...] = ()


def role_commands(spec: PermSpec) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return ``(allowed_prefixes, denied_prefixes)`` for ``spec``."""
    allow = tuple(
        dict.fromkeys(
            (*_COMMON_ALLOW, *_ROLE_EXTRAS.get(spec.role, ()), *spec.allow_commands)
        )
    )
    defaults = (
        tuple(c for c in _DEFAULT_DENY if c not in _TAG_WRITE_DENY)
        if spec.role == "release"
        else _DEFAULT_DENY
    )
    deny = tuple(dict.fromkeys((*defaults, *spec.deny_commands)))
    return allow, deny


def _has_flag(args: Sequence[str], names: Sequence[str]) -> bool:
    prefixes = tuple(f"{n}=" for n in names)
    return any(arg in names or arg.startswith(prefixes) for arg in args)


def _has_explicit_perm(args: Sequence[str]) -> bool:
    return any(
        arg in _EXPLICIT_PERM_FLAGS or arg.startswith(_EXPLICIT_PERM_PREFIXES)
        for arg in args
    )


def _agy_args(spec: PermSpec, extra: Sequence[str]) -> list[str]:
    bypass = spec.level == "bypass"
    flags = ["--dangerously-skip-permissions"] if bypass else ["--mode", spec.level]
    if _has_flag(extra, ("--settings",)):
        return flags
    allowed, denied = role_commands(spec)
    deny_rules = [*(f"command({cmd} *)" for cmd in denied), *_AGY_DENY_FILES]
    perms: dict[str, list[str]] = {
        "allow": [
            rule
            for cmd in allowed
            for rule in (f"command({cmd} *)", f"unsandboxed({cmd} *)")
        ],
        "deny": deny_rules,
    }
    payload = json.dumps({"permissions": perms}, separators=(",", ":"))
    return [*flags, "--settings", payload]


def _claude_args(spec: PermSpec, extra: Sequence[str]) -> list[str]:
    bypass = spec.level == "bypass"
    mode = "auto" if spec.level == "auto" else "acceptEdits"
    flags = (
        ["--dangerously-skip-permissions"] if bypass else ["--permission-mode", mode]
    )
    allowed, denied = role_commands(spec)
    if not bypass and not _has_flag(extra, ("--allowedTools", "--allowed-tools")):
        flags.extend(["--allowedTools", ",".join(f"Bash({c} *)" for c in allowed)])
    if not _has_flag(extra, ("--disallowedTools", "--disallowed-tools")):
        flags.extend(["--disallowedTools", ",".join(f"Bash({c} *)" for c in denied)])
    return flags


def _grok_args(spec: PermSpec, extra: Sequence[str]) -> list[str]:
    if spec.level == "bypass":
        return ["--always-approve"]
    mode = "auto" if spec.level == "auto" else "acceptEdits"
    flags = ["--permission-mode", mode]
    allowed, denied = role_commands(spec)
    if not _has_flag(extra, ("--allow", "--allowedTools", "--allowed-tools")):
        for cmd in allowed:
            flags.extend(["--allow", f"Bash({cmd} *)"])
    if not _has_flag(extra, ("--deny", "--disallowedTools")):
        for cmd in denied:
            flags.extend(["--deny", f"Bash({cmd} *)"])
    return flags


def _codex_args(spec: PermSpec) -> list[str]:
    if spec.level == "bypass":
        return ["--yolo"]
    if spec.level == "accept-edits":
        return ["--ask-for-approval", "on-request", "--sandbox", "workspace-write"]
    if spec.role in _READ_ONLY_ROLES:
        return ["--approve-for-me"]
    return ["--ask-for-approval", "never", "--sandbox", "workspace-write"]


def as_perm_spec(
    permissions: str | PermSpec, *, default_role: str = "build"
) -> PermSpec:
    """Coerce a permission level string or ``PermSpec`` into a ``PermSpec``."""
    if isinstance(permissions, PermSpec):
        return permissions
    return PermSpec(level=permissions, role=default_role)


def permission_args(
    kind: str, permissions: str | PermSpec, extra_args: Sequence[str] = ()
) -> list[str]:
    """Native host CLI permission flags for ``kind`` and ``permissions``."""
    spec = as_perm_spec(permissions)
    if spec.level == "prompt" or _has_explicit_perm(extra_args):
        return []
    builders = {
        "agy": lambda: _agy_args(spec, extra_args),
        "claude": lambda: _claude_args(spec, extra_args),
        "grok": lambda: _grok_args(spec, extra_args),
        "codex": lambda: _codex_args(spec),
    }
    builder = builders.get(kind)
    return builder() if builder is not None else []
