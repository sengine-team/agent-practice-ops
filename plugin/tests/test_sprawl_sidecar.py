"""Refuse exact grants that a sidecar charter cannot back."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest
from _dispatch_helpers import git
from agent_ops import sprawl_approvals, sprawl_exact
from test_sprawl_joint import EXCEPTION, TESTS, edit, record, set_up, today

if TYPE_CHECKING:
    from pathlib import Path

NAME = "agent-practice-sprawl.toml"


def exported(app: Path) -> str:
    env = sprawl_approvals.check_env(app, app)
    return env.get(sprawl_approvals.CONTEXT_ENV, "")


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return set_up(tmp_path, monkeypatch, "sidecar")


def test_carve_needs_an_in_repo_charter(home: Path) -> None:
    for field in ("budget_lines", "paths"):
        with pytest.raises(ValueError, match="needs a charter inside the source repo"):
            record(home.parent / "repo", home, f"module.child.{field}")


def test_briefs_must_name_the_source_commit(home: Path) -> None:
    with pytest.raises(ValueError, match="lacks the line source-commit="):
        record(home.parent / "repo", home, TESTS, pin=False)


@pytest.mark.parametrize(
    "damage",
    [
        f"cd ../notes; mv {NAME} real.toml; ln -s real.toml {NAME}",
        "rm -rf ../notes",
        "rm ../notes/.git/HEAD",
        "rm -rf ../notes/.git/objects; mkdir ../notes/.git/objects",
        f"cp ../notes/{NAME} .; git add .; git commit -qm 'own charter'",
    ],
)
def test_unusable_sidecar_is_refused_and_drops_a_grant(home: Path, damage: str) -> None:
    app, parent = home.parent / "repo", git(home, "rev-parse", "HEAD")
    record(app, home, TESTS)
    edit(home, TESTS)
    assert exported(app).startswith(f"exact:{TESTS} ")
    subprocess.run(["sh", "-ec", damage], cwd=app, check=True)
    assert not exported(app)
    with pytest.raises(ValueError, match=r"missing charter|could not verify rev-parse"):
        sprawl_exact.metadata(app, parent, ("tools/smoke.py",), today())


def test_row_without_a_source_commit_exports_nothing(home: Path) -> None:
    app, parent = home.parent / "repo", git(home, "rev-parse", "HEAD")
    terms = sprawl_exact.metadata(app, parent, ("tools/smoke.py",), today())
    row = dict(terms, target=TESTS, overseer="practice")
    edit(home, TESTS)
    assert sprawl_exact.exact_keys(row, app, app)
    del row["source_commit"]
    assert not sprawl_exact.exact_keys(row, app, app)


@pytest.mark.parametrize("target", [TESTS, EXCEPTION])
@pytest.mark.parametrize(
    "change",
    [
        "echo 'x = 1' >> $F",
        "rm $F",
        "chmod 755 $F",
        "echo 'x = 1' >> $F; git add $F; git show HEAD:$F > $F",
        "echo 'x = 1' >> $F; git commit -qam x; git checkout -q HEAD~1 -- $F",
        "git rm -q --cached $F",
    ],
)
def test_source_change_after_the_grant_drops_it(
    home: Path, target: str, change: str
) -> None:
    app = home.parent / "repo"
    record(app, home, target)
    edit(home, target)
    git(app, "commit", "--allow-empty", "-m", "unrelated")
    assert exported(app)
    assert not sprawl_approvals.env_pairs(app, app), "a launch must not carry it"
    subprocess.run(["sh", "-ec", f"F=tools/smoke.py; {change}"], cwd=app, check=True)
    assert not exported(app)


def test_new_matching_file_drops_the_grant(home: Path) -> None:
    app = home.parent / "repo"
    record(app, home, TESTS)
    edit(home, TESTS)
    charter = home / NAME
    charter.write_text(
        charter.read_text(encoding="utf-8").replace("tools/smoke.py", "tools/*.py"),
        encoding="utf-8",
    )
    assert exported(app)
    (app / "tools/late.py").write_text("print()\n", encoding="utf-8")
    assert not exported(app)
