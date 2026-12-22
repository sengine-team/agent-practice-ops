"""Use real compressed bytes without publishing an archive or removing a live file."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from agent_ops import token_usage_loader as loader
from agent_ops import token_usage_refresh
from agent_ops import token_usage_store as store
from agent_ops.token_usage_types import TranscriptBinding


@pytest.mark.skipif(not shutil.which("zstd"), reason="requires zstd")
def test_reuse_then_revalidate_changed_archive(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    source = tmp_path / "rollout-test.jsonl"
    archived = source.with_suffix(".jsonl.zst")
    data = Path(__file__).with_name("transcript_fixtures") / "codex_session.jsonl"
    compressed = subprocess.run(
        ["zstd", "-qc", str(data)], capture_output=True, check=True
    ).stdout
    archived.write_bytes(compressed)
    os.utime(archived, (10, 10))
    binding = TranscriptBinding("codex", str(source), "practice")
    record = loader.record_for_binding(binding, now=20)
    assert record is not None
    store.save_session_record(record, tmp_path)
    reads = []
    parse = token_usage_refresh.parse_transcript

    def tracked(path, **kw):
        reads.append(path)
        return parse(path, **kw)

    monkeypatch.setattr(token_usage_refresh, "parse_transcript", tracked)
    first = loader.load_session_records(None, state_dir=tmp_path)
    assert loader.load_session_records(None, state_dir=tmp_path) == first
    assert reads == [source]
    replacement = tmp_path / "bad.zst"
    replacement.write_bytes(bytes(len(compressed)))
    os.utime(replacement, (10, 10))
    replacement.replace(archived)
    with pytest.raises(OSError, match="Cannot read transcript archive"):
        loader.load_session_records(record.updated_at + 1, state_dir=tmp_path)
    assert reads == [source, source]
