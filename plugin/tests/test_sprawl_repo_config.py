"""Selection and containment checks for the canonical Sprawl config."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest
from agent_ops.sprawl_repo_config import SPRAWL_TOML, checkout_config, config_path

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def layout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    app = repo / "app"
    app.mkdir(parents=True)
    (app / SPRAWL_TOML).touch()
    settings = tmp_path / "agent-ops" / "config.toml"
    settings.parent.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    return repo, settings


@pytest.mark.parametrize("root", ["", "../repo/app", "app/../app", "/app", "missing"])
def test_refuses_invalid_sidecar(layout: tuple[Path, Path], root: str) -> None:
    repo, settings = layout
    settings.write_text(f'[[sprawl_roots]]\nrepo = "{repo}"\nroot = "{root}"\n')
    assert config_path(repo) is None


def test_root_precedence_and_duplicate_rejection(layout: tuple[Path, Path]) -> None:
    repo, settings = layout
    row = f'[[sprawl_roots]]\nrepo = "{repo}"\nroot = "app"\n'
    assert config_path(repo) is None
    settings.write_text(row * 2)
    assert config_path(repo) is None
    direct = repo / SPRAWL_TOML
    direct.touch()
    assert checkout_config(repo) == direct
    direct.write_text("[malformed")
    assert checkout_config(repo) is None
    direct.unlink()
    direct.symlink_to(repo / "app" / SPRAWL_TOML)
    assert checkout_config(repo) is None


def test_linked_tree_uses_main_selection(layout: tuple[Path, Path]) -> None:
    repo, settings = layout
    tree = repo.parent / "tree"
    subprocess.run(["git", "init", str(repo)], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.test",
            "commit",
            "--allow-empty",
            "-m",
            "base",
        ],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "--detach", str(tree)], check=True
    )
    (tree / SPRAWL_TOML).touch()
    assert checkout_config(tree) is None
    settings.write_text(f'[[sprawl_roots]]\nrepo = "{repo}"\nroot = "app"\n')
    assert str(config_path(tree)) == f"app/{SPRAWL_TOML}"
    assert checkout_config(tree) is None
    path = tree / "app" / SPRAWL_TOML
    path.parent.mkdir()
    path.symlink_to(repo / "app" / SPRAWL_TOML)
    assert checkout_config(tree) is None
    path.unlink()
    path.touch()
    assert checkout_config(tree) == path
