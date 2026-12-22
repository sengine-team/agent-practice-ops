"""Plan and verify trust for standalone Codex hook files."""

from __future__ import annotations

from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.codex_hook_trust import (
    TRUSTED,
    TrustReport,
    apply_trust_plan,
    listed_hooks,
)
from agent_ops.codex_plugin_tree import hooks_in_file, user_hooks_path
from agent_ops.codex_project_hooks import HOOK_FILE, project_hook_commands

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from agent_ops.codex_hook_trust import AppServer
    from agent_ops.jsontypes import JsonObject


def _file_problem(hook: JsonObject, expected: Mapping[str, str], path: Path) -> str:
    key = str(hook.get("key", ""))
    if key not in expected or hook.get("command") != expected[key]:
        return f"{key}: command differs from {path}"
    current = hook.get("currentHash")
    if not isinstance(current, str) or not current or "/" in current:
        return f"{key}: Codex reported no usable file hook hash"
    return ""


def _plan_file(
    hooks: Sequence[JsonObject],
    expected: Mapping[str, str],
    path: Path,
    source: str,
) -> TrustReport:
    report = TrustReport()
    for hook in hooks:
        if (
            hook.get("source") != source
            or hook.get("sourcePath") != str(path)
            or hook.get("enabled") is False
        ):
            continue
        key = str(hook.get("key", ""))
        already = hook.get("trustStatus") in TRUSTED
        if problem := _file_problem(hook, expected, path):
            (report.stale if already else report.problems).append(problem)
            continue
        report.hashes[key] = str(hook.get("currentHash"))
        if already:
            report.already.append(key)
        else:
            report.pending[key] = report.hashes[key]
    return report


def trust_user_hooks(
    server: AppServer, hooks_path: Path, *, dry_run: bool = False
) -> TrustReport:
    """Trust user-level Codex hooks from ``hooks_path``; refuse all writes on any mismatch."""
    home = hooks_path.parent
    plan = partial(_user_plan, home=home)
    report = plan(listed_hooks(server, home))
    if not dry_run:
        apply_trust_plan(server, home, report, plan)
    return report


def _user_plan(
    hooks: Sequence[JsonObject], *, home: Path, session_start: bool = False
) -> TrustReport:
    try:
        if (path := user_hooks_path(home)) is None:
            return TrustReport()
        expected = hooks_in_file(path, str(path))
        selected = (
            [h for h in hooks if str(h.get("key")).startswith(f"{path}:session_start:")]
            if session_start
            else hooks
        )
        return _plan_file(selected, expected, path, "user")
    except (OSError, ValueError) as exc:
        return TrustReport(problems=[str(exc)])


def _project_plan(
    hooks: Sequence[JsonObject], *, cwd: Path, path: Path, repos: set[Path]
) -> TrustReport:
    try:
        expected = project_hook_commands(path, cwd, repos)
    except (OSError, ValueError) as exc:
        return TrustReport(problems=[str(exc)])
    return _plan_file(hooks, expected, path, "project")


def _project_paths(pending: Sequence[JsonObject]) -> set[Path]:
    return {
        Path(source)
        for hook in pending
        if hook.get("source") == "project"
        and isinstance(source := hook.get("sourcePath"), str)
        and Path(source).is_absolute()
        and Path(source).as_posix().endswith(f"/{HOOK_FILE}")
    }


def trust_launch_files(
    server: AppServer, cwd: Path, home: Path, hooks: Sequence[JsonObject]
) -> TrustReport:
    """Reconcile eligible standalone hooks using the launch directory's discovery."""
    pending = [
        h
        for h in hooks
        if h.get("trustStatus") not in TRUSTED and h.get("enabled") is not False
    ]
    plans: list[Callable[[Sequence[JsonObject]], TrustReport]] = []
    if any(hook.get("source") == "user" for hook in pending):
        plans.append(partial(_user_plan, home=home, session_start=True))
    if paths := _project_paths(pending):
        repos = {
            repo.resolve()
            for div in divisions.load_divisions().values()
            for repo in div.repos
        }
        plans.extend(
            partial(_project_plan, cwd=cwd, path=path, repos=repos)
            for path in sorted(paths)
        )
    result = TrustReport()
    for plan in plans:
        report = plan(hooks)
        apply_trust_plan(server, cwd, report, plan)
        result.trusted.extend(report.trusted)
        result.problems.extend(report.problems)
    return result
