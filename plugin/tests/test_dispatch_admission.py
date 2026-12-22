"""Test worker admission, host selection and preflight checks."""

from __future__ import annotations

import json
import time
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from _dispatch_helpers import fake_herdr, git, init_repo
from _dispatch_queue_helpers import HOST as _HOST
from _dispatch_queue_helpers import REMOTE as _REMOTE
from _dispatch_queue_helpers import entry as _entry
from _dispatch_queue_helpers import fix as _fix
from _dispatch_queue_helpers import host as _host
from _dispatch_queue_helpers import logs as _logs
from _dispatch_queue_helpers import meminfo as _meminfo
from _dispatch_queue_helpers import perm as _perm
from _dispatch_queue_helpers import result as _result
from agent_ops import (
    admission,
    briefs,
    cli,
    dispatch_cli,
    dispatch_gate,
    dispatch_queue,
    dispatch_worker,
    divisions,
    offload,
)
from agent_ops import dispatch_queue_store as store

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.dispatch_worker import DispatchOptions, DispatchResult


def test_limits_read_worker_ram_and_floor_and_ignore_the_old_reserve(
    tmp_path: Path,
) -> None:
    path = tmp_path / "host.toml"
    _ = path.write_text(_HOST, encoding="utf-8")
    limits = admission.load_limits(path)
    assert (limits.floor_gib, limits.worker_ram_gib) == (13, 2)
    _ = path.write_text(
        "[worker_admission]\nreserve_gib = 16\nreserve_ci_runs = 2\nfloor_gib = -5\n"
        "[build_queue]\nreserve_peak_gib = 11\n",
        encoding="utf-8",
    )
    assert admission.load_limits(path) == admission.AdmissionLimits()
    assert (
        admission.load_limits(tmp_path / "missing.toml") == admission.AdmissionLimits()
    )


def test_decide_counts_this_and_pending_workers() -> None:
    limits = admission.AdmissionLimits(worker_ram_gib=2, floor_gib=10)
    assert admission.decide(limits, 12.0).admitted
    assert not admission.decide(limits, 11.9).admitted
    assert not admission.decide(limits, 13.0, pending=1).admitted
    short = admission.decide(limits, 11.0)
    assert "short" in short.reason()
    assert "floor 10.0" in short.reason()
    assert admission.decide(limits, None).admitted


@pytest.mark.parametrize("mode", ["build", "investigate", "review", "garden", "docs"])
def test_every_mode_starts_its_session_without_a_ci_reserve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    _ = _host(tmp_path, monkeypatch, "")
    _meminfo(tmp_path, monkeypatch, 3.0)
    calls: list[list[str]] = []
    base = _logs(tmp_path, "local")
    opts = replace(base, mode=mode, scope="docs-only" if mode == "build" else "")
    result = dispatch_gate.dispatch(opts, runner=fake_herdr(calls))
    assert not result.queued
    assert "needs 2.5 GiB (floor 2.0 + 1 x worker 0.5)" in result.policy_note


@pytest.mark.parametrize("queued", [False, True])
def test_nested_checkout_uses_library_dispatch_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, queued: bool
) -> None:
    _ = _host(tmp_path, monkeypatch)
    _meminfo(tmp_path, monkeypatch, 14.0 if queued else 20.0)
    library = tmp_path / "data-engine-library"
    library.mkdir()
    _ = git(library, "init", "-b", "master")
    title = init_repo(library)
    config = divisions.config_path()
    config.parent.mkdir(parents=True, exist_ok=True)
    _ = config.write_text(
        '[divisions.data-engine]\nshort = "data-eng"\n'
        'repo_prefixes = ["data-engine"]\n',
        encoding="utf-8",
    )

    calls: list[list[str]] = []
    result = dispatch_gate.dispatch(_fix(title, "local"), runner=fake_herdr(calls))

    assert (result.error, bool(result.queued)) == ("", queued)
    assert result.repo == title
    if queued:
        assert [item.division for item in store.entries()] == ["data-engine"]
    else:
        assert result.division == "data-engine"
        (opened,) = [call for call in calls if call[:2] == ["workspace", "create"]]
        assert "data-eng:ao" in opened


def test_mem_available_reads_meminfo(tmp_path: Path) -> None:
    path = tmp_path / "meminfo"
    _ = path.write_text("MemTotal: 2097152 kB\nMemAvailable: 1048576 kB\n")
    assert admission.mem_available_gib(path) == 1.0
    assert admission.mem_available_gib(tmp_path / "none") is None


def test_local_host_is_not_capped_by_worker_count(tmp_path: Path) -> None:
    local = offload.local_host(tmp_path)
    busy = offload.ProbeResult(True, 20.0, 20.0, 40, "")
    assert offload.over_cap(local, busy) == ""
    remote = offload.OffloadHost("desk", "desk.example", max_concurrent_workers=2)
    assert "max_concurrent_workers" in offload.over_cap(remote, busy)


