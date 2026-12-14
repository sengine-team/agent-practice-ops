"""Tests for multi-host token & cache-efficiency telemetry, CLI, and garden wiring."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    cli,
    dispatch_worktree,
    garden,
    hook,
    paths,
    runs,
    token_usage,
)
from agent_ops.commands import CommandResult, make_runner

if TYPE_CHECKING:
    from collections.abc import Sequence

FIXTURES = Path(__file__).parent / "transcript_fixtures"


def test_parse_claude_transcript_dedupes_streaming_chunks() -> None:
    parsed = token_usage.parse_transcript(FIXTURES / "claude_session.jsonl")
    assert parsed.host == "claude"
    assert parsed.model == "claude-opus-5-5"
    assert parsed.turn_count == 3
    assert parsed.turns[0].buckets.output == 120
    assert parsed.turns[0].buckets.reasoning == 30
    cum = parsed.cumulative
    assert cum.uncached_input == 800
    assert cum.cache_read == 22200
    assert cum.cache_write == 11500
    assert cum.total_input == 34500
    assert cum.output == 550
    assert cum.reasoning == 100
    assert cum.cache_hit_rate == pytest.approx(22200 / 34500)


def test_parse_codex_transcript_prefers_token_usage_record_over_paired_events() -> None:
    parsed = token_usage.parse_transcript(FIXTURES / "codex_session.jsonl")
    assert parsed.host == "codex"
    assert parsed.model == "gpt-6.2-astra"
    assert parsed.turn_count == 3
    assert parsed.turns[1].buckets.output == 150
    cum = parsed.cumulative
    assert cum.total_input == 36000
    assert cum.cache_read == 29500
    assert cum.cache_write == 0
    assert cum.uncached_input == 6500
    assert cum.output == 450
    assert cum.reasoning == 120
    assert cum.cache_hit_rate == pytest.approx(29500 / 36000)


def test_parse_codex_legacy_event_msg_fallback_dedupes_repeated_snapshots() -> None:
    parsed = token_usage.parse_transcript(FIXTURES / "codex_legacy_events.jsonl")
    assert parsed.host == "codex"
    assert parsed.model == "gpt-5.6-terra"
    assert parsed.turn_count == 2
    cum = parsed.cumulative
    assert cum.total_input == 18000
    assert cum.cache_read == 9500
    assert cum.cache_write is None
    assert cum.uncached_input == 8500
    assert cum.output == 200
    assert cum.reasoning == 40


def test_parse_grok_updates_and_events_redirect(tmp_path: Path) -> None:
    grok_dir = tmp_path / ".grok" / "sessions" / "demo" / "s1"
    grok_dir.mkdir(parents=True)
    updates = grok_dir / "updates.jsonl"
    updates.write_text((FIXTURES / "grok_updates.jsonl").read_text(encoding="utf-8"))
    events = grok_dir / "events.jsonl"
    events.write_text('{"type":"turn_started","model_id":"grok-4.7"}\n')

    parsed = token_usage.parse_transcript(events, host="grok")
    assert parsed.host == "grok"
    assert parsed.model == "grok-4.7-build"
    assert parsed.turn_count == 2
    assert parsed.model_calls == 5
    cum = parsed.cumulative
    assert cum.total_input == 50000
    assert cum.cache_read == 19000
    assert cum.cache_write == 0
    assert cum.uncached_input == 31000
    assert cum.output == 650
    assert cum.reasoning == 250
    assert cum.cache_hit_rate == pytest.approx(0.38)


def test_parse_agy_transcript_includes_checkpoint_and_keeps_optional_none() -> None:
    parsed = token_usage.parse_transcript(FIXTURES / "agy_transcript.jsonl")
    assert parsed.host == "agy"
    assert parsed.model == "gemini-4-neon-high"
    assert parsed.turn_count == 4
    assert parsed.turns[3].model == "gemini-4-neon-high"
    cum = parsed.cumulative
    assert cum.uncached_input == 14000
    assert cum.cache_read == 35500
    assert cum.cache_write is None
    assert cum.total_input == 49500
    assert cum.output == 1070
    assert cum.reasoning is None
    assert cum.cache_hit_rate == pytest.approx(35500 / 49500)


def test_policy_reads_config_toml_and_env_override(tmp_path: Path) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        "[garden]\ncache_hit_threshold = 0.72\ncache_hit_min_turns = 3\n",
        encoding="utf-8",
    )
    loaded = token_usage.load_policy(cfg, environ={})
    assert loaded == token_usage.UsagePolicy(cache_hit_threshold=0.72, min_turns=3)
    overridden = token_usage.load_policy(
        cfg, environ={"AGENT_OPS_CACHE_HIT_THRESHOLD": "0.55"}
    )
    assert overridden == token_usage.UsagePolicy(cache_hit_threshold=0.55, min_turns=3)


def test_hook_capture_records_binding_and_snapshots_on_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    transcript = tmp_path / "claude.jsonl"
    transcript.write_text((FIXTURES / "claude_session.jsonl").read_text())
    env = {
        "AGENT_OPS_DIVISION": "agent-practice",
        "AGENT_OPS_REPO": "agent-practice-ops",
        "AGENT_OPS_DISPATCH_ID": "d-20261211-1600-abcd",
        "AGENT_OPS_MODE": "build",
    }
    payload = {
        "session_id": "sess-claude-1",
        "cwd": str(tmp_path),
        "transcript_path": str(transcript),
    }
    assert hook.handle("claude", "SessionStart", payload, environ=env, now=1000.0) == ""
    bindings_dir = paths.state_dir() / "usage" / "bindings"
    assert (bindings_dir / "run-d-20261211-1600-abcd.json").is_file()

    _ = hook.handle("claude", "Stop", payload, environ=env, now=1050.0)
    report = token_usage.collect_report(token_usage.UsageQuery(since="1h"), now=1100.0)
    assert report.totals.sessions == 1
    assert report.totals.buckets.total_input == 34500
    assert "agent-practice" in report.by_division
    assert "agent-practice-ops" in report.by_repo
    assert "d-20261211-1600-abcd" in report.by_run
    assert "claude" in report.by_host
    assert "claude-opus-5-5" in report.by_model


def test_outlier_flagging_respects_min_turns_and_threshold(tmp_path: Path) -> None:
    cold_single = tmp_path / "single.jsonl"
    cold_single.write_text(
        '{"step_index":1,"model":"gemini-4-neon-high","input_tokens":20000,"cache_read_tokens":0,"output_tokens":100}\n'
    )
    low_multi = FIXTURES / "grok_updates.jsonl"
    high_multi = FIXTURES / "codex_session.jsonl"

    report = token_usage.collect_report(
        token_usage.UsageQuery(
            since="all",
            threshold=0.60,
            min_turns=2,
            transcripts=(cold_single, low_multi, high_multi),
        ),
        now=1_800_000_000.0,
    )
    assert report.totals.sessions == 3
    assert len(report.outliers) == 1
    outlier = report.outliers[0]
    assert outlier.host == "grok"
    assert outlier.buckets.cache_hit_rate == pytest.approx(0.38)
    assert "38.0% (<60%)" in outlier.finding_line()


def test_dispatch_completion_attributes_totals_on_clean_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    git = make_runner("git")
    repo = tmp_path / "demo-repo"
    assert git(["init", "-q", "-b", "master", str(repo)]).returncode == 0
    assert git(["-C", str(repo), "config", "user.name", "Test"]).returncode == 0
    assert (
        git(
            ["-C", str(repo), "config", "user.email", "test@example.invalid"]
        ).returncode
        == 0
    )
    (repo / "a.txt").write_text("base\n")
    assert git(["-C", str(repo), "add", "a.txt"]).returncode == 0
    assert git(["-C", str(repo), "commit", "-qm", "init"]).returncode == 0

    wt = dispatch_worktree.for_mode(
        "build", repo, "d-20261211-1615-1111", "agent-practice", "ao-demo-1"
    )
    assert wt is not None
    (Path(wt.worktree) / "a.txt").write_text("updated\n")
    assert git(["-C", wt.worktree, "add", "a.txt"]).returncode == 0
    assert (
        git(
            [
                "-C",
                wt.worktree,
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "-qm",
                "work",
            ]
        ).returncode
        == 0
    )
    _ = briefs.add_brief(
        briefs.BriefInput(
            division="agent-practice",
            title="gate: pass",
            summary="ci passed",
            severity="info",
            repo="demo-repo",
            run_id=wt.dispatch_id,
        ),
        state_dir=paths.state_dir(),
    )
    transcript = tmp_path / "codex_rollout.jsonl"
    transcript.write_text((FIXTURES / "codex_session.jsonl").read_text())
    _ = token_usage.record_hook_transcript(
        token_usage.HookCapture(
            "codex",
            "SessionStart",
            {
                "AGENT_OPS_DIVISION": "agent-practice",
                "AGENT_OPS_REPO": "demo-repo",
                "AGENT_OPS_DISPATCH_ID": wt.dispatch_id,
            },
            {"transcript_path": str(transcript)},
            cwd=wt.worktree,
            session_id="codex-sess-1",
            now=2000.0,
        ),
        state_dir=paths.state_dir(),
    )

    merged = dispatch_worktree.integrate_dispatch(
        wt,
        git=git,
        state_dir=paths.state_dir(),
        agent_statuses={"ao-demo-1": "done"},
    )
    assert merged.outcome == "merged"
    completions = (paths.state_dir() / "usage" / "completions.jsonl").read_text()
    row = json.loads(completions.splitlines()[-1])
    assert row["completed"] is True
    assert row["completed_kind"] == "dispatch"
    assert row["run_id"] == wt.dispatch_id
    assert row["cumulative"]["total_input"] == 36000
    events_text = paths.events_file().read_text()
    assert '"kind": "token-usage"' in events_text


def test_unit_attribution_records_completion_for_parallel_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    repo = tmp_path / "ops-repo"
    (repo / ".git").mkdir(parents=True)
    transcript = tmp_path / "agy.jsonl"
    transcript.write_text((FIXTURES / "agy_transcript.jsonl").read_text())
    _ = token_usage.record_hook_transcript(
        token_usage.HookCapture(
            "agy",
            "SessionStart",
            {
                "AGENT_OPS_DIVISION": "agent-practice",
                "AGENT_RUNS_RUN_ID": "r-20261211-1620-2222",
                "AGENT_RUNS_UNIT": "u1",
            },
            {"transcript_path": str(transcript)},
            cwd=str(repo),
            session_id="agy-u1",
            now=3000.0,
        )
    )
    rec = token_usage.attribute_unit(
        token_usage.UnitAttribution(
            "r-20261211-1620-2222", "u1", repo, ("agy-u1",), now=3100.0
        )
    )
    assert rec is not None
    assert rec.completed is True
    assert rec.completed_kind == "unit"
    assert rec.cumulative.total_input == 49500
    assert rec.cumulative.cache_read == 35500


def test_usage_and_garden_cli_json_and_human_outputs_with_division_digests(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    state = tmp_path / "state"
    cfg_dir = tmp_path / "config" / "agent-ops"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "config.toml").write_text(
        '[divisions.alpha]\nshort = "a"\n[divisions.beta]\nshort = "b"\n'
        "[garden]\ncache_hit_threshold = 0.60\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))

    for host, fname, div, repo_name, rid in (
        ("claude", "claude_session.jsonl", "alpha", "repo-a", "d-a1"),
        ("grok", "grok_updates.jsonl", "beta", "repo-b", "d-b1"),
    ):
        tcopy = tmp_path / fname
        tcopy.write_text((FIXTURES / fname).read_text())
        _ = token_usage.record_hook_transcript(
            token_usage.HookCapture(
                host,
                "Stop",
                {
                    "AGENT_OPS_DIVISION": div,
                    "AGENT_OPS_REPO": repo_name,
                    "AGENT_OPS_DISPATCH_ID": rid,
                },
                {"transcript_path": str(tcopy)},
                session_id=f"s-{rid}",
                now=5000.0,
            )
        )

    assert cli.main(["usage", "--since", "24h", "--json", "--turns"], now=5100.0) == 0
    usage_json = json.loads(capsys.readouterr().out)
    assert usage_json["totals"]["sessions"] == 2
    assert set(usage_json["by_division"]) == {"alpha", "beta"}
    assert set(usage_json["by_repo"]) == {"repo-a", "repo-b"}
    assert set(usage_json["by_run"]) == {"d-a1", "d-b1"}
    assert set(usage_json["by_host"]) == {"claude", "grok"}
    assert set(usage_json["by_model"]) == {"claude-opus-5-5", "grok-4.7-build"}
    assert len(usage_json["outliers"]) == 1
    assert usage_json["outliers"][0]["division"] == "beta"
    assert len(usage_json["sessions"][0]["turns"]) >= 2

    assert cli.main(["usage", "--since", "24h", "--division", "beta"], now=5100.0) == 0
    human = capsys.readouterr().out
    assert "by division:" in human
    assert "low-cache-hit outliers" in human
    assert "grok/grok-4.7-build" in human

    def fake_exec(_argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        return CommandResult(0, "", "")

    repo_a = tmp_path / "repo-a"
    repo_b = tmp_path / "repo-b"
    repo_a.mkdir()
    repo_b.mkdir()
    digest = garden.run_garden(
        garden.GardenOptions(since="24h", repos=(repo_a, repo_b)),
        now=5100.0,
        events_path=tmp_path / "missing-events.jsonl",
        nightly_dir=tmp_path / "missing-nightly",
        exec_fn=fake_exec,
    )
    assert any("cache-efficiency: low hit rate 38.0%" in f for f in digest.findings)
    assert "## Token & cache efficiency" in digest.markdown
    div_dir = paths.state_dir() / "garden" / "divisions"
    beta_md = (div_dir / "beta.md").read_text()
    alpha_md = (div_dir / "alpha.md").read_text()
    assert "## Token & cache efficiency" in beta_md
    assert "38.0%" in beta_md
    assert "## Token & cache efficiency" in alpha_md
    assert "38.0%" not in alpha_md

    monkeypatch.setattr(garden, "default_exec", fake_exec)
    monkeypatch.setattr(garden, "default_repos", lambda _now: (repo_a, repo_b))
    assert (
        cli.main(
            [
                "garden",
                "--since",
                "24h",
                "--json",
            ],
            now=5100.0,
        )
        == 0
    )
    garden_json = json.loads(capsys.readouterr().out)
    assert garden_json["usage"]["totals"]["sessions"] == 2
    assert len(garden_json["usage"]["outliers"]) == 1
    assert any("cache-efficiency:" in f for f in garden_json["findings"])

    assert (
        cli.main(
            [
                "garden",
                "--since",
                "24h",
                "--repos",
                str(repo_b),
            ],
            now=5100.0,
        )
        == 0
    )
    garden_human = capsys.readouterr().out
    assert "usage: 1 session(s)" in garden_human
    assert "cache-efficiency: low hit rate 38.0%" in garden_human
    _ = runs.all_runs()


def test_route_transcript_pointer_and_invalid_cli_args(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    state = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    tfile = tmp_path / "agy_route.jsonl"
    tfile.write_text((FIXTURES / "agy_transcript.jsonl").read_text())
    ptr = paths.state_dir() / "transcripts" / "oversee.path"
    ptr.parent.mkdir(parents=True)
    ptr.write_text(f"{tfile}\n", encoding="utf-8")

    report = token_usage.collect_report(token_usage.UsageQuery(since="all"))
    assert report.totals.sessions == 1
    assert report.by_division["oversee"].buckets.total_input == 49500
    assert report.by_host["agy"].turns == 4

    assert cli.main(["usage", "--since", "bad"]) == 2
    assert "invalid --since" in capsys.readouterr().err
    assert cli.main(["usage", "--min-cache-hit-rate", "1.5"]) == 2
    assert "between 0.0 and 1.0" in capsys.readouterr().err


def test_parse_modern_grok_agent_host_usage_json_and_redirect(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    sid = "83773824-6087-4a20-abb3-d73785a2b0f6"
    host_dir = tmp_path / ".grok" / "agent-host"
    usage = host_dir / "sessions" / sid / "usage.json"
    usage.parent.mkdir(parents=True)
    raw = json.loads((FIXTURES / "grok_usage.json").read_text(encoding="utf-8"))
    _ = usage.write_text(json.dumps(raw, indent=2), encoding="utf-8")
    tpath = host_dir / "projects" / "w" / "agent-transcripts" / sid / f"{sid}.jsonl"
    sub = tpath.parent / "subagents" / "sub-1" / "sub-1.jsonl"
    for p in (tpath, sub):
        p.parent.mkdir(parents=True, exist_ok=True)
        _ = p.write_text('{"role":"user","message":{"content":[]}}\n', encoding="utf-8")
    for p in (
        token_usage.parse_transcript(usage),
        token_usage.parse_transcript(tpath, host="claude"),
    ):
        c = p.cumulative
        assert (p.host, p.model, p.turn_count, p.model_calls) == (
            "grok",
            "grok-4.7",
            2,
            5,
        )
        assert (c.total_input, c.cache_read, c.output, c.reasoning) == (
            40000,
            32000,
            700,
            200,
        )
    assert token_usage.parse_transcript(sub, host="claude").turn_count == 0
    summary = tmp_path / "summary.json"
    sraw = '{"sessionId":"s2","updatedAt":"2026-12-14T18:00:00Z","session":{"primaryModelId":"grok-4.7","inputTokens":5000,"cachedReadTokens":3000,"outputTokens":100,"modelCalls":2},"turns":[]}\n'
    _ = summary.write_text(sraw, encoding="utf-8")
    fb = token_usage.parse_transcript(summary)
    assert (fb.host, fb.model, fb.turn_count, fb.cumulative.total_input) == (
        "grok",
        "grok-4.7",
        1,
        5000,
    )
    cap = token_usage.HookCapture(
        "claude",
        "SessionStart",
        {"AGENT_OPS_DIVISION": "oversee"},
        {"transcript_path": str(tpath)},
        session_id=sid,
        now=1_800_000_000.0,
    )
    _ = token_usage.record_hook_transcript(cap)
    args = ["usage", "--since", "all", "--host", "grok", "--json"]
    assert cli.main(args, now=1_800_000_010.0) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["by_host"]["grok"]["total_input"] == 40000
    assert out["by_model"]["grok-4.7"]["turns"] == 2
