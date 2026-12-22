"""Verify a passing gate receipt and the corresponding Git history."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from agent_ops import claims, modules, units
from agent_ops.commands import make_runner
from agent_ops.integrate import IntegrateError
from agent_ops.integration import INTEGRATION_FILE, IntegrationError, recorded_base

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.declare import Run

HEADS = "refs/heads/"
_GIT = make_runner("git")


@dataclass(frozen=True)
class Landing:
    """The operator's unit, commit ID and passing brief."""

    unit: str
    commit: str
    receipt: Receipt


class Receipt(Protocol):
    @property
    def id(self) -> str: ...
    @property
    def repo(self) -> str: ...
    @property
    def run_id(self) -> str: ...
    @property
    def severity(self) -> str: ...
    @property
    def created(self) -> float: ...
    @property
    def summary(self) -> str: ...


@dataclass(frozen=True)
class Evidence:
    commit: str
    target: str
    receipt: str
    plan_sha: str


def git_read(repo: Path, *args: str) -> str | None:
    result = _GIT(["-C", str(repo), "--no-replace-objects", *args])
    return result.stdout if result.returncode == 0 else None


def is_ancestor(repo: Path, before: str, after: str) -> bool:
    result = _GIT(
        [
            "-C",
            str(repo),
            "--no-replace-objects",
            "merge-base",
            "--is-ancestor",
            before,
            after,
        ]
    )
    return result.returncode == 0


def resolve_commit(repo: Path, requested: str) -> str:
    if re.fullmatch(r"[0-9a-f]{7,64}", requested) is None:
        raise IntegrateError("Give a Git commit ID with at least seven hex characters.")
    objects = (git_read(repo, "rev-parse", f"--disambiguate={requested}") or "").split()
    if len(objects) != 1 or git_read(repo, "cat-file", "-t", objects[0]) != "commit\n":
        raise IntegrateError(f"{requested} does not identify one commit.")
    return objects[0]


def grouped_receipt(
    repo: Path, run: Run, landing: Landing, target: str, commit: str
) -> bool:
    """Return whether a passing receipt uses the legacy grouped format."""
    brief = landing.receipt
    primary = units.main_checkout(repo)
    if (
        brief.severity == "blocker"
        or brief.created < run.created
        or brief.repo not in ("", primary.name, str(primary), str(repo))
        or brief.run_id not in ("", run.id)
    ):
        raise IntegrateError(f"Gate receipt {brief.id} does not apply to run {run.id}.")
    passed = f"Gate passed for {run.id}/{landing.unit} at {commit}: just ci"
    if any(line.strip() == passed for line in brief.summary.splitlines()):
        return False
    branch = target.removeprefix(HEADS)
    header = f"All landed locally on {primary.name} {branch} as --no-ff merges with just ci green "
    grouped = re.search(re.escape(header) + r"[^;\n]+ at each step;", brief.summary)
    if grouped is not None:
        cited = re.findall(
            r"\(\d+\) ([0-9a-f]{7,64})\b",
            brief.summary[grouped.end() :].split("\n", 1)[0],
        )
        for prefix in cited:
            if commit.startswith(prefix) and resolve_commit(repo, prefix) == commit:
                return True
    raise IntegrateError(
        f"Gate receipt {brief.id} does not cover {landing.unit} at {commit[:12]}."
    )


def validate_scope(
    repo: Path, folder: Path, approval: units.Approval, row: units.Unit, commit: str
) -> None:
    try:
        base = recorded_base(folder / INTEGRATION_FILE)
        from agent_ops import unit_scope

        bound = claims.file_scopes(repo, approval.units.run, approval)
        unit_scope.check_content(repo, approval.units.run, row.id, commit)
        if base is None or base == commit or not is_ancestor(repo, base, commit):
            raise IntegrateError("The landing must descend from the recorded run base.")
        diff = git_read(
            repo, "diff", "--name-only", "--no-renames", "-z", f"{commit}^1", commit
        )
        if not diff:
            raise IntegrateError("The landing has no changes against its first parent.")
        changed = set(diff.rstrip("\0").split("\0"))
        if bound is None:
            modules.verify_module_scope(
                lambda spec: git_read(repo, "show", spec),
                base=base,
                commit=commit,
                names=row.modules,
                diff=modules.LandingDiff(
                    changed,
                    set(
                        (
                            git_read(
                                repo,
                                "diff",
                                "--name-only",
                                "--no-renames",
                                "--diff-filter=A",
                                "-z",
                                f"{commit}^1",
                                commit,
                            )
                            or ""
                        )
                        .rstrip("\0")
                        .split("\0")
                    ),
                ),
            )
        elif not changed <= bound[row.id]:
            raise IntegrateError(
                "The landing changes files outside the approved named scope."
            )
    except (IntegrationError, modules.LandingScopeError, claims.FileScopeError) as exc:
        raise IntegrateError(str(exc)) from exc