def test_short_ram_queues_local_dispatch_with_its_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _ = _host(tmp_path, monkeypatch)
    _meminfo(tmp_path, monkeypatch, 14.0)
    repo = init_repo(tmp_path)
    monkeypatch.setattr(dispatch_worker, "duplicate_error", lambda _opts, _repo: "")
    calls: list[list[str]] = []
    opts = dispatch_worker.DispatchOptions(
        str(repo),
        "Fix the parser",
        "build",
        "claude",
        name="parser",
        machine="local",
        permissions_override="yolo",
        hold_reason="review before merge",
        supersedes=("d-old", "d-older"),
        write_paths=("parser.py", "tests/test_parser.py"),
        plan=("docs/plan.md",),
        unit=("parse", "validate"),
        design="README.md",
    )
    result = dispatch_gate.dispatch(opts, runner=fake_herdr(calls))
    assert result.queued
    assert not result.error
    assert result.policy_note.startswith(f"queued {result.queued} at position 1")
    assert "floor 13.0" in result.policy_note
    with monkeypatch.context() as output_only:
        output_only.setattr(dispatch_gate, "dispatch", lambda _opts: result)
        for receipt in (False, True):
            assert dispatch_cli.cmd_dispatch(opts, receipt=receipt) == 0
            extra = f"dispatch-receipt queued {result.queued}\n" if receipt else ""
            assert capsys.readouterr().out == f"{result.policy_note}\n{extra}"
    assert not [c for c in calls if c[:2] == ["agent", "start"]]
    (entry,) = store.entries()
    assert entry.repo == str(repo)
    assert (entry.mode, entry.kind, entry.name) == ("build", "claude", "parser")
    assert entry.division == result.division
    assert entry.permissions == "yolo"
    assert dispatch_queue.options_for(entry, _perm).hold_reason == opts.hold_reason
    assert dispatch_queue.options_for(entry, _perm).supersedes == opts.supersedes
    resumed = dispatch_queue.options_for(entry, _perm)
    assert (resumed.write_paths, resumed.plan, resumed.unit) == (
        opts.write_paths,
        opts.plan,
        opts.unit,
    )
    assert entry.task == opts.task
    assert dispatch_queue.options_for(entry, _perm).design == opts.design
    path = store.queue_file()
    state = json.loads(path.read_text(encoding="utf-8"))
    row = state["queue"][0]
    state["queue"].append(
        {
            **row,
            "id": "q-bad",
            "design": "",
            "design_required": False,
            "supersedes": "d-old",
        }
    )
    _ = path.write_text(json.dumps(state), encoding="utf-8")
    assert store.entries()[1].supersedes == ("d-old",)
    _ = git(repo, "rm", "README.md")
    _ = git(repo, "commit", "-m", "Remove the design")
    _meminfo(tmp_path, monkeypatch, 25.0)
    assert dispatch_queue.drain(_perm).failed == (entry.id, "q-bad")
    assert any("README.md" in b.summary for b in briefs.list_briefs(entry.division))


def test_roomy_ram_launches_and_counts_the_pending_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _host(tmp_path, monkeypatch)
    _meminfo(tmp_path, monkeypatch, 16.0)
    calls: list[list[str]] = []
    opts = _logs(tmp_path, "local")
    first = dispatch_gate.dispatch(opts, runner=fake_herdr(calls))
    assert not first.error
    assert not first.queued
    second = dispatch_gate.dispatch(opts, runner=fake_herdr(calls))
    assert second.queued


def test_waiting_queue_keeps_new_dispatches_behind_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _host(tmp_path, monkeypatch)
    _ = store.enqueue(_entry("q-old", 1.0))
    opts = _logs(tmp_path, "local")
    result = dispatch_gate.dispatch(opts, runner=fake_herdr([]))
    assert result.policy_note.startswith(f"queued {result.queued} at position 2")


def test_interactive_and_release_bypass_the_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _host(tmp_path, monkeypatch)
    _meminfo(tmp_path, monkeypatch, 1.0)
    base = dispatch_worker.DispatchOptions(
        str(tmp_path), "t", "build", "claude", scope="docs-only"
    )
    assert dispatch_gate._bypass(replace(base, interactive=True), "local")
    assert dispatch_gate._bypass(replace(base, mode="release"), "auto")
    assert dispatch_gate._bypass(base, "desk-a")
    assert not dispatch_gate._bypass(base, "auto")
    gate = dispatch_gate.check(False, _host(tmp_path, monkeypatch), queued=False, now=1)
    assert not gate.local_ok
    assert not gate.hold
    interactive = replace(base, interactive=True, machine="local")
    result = dispatch_gate.dispatch(interactive, runner=fake_herdr([]))
    assert not result.queued
    assert not result.error


