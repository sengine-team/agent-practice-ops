"""Tests for per-launch Codex ``-c KEY=VALUE`` overrides on dispatches and runs."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from _dispatch_helpers import fake_herdr
from agent_ops import (
    cli,
    dispatch_hosts,
    dispatch_queue,
    dispatch_worker,
    quota_desks,
    quota_select,
    runs,
    worker_models,
)
from agent_ops import dispatch_queue_store as store
from agent_ops.declare import Run

if TYPE_CHECKING:
    from pathlib import Path

CFG = ("features.example=true", "sandbox_mode=workspace-write")
CFG_ARGS = ("-c", CFG[0], "-c", CFG[1])


def test_codex_config_args_appends_each_override() -> None:
    assert quota_desks.codex_config_args("codex", ("-m", "x"), CFG) == (
        "-m",
        "x",
        *CFG_ARGS,
    )
    assert quota_desks.codex_config_args("claude", ("--model", "y"), ()) == (
        "--model",
        "y",
    )


@pytest.mark.parametrize("item", ["novalue", "=v", " k=v", ""])
def test_codex_config_args_refuses_malformed_items(item: str) -> None:
    with pytest.raises(ValueError, match="KEY=VALUE"):
        _ = quota_desks.codex_config_args("codex", (), (item,))


def test_codex_config_args_refuses_other_hosts() -> None:
    with pytest.raises(ValueError, match="only to codex"):
        _ = quota_desks.codex_config_args("claude", (), CFG)


def test_dispatch_parser_collects_repeated_flags() -> None:
    args = cli._parser().parse_args(
        ["dispatch", "repo", "task", "--kind", "codex"]
        + [arg for item in CFG for arg in ("--codex-config", item)]
    )
    opts = dispatch_worker.options_from_args(args, lambda *_a: "default")
    assert opts.codex_config == CFG


def test_worker_host_appends_overrides_and_disables_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(worker_models, "codex_workers_only", lambda: True)
    opts = dispatch_worker.DispatchOptions("r", "t", kind="codex", codex_config=CFG)
    ctx = quota_select.SelectContext("build", explicit_kind="codex")
    kind, flags, fallback = dispatch_worker.worker_host(opts, ctx)
    assert (kind, flags[-4:], fallback) == ("codex", CFG_ARGS, False)


def test_worker_host_refuses_overrides_for_non_codex(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(worker_models, "codex_workers_only", lambda: False)
    monkeypatch.setattr(quota_select, "active_override", lambda *_a, **_k: None)
    opts = dispatch_worker.DispatchOptions(
        "r", "t", kind="claude", model="claude-x", codex_config=CFG
    )
    ctx = quota_select.SelectContext("build", explicit_kind="claude")
    monkeypatch.setattr(quota_select, "select_host", lambda _c: ("claude", ()))
    with pytest.raises(ValueError, match="only to codex"):
        _ = dispatch_worker.worker_host(opts, ctx)


def test_queue_row_round_trips_overrides(tmp_path: Path) -> None:
    entry = store.QueuedDispatch("q-1", 1.0, str(tmp_path), "t", "build", "d")
    assert "codex_config" not in entry.to_json()
    full = replace(entry, codex_config=list(CFG))
    path = tmp_path / "queue.json"
    _ = path.write_text(json.dumps({"queue": [full.to_json()], "launches": []}))
    rows, _ = store.parse(path)
    opts = dispatch_queue.options_for(rows[0], lambda *_a: "default")
    assert opts.codex_config == CFG


def test_run_overrides_persist_and_reach_codex_launches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(tmp_path))
    run = Run("r-1", "goal", 1.0, 200.0, 100.0, 1, worker_kind="codex")
    run.codex_config = list(CFG)
    runs.create_run(run)
    loaded = runs.load_run("r-1")
    assert loaded is not None
    assert loaded.codex_config == list(CFG)
    monkeypatch.setattr(worker_models, "codex_workers_only", lambda: True)
    host = dispatch_hosts.unit_host(loaded, None, "build", {}, fake_herdr([]))
    assert host is not None
    assert (host[0], host[1][-4:], host[2]) == ("codex", CFG_ARGS, False)
    route = dispatch_hosts.route_host(loaded, {}, fake_herdr([]))
    assert route[1][-4:] == CFG_ARGS


def test_run_overrides_skip_non_codex_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker_models, "codex_workers_only", lambda: False)
    monkeypatch.setattr(quota_select, "active_override", lambda _r: None)
    monkeypatch.setattr(
        quota_select, "oversee_host", lambda _r, _k: ("claude", ("--model", "m"))
    )
    run = Run("r-1", "goal", 1.0, 200.0, 100.0, 1, codex_config=list(CFG))
    assert dispatch_hosts.route_host(run, {}, fake_herdr([])) == (
        "claude",
        ("--model", "m"),
        True,
    )


def test_start_refuses_overrides_for_explicit_non_codex_kind(
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = cli._parser().parse_args(
        ["start", "1h", "goal", "--kind", "claude", "--codex-config", CFG[0]]
    )
    assert cli._start(args, 100.0, "/nonexistent") == 2
    assert "only to codex" in capsys.readouterr().err
