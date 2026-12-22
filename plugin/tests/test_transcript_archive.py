"""Cold transcript publication and archive-aware reader parity."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from agent_ops import cli, paths
from agent_ops import transcript_archive as archives
from agent_ops.context_usage import read_context_tokens
from agent_ops.dashboard_index import DashboardIndex
from agent_ops.dashboard_index_live import UsageCollector
from agent_ops.garden_determinism_io import read_bounded_lines
from agent_ops.token_usage import parse_transcript

NOW = 1_800_000_000
STAMP = NOW - 100_000
ZSTD = shutil.which("zstd")
apply_only = pytest.mark.skipif(
    sys.platform != "linux" or ZSTD is None, reason="requires Linux leases and zstd"
)


def _cold(
    tmp_path: Path, data: bytes = b'{"unchanged":true}\r\n\xff'
) -> archives.ColdTranscript:
    path = tmp_path / "rollout-session.jsonl"
    _ = path.write_bytes(data)
    os.utime(path, (STAMP, STAMP))
    return archives.ColdTranscript(path, tmp_path, STAMP, NOW)


def _store_archive(path: Path, *, trailing: bytes = b"") -> Path:
    assert ZSTD is not None
    target = path.with_suffix(".jsonl.zst")
    encoded = subprocess.run(
        [ZSTD, "-q", "-c", str(path)], check=True, capture_output=True
    ).stdout
    _ = target.write_bytes(encoded + trailing)
    return target


def _configure_offline_root(root: Path) -> None:
    config = paths.config_file()
    config.parent.mkdir(parents=True)
    _ = config.write_text(
        f"[transcript_archive]\noffline_roots = [{json.dumps(str(root))}]\n",
        encoding="utf-8",
    )


@apply_only
def test_cli_preview_then_lossless_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    candidate = _cold(tmp_path)
    original = candidate.path.read_bytes()
    target = candidate.path.with_suffix(".jsonl.zst")
    args = ["transcript-archive", str(candidate.path), "--cold-days", "1"]
    assert cli.main([*args, "--apply"], now=NOW) == 1
    _configure_offline_root(tmp_path)
    assert cli.main([*args, "--apply"], now=NOW) == 1
    _write(
        paths.state_dir() / "usage/completions.jsonl",
        {
            "transcript_path": str(candidate.path),
            "updated_at": STAMP,
            "completed": True,
            "completed_kind": "dispatch",
        },
    )

    assert cli.main(args, now=NOW) == 0
    assert set(tmp_path.glob("*jsonl*")) == {candidate.path}
    assert cli.main([*args, "--apply"], now=NOW) == 0
    assert set(tmp_path.glob("*jsonl*")) == {target}
    assert target.stat().st_mode & 0o777 == 0o600
    assert target.stat().st_mtime == STAMP
    with archives.read_archive(target) as content:
        assert content.read() == original
    assert archives.read_text(candidate.path) == original.decode(
        "utf-8", errors="replace"
    )


@apply_only
def test_active_writer_and_links_are_rejected(tmp_path: Path) -> None:
    candidate = _cold(tmp_path)
    with (
        candidate.path.open("ab"),
        pytest.raises(OSError, match="exclude transcript writers"),
    ):
        archives.archive(candidate)
    link = tmp_path / "link.jsonl"
    _ = link.hardlink_to(candidate.path)
    with pytest.raises(ValueError, match="without links"):
        archives.archive(candidate)
    link.unlink()
    _ = link.symlink_to(candidate.path)
    with pytest.raises(ValueError, match="without links"):
        archives.preview(archives.ColdTranscript(link, tmp_path, STAMP, NOW))
    assert candidate.path.is_file()
    assert not candidate.path.with_suffix(".jsonl.zst").exists()


def test_preview_requires_end_after_last_write_and_age(tmp_path: Path) -> None:
    candidate = _cold(tmp_path.resolve())
    with pytest.raises(ValueError, match="cold session end"):
        archives.preview(
            archives.ColdTranscript(candidate.path, tmp_path, STAMP - 1, NOW)
        )
    with pytest.raises(ValueError, match="cold session end"):
        archives.preview(
            archives.ColdTranscript(candidate.path, tmp_path, STAMP, STAMP - 1)
        )


@apply_only
def test_resume_after_interrupted_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    candidate = _cold(tmp_path)
    original_sync = os.fsync

    def fail_directory_sync(fd: int) -> None:
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError("interrupted after publication")
        original_sync(fd)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", fail_directory_sync)
        with pytest.raises(OSError, match="interrupted"):
            archives.archive(candidate)
    target = candidate.path.with_suffix(".jsonl.zst")
    inode = target.stat().st_ino
    assert archives.resolve_source(target) == candidate.path
    archives.archive(candidate)
    assert not candidate.path.exists()
    assert target.stat().st_ino == inode


@apply_only
def test_verification_refuses_wrong_existing_sibling_and_changed_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    candidate = _cold(tmp_path, b"source\n")
    other = tmp_path / "other.jsonl"
    _ = other.write_bytes(b"wrong!\n")
    target = _store_archive(other).rename(candidate.path.with_suffix(".jsonl.zst"))
    target.chmod(0o600)
    os.utime(target, (STAMP, STAMP))
    with pytest.raises(ValueError, match="SHA-256"):
        archives.archive(candidate)
    assert candidate.path.read_bytes() == b"source\n"
    target.unlink()
    original_sync = os.fsync

    def modify_name_after_publish(fd: int) -> None:
        original_sync(fd)
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            _ = candidate.path.rename(other)
            _ = candidate.path.write_bytes(b"new original\n")

    monkeypatch.setattr(os, "fsync", modify_name_after_publish)
    with pytest.raises(OSError, match="changed during publication"):
        archives.archive(candidate)
    assert candidate.path.read_bytes() == b"new original\n"
    assert other.read_bytes() == b"source\n"


def test_missing_zstd_leaves_original(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    candidate = _cold(tmp_path)
    monkeypatch.setattr(shutil, "which", lambda _: None)
    with pytest.raises(FileNotFoundError, match="zstd"):
        archives.archive(candidate)
    assert set(tmp_path.glob("*jsonl*")) == {candidate.path}


def _write(path: Path, *records: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(
        "".join(json.dumps(record) + "\n" for record in records), encoding="utf-8"
    )
    os.utime(path, (STAMP, STAMP))


def _dashboard_sources(root: Path) -> tuple[Path, Path, Path]:
    codex = root / "rollout-codex.jsonl"
    _write(
        codex,
        {
            "type": "token_usage_record",
            "timestamp": STAMP,
            "payload": {
                "model": "gpt-test",
                "turn_id": "c1",
                "usage": {"input_tokens": 150_000, "output_tokens": 3},
            },
        },
        {
            "timestamp": STAMP,
            "payload": {"type": "function_call", "name": "shell", "call_id": "c"},
        },
    )
    grok = root / ".grok" / "agent-host"
    usage = grok / "sessions/g1/usage.json"
    _write(
        usage,
        {
            "sessionId": "g1",
            "updatedAt": STAMP,
            "turns": [],
            "session": {"inputTokens": 20, "outputTokens": 4, "modelCalls": 1},
        },
    )
    activity = grok / "projects/p/agent-transcripts/g1/g1.jsonl"
    _write(grok / "projects/README", "Project entries may include regular files")
    _write(
        activity,
        {
            "timestamp": STAMP,
            "params": {
                "update": {
                    "sessionUpdate": "tool_call",
                    "title": "Read",
                    "toolCallId": "g-tool",
                }
            },
        },
    )
    return codex, usage, activity


@apply_only
def test_archive_refresh_and_empty_db_rebuild_match_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    _configure_offline_root(tmp_path)
    codex, usage, activity = _dashboard_sources(tmp_path)
    _write(
        paths.state_dir() / "usage/completions.jsonl",
        {
            "host": "grok",
            "session_id": "g1",
            "transcript_path": str(usage),
            "updated_at": STAMP,
            "completed": True,
            "completed_kind": "dispatch",
        },
    )
    unrelated = activity.parent.with_name("g2") / "g2.jsonl"
    _write(unrelated, {"timestamp": STAMP})
    args = ["transcript-archive", "--cold-days", "1", "--apply"]
    assert cli.main([*args, str(unrelated)], now=NOW) == 1
    assert "no recorded Agent Ops completion" in capsys.readouterr().err
    assert unrelated.is_file()
    for host, source in (("codex", codex), ("grok", usage)):
        _write(
            tmp_path / f"usage/bindings/{host}.json",
            {
                "host": host,
                "transcript_path": str(source),
                "division": "practice",
                "updated_at": STAMP,
                "session_id": host,
            },
        )
    _ = (tmp_path / "transcripts").mkdir()
    _ = (tmp_path / "transcripts/route.path").write_text(str(codex), encoding="utf-8")
    groups = ("context", "model", "tool", "role")
    baseline_text = usage.read_bytes()
    with DashboardIndex(tmp_path / "live.db") as index:
        live = UsageCollector(index, tmp_path)
        live.refresh(NOW)
        source_ids = index.source_ids()
        baseline = {
            group: live.read({"group": group, "window": "7d"}, NOW) for group in groups
        }
        assert len(source_ids) == 2
        assert baseline["context"]["top_sessions"]
        assert len(baseline["tool"]["items"]) == 2
        before = parse_transcript(codex)
        assert read_context_tokens("route", state_dir=tmp_path) == 150_000

        archives.archive(archives.ColdTranscript(codex, tmp_path, STAMP, NOW))
        assert cli.main([*args, str(activity)], now=NOW) == 0
        assert not activity.exists()
        assert archives.grok_activity_path(usage) == activity
        assert usage.read_bytes() == baseline_text
        assert parse_transcript(codex.with_suffix(".jsonl.zst")) == before
        assert read_context_tokens("route", state_dir=tmp_path) == 150_000

        live.refresh(NOW)
        assert index.source_ids() == source_ids
        for group in groups:
            assert live.read({"group": group, "window": "7d"}, NOW) == baseline[group]

        with DashboardIndex(tmp_path / "rebuilt.db") as rebuilt_index:
            rebuilt = UsageCollector(rebuilt_index, tmp_path)
            rebuilt.refresh(NOW)
            assert rebuilt_index.source_ids() == source_ids
            for group in groups:
                assert (
                    rebuilt.read({"group": group, "window": "7d"}, NOW)
                    == baseline[group]
                )

        # zstd emits the verified frame before it rejects trailing bytes.
        corrupt = activity.with_suffix(".jsonl.zst")
        with corrupt.open("ab") as handle:
            _ = handle.write(b"not a zstd frame")
        (tmp_path / "usage/bindings/codex.json").unlink()
        (tmp_path / "transcripts/route.path").unlink()
        with pytest.raises(OSError, match="Cannot read transcript archive"):
            live.refresh(NOW)
        assert index.source_ids() == source_ids
        assert live.read({"group": "tool", "window": "7d"}, NOW) == baseline["tool"]


@apply_only
def test_refresh_during_archive_publication_preserves_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    codex, _, _ = _dashboard_sources(tmp_path)
    _write(
        tmp_path / "usage/bindings/codex.json",
        {
            "host": "codex",
            "transcript_path": str(codex),
            "division": "practice",
            "updated_at": STAMP,
            "session_id": "codex",
        },
    )
    is_file = Path.is_file
    published = False

    def publish_after_live_probe(path: Path) -> bool:
        nonlocal published
        exists = is_file(path)
        if path == codex and exists and not published:
            published = True
            archives.archive(archives.ColdTranscript(codex, tmp_path, STAMP, NOW))
        return exists

    with DashboardIndex(tmp_path / "usage.db") as index:
        collector = UsageCollector(index, tmp_path)
        collector.refresh(NOW)
        source_ids = index.source_ids()
        assert len(source_ids) == 1
        filters = {"group": "tool", "window": "7d"}
        baseline = collector.read(filters, NOW)
        assert baseline["items"]

        monkeypatch.setattr(Path, "is_file", publish_after_live_probe)
        collector.refresh(NOW)

        assert published
        assert index.source_ids() == source_ids
        assert collector.read(filters, NOW) == baseline


@pytest.mark.skipif(ZSTD is None, reason="requires zstd")
@pytest.mark.parametrize("size", [5, 5000, 45000])
def test_archive_audit_head_tail_and_gap_match_live(tmp_path: Path, size: int) -> None:
    candidate = _cold(tmp_path, b'{"record":"' + b"x" * 40 + b'"}\n')
    row = candidate.path.read_bytes()
    _ = candidate.path.write_bytes(row * size)
    expected = read_bounded_lines(candidate.path)
    _ = _store_archive(candidate.path)
    candidate.path.unlink()
    assert read_bounded_lines(candidate.path) == expected