def test_auto_placement_skips_local_when_ram_is_short(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _host(tmp_path, monkeypatch, _HOST + _REMOTE)
    idle = offload.ProbeResult(True, 1.0, 1.0, 0, "")
    monkeypatch.setattr(offload, "probe_host", lambda _host, _ssh=None: idle)
    monkeypatch.setattr(offload, "probe_local", lambda: idle)
    roomy = offload.placement("auto", "", "build", (tmp_path, True, False), False)
    assert not roomy.remote
    short = offload.placement("offload", "", "build", (tmp_path, True, False), False)
    assert short.remote
    assert short.host is not None
    assert short.host.name == "desk-a"


def test_auto_dispatch_queues_when_no_host_has_room(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _host(tmp_path, monkeypatch)
    _meminfo(tmp_path, monkeypatch, 2.0)
    opts = _logs(tmp_path, "auto")
    result = dispatch_gate.dispatch(opts, runner=fake_herdr([]))
    assert result.queued
    assert "no eligible offload host" in result.policy_note


def test_short_auto_dispatch_goes_to_offload_past_waiting_local_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _host(tmp_path, monkeypatch)
    _meminfo(tmp_path, monkeypatch, 2.0)
    _ = store.enqueue(replace(_entry("q-local", 1.0), machine="local"))
    machines: list[str] = []

    def launch(opts: DispatchOptions, **_kw: object) -> DispatchResult:
        machines.append(opts.machine)
        return _result(opts, machine="desk-a")

    monkeypatch.setattr(dispatch_worker, "dispatch_worker", launch)
    opts = _logs(tmp_path, "auto")
    result = dispatch_gate.dispatch(opts)
    assert machines == ["offload"]
    assert not result.queued
    assert store.pending_launches(time.time(), 600.0) == 0


def test_duplicate_preflight_refuses_before_admission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _host(tmp_path, monkeypatch)
    _meminfo(tmp_path, monkeypatch, 2.0)
    monkeypatch.setattr(
        dispatch_worker, "duplicate_error", lambda _opts, _repo: "d-old overlaps"
    )
    result = dispatch_gate.dispatch(_logs(tmp_path, "local"))
    assert result.error == "d-old overlaps"
    assert not result.queued
    assert not store.entries()
    assert store.pending_launches(time.time(), 600.0) == 0


@pytest.mark.parametrize("flags", [[], ["--dry-run"], ["--interactive"]])
def test_default_build_requires_design_or_scope_before_overlap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flags: list[str],
) -> None:
    monkeypatch.setattr(
        dispatch_worker, "duplicate_error", lambda *_: pytest.fail("overlap checked")
    )
    assert (
        cli.main(
            ["dispatch", str(tmp_path), "Add a copy installer and service", *flags]
        )
        == 1
    )
    error = capsys.readouterr().err
    assert "--design" in error
    assert "--scope" in error
    assert not store.entries()
    assert store.pending_launches(time.time(), 600.0) == 0


def test_build_cli_rejects_combined_design_and_scope(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        _ = cli.main(
            [
                "dispatch",
                str(tmp_path),
                "Fix existing module",
                "--design",
                "README.md",
                "--scope",
                "existing-module-fix",
            ]
        )
    assert exit_info.value.code == 2
    assert "--scope: not allowed with argument --design" in capsys.readouterr().err
    assert not store.entries()


def test_design_lookup_uses_regular_nonempty_markdown_at_repo_head(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = init_repo(tmp_path)
    subdir = repo / "subdir"
    subdir.mkdir()
    (repo / "link.md").symlink_to("README.md")
    _ = (repo / "empty.md").write_text("")
    _ = (repo / "not-markdown.txt").write_text("text")
    _ = git(repo, "add", ".")
    _ = git(repo, "commit", "-m", "Invalid design fixtures")
    _ = (repo / "staged.md").write_text("# Staged only\n")
    _ = git(repo, "add", "staged.md")
    opts = dispatch_worker.DispatchOptions(
        str(subdir), "Add service", "build", "claude", machine="local"
    )
    for design in (
        "/README.md",
        "../README.md",
        "*.md",
        "link.md",
        "empty.md",
        "not-markdown.txt",
        "staged.md",
    ):
        assert "--design" in dispatch_gate.dispatch(replace(opts, design=design)).error

    def advance_head(_opts: DispatchOptions, _repo: Path) -> str:
        _ = git(repo, "rm", "README.md")
        _ = git(repo, "commit", "-m", "Advance HEAD before placement")
        return ""

    monkeypatch.setattr(dispatch_worker, "duplicate_error", advance_head)
    calls: list[list[str]] = []
    result = dispatch_gate.dispatch(
        replace(opts, design="README.md"), runner=fake_herdr(calls)
    )
    assert not result.error
    prompt = divisions.state_path() / "prompts" / f"dispatch-{result.dispatch_id}.md"
    assert "Build design: `README.md`" in prompt.read_text(encoding="utf-8")
    (worktree,) = (repo / ".worktrees").iterdir()
    assert (worktree / "README.md").is_file()
