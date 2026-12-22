"""Sprawl exact terms."""

from __future__ import annotations

import datetime
import re
import tomllib
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from agent_ops.commands import make_runner
from agent_ops.jsontypes import is_list
from agent_ops.sprawl_repo_config import (
    is_table,
    pinned_files,
    read_toml,
    require_home,
    sidecar_problem,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping


type Row = Mapping[str, object]

type Table = dict[str, object]

EXCEPTION = re.compile(r"module\.([\w.-]+)\.exceptions\.([\w@./:+-]+)")

CHILD = re.compile(r"module\.([\w.-]+)\.(?:budget_lines|paths)")

_SHA = re.compile("[0-9a-f]{40}")

_MAX_DAYS = 90


def run_git_command(repo: Path, *args: str) -> str:
    result = make_runner("git")(["-C", str(repo), *args])
    if result.returncode:
        raise ValueError(f"could not verify {args[0]} for exact grant")
    return result.stdout.rstrip("\n")


def require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def require_table(value: object) -> Table:
    if not is_table(value):
        raise ValueError("expected a table")
    return value


def require_tables(value: object) -> list[Table]:
    if not is_list(value):
        raise ValueError("expected a list of tables")
    return [require_table(item) for item in value]


def strings(value: object) -> list[str]:
    if not is_list(value) or not all(isinstance(v, str) and v for v in value):
        raise ValueError("expected a list of literal paths")
    return [str(v) for v in value]


def module_index(data: Table) -> dict[str, Table]:
    rows = require_tables(data.get("module", []))
    mods = {str(m["name"]): m for m in rows}
    require(len(mods) == len(rows), "duplicate modules")
    return mods


def matches(path: str, globs: list[str]) -> bool:
    return any(PurePosixPath(path).full_match(g) for g in globs)


def _safe(path: str) -> bool:
    p = PurePosixPath(path)
    return (
        bool(re.fullmatch(r"[A-Za-z0-9_+.@-]+(?:/[A-Za-z0-9_+.@-]+)*", path))
        and not {"..", ".", ".git"}.intersection(path.split("/"))
        and str(p) == path
    )


def target_problem(_kind: str, target: str, modules: Collection[str]) -> str:
    exc = EXCEPTION.fullmatch(target)
    child = CHILD.fullmatch(target)
    if target == "growth.tests" or (exc and exc[1] in modules and ".." not in exc[2]):
        return ""
    if child and child[1] not in {*modules, "tests", "unassigned"}:
        return ""
    return "unsupported exact target or module"


def metadata(repo: Path, parent: str, importers: tuple[str, ...], review: str) -> Table:
    home, path = require_home(repo)
    if not _safe(str(path)) or not _SHA.fullmatch(parent):
        raise ValueError("missing charter or invalid parent commit")
    blob = run_git_command(home, "rev-parse", "--verify", f"{parent}:{path}")
    terms: Table = {
        "parent_commit": parent,
        "charter": {"path": str(path), "blob": blob},
        "importers": sorted(importers),
        "review_by": review,
    }
    if home != repo:
        terms["source_commit"] = run_git_command(repo, "rev-parse", "HEAD")
    return terms


def require_source(row: Row, root: Path) -> None:
    """Refuse when a listed file differs from the source commit a sidecar grant names.

    HEAD, the index and the working file must each hold the reviewed mode and content.
    """
    form = "--format=%(objectmode) %(objectname)"
    for path, commit in pinned_files(row):
        reviewed = run_git_command(root, "ls-tree", form, commit, "--", path)
        head = run_git_command(root, "ls-tree", form, "HEAD", "--", path)
        index = run_git_command(root, "ls-files", form, "--", path)
        # Filters stay on: --no-filters would refuse an unchanged file in a checkout that
        # converts line endings. A configured clean filter can therefore hide a change.
        blob = run_git_command(root, "hash-object", "--", path)
        mode = ("100644", "100755")[bool((root / path).stat().st_mode & 0o100)]
        same = {head, index, f"{mode} {blob}"} == {reviewed}
        require(same, f"{path} changed since review")


def source_globs(data: Table, target: str, paths: Collection[str] = ()) -> list[str]:
    modules = module_index(data)
    if exc := EXCEPTION.fullmatch(target):
        return strings(modules[exc[1]].get("paths", []))
    tests = strings(require_table(data.get("growth", {})).get("tests", []))
    for name, m in modules.items():
        claimed = strings(m.get("tests", [])) + strings(m.get("paths", []))
        if name == "tests" or target == "growth.tests":
            tests.extend(claimed)
        else:
            require(
                not any(matches(p, claimed) for p in paths),
                "test already claimed by another module",
            )
    return tests


def parse_day(raw: object) -> datetime.date:
    day = datetime.date.fromisoformat(str(raw))
    require(day.isoformat() == str(raw), "expected YYYY-MM-DD")
    return day


def parent_charter(row: Row, repo: Path) -> Table:
    """The reviewed charter, while the branch that holds it still has the same terms."""
    parent = str(row["parent_commit"])
    paths = strings(row["importers"])
    review = parse_day(row["review_by"])
    require(
        0 <= (review - datetime.datetime.now().astimezone().date()).days <= _MAX_DAYS,
        "review_by must be today through 90 days from today",
    )
    require(
        bool(paths) and paths == sorted(set(paths)) and all(map(_safe, paths)),
        "invalid literal importer paths",
    )
    expected = metadata(repo, parent, tuple(paths), str(review))
    require(row["charter"] == expected["charter"], "charter path or blob mismatch")
    problem = sidecar_problem(row, repo)
    require(not problem, problem)
    repo, _ = require_home(repo)
    profile = repo / "agent-verify.toml"
    branch = (
        (read_toml(profile) or {}).get("base", "master")
        if profile.exists()
        else "master"
    )
    require(isinstance(branch, str) and bool(branch), "invalid integration branch")
    ref = f"refs/heads/{branch}"
    _ = run_git_command(repo, "check-ref-format", ref)
    _ = run_git_command(repo, "merge-base", "--is-ancestor", parent, ref)
    blob = str(require_table(row["charter"])["blob"])
    data = require_table(tomllib.loads(run_git_command(repo, "cat-file", "blob", blob)))
    current = require_table(
        tomllib.loads(
            run_git_command(
                repo, "show", f"{ref}:{require_table(row['charter'])['path']}"
            )
        )
    )
    require(current == data, "integration branch charter changed since review")
    target = str(row["target"])
    require(
        not target_problem("exact", target, module_index(data)),
        "invalid parent charter target",
    )
    globs = source_globs(data, target, paths)
    require(all(matches(p, globs) for p in paths), "importers outside parent module")
    return data


def importers(row: Row) -> list[str]:
    return strings(row["importers"])
