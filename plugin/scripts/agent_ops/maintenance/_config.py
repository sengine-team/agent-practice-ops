"""Validate decoded repository maintenance configuration."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, TypeGuard

if TYPE_CHECKING:
    from collections.abc import Iterable

type Ecosystem = Literal["crates.io", "PyPI"]

_ID = re.compile(r"[a-z0-9][a-z0-9_-]*")
_REPO = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+")
_PACKAGE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9_.-]*[A-Za-z0-9])?")


@dataclass(frozen=True, order=True)
class Package:
    ecosystem: Ecosystem
    name: str


@dataclass(frozen=True)
class Upstream:
    repo: str
    branch: str


@dataclass(frozen=True)
class MaintenanceConfig:
    repo_id: str
    repo: str
    branch: str
    issues_enabled: bool
    upstream: tuple[Upstream, ...]
    lockfiles: tuple[str, ...]
    updates: tuple[Package, ...]
    workflows: tuple[str, ...]
    grace_seconds: int


def _is_table(value: object) -> TypeGuard[Mapping[str, object]]:
    return isinstance(value, Mapping)


def _is_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _table(value: object, name: str, keys: str) -> Mapping[str, object]:
    if not _is_table(value) or set(value) != set(keys.split()):
        raise ValueError(f"{name} must contain exactly: {keys}")
    return value


def _list(value: object, name: str) -> list[object]:
    if not _is_list(value):
        raise ValueError(f"{name} must be a list")
    return value


def _text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{name} must be a non-empty string without outer whitespace")
    return value


def _repo(value: object) -> str:
    repo = _text(value, "repo")
    if _REPO.fullmatch(repo) is None or repo.split("/")[1] in {".", ".."}:
        raise ValueError("repo must be an owner/name slug")
    return repo.lower()


def _branch(value: object) -> str:
    branch = _text(value, "branch")
    invalid_part = any(
        not part or part.startswith(".") or part.endswith(".lock")
        for part in branch.split("/")
    )
    invalid_ref = re.search(r"[\x00-\x20\x7f~^:?*\[\\]|\.\.|@\{", branch)
    if (
        invalid_part
        or invalid_ref
        or branch.endswith(".")
        or branch.startswith("-")
        or branch == "@"
    ):
        raise ValueError("branch must be a valid Git branch name")
    return branch


def _paths(value: object, name: str) -> tuple[str, ...]:
    paths = tuple(_text(entry, name) for entry in _list(value, name))
    for path in paths:
        invalid = set(path.split("/")) & {"", ".", ".."}
        if invalid or re.search(r"[\x00-\x1f\x7f\\:]", path):
            raise ValueError(f"{name} must use canonical repo-relative paths")
    return _unique(paths, name)


def _unique[T](entries: Iterable[T], name: str) -> tuple[T, ...]:
    result = tuple(entries)
    if len(set(result)) != len(result):
        raise ValueError(f"{name} contains duplicates")
    return result


def _upstream(value: object) -> Upstream:
    row = _table(value, "upstream entry", "repo branch release_channel")
    if row["release_channel"] != "stable":
        raise ValueError("upstream release_channel must be stable")
    return Upstream(_repo(row["repo"]), _branch(row["branch"]))


def _package(value: object) -> Package:
    ecosystem, _, name = _text(value, "update").partition(":")
    if ecosystem not in ("crates.io", "PyPI") or not _PACKAGE.fullmatch(name):
        raise ValueError("update must name a crates.io or PyPI package")
    if ecosystem == "PyPI":
        return Package("PyPI", re.sub(r"[-_.]+", "-", name).lower())
    return Package("crates.io", name.lower())


def validate_config(repo_id: str, raw: Mapping[str, object]) -> MaintenanceConfig:
    """Validate decoded v1 TOML. Use an empty upstream array to omit upstream checks."""
    if not _ID.fullmatch(repo_id):
        raise ValueError("invalid maintenance repo ID")
    config = _table(
        raw, "config", "schema_version repo branch issues upstream dependencies ci"
    )
    if type(config["schema_version"]) is not int or config["schema_version"] != 1:
        raise ValueError("unsupported maintenance config schema_version")
    issues = _table(config["issues"], "issues", "enabled")
    deps = _table(
        config["dependencies"], "dependencies", "lockfiles updates advisory_source"
    )
    ci = _table(config["ci"], "ci", "workflows grace_seconds")
    enabled = issues["enabled"]
    grace = ci["grace_seconds"]
    if not isinstance(enabled, bool):
        raise ValueError("issues.enabled must be a boolean")
    if deps["advisory_source"] != "osv":
        raise ValueError("dependencies.advisory_source must be osv")
    if type(grace) is not int or grace < 0:
        raise ValueError("ci.grace_seconds must be a nonnegative integer")
    upstream = tuple(_upstream(row) for row in _list(config["upstream"], "upstream"))
    _unique((row.repo for row in upstream), "upstream repos")
    return MaintenanceConfig(
        repo_id=repo_id,
        repo=_repo(config["repo"]),
        branch=_branch(config["branch"]),
        issues_enabled=enabled,
        upstream=upstream,
        lockfiles=_paths(deps["lockfiles"], "lockfiles"),
        updates=_unique(
            (_package(row) for row in _list(deps["updates"], "updates")), "updates"
        ),
        workflows=_paths(ci["workflows"], "workflows"),
        grace_seconds=grace,
    )
