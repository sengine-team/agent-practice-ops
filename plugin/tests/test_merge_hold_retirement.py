"""Test exact retirement receipts and archived worktree evidence."""

from __future__ import annotations

import json
from dataclasses import asdict, replace
from pathlib import Path

import pytest
from _dispatch_helpers import git, init_repo
from agent_ops import (
    briefs,
    dispatch_worktree,
    merge_holds,
)
from agent_ops._dashboard_action_live import LiveStores
from agent_ops._merge_hold_store import retirement_evidence
from agent_ops.commands import CommandResult
from agent_ops.retirement_config import RetirementExpectation
from test_retirement_config import AUTHORIZED, configure, toml_pin


@pytest.fixture(autouse=True)
def _config_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))


def _herdr(_args: object) -> CommandResult:
    return CommandResult(0, '{"result": {"agents": []}}', "")


@pytest.fixture
def retirement_row(
    tmp_path: Path,
) -> tuple[RetirementExpectation, merge_holds.Hold]:
    pin = RetirementExpectation(
        hold_id="mh-old",
        repo=str(tmp_path / "repo"),
        retired_tip="a" * 40,
        replacement_id="d-new",
        landed_oid="b" * 40,
        archive_ref="refs/archive/retired/d-old",
    )
    evidence = dict(pin, predecessor="d-old", archive_oid="a" * 40)
    hold = merge_holds.Hold(
        "mh-old",
        "d-old",
        "superseded by d-new",
        "lead",
        10.0,
        "d-new",
        released=20.0,
        released_by="lead practice:ovr",
        action_receipts=({"receipt": {}, "agent_ops.retirement.v1": evidence},),
    )
    return pin, hold


def _read_retirement_without_writes(
    path: Path, predecessor: str, expected: dict[str, RetirementExpectation]
) -> str:
    before = set(path.parent.iterdir())
    contents = path.read_bytes() if path.is_file() else None
    result = retirement_evidence(path, predecessor, expected)
    assert set(path.parent.iterdir()) == before
    assert (path.read_bytes() if path.is_file() else None) == contents
    return result


def test_exact_retirement_receipt(
    tmp_path: Path, retirement_row: tuple[RetirementExpectation, merge_holds.Hold]
) -> None:
    pin, hold = retirement_row
    path = merge_holds.store_path(tmp_path)
    ordinary = {
        "fingerprint": "fixture",
        "receipt": {
            "request_id": "other",
            "kind": "hold.release",
            "state": "released",
            "target_id": hold.id,
            "result_id": hold.id,
            "committed_at": "fixture",
            "created": True,
            "released": False,
        },
    }
    row = replace(hold, action_receipts=(*hold.action_receipts, ordinary))
    ledger = json.dumps([asdict(row)])
    _ = path.write_text(ledger, encoding="utf-8")
    expected = {"d-old": pin}
    assert _read_retirement_without_writes(path, "d-outside", expected) == "unlisted"
    assert _read_retirement_without_writes(path, "d-old", expected) == "verified"
    stores = LiveStores(tmp_path)
    assert stores.find_receipt("d-old") is None
    assert stores.find_receipt("other") is not None
    _ = merge_holds.add_hold(
        merge_holds.new_hold("d-unrelated", "review", "owner"), state_dir=tmp_path
    )
    assert _read_retirement_without_writes(path, "d-old", expected) == "verified"


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"id": "mh-other"}, ""),
        ({"key": "d-other"}, ""),
        ({"authority": "owner"}, ""),
        ({"reason": "review"}, ""),
        ({"source": "d-other"}, ""),
        ({"released": "wrong"}, ""),
        ({"created": 0, "released": True}, ""),
        ({"released": None, "released_by": ""}, ""),
        ({"action_receipts": []}, ""),
        ({"reason": "review", "action_receipts": []}, ""),
        ({"id": "mh-other", "key": "d-other", "action_receipts": []}, ""),
        ({"released": None, "released_by": "", "action_receipts": []}, ""),
        ({}, "predecessor"),
        ({}, "repo"),
        ({}, "retired_tip"),
        ({}, "replacement_id"),
        ({}, "landed_oid"),
        ({}, "archive_ref"),
        ({}, "archive_oid"),
        ({}, "hold_id"),
    ],
)
def test_retirement_rejects_changed_evidence(
    tmp_path: Path,
    retirement_row: tuple[RetirementExpectation, merge_holds.Hold],
    overrides: dict[str, object],
    field: str,
) -> None:
    pin, hold = retirement_row
    row = {**asdict(hold), **overrides}
    if field:
        changed = dict(pin, predecessor="d-old", archive_oid="a" * 40)
        changed[field] = "wrong"
        row["action_receipts"] = [{"receipt": {}, "agent_ops.retirement.v1": changed}]
    path = merge_holds.store_path(tmp_path)
    _ = path.write_text(json.dumps([row]), encoding="utf-8")
    assert (
        _read_retirement_without_writes(path, "d-old", {"d-old": pin}) == "unavailable"
    )


