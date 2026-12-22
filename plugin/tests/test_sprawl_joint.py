"""Record an exact grant, export it and let the installed Sprawl check consume it."""

from __future__ import annotations

import datetime
import shutil
import subprocess
from typing import TYPE_CHECKING

import pytest
from _dispatch_helpers import git, init_repo
from agent_ops import briefs, sprawl_approvals, sprawl_exact, sprawl_grant

if TYPE_CHECKING:
    from pathlib import Path

TESTS = "growth.tests"
EXCEPTION = "module.tools.exceptions.helper"
CHARTER = """[growth]
mode = "observe"
source = ["**/*.py"]
tests = ["tests/**"]

[[module]]
name = "tools"
paths = ["tools/**"]
budget_lines = 100
reason = "Command line tools and their smoke checks live together"
"""


def today() -> str:
    return datetime.datetime.now().astimezone().date().isoformat()


def set_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, place: str) -> Path:
    """A source repository whose committed charter is in it or in its sidecar, ``notes``."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    app = init_repo(tmp_path)
    git(app, "branch", "-m", "master")
    (app / "tools").mkdir()
    (app / "tools/smoke.py").write_text("import helper\n", encoding="utf-8")
    home = tmp_path / "notes" if place == "sidecar" else app
    if home != app:
        git(tmp_path, "clone", "-q", str(app), str(home))
    (home / "agent-practice-sprawl.toml").write_text(CHARTER, encoding="utf-8")
    for repo in {app, home}:
        git(repo, "add", ".")
        author = ("-c", "user.name=Test", "-c", "user.email=test@example.test")
        git(repo, *author, "commit", "-m", "fixture")
    owner = briefs.add_brief(briefs.BriefInput("practice", "Owner", "Review", "info"))
    config = tmp_path / "config/agent-ops/config.toml"
    config.parent.mkdir(parents=True)
    config.write_text(
        f'[divisions.practice]\nrepos = ["{app}"]\n[[sprawl_delegations]]\ndivision = "practice"\n'
        f'repo = "{app}"\nkinds = ["exact"]\nevidence = "{owner.id}"\n'
        + (f'[sidecars.app]\nrepo = "{app}"\ndir = "{home}"\n' if home != app else ""),
        encoding="utf-8",
    )
    return home


def record(app: Path, home: Path, target: str, *, pin: bool = True) -> str:
    """File both briefs and record the grant."""
    parent, files = git(home, "rev-parse", "HEAD"), ("tools/smoke.py",)
    terms = sprawl_exact.metadata(app, parent, files, today())
    scope = sprawl_exact.evidence_line(dict(terms, target=target))
    if pin and "source_commit" in terms:
        scope += f"\nsource-commit={terms['source_commit']}"
    attest = "independent-reviewer=expert independent-of-lead-and-work=true"
    ids = [
        briefs.add_brief(
            briefs.BriefInput("practice", "Review", text, kind, repo=str(app))
        ).id
        for kind, text in (("decision", f"{scope}\n{attest}"), ("info", scope))
    ]
    pair, day = (ids[0], ids[1]), today()
    return sprawl_grant.grant(
        "exact", target, pair, app, parent=parent, review_by=day, importers=files
    )


def edit(home: Path, target: str) -> None:
    """Make the granted charter change without committing it."""
    entry = f'exceptions = [{{ import = "helper", reason = "smoke checks need the helper", expires = {today()} }}]\n'
    (home / "agent-practice-sprawl.toml").write_text(
        CHARTER.replace('["tests/**"]', '["tests/**", "tools/smoke.py"]')
        if target == TESTS
        else CHARTER + entry,
        encoding="utf-8",
    )


def test_in_repo_carve_needs_files_tracked_at_the_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, late = set_up(tmp_path, monkeypatch, "root"), "tests/late.py"
    (app / "tests").mkdir()
    (app / late).write_text("print()\n", encoding="utf-8")
    git(app, "add", late)
    git(app, "commit", "-m", "late")
    child = f'[[module]]\nname = "child"\npaths = ["{late}"]\nbudget_lines = 1\n'
    (app / "agent-practice-sprawl.toml").write_text(CHARTER + child, encoding="utf-8")
    for commit, granted in (("HEAD", True), ("HEAD~1", False)):
        parent = git(app, "rev-parse", commit)
        row = sprawl_exact.metadata(app, parent, (late,), today())
        row |= {"target": "module.child.budget_lines", "overseer": "practice"}
        assert bool(sprawl_exact.exact_keys(row, app, app)) == granted


@pytest.mark.skipif(
    shutil.which("agent-practice-sprawl") is None,
    reason="agent-practice-sprawl is not on PATH, so the two tools were NOT checked together",
)
@pytest.mark.parametrize("target", [TESTS, EXCEPTION])
@pytest.mark.parametrize("place", ["root", "sidecar"])
def test_sprawl_check_accepts_the_exported_grant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, place: str, target: str
) -> None:
    home, app = set_up(tmp_path, monkeypatch, place), tmp_path / "repo"
    record(app, home, target)
    edit(home, target)

    def finding(env: dict[str, str]) -> str:
        argv = ["agent-practice-sprawl", "check", "--no-update", "--all-warnings"]
        done = subprocess.run(
            argv, cwd=app, env=env, check=False, capture_output=True, text=True
        )
        lines = done.stdout.splitlines()
        return next(s for s in lines if f"limit-weakening {target}:" in s)

    env = sprawl_approvals.check_env(app, app)
    assert "approved by practice" in finding(env)
    context = env[sprawl_approvals.CONTEXT_ENV]
    parent = git(home, "rev-parse", "HEAD")
    env[sprawl_approvals.CONTEXT_ENV] = context.replace(parent, "0" * 40)
    assert "explicit approval required" in finding(env)
    monkeypatch.chdir(app)
    assert sprawl_grant.check().startswith("Sprawl check passed.")
