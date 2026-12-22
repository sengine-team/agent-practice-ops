"""Match a landing to the approved module scope at the run's base."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, TypeGuard

from agent_ops.jsontypes import is_list

SPRAWL_TOML = "agent-practice-sprawl.toml"
CURRENT_TOML = "sprawl.toml"
FORMER_TOML = "growth.toml"

if TYPE_CHECKING:
    from collections.abc import Callable, Collection

_CONFIGS = (SPRAWL_TOML, CURRENT_TOML, FORMER_TOML)


class LandingScopeError(ValueError):
    """The commit's changed files cannot be tied to the approved unit."""


type Table = dict[str, object]


def _table(value: object) -> TypeGuard[Table]:
    return isinstance(value, dict)


def _config(show: Callable[[str], str | None], commit: str) -> tuple[str, Table]:
    for name in _CONFIGS:
        raw = show(f"{commit}:{name}")
        if raw is not None:
            try:
                return name, tomllib.loads(raw)
            except tomllib.TOMLDecodeError as exc:
                raise LandingScopeError(f"Cannot parse {name} at {commit}.") from exc
    return "", {}


def _module_rows(config: Table) -> dict[str, Table]:
    rows = config.get("module", [])
    if not is_list(rows):
        raise LandingScopeError("Invalid module declarations in Sprawl configuration.")
    found: dict[str, Table] = {}
    for row in rows:
        if not _table(row):
            raise LandingScopeError(
                "Invalid module declaration in Sprawl configuration."
            )
        name = row.get("name")
        if not isinstance(name, str) or name in found:
            raise LandingScopeError("Missing or duplicate Sprawl module name.")
        found[name] = row
    return found


def _globs(row: Table, key: str) -> set[str]:
    raw = row.get(key, [])
    if not is_list(raw):
        raise LandingScopeError(f"Invalid {key} in Sprawl module.")
    return {item for item in raw if isinstance(item, str)}


def _matches(path: str, globs: Collection[str]) -> bool:
    return any(PurePosixPath(path).full_match(glob) for glob in globs)


def _test_additions(
    show: Callable[[str], str | None],
    commit: str,
    config_name: str,
    anchors: set[str],
) -> set[str]:
    """Allow registry edits that only add exact files to the anchored test list."""
    before_name, before = _config(show, f"{commit}^1")
    after_name, after = _config(show, commit)
    if {before_name, after_name} != {config_name}:
        raise LandingScopeError("The landing switches Sprawl configuration files.")
    old = _module_rows(before)
    new = _module_rows(after)
    if tuple(old) != tuple(new):
        raise LandingScopeError(
            "The landing changes the order or set of Sprawl modules."
        )
    added: set[str] = set()
    matched = 0
    for name, previous in old.items():
        current = new[name]
        if current == previous:
            continue
        tests = _globs(previous, "tests")
        updated = _globs(current, "tests")
        if (
            not tests.intersection(anchors)
            or tests - updated
            or current != {**previous, "tests": current.get("tests")}
        ):
            raise LandingScopeError(
                "The landing changes unrelated Sprawl configuration."
            )
        matched += 1
        added.update(updated - tests)
    if (
        matched != 1
        or not added
        or {key: val for key, val in before.items() if key != "module"}
        != {key: val for key, val in after.items() if key != "module"}
    ):
        raise LandingScopeError(
            "The landing must update one anchored Sprawl test list."
        )
    return added


@dataclass(frozen=True)
class LandingDiff:
    changed: set[str]
    added: set[str]


def verify_module_scope(
    show: Callable[[str], str | None],
    *,
    base: str,
    commit: str,
    names: Collection[str],
    diff: LandingDiff,
) -> None:
    """Require a base-scope change and limit any registry edit to its test list."""
    config_name, config = _config(show, base)
    approved = [row for name, row in _module_rows(config).items() if name in names]
    paths = {path for row in approved for path in _globs(row, "paths")}
    tests = {path for row in approved for path in _globs(row, "tests")}
    changed = diff.changed
    anchors = changed.intersection(tests)
    if not any(_matches(path, paths | tests) for path in changed - set(_CONFIGS)):
        raise LandingScopeError(
            "The landing changes no file in the approved unit's scope."
        )
    added: set[str] = set()
    if config_name in changed:
        added = _test_additions(show, commit, config_name, anchors)
        if not added <= diff.added:
            raise LandingScopeError("The landing registers files it did not add.")
    outside = {
        path
        for path in changed - added - {config_name}
        if not _matches(path, paths | tests)
    }
    if outside:
        raise LandingScopeError(
            f"Landing changes outside the approved unit: {', '.join(sorted(outside))}."
        )


def added_modules(
    show: Callable[[str], str | None], *, base: str, tip: str
) -> frozenset[str]:
    """Return the ``[[module]]`` names declared at ``tip`` but not at ``base``."""
    _, before = _config(show, base)
    _, after = _config(show, tip)
    return frozenset(_module_rows(after)) - frozenset(_module_rows(before))


def base_rules(
    show: Callable[[str], str | None], base: str
) -> tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...]:
    """Load only the recorded commit's source and test declarations."""
    _, config = _config(show, base)
    rows = _module_rows(config)
    if not rows:
        raise LandingScopeError("no-module-map")
    return tuple(
        (name, tuple(_globs(row, "paths")), tuple(_globs(row, "tests")))
        for name, row in rows.items()
    )