@pytest.mark.parametrize(
    "case",
    [
        "conflict",
        "duplicate",
        "bad-marker",
        "duplicate-key",
        "malformed",
        "empty",
        "missing",
        "unreadable",
    ],
)
def test_retirement_rejects_unavailable_ledger(
    tmp_path: Path,
    retirement_row: tuple[RetirementExpectation, merge_holds.Hold],
    case: str,
) -> None:
    pin, hold = retirement_row
    [receipt] = hold.action_receipts
    row = asdict(hold)
    path = merge_holds.store_path(tmp_path)
    ledgers = {
        "conflict": json.dumps([row, {**row, "id": "mh-other", "key": "d-other"}]),
        "duplicate": json.dumps([{**row, "action_receipts": [receipt, receipt]}]),
        "bad-marker": json.dumps(
            [
                {
                    **row,
                    "action_receipts": [
                        {"receipt": {}, "agent_ops.retirement.v1": None}
                    ],
                }
            ]
        ),
        "duplicate-key": json.dumps([row]).replace(
            '"released": 20.0', '"released": null, "released": 20.0'
        ),
        "malformed": "[",
        "empty": "",
    }
    if case == "unreadable":
        path.mkdir()
    if case in ledgers:
        _ = path.write_text(ledgers[case], encoding="utf-8")
    assert (
        _read_retirement_without_writes(path, "d-old", {"d-old": pin}) == "unavailable"
    )


def test_retirement_fence_archive_and_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib
    import time

    from _dispatch_helpers import git_runner
    from agent_ops import (
        dispatch_cleanup_checks,
        dispatch_retirement,
        divisions,
        handoff_identity,
        offload_return,
    )

    state = divisions.state_path()
    repo = init_repo(tmp_path)
    tip = git(repo, "rev-parse", "HEAD")
    old = dispatch_worktree.prepare_build_worktree(repo, "d-old", "homelab", "old")
    assert old
    new = replace(
        old,
        dispatch_id="d-new",
        branch="dispatch/d-new",
        created_at=time.time(),
        status="merged",
    )
    dispatch_worktree.upsert_record(new)
    hold = merge_holds.add_hold(
        merge_holds.new_hold(
            "d-old",
            "superseded by d-new",
            "lead",
            source="d-new",
            detail=f"retirement_tip={tip}",
        )
    )
    pin = RetirementExpectation(
        hold_id=hold.id,
        repo=str(repo),
        retired_tip=tip,
        replacement_id="d-new",
        landed_oid=tip,
        archive_ref="refs/archive/retired/d-old",
    )
    remote = offload_return.RemoteDispatch(
        "d-old", "homelab", str(repo), "build", "host", "remote", "path"
    )
    offload_return.remember(remote)
    configure(toml_pin(pin))
    assert not offload_return.collectable(None, "d-old", frozenset())
    assert isinstance(merge_holds.release_hold(hold.id, {}), str)
    (state / "offload-returns.json").unlink()
    folder = state / "dispatches"
    folder.mkdir(exist_ok=True)
    _ = (folder / "d-old.json").write_text(
        json.dumps(
            {
                "dispatch_id": "d-old",
                "repo": str(repo),
                "machine": "local",
                "agent": old.agent,
            }
        )
    )
    revision = hashlib.sha256(
        json.dumps(
            ["d-old", pin, hold.created, old.created_at, new.created_at], sort_keys=True
        ).encode()
    ).hexdigest()
    configure(toml_pin(pin) + AUTHORIZED)
    monkeypatch.setattr(
        briefs,
        "find_info_brief",
        lambda key, actor: briefs.Brief(
            key, actor, "approval", f"retirement {key} {revision}", "info", time.time()
        ),
    )
    monkeypatch.setattr(handoff_identity, "is_live_leader", lambda _: True)
    monkeypatch.setattr(divisions, "require_orchestrator", lambda _: None)
    monkeypatch.setattr(dispatch_cleanup_checks, "check_live", lambda *_: [])
    tools = dispatch_cleanup_checks.Tools(git_runner, _herdr, list)
    exclude = repo / ".git" / "info" / "exclude"
    with exclude.open("a", encoding="utf-8") as handle:
        _ = handle.write("secret.env\n")
    secret = Path(old.worktree) / "secret.env"
    _ = secret.write_text("value", encoding="utf-8")
    with pytest.raises(ValueError, match="locked or dirty"):
        _ = dispatch_retirement.inspect("d-old", tools, apply=True)
    assert secret.is_file()
    secret.unlink()
    assert dispatch_retirement.inspect("d-old", tools, apply=False) == "cleanup pending"
    assert Path(old.worktree).is_dir()
    assert dispatch_retirement.inspect("d-old", tools, apply=True) == "closed"
    assert not Path(old.worktree).exists()
    assert git(repo, "rev-parse", pin["archive_ref"]) == tip
    assert dispatch_retirement.inspect("d-old", tools, apply=True) == "closed"
    assert len(merge_holds.load_holds()[0].action_receipts) == 1
