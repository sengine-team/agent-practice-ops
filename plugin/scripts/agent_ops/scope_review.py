"""Scope review."""

from __future__ import annotations

import glob
import hashlib
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import (
    claims,
    integration,
    units,
)
from agent_ops.gitrun import run_git
from agent_ops.jsontypes import JsonObject, is_list
from agent_ops.unit_scope import (
    digest,
    encode,
    record,
    require,
)

if TYPE_CHECKING:
    from pathlib import Path

MANIFEST = "agent-practice-sprawl.toml"

TEST = "tests/test_categorise_paired_plan.py"


def git(repo: Path, *args: str) -> str:
    value = run_git(str(repo), *args)
    if value is None:
        raise claims.FileScopeError(f"cannot verify {args[0]}")
    return value


def _worktree(repo: Path, run: str, unit: str, files: frozenset[str], base: str) -> str:
    tree = integration.unit_worktree(repo, run, unit)
    branch = integration.unit_branch(run, unit)
    if not tree.exists(follow_symlinks=False):
        require(
            run_git(str(repo), "rev-parse", "--verify", "refs/heads/" + branch) is None,
            "orphan unit branch",
        )
        return ""
    require(
        tree.resolve() == tree
        and git(tree, "rev-parse", "--show-toplevel").strip() == str(tree)
        and git(tree, "symbolic-ref", "HEAD").strip() == "refs/heads/" + branch,
        "unexpected unit worktree",
    )
    tip = git(tree, "rev-parse", "HEAD").strip()
    require(
        git(repo, "rev-parse", "refs/heads/" + branch).strip() == tip
        and git(repo, "merge-base", base, tip).strip() == base,
        "unit tip changed",
    )
    for args in (
        ("diff", "--no-renames", "--name-only", "-z", base, tip),
        ("diff", "--no-renames", "--name-only", "-z", "--cached", base),
        ("diff", "--no-renames", "--name-only", "-z", base),
        ("ls-files", "--others", "--exclude-standard", "-z"),
    ):
        changed = set(git(tree, *args).split("\0")) - {""}
        require(changed <= files, "unexpected unit worktree changes")
    for name in files:
        path = tree / name
        require(
            path.resolve() == path and (not path.exists() or path.is_file()),
            "unsafe worktree path",
        )
        mode = git(repo, "ls-tree", base, "--", name)[:6] or "100644"
        for found in (
            git(tree, "ls-files", "--stage", "--", name),
            git(tree, "ls-tree", tip, "--", name),
        ):
            require(not found or found.startswith(mode + " "), "changed file mode")
        if path.exists():
            require(
                bool(path.stat().st_mode & 0o111) == (mode == "100755"),
                "unexpected executable bit",
            )
    return tip


def _config(repo: Path, base: str, unit: str) -> JsonObject:
    blob = git(repo, "rev-parse", base + ":" + MANIFEST).strip()
    require(
        blob == "491886eed7c8188e9db77a09642721d9a87c793c"
        and unit == "paired-plan-correction"
        and base == "5f4e6a735a38ff4619bf7462ccdd16032026056c",
        "unsupported protected change",
    )
    text = git(repo, "cat-file", "blob", blob)
    before = 'tests = ["tests/test_categorise.py"]'
    require(text.count(before) == 1, "ambiguous charter")
    result = text.replace(before, before[:-1] + f', "{TEST}"]').encode()
    oid = hashlib.sha1(
        f"blob {len(result)}\0".encode() + result, usedforsecurity=False
    ).hexdigest()
    return JsonObject(unit=unit, base=blob, result=oid)


def _new_tests(created: object) -> set[str]:
    if not is_list(created):
        raise claims.FileScopeError("expected a list of new tests")
    new = {
        p
        for p in created
        if isinstance(p, str) and p.startswith("tests/test_") and p.endswith(".py")
    }
    require(len(new) == len(created), "invalid or duplicate test creation")
    return new


@dataclass(frozen=True)
class _FileReview:
    repo: Path
    base: str
    new: set[str]
    shared: list[str]
    configs: JsonObject

    def review_files(self, row: units.Unit, files: frozenset[str]) -> None:
        guard = claims.config_guard_for(self.repo, row.config_writes)
        for name in files:
            require(
                not glob.has_magic(name)
                and not name.startswith(":")
                and not guard.denies(name)
                and not claims.integrator_path(name, self.shared),
                "nonliteral or denied path",
            )
            entry = git(self.repo, "ls-tree", "-z", self.base, "--", name)
            require(
                not entry
                if name in self.new
                else entry.startswith(("100644 blob ", "100755 blob ")),
                "unexpected base path or mode",
            )
            if name in row.config_writes:
                require(
                    name == MANIFEST and TEST in self.new and TEST in files,
                    "unreviewed protected edit",
                )
                self.configs[name] = _config(self.repo, self.base, row.id)


def review_scope(
    repo: Path, run: str, folder: Path, request: Path
) -> tuple[JsonObject, units.Approval]:
    state = units.plan_state(repo, run)
    approval = state.approval
    if state.held or not approval or not state.units:
        raise claims.FileScopeError(state.held or "approval unavailable")
    spec = record(request)
    if (
        not spec
        or spec.keys() - {"replaces"} != {"binding", "create", "configs"}
        or not isinstance(binding := spec["binding"], JsonObject)
    ):
        raise claims.FileScopeError("expected binding, create and configs")
    names = claims.decode_scope(repo, run, approval, binding)
    new = _new_tests(spec["create"])
    base = (
        integration.recorded_base(folder / integration.INTEGRATION_FILE)
        or git(repo, "rev-parse", "HEAD").strip()
    )
    plan = approval.units.plan
    require(
        re.fullmatch("[0-9a-f]{40,64}", base)
        and digest(git(repo, "show", f"{base}:{plan}").encode()) == approval.plan_sha,
        "tracked plan changed",
    )
    configs = JsonObject()
    tips = JsonObject()
    review = _FileReview(repo, base, new, state.units.integrator_paths, configs)
    used: set[str] = set()
    for row in state.units.units:
        files = names[row.id]
        require(
            files and not used.intersection(files) and set(row.config_writes) <= files,
            "empty, shared or missing protected scope",
        )
        used.update(files)
        review.review_files(row, files)
        tips[row.id] = _worktree(repo, run, row.id, files, base)
    require(
        new <= used and configs == spec["configs"],
        f"creation or config review mismatch, expected {encode(configs).decode().strip()}",
    )
    return JsonObject(
        binding=binding,
        replaces=spec.get("replaces"),
        create=sorted(new),
        configs=configs,
        tips=tips,
        base=base,
        plan=plan,
        plan_blob=git(repo, "rev-parse", base + ":" + plan).strip(),
        approval_time=approval.time,
        units_sha=approval.units_sha,
        statuses={row.id: row.status for row in state.units.units},
    ), approval
