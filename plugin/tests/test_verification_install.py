"""Tests for --live verification, pre-install and post-install gates."""

from __future__ import annotations

import os
import stat
import subprocess
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import config, verification_post_gate
from agent_ops.verification_contract import parse_contract
from agent_ops.verification_gates import post_install_gate, pre_install_gate
from agent_ops.verification_links import LinkDraft, add_links
from agent_ops.verification_live import verify_live
from agent_ops.verification_receipt import rows_of
from agent_ops.verification_scratch import Limits
from agent_ops.verification_verify import VerifyRequest, verify_sha

if TYPE_CHECKING:
    from agent_ops.verification_gates import GateMode

PLAN_PATH = "docs/plans/sample.md"

PLAN_WITH_LIVE = """\
# Sample plan

## Units

| id | title |
| --- | --- |
| 1 | Path and live |

## Acceptance contract

```toml
[[unit]]
id = "1"
title = "Path and live"
check = [
  { kind = "path", path = "hello.txt" },
  { kind = "live", argv = ["agent-ops", "--help"], expect = "usage: agent-ops" },
]
```
"""


@pytest.fixture(autouse=True)
def _scratch_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The installed command is the one a test links, never this machine's."""
    monkeypatch.setenv("AGENT_RUNS_BIN_DIR", str(tmp_path / "bin"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    path = os.environ["PATH"].split(os.pathsep)
    clean = [d for d in path if not (Path(d) / "agent-ops").exists()]
    monkeypatch.setenv("PATH", os.pathsep.join(clean))


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def _init_repo_with_origin(tmp_path: Path) -> tuple[Path, Path, str]:
    origin = tmp_path / "origin.git"
    subprocess.run(
        ["git", "init", "--bare", "--initial-branch=master", str(origin)],
        check=True,
        capture_output=True,
    )
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "--initial-branch=master")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "remote", "add", "origin", str(origin))
    (repo / "hello.txt").write_text("hi\n", encoding="utf-8")
    plan = repo / PLAN_PATH
    plan.parent.mkdir(parents=True)
    plan.write_text(PLAN_WITH_LIVE, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")
    sha = _git(repo, "rev-parse", "HEAD")
    _git(repo, "push", "-u", "origin", "master")
    return repo, origin, sha


def _make_live_binary(
    tmp_path: Path, sha: str, output: str = "usage: agent-ops"
) -> Path:
    script = tmp_path / "providers" / sha / "plugin" / "scripts" / "agent-ops"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(
        f"#!/usr/bin/env bash\nprintf '%s\\n' '{output}'\n", encoding="utf-8"
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    link = tmp_path / "bin" / "agent-ops"
    link.parent.mkdir(parents=True, exist_ok=True)
    if link.exists() or link.is_symlink():
        link.unlink()
    link.symlink_to(script)
    return link


def _link_unit(repo: Path, sha: str, unit: str = "1") -> None:
    _ = add_links(LinkDraft(repo, (sha,), PLAN_PATH, unit, "d-test", "test"))


def test_pre_install_refuses_candidate_not_on_origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, _, _ = _init_repo_with_origin(tmp_path)
    (repo / "extra.txt").write_text("local only\n", encoding="utf-8")
    _git(repo, "add", "extra.txt")
    _git(repo, "commit", "-m", "unpushed")
    local_sha = _git(repo, "rev-parse", "HEAD")
    _link_unit(repo, local_sha)

    decision = pre_install_gate(repo, local_sha, (), mode="enforce")
    assert decision.verdict == "refuse"
    assert any("not reachable from origin" in r for r in decision.reasons)

    obs = pre_install_gate(repo, local_sha, (), mode="observe")
    assert obs.verdict == "would-refuse"


def test_pre_install_refuses_failed_fetch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, _, sha = _init_repo_with_origin(tmp_path)
    _link_unit(repo, sha)
    _git(repo, "remote", "set-url", "origin", str(tmp_path / "missing-origin.git"))

    decision = pre_install_gate(repo, sha, (), mode="enforce")
    assert decision.verdict == "refuse"
    assert any("fetch origin failed" in r for r in decision.reasons)


def test_pre_install_refuses_missing_delivers_and_regression(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, _, sha1 = _init_repo_with_origin(tmp_path)
    _link_unit(repo, sha1)

    missing_flag = pre_install_gate(repo, sha1, None, mode="enforce")
    assert missing_flag.verdict == "refuse"
    assert any("--delivers" in r for r in missing_flag.reasons)

    live_bin = _make_live_binary(tmp_path, sha1)
    live_receipt = verify_live(
        VerifyRequest(repo, repo / PLAN_PATH, ""), live_binary=live_bin
    )
    assert live_receipt["mode"] == "live"
    assert live_receipt["commit"] == sha1

    # Break hello.txt in a new pushed commit -> regresses unit 1 from shipped on live.
    (repo / "hello.txt").unlink()
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "remove hello")
    sha2 = _git(repo, "rev-parse", "HEAD")
    _git(repo, "push", "origin", "master")
    _link_unit(repo, sha2)

    regressed = pre_install_gate(repo, sha2, (), mode="enforce")
    assert regressed.verdict == "refuse"
    assert any("regressed unit" in r for r in regressed.reasons)


def test_post_install_live_check_not_mismatch_and_failure_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, _, sha = _init_repo_with_origin(tmp_path)
    _link_unit(repo, sha)

    pre = pre_install_gate(repo, sha, (PLAN_PATH,), mode="enforce")
    assert pre.verdict == "pass"

    good_bin = _make_live_binary(tmp_path, sha, "usage: agent-ops")
    post_ok = post_install_gate(
        repo, sha, pre.receipts, mode="enforce", live_binary=good_bin
    )
    assert post_ok.verdict == "pass"
    extra: dict[str, object] = {"id": "pre-only", "checks": []}
    receipts = [
        dict(row, units=[*rows_of(row["units"]), extra]) for row in pre.receipts
    ]
    omitted = post_install_gate(
        repo, sha, receipts, mode="enforce", live_binary=good_bin
    )
    assert omitted.verdict == "refuse"
    assert any("pre-only missing from post-install" in r for r in omitted.reasons)

    bad_bin = _make_live_binary(tmp_path, sha, "broken output")
    post_fail = post_install_gate(
        repo, sha, pre.receipts, mode="enforce", live_binary=bad_bin
    )
    assert post_fail.verdict == "refuse"
    assert any("live check failed" in r for r in post_fail.reasons)

    wrong_sha = "1" * 40
    wrong_bin = _make_live_binary(tmp_path, wrong_sha, "usage: agent-ops")
    post_wrong = post_install_gate(
        repo, sha, pre.receipts, mode="enforce", live_binary=wrong_bin
    )
    assert post_wrong.verdict == "refuse"
    assert any("differs from candidate" in r for r in post_wrong.reasons)


def test_verify_sha_and_live_receipts_differ_only_on_live_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, _, sha = _init_repo_with_origin(tmp_path)
    _link_unit(repo, sha)

    sha_receipt = verify_sha(VerifyRequest(repo, repo / PLAN_PATH, sha))
    live_bin = _make_live_binary(tmp_path, sha, "usage: agent-ops")
    live_receipt = verify_live(
        VerifyRequest(repo, repo / PLAN_PATH, ""), live_binary=live_bin
    )
    assert sha_receipt["mode"] == "sha"
    assert live_receipt["mode"] == "live"
    assert live_receipt["commit"] == sha


def _commit_plan(repo: Path, rel: str, text: str) -> str:
    path = repo / rel
    _ = path.write_text(text, encoding="utf-8")
    _git(repo, "add", rel)
    _git(repo, "commit", "-m", f"add {rel}")
    _git(repo, "push", "origin", "master")
    return _git(repo, "rev-parse", "HEAD")


FILE_ONLY_NODE_PLAN = PLAN_WITH_LIVE.replace(
    '{ kind = "path", path = "hello.txt" },',
    '{ kind = "pytest", node = "tests/test_x.py" },',
)

NO_UNITS_TABLE_PLAN = PLAN_WITH_LIVE.replace(
    "## Units\n\n| id | title |\n| --- | --- |\n| 1 | Path and live |\n", ""
)


def test_pre_install_reports_malformed_contracts_without_crashing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, _, _ = _init_repo_with_origin(tmp_path)
    _ = _commit_plan(repo, "docs/plans/file-node.md", FILE_ONLY_NODE_PLAN)
    sha = _commit_plan(repo, "docs/plans/no-units.md", NO_UNITS_TABLE_PLAN)

    decision = pre_install_gate(repo, sha, (), mode="enforce")

    assert decision.verdict == "refuse"
    malformed = [r for r in decision.reasons if r.startswith("malformed contract")]
    assert any("docs/plans/file-node.md" in r and "pytest test" in r for r in malformed)
    assert any("docs/plans/no-units.md" in r and "units table" in r for r in malformed)
    assert "docs/plans/file-node.md" in decision.partial_plans
    assert [r.get("plan") for r in decision.receipts] == [PLAN_PATH]
    observed = pre_install_gate(repo, sha, (), mode="observe")
    assert observed.verdict == "would-refuse"


def test_repository_plan_contracts_all_parse() -> None:
    docs = Path(__file__).resolve().parents[2] / "docs"
    plans = sorted([*docs.glob("plans/*.md"), *docs.glob("features/*.md")])
    assert plans
    for plan in plans:
        _ = parse_contract(plan.read_text(encoding="utf-8"))


def test_post_install_rejects_omitted_live_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, _, sha = _init_repo_with_origin(tmp_path)
    _link_unit(repo, sha)
    pre = pre_install_gate(repo, sha, (PLAN_PATH,), mode="enforce")
    assert pre.verdict == "pass"
    binary = _make_live_binary(tmp_path, sha)
    good = post_install_gate(
        repo, sha, pre.receipts, mode="enforce", live_binary=binary
    )
    assert good.verdict == "pass"
    assert pre.receipt_ids
    assert good.receipt_ids
    first = good.receipts[0]
    unit = rows_of(first["units"])[0]
    checks = [c for c in rows_of(unit["checks"]) if c["kind"] != "live"]
    partial = dict(first, units=[dict(unit, checks=checks)])
    monkeypatch.setattr(
        "agent_ops.verification_post_gate.verify_live", lambda *_a, **_kw: partial
    )
    result = post_install_gate(
        repo, sha, pre.receipts, mode="enforce", live_binary=binary
    )
    assert result.verdict == "refuse"
    assert result.receipt_ids == good.receipt_ids
    assert any("live check" in reason for reason in result.reasons)


def test_pre_install_reports_what_it_cannot_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, _, sha = _init_repo_with_origin(tmp_path)
    _link_unit(repo, sha)

    unknown = pre_install_gate(repo, "f" * 40, (), mode="enforce")
    assert unknown.verdict == "refuse"
    assert any("cannot read candidate" in r for r in unknown.reasons)

    state = tmp_path / "state" / "agent-ops" / "verification" / "links.jsonl"
    _ = state.write_text("not json\n", encoding="utf-8")
    unreadable = pre_install_gate(repo, sha, (), mode="enforce")
    assert unreadable.verdict == "refuse"
    assert any(f"cannot verify {PLAN_PATH}" in r for r in unreadable.reasons)
    assert pre_install_gate(repo, sha, ()).verdict == "would-refuse"


def test_pre_install_sees_live_receipts_from_another_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, _, sha = _init_repo_with_origin(tmp_path)
    _link_unit(repo, sha)
    _ = verify_live(
        VerifyRequest(repo, repo / PLAN_PATH, ""),
        live_binary=_make_live_binary(tmp_path, sha),
    )
    (repo / "hello.txt").unlink()
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "remove hello")
    _git(repo, "push", "origin", "master")
    other = tmp_path / "other-checkout"
    _git(repo, "worktree", "add", "--detach", str(other), "HEAD")

    decision = pre_install_gate(other, "HEAD", (), mode="enforce")

    assert decision.verdict == "refuse"
    assert any("regressed unit" in r for r in decision.reasons)


def test_install_gate_rules_are_known_to_the_config_loader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    path = tmp_path / "agent-ops" / "config.toml"
    path.parent.mkdir()
    _ = path.write_text(
        '[rules]\npre-install = "enforce"\npost-install = "enforce"\n',
        encoding="utf-8",
    )

    loaded = config.load_config()

    assert loaded.mode("pre-install") == loaded.mode("post-install") == "enforce"


def _with_contract(repo: Path, checks: str) -> str:
    """Replace the plan's contract with one unit, push it and return the commit."""
    plan = repo / PLAN_PATH
    head = plan.read_text(encoding="utf-8").partition("## Units")[0]
    _ = plan.write_text(
        f"{head}## Units\n\n| id | title |\n| --- | --- |\n| 1 | Unit |\n\n"
        f'## Acceptance contract\n\n```toml\n[[unit]]\nid = "1"\n'
        f"check = [{checks}]\n```\n",
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "contract")
    _git(repo, "push", "origin", "master")
    return _git(repo, "rev-parse", "HEAD")


_MANUAL = '{ kind = "manual", reviewer = "owner" }'
_LIVE = '{ kind = "live", argv = ["agent-ops", "--help"], expect = "usage" }'


@pytest.mark.parametrize("checks", [_MANUAL, _LIVE, f"{_MANUAL}, {_LIVE}"])
def test_delivered_unit_only_checkable_later_is_listed_not_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, checks: str
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, _, _ = _init_repo_with_origin(tmp_path)
    sha = _with_contract(repo, checks)

    decision = pre_install_gate(repo, sha, (PLAN_PATH,), mode="enforce")

    assert decision.verdict == "pass", decision.reasons
    assert decision.deferred == (f"{PLAN_PATH}#1",)
    assert decision.partial_plans == ()


def test_unit_shipped_live_does_not_block_a_later_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, _, _ = _init_repo_with_origin(tmp_path)
    sha = _with_contract(repo, _LIVE)
    _link_unit(repo, sha)
    live = verify_live(
        VerifyRequest(repo, repo / PLAN_PATH, ""),
        live_binary=_make_live_binary(tmp_path, sha),
    )
    assert [row["verdict"] for row in rows_of(live["units"])] == ["shipped"]

    decision = pre_install_gate(repo, sha, (), mode="enforce")

    assert decision.verdict == "pass", decision.reasons


def _ship_live(tmp_path: Path, repo: Path, sha: str) -> None:
    _link_unit(repo, sha)
    _ = verify_live(
        VerifyRequest(repo, repo / PLAN_PATH, ""),
        live_binary=_make_live_binary(tmp_path, sha),
    )


def _break_and_push(repo: Path) -> None:
    (repo / "hello.txt").unlink()
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "remove hello")
    _git(repo, "push", "origin", "master")


