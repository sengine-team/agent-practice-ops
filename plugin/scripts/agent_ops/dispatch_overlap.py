"""Guard dispatch launches with a build design check and an overlap check."""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from agent_ops import dispatch_worktree
from agent_ops.commands import make_runner

if TYPE_CHECKING:
    import argparse

    from agent_ops.dispatch_worker import DispatchOptions


from agent_ops.dispatch_overlap_checks import valid_path as valid_path
from agent_ops.dispatch_overlap_inventory import overlap as overlap
from agent_ops.dispatch_overlap_inventory import repo_root as repo_root

BUILD_SCOPES = ("existing-module-fix", "docs-only")
_BUILD_METADATA = (
    "--design <repo-relative .md> or --scope existing-module-fix|docs-only"
)


def add_build_flags(cmd: argparse.ArgumentParser) -> None:
    """Register the mutually exclusive build metadata options."""
    metadata = cmd.add_mutually_exclusive_group()
    _ = metadata.add_argument(
        "--design",
        metavar="REPO_RELATIVE_MD",
        help="build design or plan tracked at the target repository HEAD",
    )
    _ = metadata.add_argument(
        "--scope",
        choices=BUILD_SCOPES,
        help="build scope for a small existing-module fix or documentation-only change",
    )
    for flag, metavar, help_text in (
        (
            "--write-path",
            "FILE",
            "exact repository-relative file this build may change (repeat for every file)",
        ),
        ("--plan", "PATH", "plan file path claimed by this dispatch (repeatable)"),
        ("--unit", "ID", "plan unit ID claimed by this dispatch (repeatable)"),
    ):
        _ = cmd.add_argument(
            flag, action="append", default=[], metavar=metavar, help=help_text
        )


def validate_build_metadata(
    opts: DispatchOptions, repo: Path, *, base: str = ""
) -> tuple[str, str]:
    """Return an error or the commit containing the checked design."""
    if error := _validate_write_paths(opts, repo):
        return error, ""
    try:
        _ = dispatch_worktree.plan_link_pairs(opts.plan, opts.unit)
    except ValueError as exc:
        return str(exc), ""
    if opts.mode != "build":
        return _non_build_metadata(opts), ""
    return _build_metadata(opts, repo, base)


def _validate_write_paths(opts: DispatchOptions, repo: Path) -> str:
    if not opts.write_paths:
        return ""
    if opts.mode != "build":
        return "--write-path requires build mode"
    root = repo.resolve()
    for name in opts.write_paths:
        if not valid_path(name) or (repo / name).is_dir():
            return f"--write-path requires an exact repository file: {name!r}"
        if (repo / name).resolve() != root / name:
            return f"--write-path cannot traverse symlinks: {name!r}"
    return ""


def _non_build_metadata(opts: DispatchOptions) -> str:
    return (
        "--design and --scope require build mode" if opts.design or opts.scope else ""
    )


def _build_metadata(opts: DispatchOptions, repo: Path, base: str) -> tuple[str, str]:
    design, scope = opts.design, opts.scope
    if opts.legacy_build and not (design or scope):
        return "", ""
    if bool(design) == bool(scope):
        return f"build dispatch requires exactly one of {_BUILD_METADATA}", ""
    if scope:
        return ("", "") if scope in BUILD_SCOPES else (f"use {_BUILD_METADATA}", "")
    if not _valid_design(design):
        return f"--design must name a repo-relative .md file: {design!r}", ""
    return _design_base(repo, design, base or "HEAD")


def _valid_design(design: str) -> bool:
    path = PurePosixPath(design)
    return (
        not path.is_absolute()
        and path.suffix == ".md"
        and ".." not in path.parts
        and "\0" not in design
    )


def _design_base(repo: Path, design: str, ref: str) -> tuple[str, str]:
    git = make_runner("git")
    prefix = ["-C", str(repo)]
    base = git([*prefix, "rev-parse", "--verify", "-q", ref])
    commit = base.stdout.strip()
    if base.returncode != 0 or not commit:
        return "could not read the target build base for --design", ""
    fmt = "--format=%(objectmode) %(objectsize)"
    spec = f":(literal){design}"
    listed = git([*prefix, "ls-tree", "--full-tree", fmt, commit, "--", spec])
    mode, _, size = listed.stdout.strip().partition(" ")
    if (
        listed.returncode == 0
        and mode in {"100644", "100755"}
        and size.isdecimal()
        and int(size) > 0
    ):
        return "", commit
    return (
        f"--design {design!r} must be a nonempty regular Markdown file at the target build base",
        "",
    )
