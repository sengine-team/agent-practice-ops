"""Record an exact grant, export it and let the installed Sprawl check consume it."""

from __future__ import annotations

import datetime
import shutil
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest
from _dispatch_helpers import git, init_repo
from agent_ops import briefs, sprawl_approvals, sprawl_exact, sprawl_grant

if TYPE_CHECKING:
    from pathlib import Path

FINDING = "limit-weakening growth.tests"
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


@dataclass(frozen=True)
class _Case:
    app: Path
    charter: Path


@pytest.fixture(params=["root", "sidecar"])
def case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> _Case:
    """A granted growth.tests change with its charter in the app or in its own repository."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    app = home = init_repo(tmp_path)
    (app / "tools").mkdir()
    (app / "tools/smoke.py").write_text("print()\n")
    if request.param == "sidecar":
        home = tmp_path / "notes"
        home.mkdir()
        git(home, "init", "-b", "master")
        git(home, "config", "user.name", "Test")
        git(home, "config", "user.email", "test@example.test")
    else:
        git(app, "branch", "-m", "master")
    charter = home / "agent-practice-sprawl.toml"
    charter.write_text(CHARTER)
    for repo in {app, home}:
        git(repo, "add", ".")
        git(repo, "commit", "-m", "fixture")
    owner = briefs.add_brief(briefs.BriefInput("practice", "Owner", "Review", "info"))
    config = tmp_path / "config/agent-ops/config.toml"
    config.parent.mkdir(parents=True)
    config.write_text(
        f'[divisions.practice]\nrepos = ["{app}"]\n[[sprawl_delegations]]\ndivision = "practice"\n'
        f'repo = "{app}"\nkinds = ["exact"]\nevidence = "{owner.id}"\n'
        + (f'[sidecars.app]\nrepo = "{app}"\ndir = "{home}"\n' if home != app else "")
    )
    parent, files = git(home, "rev-parse", "HEAD"), ("tools/smoke.py",)
    day = datetime.datetime.now().astimezone().date().isoformat()
    terms = sprawl_exact.metadata(app, parent, files, day)
    scope = sprawl_exact.evidence_line(dict(terms, target="growth.tests"))
    attest = "independent-reviewer=expert independent-of-lead-and-work=true"
    notes: tuple[tuple[briefs.Severity, str], ...] = (
        ("decision", f"{scope}\n{attest}"),
        ("info", scope),
    )
    decision, expert = (
        briefs.add_brief(
            briefs.BriefInput("practice", "Review", text, kind, repo=str(app))
        ).id
        for kind, text in notes
    )
    _ = sprawl_grant.grant(
        "exact",
        "growth.tests",
        (decision, expert),
        app,
        parent=parent,
        review_by=day,
        importers=files,
    )
    charter.write_text(
        CHARTER.replace('["tests/**"]', '["tests/**", "tools/smoke.py"]')
    )
    return _Case(app, charter)


def test_export_binds_the_committed_charter(case: _Case) -> None:
    exported = dict(sprawl_approvals.env_pairs(case.app, case.app))
    assert exported[sprawl_approvals.ROOT_ENV] == str(case.app)
    assert exported[sprawl_approvals.CONTEXT_ENV].startswith("exact:growth.tests ")
    case.charter.write_text(case.charter.read_text().replace("= 100", "= 101"))
    assert not sprawl_approvals.env_pairs(case.app, case.app)


@pytest.mark.skipif(
    shutil.which("agent-practice-sprawl") is None, reason="Sprawl is not installed"
)
def test_sprawl_check_accepts_the_exported_grant(
    case: _Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    def findings(env: dict[str, str]) -> list[str]:
        done = subprocess.run(
            ["agent-practice-sprawl", "check", "--no-update", "--all-warnings"],
            cwd=case.app,
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        return [line for line in done.stdout.splitlines() if FINDING in line]

    env = sprawl_approvals.check_env(case.app, case.app)
    (granted,) = findings(env)
    assert "approved by practice" in granted
    context = env[sprawl_approvals.CONTEXT_ENV]
    parent = context.partition("parent=")[2][:40]
    env[sprawl_approvals.CONTEXT_ENV] = context.replace(parent, "0" * 40)
    (refused,) = findings(env)
    assert "explicit approval required" in refused
    monkeypatch.chdir(case.app)
    assert sprawl_grant.check().startswith("Sprawl check passed.")
