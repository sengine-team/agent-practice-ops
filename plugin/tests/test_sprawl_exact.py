"""Exercise review, recording and checkout-bound exact grant export."""

from __future__ import annotations

import datetime
import hashlib
from typing import TYPE_CHECKING

import pytest
from _dispatch_helpers import git, init_repo
from agent_ops import briefs, sprawl_approvals, sprawl_exact, sprawl_grant

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize(
    "key",
    [
        "growth.tests",
        "module.parser.exceptions.helper",
        "module.test_child.paths",
        "module.sibling.paths",
        "module.sibling_path.paths",
        "module.test_child.budget_lines",
    ],
)
def test_exact_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    repo = init_repo(tmp_path)
    git(repo, "branch", "-m", "master")
    config = tmp_path / "config" / "agent-ops"
    config.mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config.parent))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    owner = briefs.add_brief(briefs.BriefInput("practice", "Owner", "Review", "info"))
    (config / "config.toml").write_text(
        f'[divisions.practice]\nrepos = ["{repo}"]\n[[sprawl_delegations]]\ndivision="practice"\nrepo="{repo}"\nkinds=["exact"]\nevidence="{owner.id}"\n'
    )
    file = repo / "agent-practice-sprawl.toml"
    (repo / "parser.py").write_text("import helper\n")
    (repo / "test.py").write_text("pass\n")
    original = '[growth]\ntests = ["test.py"]\n[[module]]\nname="parser"\npaths=["parser.py","README.md"]\nbudget_lines=100\nreason="Parser and documentation stay together in one module"\n'
    if "sibling_path" in key:
        original = original.replace('["parser.py",', '["test.py","parser.py",')
    elif "sibling" in key:
        original += 'tests=["test.py"]\n'
    file.write_text(original)
    git(repo, "add", ".")
    git(repo, "commit", "-m", "fixture")
    parent = git(repo, "rev-parse", "HEAD")
    files = ("test.py",) if "child" in key or "sibling" in key else ("parser.py",)
    day = (
        datetime.datetime.now().astimezone().date() + datetime.timedelta(days=5)
    ).isoformat()
    terms = sprawl_exact.metadata(repo, parent, files, day)
    scope = sprawl_exact.evidence_line(dict(terms, target=key))

    def note(kind: briefs.Severity, text: str) -> str:
        return briefs.add_brief(
            briefs.BriefInput("practice", "Review", text, kind, repo=str(repo))
        ).id

    if "sibling" in key:
        _, reason = sprawl_exact.checked_line(dict(terms, target=key), repo, "")
        assert "already claimed" in reason
        return
    evidence = note("info", scope)
    bad = note("decision", scope)
    with pytest.raises(ValueError, match="attestation"):
        sprawl_grant.grant(
            "exact",
            key,
            (bad, evidence),
            repo,
            parent=parent,
            review_by=day,
            importers=files,
        )
    lead = note(
        "decision",
        scope + "\nindependent-reviewer=reviewer independent-of-lead-and-work=true",
    )
    sprawl_grant.grant(
        "exact",
        key,
        (lead, evidence),
        repo,
        parent=parent,
        review_by=day,
        importers=files,
    )
    assert sprawl_approvals.has_grant(repo, scope, "practice")
    assert not sprawl_approvals.has_grant(repo, f"exact:{key}", "practice")
    assert not sprawl_approvals.env_pairs(repo, repo)
    if key == "growth.tests":
        candidate = original.replace('["test.py"]', '["test.py","parser.py"]')
    elif "child" in key:
        candidate = (
            original
            + '[[module]]\nname="test_child"\npaths=["test.py"]\nbudget_lines=10\nreason="Own the parser tests as an independent module"\nexternal=[]\n'
        )
    else:
        candidate = (
            original
            + f'exceptions=[{{import="helper",reason="helper needed to verify test",expires={day}}}]\n'
        )
    file.write_text(candidate)
    digest = hashlib.sha256(file.read_bytes()).hexdigest()
    assert (
        dict(sprawl_approvals.env_pairs(repo, repo))[sprawl_approvals.CONTEXT_ENV]
        == f"{scope} candidate={digest}=practice"
    )
    assert not sprawl_approvals.env_pairs(repo, repo, remote=True)
    file.write_text(candidate + "\n[guardrails]\nmax_accepted=501\n")
    assert not sprawl_approvals.env_pairs(repo, repo)
    git(repo, "add", ".")
    git(repo, "commit", "-m", "integration charter changed")
    assert not sprawl_approvals.has_grant(repo, scope, "practice")
