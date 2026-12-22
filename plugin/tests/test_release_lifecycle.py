"""Gate a release on every contract, at the candidate and then live."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest
from agent_ops import release_site_verify, verification_links, verification_verify
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from pathlib import Path

_PLAN = """# Plan

## Units

| id | title |
| --- | --- |
| 1 | Unit |

## Acceptance contract

```toml
[[unit]]
id = "1"
check = [
  { kind = "live", argv = ["agent-ops", "--help"], expect = "usage" },
  { kind = "path", path = "hello.txt" },
]
```
"""


def test_candidate_and_live_contract_gates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(tmp_path / "state"))
    origin, repo = tmp_path / "origin.git", tmp_path / "repo"
    _ = subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    _ = subprocess.run(["git", "clone", "-q", str(origin), str(repo)], check=True)

    def git(*args: str) -> str:
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True)

    _ = git("config", "user.name", "Test")
    _ = git("config", "user.email", "test@example.invalid")
    _ = (repo / "plan.md").write_text(_PLAN, encoding="utf-8")
    _ = (repo / "hello.txt").write_text("hi\n", encoding="utf-8")
    _ = git("add", ".")
    _ = git("commit", "-qm", "base")
    _ = git("push", "-q", "origin", "HEAD:master")
    commit = git("rev-parse", "HEAD").strip()
    pin = verification_verify.contract_of(_PLAN)[1]
    policy = JsonObject(repo=str(repo), contracts=JsonObject({"plan.md": pin}))
    data = JsonObject(commit=commit, delivers=["plan.md"])

    def binary(output: str) -> Path:
        path = tmp_path / output / commit / "plugin/scripts/agent-ops"
        path.parent.mkdir(parents=True)
        _ = path.write_text(f"#!/bin/sh\necho {output}\n", encoding="utf-8")
        path.chmod(0o755)
        return path

    with pytest.raises(ValueError, match="verification failed"):
        _ = release_site_verify.verify_plans(policy, data, None)  # No link yet.
    _ = verification_links.add_links(
        verification_links.LinkDraft(repo, (commit,), "plan.md", "1", "d", "test")
    )
    assert "plan.md" in release_site_verify.verify_plans(policy, data, None)
    assert "plan.md" in release_site_verify.verify_plans(policy, data, binary("usage"))
    with pytest.raises(ValueError, match="verification failed"):
        _ = release_site_verify.verify_plans(policy, data, binary("broken"))
    changed = JsonObject(repo=str(repo), contracts=JsonObject({"plan.md": "0" * 64}))
    with pytest.raises(ValueError, match="verification failed"):
        _ = release_site_verify.verify_plans(changed, data, None)
