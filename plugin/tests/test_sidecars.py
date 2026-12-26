"""Tests for upstream repo sidecars in config, dispatch, and garden."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import dispatch_worker, garden_report, sidecars
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence


def test_parse_and_resolve_sidecar_explicit_and_default(
    tmp_path: Path, monkeypatch: object
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))  # type: ignore[attr-defined]
    herdr = tmp_path / "herdr"
    patches = tmp_path / "herdr-patches"
    qs = tmp_path / "quickshell"
    herdr.mkdir()
    qs.mkdir()
    parsed = sidecars.parse_sidecars(
        {
            "herdr": {"repo": str(herdr), "dir": str(patches)},
            "quickshell": {"repo": str(qs)},
        }
    )
    hit_h = sidecars.resolve_sidecar(herdr, parsed)
    assert hit_h is not None
    assert hit_h.dir == patches
    hit_q = sidecars.resolve_sidecar(qs, parsed)
    assert hit_q is not None
    assert hit_q.dir == tmp_path / "state" / "agent-ops" / "sidecars" / "quickshell"


def test_dispatch_injects_sidecar_and_garden_skips_upstream_repo(
    tmp_path: Path, monkeypatch: object
) -> None:
    cfg_dir = tmp_path / "config" / "agent-ops"
    cfg_dir.mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))  # type: ignore[attr-defined]
    repo = tmp_path / "herdr"
    (repo / ".git").mkdir(parents=True)
    patches = tmp_path / "herdr-patches"
    _ = (cfg_dir / "config.toml").write_text(
        f'[sidecars.herdr]\nrepo = "{repo}"\ndir = "{patches}"\n',
        encoding="utf-8",
    )

    calls: list[list[str]] = []

    def fake_herdr(args: Sequence[str]) -> CommandResult:
        calls.append(list(args))
        head = tuple(args[:2])
        if head == ("workspace", "list"):
            return CommandResult(0, json.dumps({"result": {"workspaces": []}}), "")
        if head == ("workspace", "create"):
            return CommandResult(
                0,
                json.dumps(
                    {
                        "result": {
                            "root_pane": {"workspace_id": "wAO", "pane_id": "wAO:p1"}
                        }
                    }
                ),
                "",
            )
        if head == ("agent", "read"):
            return CommandResult(0, "───\n> \n───\n", "")
        if head == ("agent", "get"):
            return CommandResult(
                0, json.dumps({"result": {"agent": {"agent_status": "working"}}}), ""
            )
        return CommandResult(0, json.dumps({"result": {}}), "")

    res = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(
            repo=str(repo), task="Check patch", scope="existing-module-fix"
        ),
        runner=fake_herdr,
    )
    assert res.error == ""
    ws_create = next(c for c in calls if c[:2] == ["workspace", "create"])
    assert f"AGENT_OPS_SIDECAR={patches}" in ws_create
    prompt = next(c for c in calls if c[:2] == ["agent", "prompt"])
    assert prompt[3].startswith("Read ")
    assert prompt[3].endswith(" and follow it.")
    prompt_file = Path(prompt[3].removeprefix("Read ").removesuffix(" and follow it."))
    assert str(patches) in prompt_file.read_text(encoding="utf-8")

    (patches / ".git").mkdir(parents=True)
    scanned: list[Path] = []
    found = list(
        garden_report.scan_grouped(
            (repo, patches), {}, lambda r: scanned.append(r) or [f"{r.name}: checked"]
        )
    )
    assert scanned == [patches.resolve()]
    expected_route = (patches.resolve(), {"herdr", "herdr-patches"}, "herdr")
    assert found == [(*expected_route, ["herdr-patches: checked"])]


def test_require_orchestrator_allow_chat_opt_in() -> None:
    chat = {
        "AGENT_OPS_CHAT_SUBJECT": "oversee",
        "AGENT_OPS_DISPATCH_ID": "d-chat",
        "AGENT_OPS_MODE": "investigate",
    }
    worker = {"AGENT_OPS_DISPATCH_ID": "d-work", "AGENT_OPS_MODE": "build"}
    unit = {**chat, "AGENT_RUNS_UNIT": "u1"}
    assert sidecars.is_chat_session(chat) is True
    assert sidecars.is_chat_session(worker) is False
    assert sidecars.is_chat_session(unit) is False
    assert sidecars.is_chat_session({"AGENT_OPS_CHAT_SUBJECT": "   "}) is False
    assert "owner chat sessions cannot run" in (
        sidecars.require_orchestrator(chat) or ""
    )
    assert sidecars.require_orchestrator(chat, allow_chat=True) is None
    assert "worker sessions cannot run" in (
        sidecars.require_orchestrator(worker, allow_chat=True) or ""
    )
    assert sidecars.require_orchestrator(unit, allow_chat=True) is not None
    assert sidecars.require_orchestrator({"AGENT_OPS_MODE": "build"}, allow_chat=True)
    assert sidecars.require_orchestrator({"AGENT_OPS_MODE": "oversee"}) is None
