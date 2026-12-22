"""Probe Sprawl's actual pytest selector for individual Ops source edits."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agent_practice_sprawl.config import Config

CHARTER = "agent-practice-sprawl.toml"


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], check=True, capture_output=True, timeout=30
    ).stdout.decode()


def inventory() -> list[str]:
    return git(
        "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "."
    ).split("\0")[:-1]


def historical(root: Path, commit: str) -> list[str]:
    # The selector checks regular-file presence and symlinks, never file contents.
    # Materialize only inert placeholders. Historical code never runs.
    paths = []
    for record in git("ls-tree", "-rz", commit).split("\0")[:-1]:
        meta, name = record.split("\t", 1)
        path = root / name
        if not path.is_relative_to(root) or ".." in path.parts:
            raise ValueError(f"unsafe Git path {name!r}")
        if meta.startswith("100"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        paths.append(name)
    return paths


def probe(root: Path, cfg: Config, paths: list[str]) -> dict[str, dict]:
    from agent_practice_sprawl.files import is_source
    from agent_practice_sprawl.lines import module_of
    from agent_practice_sprawl.testselect.command import pytest_files
    from agent_practice_sprawl.testselect.select import select

    files = set(paths)
    suite = {
        p
        for p in paths
        if p.startswith("plugin/tests/")
        and "fixtures" not in Path(p).parts
        and (Path(p).match("test_*.py") or p.endswith("_test.py"))
        and (root / p).is_file()
    }
    rows = {}
    for path in paths:
        if not is_source(path, cfg) or not (root / path).is_file():
            continue
        choice = select(cfg, [path])
        # Exact paths are by far the common case. Glob choices use the entire
        # inventory, including tracked files missing from the working tree.
        subset = (
            paths
            if any(
                any(c in pattern for c in "*?[") or Path(pattern).as_posix() != pattern
                for pattern in choice.tests
            )
            else sorted(files.intersection(choice.tests))
        )
        selected, reason = pytest_files(root, cfg, [path], subset)
        tests = [p.removeprefix("./") for p in selected]
        if suite and suite.issubset(tests):
            reason = "selection covers the entire pytest suite"
        rows[path] = {"owner": module_of(cfg, path), "tests": tests, "reason": reason}
    return rows


def summarize(rows: dict[str, dict]) -> dict:
    reasons = defaultdict(list)
    for path, row in sorted(rows.items()):
        if row["reason"]:
            reasons[row["reason"]].append(path)
    full = sum(map(len, reasons.values()))
    widths = [len(row["tests"]) for row in rows.values() if not row["reason"]]
    return {
        "sources": len(rows),
        "scoped": len(rows) - full,
        "full": full,
        "median_tests": median(widths) if widths else None,
        "max_tests": max(widths, default=None),
        "fallbacks": dict(reasons),
    }


def compare(base: str) -> dict:
    from agent_practice_sprawl.config import load_config, parse_config
    from agent_practice_sprawl.testselect import command

    commit = git(
        "rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}"
    ).strip()
    cfg = parse_config(git("show", f"{commit}:{CHARTER}"))
    with TemporaryDirectory() as tmp:
        old = probe(Path(tmp), cfg, historical(Path(tmp), commit))
    root = Path.cwd()
    current = probe(root, load_config(root), inventory())
    lost = {}
    narrower = {}
    for path, previous in old.items():
        if previous["reason"] or not (root / path).exists():
            continue
        reason = (
            current[path]["reason"]
            if path in current
            else "dropped from measured source"
        )
        if reason:
            lost[path] = reason
        elif removed := sorted(set(previous["tests"]) - set(current[path]["tests"])):
            narrower[path] = removed
    if not current:
        raise ValueError("no measured source files")
    return {
        "base": commit,
        "selector": command.__file__,
        "before": summarize(old),
        "after": summarize(current),
        "regressions": lost,
        "removed_tests": narrower,
        "paths": current,
    }


def render(report: dict) -> None:
    print(f"Selector {report['selector']} against {report['base'][:12]}")
    for key in ("before", "after"):
        summary = report[key]
        print(
            f"{key} {summary['scoped']}/{summary['sources']} scoped, {summary['full']} full"
            f" (scoped test files median {summary['median_tests']}, max {summary['max_tests']})"
        )
    for reason, paths in sorted(
        report["after"]["fallbacks"].items(), key=lambda item: -len(item[1])
    ):
        print(f"  {len(paths)} x {reason} (e.g. {paths[0]})")
    for path, tests in report["removed_tests"].items():
        print(f"REVIEW {path} no longer selects {', '.join(tests)}")
    for path, reason in report["regressions"].items():
        print(f"REGRESSION {path} -> {reason}")


def selector_library() -> Path | None:
    if explicit := os.environ.get("SPRAWL_LIB"):
        return Path(explicit).resolve()
    common = Path(git("rev-parse", "--git-common-dir").strip()).resolve()
    sibling = common.parent.parent / "agent-practice-sprawl/scripts/lib"
    if sibling.is_dir():
        return sibling
    # uv tool installs isolate Sprawl from the project interpreter.
    if cmd := shutil.which("agent-practice-sprawl"):
        prefix = Path(cmd).resolve().parent.parent
        for site in (
            *prefix.glob("lib/python*/site-packages"),
            prefix / "Lib/site-packages",
        ):
            if (site / "agent_practice_sprawl").is_dir():
                return site
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="HEAD^")
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--ci",
        action="store_true",
        help="run fixture checks when the selector is available",
    )
    args = parser.parse_args()
    try:
        library = selector_library()
        if library:
            sys.path.insert(0, str(library))
        try:
            from agent_practice_sprawl.testselect import command

            if not hasattr(command, "pytest_files"):
                raise ImportError("Sprawl lacks pytest_files")
        except ImportError as error:
            if not args.ci or "SPRAWL_LIB" in os.environ:
                raise
            print(
                f"SKIP selection coverage ({error}). Set SPRAWL_LIB to a current Sprawl scripts/lib. Full tests remain required.",
                file=sys.stderr,
            )
            return 0
        from agent_practice_sprawl.config import ConfigError

        if args.ci:
            subprocess.run(
                [sys.executable, "-I", "tests/test_selection_coverage.py"],
                check=True,
                env={
                    **os.environ,
                    "SPRAWL_LIB": str(Path(command.__file__).resolve().parents[2]),
                },
            )
            if (
                args.base == "HEAD^"
                and not git("rev-list", "--parents", "-1", "HEAD").split()[1:]
            ):
                print(
                    "No parent commit available. Checking against HEAD.",
                    file=sys.stderr,
                )
                args.base = "HEAD"
        try:
            report = compare(args.base)
        except ConfigError as error:
            raise ValueError(str(error)) from error
    except ImportError as error:
        print(
            f"Set SPRAWL_LIB to Sprawl scripts/lib with pytest_files ({error})",
            file=sys.stderr,
        )
        return 2
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print(
            f"cannot compare selection against {args.base!r}: {error}", file=sys.stderr
        )
        return 2
    if args.json:
        print(json.dumps(report, sort_keys=True))
    else:
        render(report)
    return int(bool(report["regressions"]))


if __name__ == "__main__":
    raise SystemExit(main())
