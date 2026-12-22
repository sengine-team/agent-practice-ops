"""Policy and Sprawl config loading for tiered verification."""

from __future__ import annotations

import fnmatch
import hashlib
import tomllib
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from agent_ops.verification_tier_git import show_file

if TYPE_CHECKING:
    from pathlib import Path

POLICY_FILE = "agent-ops-verification.toml"
SPRAWL_FILE = "agent-practice-sprawl.toml"
POLICY_TRIGGERS = frozenset(
    {POLICY_FILE, SPRAWL_FILE, ".markdownlint-cli2.yaml", "justfile"}
)
SUPPORTED_VERSION = 1


class PolicyError(ValueError):
    """Raised when an enrolled repository has an invalid verification policy."""


@dataclass(frozen=True)
class TierPolicy:
    version: int
    policy_hash: str
    sprawl_hash: str
    docs_allow: list[str]
    docs_exclude: list[str]
    max_paths: int
    max_lines: int
    eligible_modules: set[str]
    test_associations: dict[str, object]
    full_cmd: list[str]
    docs_cmd: list[str]
    loc_checks: list[str]
    loc_test: list[str]
    modules: list[dict[str, object]]


def glob_match(path: str, patterns: list[str]) -> bool:
    for pat in patterns:
        if fnmatch.fnmatch(path, pat):
            return True
        if "**/" in pat and fnmatch.fnmatch(path, pat.replace("**/", "")):
            return True
    return False


def str_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(x) for x in cast("list[object]", value)]


def dict_val(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        return {}
    return {str(k): v for k, v in cast("dict[object, object]", value).items()}


def load_policy(repo: Path, target: str) -> TierPolicy | None:
    raw = show_file(repo, target, POLICY_FILE)
    if raw is None:
        return None
    try:
        data = tomllib.loads(raw)
    except tomllib.TOMLDecodeError as exc:
        raise PolicyError(f"invalid {POLICY_FILE}: {exc}") from exc
    if data.get("version") != SUPPORTED_VERSION:
        raise PolicyError(f"unsupported {POLICY_FILE} version: {data.get('version')!r}")
    sprawl_raw = show_file(repo, target, SPRAWL_FILE)
    sprawl = tomllib.loads(sprawl_raw) if sprawl_raw is not None else {}
    sprawl_hash = (
        hashlib.sha256(sprawl_raw.encode("utf-8")).hexdigest()
        if sprawl_raw is not None
        else ""
    )
    recipes = dict_val(data.get("recipes"))
    docs_cfg = dict_val(data.get("docs"))
    loc_cfg = dict_val(data.get("localized"))
    raw_mods = sprawl.get("module")
    modules = (
        [d for m in cast("list[object]", raw_mods) if (d := dict_val(m))]
        if isinstance(raw_mods, list)
        else []
    )
    return TierPolicy(
        version=SUPPORTED_VERSION,
        policy_hash=hashlib.sha256(raw.encode("utf-8")).hexdigest(),
        sprawl_hash=sprawl_hash,
        docs_allow=str_list(docs_cfg.get("allow")),
        docs_exclude=str_list(docs_cfg.get("exclude")),
        max_paths=int(str(loc_cfg.get("max_paths", 5))),
        max_lines=int(str(loc_cfg.get("max_lines", 100))),
        eligible_modules=set(str_list(loc_cfg.get("eligible_modules"))),
        test_associations=dict_val(loc_cfg.get("test_associations")),
        full_cmd=str_list(recipes.get("full")) or ["just", "ci"],
        docs_cmd=str_list(recipes.get("docs")) or ["just", "docs-scoped"],
        loc_checks=str_list(recipes.get("localized_checks"))
        or ["just", "lint", "typecheck", "agent-practice-sprawl"],
        loc_test=str_list(recipes.get("localized_test_prefix")) or ["just", "test"],
        modules=modules,
    )
