"""Read-only write-scope previews never admit work or suppress normal dispatch."""

from __future__ import annotations

import io
import json
import sys
from typing import TYPE_CHECKING

from agent_ops import cli, dispatch_cli

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_preview_scopes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "agent-ops"
    state.mkdir()
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(state))
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    other = tmp_path / "other"
    (other / ".git").mkdir(parents=True)
    wt = state / "dispatch-worktrees.json"
    queue = state / "dispatch-queue.json"
    _ = wt.write_text(
        json.dumps(
            [
                {
                    "repo": str(repo),
                    "dispatch_id": "d-one",
                    "status": "active",
                    "write_paths": ["first"],
                    "plan_links": [["plan.md", "x"]],
                }
            ]
        )
    )
    _ = queue.write_text(
        json.dumps(
            {
                "queue": [
                    {
                        "id": "d-two",
                        "repo": str(repo),
                        "mode": "build",
                        "task": "queued",
                        "queued_at": 1,
                        "write_paths": ["second"],
                    }
                ]
            }
        )
    )
    original = wt.read_bytes(), queue.read_bytes()
    rows = [
        [str(repo), "one", "--write-path", path]
        for path in ("first", "second", "a", "a/b", "free", "next")
    ]
    rows[-1].extend(["--plan", "plan.md", "--unit", "x"])
    rows.append([str(other), "another", "--write-path", "first"])
    calls: list[object] = []

    def submit(row: object) -> tuple[int, str, str]:
        calls.append(row)
        return 0, '{"status":"launched"}\n', ""

    monkeypatch.setattr(dispatch_cli, "_dispatch_one", submit)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(rows)))
    assert cli.main(["dispatch-batch", "--preview"]) == 0
    assert not calls
    preview = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [r["scope"] for r in preview] == ["overlap"] * 4 + [
        "independent",
        "overlap",
        "independent",
    ]
    assert "active d-one" in preview[0]["conflicts"][0]
    assert "queued d-two" in preview[1]["conflicts"][0]
    assert "batch[3]" in preview[2]["conflicts"][0]
    assert "plan.md#x" in preview[5]["conflicts"][0]
    assert original == (wt.read_bytes(), queue.read_bytes())
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(rows[:2])))
    assert dispatch_cli.cmd_batch() == 0
    assert len(calls) == 2
    assert "active d-one" in capsys.readouterr().err
    _ = queue.write_text("{bad")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(rows[:1])))
    assert dispatch_cli.cmd_batch(preview=True) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["scope"] == "overlap"
    assert report["unresolved"]
    assert queue.read_text() == "{bad"