@pytest.mark.parametrize("source", ["removed-worktree", "clone"])
def test_receipts_from_elsewhere_still_show_the_regression(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, origin, sha = _init_repo_with_origin(tmp_path)
    other = tmp_path / "other"
    if source == "clone":
        _ = subprocess.run(["git", "clone", "-q", str(origin), str(other)], check=True)
    else:
        _git(repo, "worktree", "add", "--detach", str(other), sha)
    _ship_live(tmp_path, other, sha)
    if source == "removed-worktree":
        _git(repo, "worktree", "remove", "--force", str(other))
    _break_and_push(repo)

    decision = pre_install_gate(repo, "HEAD", (), mode="enforce")

    assert any("regressed unit" in r for r in decision.reasons), decision.reasons


def test_damaged_receipts_are_reported_not_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, _, sha = _init_repo_with_origin(tmp_path)
    _ship_live(tmp_path, repo, sha)
    ledger = tmp_path / "state" / "agent-ops" / "verification" / "receipts.jsonl"
    _ = ledger.write_text('{"plan": "docs/pl', encoding="utf-8")

    decision = pre_install_gate(repo, sha, (), mode="enforce")

    assert decision.verdict == "refuse"
    assert any("could not check" in r and "receipts" in r for r in decision.reasons)
    assert pre_install_gate(repo, sha, ()).verdict == "would-refuse"


@pytest.mark.parametrize("mode", ["observe", "enforce"])
def test_pre_install_warns_when_the_installed_build_has_no_live_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: GateMode
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, _, sha = _init_repo_with_origin(tmp_path)
    _link_unit(repo, sha)
    assert pre_install_gate(repo, sha, (), mode=mode).warnings == ()

    _ = _make_live_binary(tmp_path, sha)
    unproven = pre_install_gate(repo, sha, (), mode=mode)

    assert unproven.verdict == "pass"
    [warning] = unproven.warnings
    assert PLAN_PATH in warning
    assert sha[:12] in warning
    assert "cannot be compared" in warning
    assert f"agent-ops plan verify {PLAN_PATH} --live" in warning

    _ship_live(tmp_path, repo, sha)
    assert pre_install_gate(repo, sha, (), mode=mode).warnings == ()


def test_a_document_that_had_no_contract_then_is_not_warned_about(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, _, _ = _init_repo_with_origin(tmp_path)
    plain = "docs/plans/plain.md"
    _ = (repo / plain).write_text("# Notes\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "notes")
    _ = _make_live_binary(tmp_path, _git(repo, "rev-parse", "HEAD"))
    _ = (repo / plain).write_text(PLAN_WITH_LIVE, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "contract")
    _git(repo, "push", "origin", "master")

    warnings = pre_install_gate(repo, "HEAD", ()).warnings

    assert len(warnings) == 1
    assert plain not in warnings[0]


def test_a_plan_the_installed_build_did_not_have_is_not_warned_about(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, _, sha = _init_repo_with_origin(tmp_path)
    _ = _make_live_binary(tmp_path, sha)
    later = "docs/plans/later.md"
    _ = (repo / later).write_text(PLAN_WITH_LIVE, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "later plan")
    _git(repo, "push", "origin", "master")
    second = _git(repo, "rev-parse", "HEAD")

    warnings = pre_install_gate(repo, second, ()).warnings

    assert len(warnings) == 1
    assert later not in warnings[0]


def test_timed_out_check_is_not_called_a_regression(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, _, _ = _init_repo_with_origin(tmp_path)
    script = repo / "plugin" / "scripts" / "agent-ops"
    script.parent.mkdir(parents=True)
    _ = script.write_text("#!/bin/sh\necho usage\n", encoding="utf-8")
    script.chmod(0o755)
    sha = _with_contract(
        repo,
        '{ kind = "cli", argv = ["plugin/scripts/agent-ops"], expect = "usage" }',
    )
    _ship_live(tmp_path, repo, sha)
    _ = script.write_text("#!/bin/sh\nexec sleep 5\n", encoding="utf-8")
    _git(repo, "commit", "-am", "slow")
    _git(repo, "push", "origin", "master")

    for _attempt in range(2):  # A check that never ran must not erase history.
        decision = pre_install_gate(
            repo, "HEAD", (PLAN_PATH,), mode="enforce", limits=Limits(0.5, 30)
        )
        assert decision.verdict == "refuse"
        [reason] = decision.reasons
        assert "could not check" in reason
        assert "timed out" in reason
        assert "regressed" not in reason


_SLOW_CLI = '{ kind = "cli", argv = ["plugin/scripts/agent-ops"], expect = "usage" }'


def _slow_when_flagged(tmp_path: Path, repo: Path) -> Path:
    """Commit a command that hangs while the returned flag file exists."""
    flag = tmp_path / "slow"
    script = repo / "plugin" / "scripts" / "agent-ops"
    script.parent.mkdir(parents=True)
    _ = script.write_text(
        f"#!/bin/sh\n[ -f '{flag}' ] && exec sleep 5\necho usage\n", encoding="utf-8"
    )
    script.chmod(0o755)
    return flag


def test_timeout_on_a_plan_not_delivered_only_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, _, _ = _init_repo_with_origin(tmp_path)
    flag = _slow_when_flagged(tmp_path, repo)
    sha = _with_contract(repo, _SLOW_CLI)
    flag.touch()

    decision = pre_install_gate(repo, sha, (), mode="enforce", limits=Limits(0.5, 30))

    assert decision.verdict == "pass", decision.reasons
    [warning] = decision.warnings
    assert "could not check" in warning
    assert "timed out" in warning
    assert decision.partial_plans == (PLAN_PATH,)


def test_timeout_does_not_hide_a_regression_on_a_plan_not_delivered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, _, _ = _init_repo_with_origin(tmp_path)
    flag = _slow_when_flagged(tmp_path, repo)
    sha = _with_contract(repo, f'{_SLOW_CLI}, {{ kind = "path", path = "hello.txt" }}')
    _ship_live(tmp_path, repo, sha)
    _break_and_push(repo)
    flag.touch()

    decision = pre_install_gate(
        repo, "HEAD", (), mode="enforce", limits=Limits(0.5, 30)
    )

    assert decision.verdict == "refuse"
    assert any("regressed unit" in reason for reason in decision.reasons)


@pytest.mark.parametrize("slow", ["pre", "post"])
@pytest.mark.parametrize("delivered", [False, True])
def test_post_install_timeout_refuses_only_a_delivered_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, slow: str, delivered: bool
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, _, _ = _init_repo_with_origin(tmp_path)
    flag = _slow_when_flagged(tmp_path, repo)
    sha = _with_contract(repo, _SLOW_CLI)
    limits = Limits(0.5, 30)
    monkeypatch.setattr(
        verification_post_gate, "VerifyRequest", partial(VerifyRequest, limits=limits)
    )
    delivers = (PLAN_PATH,) if delivered else ()
    if slow == "pre":
        flag.touch()
    pre = pre_install_gate(repo, sha, delivers, mode="enforce", limits=limits)
    flag.unlink(missing_ok=True)
    if slow == "post":
        flag.touch()

    decision = post_install_gate(
        repo,
        sha,
        pre.receipts,
        mode="enforce",
        live_binary=_make_live_binary(tmp_path, sha),
    )

    if delivered:
        assert decision.verdict == "refuse", decision.warnings
    else:
        assert decision.verdict == "pass", decision.reasons
        assert any("could not check" in warning for warning in decision.warnings)


def test_regression_seen_only_after_a_timed_out_check_still_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, _, _ = _init_repo_with_origin(tmp_path)
    flag = _slow_when_flagged(tmp_path, repo)
    sha = _with_contract(repo, _SLOW_CLI)
    _ship_live(tmp_path, repo, sha)
    limits = Limits(0.5, 30)
    flag.touch()
    pre = pre_install_gate(repo, sha, (), mode="enforce", limits=limits)
    flag.unlink()
    script = repo / "plugin" / "scripts" / "agent-ops"
    _ = script.write_text("#!/bin/sh\necho broken\n", encoding="utf-8")
    _git(repo, "commit", "-am", "broken")
    _git(repo, "push", "origin", "master")
    broken = _git(repo, "rev-parse", "HEAD")

    decision = post_install_gate(
        repo,
        broken,
        pre.receipts,
        mode="enforce",
        live_binary=_make_live_binary(tmp_path, broken),
    )

    assert decision.verdict == "refuse"
    assert any("regressed unit" in reason for reason in decision.reasons)


def test_live_check_keeps_its_time_limit_after_the_run_limit_is_spent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, _, sha = _init_repo_with_origin(tmp_path)

    receipt = verify_live(
        VerifyRequest(repo, repo / PLAN_PATH, "", limits=Limits(5.0, 0.0)),
        live_binary=_make_live_binary(tmp_path, sha),
    )

    [unit] = rows_of(receipt["units"])
    assert [check["outcome"] for check in rows_of(unit["checks"])] == ["pass", "pass"]


@pytest.mark.parametrize("delivered", [False, True])
def test_post_install_live_check_timeout_always_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, delivered: bool
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, _, sha = _init_repo_with_origin(tmp_path)
    monkeypatch.setattr(
        verification_post_gate,
        "VerifyRequest",
        partial(VerifyRequest, limits=Limits(0.5, 30)),
    )
    delivers = (PLAN_PATH,) if delivered else ()
    pre = pre_install_gate(repo, sha, delivers, mode="enforce")
    binary = _make_live_binary(tmp_path, sha)
    _ = binary.resolve().write_text("#!/bin/sh\nexec sleep 5\n", encoding="utf-8")

    decision = post_install_gate(
        repo, sha, pre.receipts, mode="enforce", live_binary=binary
    )

    assert decision.verdict == "refuse", decision.warnings
    assert any("could not check" in r and "--help" in r for r in decision.reasons)


def _regression_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Regression:
    """A shipped commit is installed and the next one breaks its command."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("AGENT_RUNS_BIN_DIR", str(tmp_path / "bin"))
    repo, _, _ = _init_repo_with_origin(tmp_path)
    flag = _slow_when_flagged(tmp_path, repo)
    good = _with_contract(repo, _SLOW_CLI)
    _ship_live(tmp_path, repo, good)
    script = repo / "plugin" / "scripts" / "agent-ops"
    text = script.read_text(encoding="utf-8").replace("echo usage", "echo broken")
    _ = script.write_text(text, encoding="utf-8")
    _git(repo, "commit", "-am", "broken")
    _git(repo, "push", "origin", "master")
    return Regression(tmp_path, repo, good, _git(repo, "rev-parse", "HEAD"), flag)


@dataclass(frozen=True)
class Regression:
    root: Path
    repo: Path
    good: str
    bad: str
    flag: Path

    def attempt(self, mode: GateMode, *, slow_pre: bool) -> list[str]:
        """Run both gates as an install does; a refusal puts the good build back."""
        _ = _make_live_binary(self.root, self.good if mode == "enforce" else self.now())
        if slow_pre:
            self.flag.touch()
        pre = pre_install_gate(
            self.repo, self.bad, (), mode=mode, limits=Limits(0.5, 30)
        )
        self.flag.unlink(missing_ok=True)
        post = post_install_gate(
            self.repo,
            self.bad,
            pre.receipts,
            mode=mode,
            live_binary=_make_live_binary(self.root, self.bad),
        )
        expected = "refuse" if mode == "enforce" else "would-refuse"
        assert post.verdict == expected or pre.verdict == expected
        return [*pre.reasons, *post.reasons]

    def now(self) -> str:
        link = self.root / "bin" / "agent-ops"
        return link.resolve().parents[2].name


@pytest.mark.parametrize("mode", ["enforce", "observe"])
def test_a_regression_is_still_reported_on_a_retry_with_a_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: GateMode
) -> None:
    case = _regression_setup(tmp_path, monkeypatch)

    for slow_pre in (False, True, False, True):
        reasons = case.attempt(mode, slow_pre=slow_pre)

        assert any("regressed unit" in r for r in reasons), (slow_pre, reasons)


_TWO_UNITS = """\
# Sample plan

## Units

| id | title |
| --- | --- |
| 1 | Hello |
| 2 | Feature |

## Acceptance contract

```toml
[[unit]]
id = "1"
check = [{ kind = "path", path = "hello.txt" }]

[[unit]]
id = "2"
check = [{ kind = "path", path = "feature.txt" }]
```
"""


def _commit(repo: Path, files: dict[str, str | None], *, push: bool = True) -> str:
    for name, text in files.items():
        if text is None:
            (repo / name).unlink()
        else:
            _ = (repo / name).write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "--allow-empty", "-m", "change")
    if push:
        _git(repo, "push", "origin", "master")
    return _git(repo, "rev-parse", "HEAD")


def _install(tmp_path: Path, repo: Path, sha: str, *, slow: Path | None = None) -> str:
    """A good install delivering nothing: both gates pass and ``sha`` stays."""
    limits = Limits(0.5, 30)
    pre = pre_install_gate(repo, sha, (), mode="enforce", limits=limits)
    assert pre.verdict == "pass", pre.reasons
    if slow is not None:
        slow.touch()
    post = post_install_gate(
        repo,
        sha,
        pre.receipts,
        mode="enforce",
        live_binary=_make_live_binary(tmp_path, sha),
    )
    if slow is not None:
        slow.unlink()
    assert post.verdict == "pass", post.reasons
    return post.verdict


def test_a_sha_run_on_an_uninstalled_branch_never_blocks_an_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, _, _ = _init_repo_with_origin(tmp_path)
    base = _commit(repo, {PLAN_PATH: _TWO_UNITS})
    _link_unit(repo, base)
    _install(tmp_path, repo, base)
    _git(repo, "checkout", "-q", "-b", "side")
    side = _commit(repo, {"feature.txt": "x\n"}, push=False)
    _link_unit(repo, side, "2")
    receipt = verify_sha(VerifyRequest(repo, repo / PLAN_PATH, side))
    assert [u["verdict"] for u in rows_of(receipt["units"])][1] == "shipped"
    _git(repo, "checkout", "-q", "master")

    for _attempt in range(3):
        assert _install(tmp_path, repo, _commit(repo, {})) == "pass"


def test_a_reinstalled_older_build_owes_only_what_it_shipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, _, sha = _init_repo_with_origin(tmp_path)
    _link_unit(repo, sha)
    _install(tmp_path, repo, sha)
    newer = _commit(repo, {PLAN_PATH: _TWO_UNITS, "feature.txt": "x\n"})
    _link_unit(repo, newer, "2")
    _install(tmp_path, repo, newer)

    _install(tmp_path, repo, sha)

    assert _install(tmp_path, repo, _commit(repo, {"feature.txt": None})) == "pass"


def test_an_installed_build_that_could_not_be_checked_still_owes_its_units(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _regression_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(
        verification_post_gate,
        "VerifyRequest",
        partial(VerifyRequest, limits=Limits(0.5, 30)),
    )
    _git(case.repo, "revert", "--no-edit", case.bad)
    _git(case.repo, "push", "origin", "master")
    untimed = _git(case.repo, "rev-parse", "HEAD")
    _install(tmp_path, case.repo, untimed, slow=case.flag)
    _git(case.repo, "revert", "--no-edit", untimed)
    _git(case.repo, "push", "origin", "master")

    decision = pre_install_gate(case.repo, "HEAD", (), mode="enforce")

    assert any("regressed unit" in r for r in decision.reasons), decision.reasons


def test_a_post_install_mismatch_on_a_plan_not_delivered_only_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo, _, _ = _init_repo_with_origin(tmp_path)
    flag = tmp_path / "broken"
    script = repo / "plugin" / "scripts" / "agent-ops"
    script.parent.mkdir(parents=True)
    _ = script.write_text(
        f"#!/bin/sh\n[ -f '{flag}' ] && exit 1\necho usage\n", encoding="utf-8"
    )
    script.chmod(0o755)
    sha = _with_contract(repo, _SLOW_CLI)
    pre = pre_install_gate(repo, sha, (), mode="enforce")
    flag.touch()

    decision = post_install_gate(
        repo,
        sha,
        pre.receipts,
        mode="enforce",
        live_binary=_make_live_binary(tmp_path, sha),
    )

    assert decision.verdict == "pass", decision.reasons
    assert any("shared checks differed" in w for w in decision.warnings)
