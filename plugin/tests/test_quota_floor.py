"""Chat, dispatch and oversee skip a defaulted host kind below its agent-quota floor."""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING

from agent_ops import dispatch_worker, quota_desks, quota_floor, quota_select
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence

    import pytest

_SCORES = [
    {"agent": "claude", "left_pct": 52.0, "value": 0.58, "skipped": None},
    {"agent": "codex", "left_pct": 88.0, "value": 0.57, "skipped": None},
    {"agent": "agy", "left_pct": 0.0, "value": None, "skipped": "below 3% left"},
]


def _quota(argv: Sequence[str]) -> CommandResult:
    if argv[:1] == ["status"]:
        return CommandResult(1, "", "")
    excluded = {argv[i + 1] for i, a in enumerate(argv) if a == "--exclude"}
    excluded.add("agy")
    kind = next((r["agent"] for r in _SCORES if r["agent"] not in excluded), None)
    if kind is None:
        return CommandResult(1, '{"kind": null}', "")
    return CommandResult(0, json.dumps({"kind": kind, "scores": _SCORES}), "")


def _install(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(quota_floor.shutil, "which", lambda _n: "/bin/quota")
    monkeypatch.setattr(quota_floor, "make_runner", lambda *_a, **_k: _quota)
    monkeypatch.setattr(quota_desks, "make_runner", lambda *_a, **_k: _quota)


def test_floored_kinds_reads_below_floor_skips() -> None:
    assert quota_floor.floored_kinds("chat", _quota) == frozenset({"agy"})


def test_chat_without_kind_skips_agy_below_floor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(monkeypatch)
    opts = dispatch_worker.DispatchOptions("r", "talk", workspace="chat")
    ctx = quota_select.SelectContext("chat", environ={}, quota_runner=_quota)
    assert dispatch_worker.worker_host(opts, ctx)[0] == "claude"


def test_chat_with_explicit_agy_keeps_it(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch)
    opts = dispatch_worker.DispatchOptions("r", "talk", kind="agy", workspace="chat")
    ctx = quota_select.SelectContext("chat", explicit_kind="agy", quota_runner=_quota)
    assert dispatch_worker.worker_host(opts, ctx)[0] == "agy"


def test_dispatch_fallback_skips_agy_below_floor() -> None:
    ctx = quota_select.SelectContext(
        "build",
        use_quota=False,
        environ={"ANTIGRAVITY_AGENT": "1"},
        quota_runner=_quota,
    )
    assert quota_select.select_host(ctx)[0] == "claude"


def test_oversee_default_and_pin_skip_agy_below_floor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(monkeypatch)
    assert quota_select.pick_oversee("oversee")[0] == "claude"
    monkeypatch.setattr(quota_desks.host_pin, "desk_pin", lambda: ("agy", ""))
    assert quota_select.pick_oversee("oversee")[0] == "claude"
    assert quota_select.pick_oversee("oversee", "agy")[0] == "agy"


def test_a_slow_quota_check_floors_nobody(monkeypatch: pytest.MonkeyPatch) -> None:
    def slow(argv: Sequence[str], **_options: object) -> None:
        raise subprocess.TimeoutExpired(list(argv), 30)

    monkeypatch.setattr(quota_floor.shutil, "which", lambda _name: "/bin/true")
    monkeypatch.setattr(quota_floor.subprocess, "run", slow)
    assert quota_floor.floored_kinds("oversee") == frozenset()
