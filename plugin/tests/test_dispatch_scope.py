"""Build dispatch records keep their ``--scope`` or ``--design`` for merge checks."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    build_scope,
    config_guard,
    dispatch_context,
    dispatch_scope,
    dispatch_worktree,
    dispatch_worktree_store,
    divisions,
    modules,
    offload,
    offload_return,
    offload_return_adopt,
    offload_return_git,
)
from agent_ops.commands import CommandResult, make_runner
from agent_ops.sprawl_api import SprawlModule

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


DID = "d-20261220-0105-aaaa"
GIT = make_runner("git")
DESIGN = "docs/plans/p.md"


def _git(repo: Path, *args: str) -> str:
    done = GIT(("-C", str(repo), *args))
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def _repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "agent-practice-ops"
    _ = _git(tmp_path, "init", "-q", "-b", "master", str(repo))
    _ = _git(repo, "config", "user.name", "T")
    _ = _git(repo, "config", "user.email", "t@e")
    _ = (repo / "a.md").write_text("a\n", encoding="utf-8")
    _ = _git(repo, "add", "a.md")
    _ = _git(repo, "commit", "-q", "-m", "a")
    return repo, _git(repo, "rev-parse", "HEAD")


def test_build_records_keep_scope_or_design(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(tmp_path / "st"))
    repo, _ = _repo(tmp_path)
    wt = dispatch_worktree.for_mode("build", repo, DID, "agent-practice", "ao-w")
    assert wt is not None
    assert (wt.scope, wt.design) == ("", "")
    scoped = dispatch_worktree.record_goal(wt, "Fix docs.", scope="docs-only")
    assert scoped is not None
    assert (scoped.scope, scoped.design) == ("docs-only", "")
    (row,) = dispatch_worktree_store.load_worktrees()
    assert (row.scope, row.design, row.goal) == ("docs-only", "", "Fix docs.")
    designed = dispatch_worktree.record_goal(row, "", design=DESIGN)
    assert designed is not None
    (row,) = dispatch_worktree_store.load_worktrees()
    assert (row.scope, row.design) == ("", DESIGN)
    assert dispatch_worktree.record_goal(None, "x", scope="docs-only") is None


def test_legacy_records_load_with_empty_scope_and_design(tmp_path: Path) -> None:
    old = {
        "dispatch_id": "d-old",
        "repo": "/r",
        "worktree": "/w",
        "branch": "b",
        "base_commit": "c",
        "created_at": 1.0,
        "scope": 7,
    }
    _ = (tmp_path / "dispatch-worktrees.json").write_text(json.dumps([old]))
    (row,) = dispatch_worktree_store.load_worktrees(tmp_path)
    assert (row.scope, row.design) == ("", "")
    legacy = dict.fromkeys(("dispatch_id", "division", "repo", "mode"), "x")
    legacy |= {
        "host": "h",
        "ssh_host": "s",
        "remote_path": "/p",
        "agent": "",
        "base_commit": "",
    }
    path = tmp_path / "offload-returns.json"
    _ = path.write_text(json.dumps([legacy]), encoding="utf-8")
    assert [(r.scope, r.design) for r in offload_return.load(tmp_path)] == [("", "")]


def test_offload_launch_adopt_and_return_keep_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "st" / "agent-ops"
    (state / "dispatches").mkdir(parents=True)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "st"))
    repo, base = _repo(tmp_path)
    ctx = dispatch_context.DispatchContext(
        repo,
        divisions.Division("agent-practice"),
        "build",
        DID,
        None,
        launch_cwd=f"/mnt/data/offload/dispatch-{DID}",
        offload_host=offload.OffloadHost("laptop", "laptop.example"),
        task="Fix docs.",
        scope="docs-only",
    )
    _ = dispatch_scope.track_remote(ctx, "ao-w")
    (rec,) = offload_return.load(state)
    assert (rec.scope, rec.design) == ("docs-only", "")
    launch = {"repo": str(repo), "machine": "laptop", "mode": "build"}
    _ = (state / "dispatches" / f"{DID}.json").write_text(json.dumps(launch))
    adopted = offload_return_adopt.adopt(DID, ("laptop", "lx", "/mnt/o", "/w"))
    assert adopted.scope == "docs-only"
    remote = tmp_path / "remote"
    _ = _git(tmp_path, "clone", "-q", str(repo), str(remote))
    _ = _git(remote, "config", "user.name", "T")
    _ = _git(remote, "config", "user.email", "t@e")
    _ = _git(remote, "checkout", "-q", "-b", f"dispatch/{DID}")
    _ = (remote / "b.md").write_text("b\n", encoding="utf-8")
    _ = _git(remote, "add", "b.md")
    _ = _git(remote, "commit", "-q", "-m", "b")
    url = f"lx:{remote}"

    def git(argv: Sequence[str]) -> CommandResult:
        return GIT([str(remote) if a == url else a for a in argv])

    rec = replace(adopted, scope="", design=DESIGN, remote_path=str(remote))
    _, note = offload_return_git.return_branch(rec, git, state)
    assert note.startswith("Returned"), note
    (row,) = dispatch_worktree_store.load_worktrees(state)
    assert (row.scope, row.design, row.base_commit) == ("", DESIGN, base)


_INSTRUCTION = build_scope.AGENT_INSTRUCTION
_INSTRUCTION_NAMES = (
    "AGENTS.md",
    "CLAUDE.md",
    "CLAUDE.local.md",
    "GEMINI.md",
    "AGENT-PRACTICE-DOCS.md",
    "SKILL.md",
)


def _docs_only(tmp_path: Path, *paths: str) -> list[build_scope.Outside]:
    guard = config_guard.config_guard_for(tmp_path, ())
    return build_scope.outside_build_scope(build_scope.DOCS_ONLY, paths, guard.denies)


def test_plain_markdown_and_docs_tree_pass(tmp_path: Path) -> None:
    assert (
        _docs_only(
            tmp_path,
            "README.md",
            "plugin/notes.md",
            "docs/a/diagram.puml",
            "docs/x.png",
        )
        == []
    )


@pytest.mark.parametrize("name", _INSTRUCTION_NAMES)
@pytest.mark.parametrize("prefix", ["", "docs/", "plugin/deep/"])
def test_instruction_files_fail_at_any_depth(
    tmp_path: Path, name: str, prefix: str
) -> None:
    rel = prefix + name
    assert _docs_only(tmp_path, rel) == [build_scope.Outside(rel, _INSTRUCTION)]


@pytest.mark.parametrize(
    "rel",
    [
        "plugin/skills/x/README.md",
        "plugin/hooks/a.md",
        ".claude/commands/c.md",
        "docs/agents/a.md",
    ],
)
def test_harness_trees_fail_as_instructions(tmp_path: Path, rel: str) -> None:
    assert _docs_only(tmp_path, rel) == [build_scope.Outside(rel, _INSTRUCTION)]


@pytest.mark.parametrize(
    "rel", ["docs/config.toml", "agent-ops-guard.toml", "justfile", "docs/a.json"]
)
def test_config_fails_with_config(tmp_path: Path, rel: str) -> None:
    assert _docs_only(tmp_path, rel) == [build_scope.Outside(rel, build_scope.CONFIG)]


def test_repo_guard_globs_count_as_config(tmp_path: Path) -> None:
    _ = (tmp_path / config_guard.GUARD_FILE).write_text(
        'protected = ["docs/locked/**"]\n', encoding="utf-8"
    )
    assert _docs_only(tmp_path, "docs/locked/a.md") == [
        build_scope.Outside("docs/locked/a.md", build_scope.CONFIG)
    ]


@pytest.mark.parametrize(
    "rel", ["docs/tool.py", "docs/lib/x.JS", "docs/run", "docs/a.md.sh"]
)
def test_docs_directory_does_not_exempt_source(tmp_path: Path, rel: str) -> None:
    assert _docs_only(tmp_path, rel) == [build_scope.Outside(rel, build_scope.NOT_DOCS)]


def test_source_fails_with_not_docs(tmp_path: Path) -> None:
    assert _docs_only(tmp_path, "plugin/scripts/x.py") == [
        build_scope.Outside("plugin/scripts/x.py", build_scope.NOT_DOCS)
    ]


def test_rename_into_docs_fails_on_old_path(tmp_path: Path) -> None:
    assert _docs_only(tmp_path, "src/guide.txt", "docs/guide.txt") == [
        build_scope.Outside("src/guide.txt", build_scope.NOT_DOCS)
    ]


def test_instruction_reason_wins_over_config(tmp_path: Path) -> None:
    assert _docs_only(tmp_path, ".claude/settings.json") == [
        build_scope.Outside(".claude/settings.json", _INSTRUCTION)
    ]


def test_unsupported_scope_raises(tmp_path: Path) -> None:
    guard = config_guard.config_guard_for(tmp_path, ())
    with pytest.raises(ValueError, match="module-fix-later"):
        _ = build_scope.outside_build_scope("module-fix-later", ["a.md"], guard.denies)


_MAP = modules.ModuleMap(
    "sprawl-toml",
    rules=(
        SprawlModule("a", ("src/a/*.py",), ("tests/test_a.py",)),
        SprawlModule("b", ("src/b/*.py",)),
    ),
)


def _module_fix(
    tmp_path: Path, *paths: str, new_module: bool = False
) -> list[build_scope.Outside]:
    guard = config_guard.config_guard_for(tmp_path, ())
    return build_scope.outside_build_scope(
        build_scope.EXISTING_MODULE_FIX,
        paths,
        guard.denies,
        _MAP.owner_of,
        new_module=new_module,
    )


def test_one_module_with_tests_and_docs_passes(tmp_path: Path) -> None:
    assert _module_fix(tmp_path, "src/a/x.py", "tests/test_a.py", "docs/n.md") == []


def test_two_modules_fail_as_multi_module(tmp_path: Path) -> None:
    assert _module_fix(tmp_path, "src/a/x.py", "src/b/y.py") == [
        build_scope.Outside("src/a/x.py", build_scope.MULTI_MODULE),
        build_scope.Outside("src/b/y.py", build_scope.MULTI_MODULE),
    ]


def test_added_module_row_wins_over_config(tmp_path: Path) -> None:
    toml = modules.SPRAWL_TOML
    assert _module_fix(tmp_path, toml, new_module=True) == [
        build_scope.Outside(toml, build_scope.NEW_MODULE)
    ]
    assert _module_fix(tmp_path, toml) == [
        build_scope.Outside(toml, build_scope.CONFIG)
    ]


def test_unowned_and_instruction_paths_fail(tmp_path: Path) -> None:
    assert _module_fix(tmp_path, "src/c/z.py", "src/a/SKILL.md") == [
        build_scope.Outside("src/c/z.py", build_scope.UNOWNED),
        build_scope.Outside("src/a/SKILL.md", _INSTRUCTION),
    ]


def test_missing_module_map_is_not_checked(tmp_path: Path) -> None:
    with pytest.raises(build_scope.ModuleMapMissing, match="no-module-map"):
        _ = build_scope.outside_build_scope(
            build_scope.EXISTING_MODULE_FIX, ["src/a/x.py"], lambda _: False
        )


def test_added_modules_compares_base_and_tip() -> None:
    rows = {
        "base:agent-practice-sprawl.toml": '[[module]]\nname = "a"\npaths = []\n',
        "tip:agent-practice-sprawl.toml": (
            '[[module]]\nname = "a"\npaths = ["x"]\n'
            '[[module]]\nname = "n"\npaths = []\n'
        ),
    }
    assert modules.added_modules(rows.get, base="base", tip="tip") == {"n"}
    assert modules.added_modules(rows.get, base="base", tip="base") == frozenset()
