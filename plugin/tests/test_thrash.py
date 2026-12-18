"""Regression tests for the thrash circuit breaker."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from _claims_helpers import NOW, isolate_claims_state, make_run, reason, worktree, write
from _claims_helpers import shell_runner as _shell_runner
from _dispatch_helpers import fake_herdr, git_runner, init_plan, init_repo
from agent_ops import (
    briefs,
    cli,
    dispatch,
    handoffs,
    ledger,
    run_policy,
    runs,
    thrash,
    units,
)
from agent_ops.declare import Run

if TYPE_CHECKING:
    from pathlib import Path

_ = cli  # register the CLI's inbox pointer adapter
_RID = "r-20261218-1104-f096"
_HIDDEN = 'folder=src/proofs; stem=ruff; printf changed > "$folder/$stem.toml"'


def _entries(*rows: tuple[str, dict[str, object]]) -> list[ledger.Entry]:
    return [ledger.Entry(float(i), kind, f) for i, (kind, f) in enumerate(rows)]


def _spawns(n: int) -> list[tuple[str, dict[str, object]]]:
    return [("spawn", {"unit": "u1"})] * n


def test_incident_replay_session_churn() -> None:
    trip = thrash.detect(_entries(*_spawns(12)), None)
    assert trip is not None
    assert (trip.rule, trip.sessions) == ("session-churn", 12)
    assert thrash.detect(_entries(*_spawns(11)), None) is None


def test_merge_resets_the_window() -> None:
    rows = [*_spawns(15), (ledger.MERGED, {"unit": "u1"}), *_spawns(5)]
    assert thrash.detect(_entries(*rows), None) is None


def test_repeat_need_folds_shas_and_numbers() -> None:
    texts = [
        f"/wt/{sha}/a.py line {n}: restore denied at {sha}"
        for sha, n in zip(
            ("abc1234", "def5678", "0a1b2c3d", "9f8e7d6", "1234abcd"),
            (10, 11, 12, 13, 14),
            strict=True,
        )
    ]
    need = [("need", {"unit": "u2", "session": "s", "text": t}) for t in texts]
    trip = thrash.detect(_entries(*need), None)
    assert trip is not None
    assert (trip.rule, trip.unit, trip.count) == ("repeat-need", "u2", 5)
    assert thrash.detect(_entries(*need[:4]), None) is None
    split = [
        ("need", {**f, "unit": "u2" if i % 2 else "u3"})
        for i, (_, f) in enumerate(need)
    ]
    assert thrash.detect(_entries(*split), None) is None


def _deny(session: str) -> tuple[str, dict[str, object]]:
    return (thrash.DENY, {"unit": "u1", "session": session, "signature": "s1g"})


def test_repeat_deny_counts_distinct_sessions() -> None:
    trip = thrash.detect(_entries(_deny("a"), _deny("b"), _deny("c")), None)
    assert trip is not None
    assert (trip.rule, trip.signature, trip.count) == ("repeat-deny", "s1g", 3)
    assert thrash.detect(_entries(_deny("a"), _deny("a"), _deny("a")), None) is None


def test_policy_zero_disables_and_bad_values_fail() -> None:
    off = run_policy.parse_run_policy(["- thrash_sessions: 0"])
    assert off is not None
    assert off.thrash[0] == 0
    assert thrash.detect(_entries(*_spawns(50)), off) is None
    for bad in ("-1", "two", "1.5"):
        with pytest.raises(ValueError, match="The plan's ## Run policy section"):
            _ = run_policy.parse_run_policy([f"- thrash_repeats: {bad}"])
    custom = run_policy.parse_run_policy(["- thrash_sessions: 3", "- max_workers: 2"])
    assert custom is not None
    assert run_policy.from_dict(run_policy.to_dict(custom)) == custom
    assert custom.thrash == (3, 5, 3)


def test_hook_writes_one_deny_entry_per_signature(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = isolate_claims_state(tmp_path, monkeypatch)
    setup = make_run(tmp_path, monkeypatch)
    tree = worktree(setup, "b")
    inside = tree / "src/proofs/n.py"
    assert write(setup, tree, "w1", inside, at=NOW + 1, unit="b") == ""
    run_shell = _shell_runner(setup, tree)
    assert run_shell(_HIDDEN, NOW + 2) == ""
    assert "ruff.toml" in reason(write(setup, tree, "w1", inside, at=NOW + 4))
    assert "ruff.toml" in reason(write(setup, tree, "w1", inside, at=NOW + 5))
    denies = [e for e in ledger.read(setup.folder) if e.kind == thrash.DENY]
    assert len(denies) == 1
    assert denies[0].fields["deny_kind"] == "config"
    assert denies[0].fields["paths"] == ["src/proofs/ruff.toml"]
    assert denies[0].fields["unit"] == "b"


def _thrash_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    repo = init_repo(tmp_path)
    cfg = tmp_path / "cfg" / "agent-ops"
    cfg.mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    _ = (cfg / "config.toml").write_text(
        f'[divisions.series-engine]\nshort = "se"\nrepos = ["{repo}"]\n'
    )
    runs.create_run(
        Run(
            _RID,
            "Se llm",
            4.0,
            5000.0,
            100.0,
            50,
            report=str(repo / "report.md"),
            units_repo=str(repo),
            notify=["true"],
        )
    )
    _ = init_plan(repo, ("u1 | Unit | unassigned | - | no | `true`",), run_id=_RID)
    folder = units.units_dir(repo, _RID)
    assert folder is not None
    for i in range(12):
        ledger.append(folder, "spawn", 101.0 + i, unit="u1", session=f"s{i}")
    return repo, folder


def _state(folder: Path) -> tuple[str, int, int, int]:
    run = runs.load_run(_RID)
    assert run is not None
    trips = sum(1 for e in ledger.read(folder) if e.kind == thrash.TRIP)
    open_b = [b for b in briefs.list_briefs("series-engine") if b.run_id == _RID]
    notes = [
        h
        for h in handoffs.list_handoffs("series-engine", inbox=True)
        if h.message.startswith("thrash:")
    ]
    return run.status, trips, len(open_b), len(notes)


def test_trip_pauses_briefs_and_wakes_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, folder = _thrash_run(tmp_path, monkeypatch)
    opts = dispatch.TickOptions(wake=True, git=git_runner, herdr=fake_herdr([]))
    _ = dispatch.tick(repo, _RID, 120.0, opts)
    assert _state(folder) == ("paused", 1, 1, 1)
    (brief,) = briefs.list_briefs("series-engine")
    assert (brief.severity, brief.title) == (
        "blocker",
        "thrash: Se llm paused (session-churn)",
    )
    assert f"agent-ops resume {_RID}" in brief.summary
    _ = dispatch.tick(repo, _RID, 130.0, opts)
    assert _state(folder) == ("paused", 1, 1, 1)


def test_crash_after_trip_record_finishes_without_second_trip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, folder = _thrash_run(tmp_path, monkeypatch)
    ledger.append(folder, thrash.TRIP, 115.0, rule="session-churn")
    opts = dispatch.TickOptions(wake=True, git=git_runner, herdr=fake_herdr([]))
    _ = dispatch.tick(repo, _RID, 120.0, opts)
    assert _state(folder) == ("paused", 1, 1, 1)


def test_resume_resets_the_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, folder = _thrash_run(tmp_path, monkeypatch)
    opts = dispatch.TickOptions(wake=False, git=git_runner, herdr=fake_herdr([]))
    _ = dispatch.tick(repo, _RID, 120.0, opts)
    assert cli.main(["resume", _RID], now=125.0) == 0
    kinds = [e.kind for e in ledger.read(folder)]
    assert kinds[-1] == thrash.RESUME
    assert thrash.detect(ledger.read(folder), None) is None
    run = runs.load_run(_RID)
    assert run is not None
    assert run.status == "running"
