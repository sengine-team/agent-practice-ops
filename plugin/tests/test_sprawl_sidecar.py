"""Refuse exact grants that a sidecar charter cannot back."""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING

import pytest
from _dispatch_helpers import git
from agent_ops import sprawl_approvals, sprawl_exact
from test_sprawl_joint import CHARTER, EXCEPTION, TESTS, edit, record, set_up, today

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

NAME = "agent-practice-sprawl.toml"


def exported(app: Path) -> str:
    env = sprawl_approvals.check_env(app, app)
    return env.get(sprawl_approvals.CONTEXT_ENV, "")


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return set_up(tmp_path, monkeypatch, "sidecar")


def test_carve_needs_an_in_repo_charter(tmp_path: Path, home: Path) -> None:
    for field in ("budget_lines", "paths"):
        with pytest.raises(ValueError, match="needs a charter inside the source repo"):
            record(tmp_path / "repo", home, f"module.child.{field}")


def test_briefs_must_name_the_source_commit(tmp_path: Path, home: Path) -> None:
    with pytest.raises(ValueError, match="lacks the line source-commit="):
        record(tmp_path / "repo", home, TESTS, pin=False)


def _symlink(_app: Path, home: Path) -> None:
    (home / NAME).rename(home / "real.toml")
    (home / NAME).symlink_to("real.toml")


def _missing(_app: Path, home: Path) -> None:
    shutil.rmtree(home)


def _broken_git(_app: Path, home: Path) -> None:
    (home / ".git/HEAD").unlink()


def _lost_objects(_app: Path, home: Path) -> None:
    shutil.rmtree(home / ".git/objects")
    (home / ".git/objects").mkdir()


def _own_charter(app: Path, _home: Path) -> None:
    (app / NAME).write_text(CHARTER)
    git(app, "add", ".")
    git(app, "commit", "-m", "own charter")


@pytest.mark.parametrize(
    "damage", [_symlink, _missing, _broken_git, _lost_objects, _own_charter]
)
def test_unusable_sidecar_is_refused_and_drops_a_grant(
    tmp_path: Path, home: Path, damage: Callable[[Path, Path], None]
) -> None:
    app, parent = tmp_path / "repo", git(home, "rev-parse", "HEAD")
    record(app, home, TESTS)
    edit(home, TESTS)
    assert exported(app).startswith(f"exact:{TESTS} ")
    damage(app, home)
    assert not exported(app)
    with pytest.raises(ValueError, match=r"missing charter|could not verify rev-parse"):
        sprawl_exact.metadata(app, parent, ("tools/smoke.py",), today())


@pytest.mark.parametrize("target", [TESTS, EXCEPTION])
def test_source_change_after_the_grant_drops_it(
    tmp_path: Path, home: Path, target: str
) -> None:
    app = tmp_path / "repo"
    source = app / "tools/smoke.py"
    record(app, home, target)
    edit(home, target)
    assert exported(app)
    assert not sprawl_approvals.env_pairs(app, app), "a launch must not carry it"
    (app / "README.md").write_text("unrelated\n")
    git(app, "commit", "-am", "unrelated")
    assert exported(app)
    source.write_text("import helper\nhelper.run()\n")
    assert not exported(app)
    git(app, "commit", "-am", "changed after review")
    assert not exported(app)
    source.unlink()
    assert not exported(app)


def test_new_matching_file_drops_the_grant(tmp_path: Path, home: Path) -> None:
    app = tmp_path / "repo"
    record(app, home, TESTS)
    edit(home, TESTS)
    charter = home / NAME
    charter.write_text(charter.read_text().replace("tools/smoke.py", "tools/*.py"))
    assert exported(app)
    (app / "tools/late.py").write_text("print()\n")
    assert not exported(app)
