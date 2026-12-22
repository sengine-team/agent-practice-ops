"""Classify a build dispatch's changed paths against its ``--scope``."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.docs_scope import AGENT_INSTRUCTION as AGENT_INSTRUCTION
from agent_ops.docs_scope import CONFIG as CONFIG
from agent_ops.docs_scope import NOT_DOCS as NOT_DOCS
from agent_ops.docs_scope import docs_only_reason as _docs_only_reason

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

DOCS_ONLY = "docs-only"
EXISTING_MODULE_FIX = "existing-module-fix"
MULTI_MODULE = "multi-module"
NEW_MODULE = "new-module"
UNOWNED = "unowned"
NO_MODULE_MAP = "no-module-map"
_UNASSIGNED = "unassigned"
_SPRAWL_TOML = "agent-practice-sprawl.toml"


@dataclass(frozen=True)
class Outside:
    path: str
    reason: str


class ModuleMapMissing(ValueError):
    """``existing-module-fix`` needs the base module map; record ``no-module-map``."""


def _module_fix(
    paths: Iterable[str],
    denies: Callable[[str], bool],
    owner: Callable[[str], str],
    *,
    new_module: bool,
) -> list[Outside]:
    refused: list[Outside] = []
    owned: dict[str, str] = {}
    for rel in paths:
        reason = _docs_only_reason(rel, denies)
        if reason == CONFIG and rel == _SPRAWL_TOML and new_module:
            reason = NEW_MODULE
        if reason == NOT_DOCS:
            module = owner(rel)
            if module != _UNASSIGNED:
                owned[rel] = module
                continue
            reason = UNOWNED
        if reason:
            refused.append(Outside(rel, reason))
    if len(set(owned.values())) > 1:
        refused.extend(Outside(rel, MULTI_MODULE) for rel in owned)
    return refused


def outside_build_scope(
    scope: str,
    paths: Iterable[str],
    denies: Callable[[str], bool],
    owner: Callable[[str], str] | None = None,
    *,
    new_module: bool = False,
) -> list[Outside]:
    """Return each path the scope refuses, with one reason. Reads no files.

    ``owner`` maps a path to its module at the base commit, or ``unassigned``.
    ``new_module`` says the tip adds a ``[[module]]`` row to the Sprawl config.
    """
    if scope == EXISTING_MODULE_FIX:
        if owner is None:
            raise ModuleMapMissing(NO_MODULE_MAP)
        return _module_fix(paths, denies, owner, new_module=new_module)
    if scope != DOCS_ONLY:
        msg = f"unsupported build scope: {scope}"
        raise ValueError(msg)
    found = ((rel, _docs_only_reason(rel, denies)) for rel in paths)
    return [Outside(rel, reason) for rel, reason in found if reason]
