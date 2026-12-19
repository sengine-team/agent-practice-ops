from __future__ import annotations

import json
import os
import shutil
import stat
from typing import TYPE_CHECKING

import pytest
from agent_ops import briefs, cli, dispatch, garden, handoffs, message_receipts, wake
from agent_ops.declare import Run
from agent_ops.garden_report import GardenOptions
from agent_ops.message import DeliveryRequest, FailureSpec, failure
from agent_ops.message_composer import owner_division
from agent_ops.message_delivery import SendOptions, _store_result, send
from agent_ops.message_stale import check_stale

if TYPE_CHECKING:
    from pathlib import Path

SUBJECT = "four word subject here"
BODY = "please continue the assigned worker task"
QUEUED = f"\u276f {SUBJECT}\n\n{BODY}\n  Queued · ctrl+enter to send now"
WORKER = "worker-1"
PANE = "w1:p2"
HERDR = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
log = Path(os.environ["FAKE_LOG"])
args = sys.argv[1:]
with (log / "herdr.jsonl").open("a", encoding="utf-8") as handle:
    handle.write(json.dumps({"argv": args}) + "\\n")
if args[:2] == ["agent", "list"]:
    sys.stdout.write((log / "agents.json").read_text(encoding="utf-8")); raise SystemExit(0)
if args[:2] == ["agent", "get"]:
    sys.stdout.write((log / "agent.json").read_text(encoding="utf-8")); raise SystemExit(0)
if args == ["--machine", "remote", "pane", "list"] and os.environ.get("FAKE_PANE_LIST") == "ok":
    print('{"result":{"panes":[]}}'); raise SystemExit(0)
if args[:2] == ["agent", "prompt"]:
    raise SystemExit(0)
if args[:2] == ["agent", "read"]:
    if os.environ.get("FAKE_READ_OK") != "1":
        raise SystemExit(1)
    sys.stdout.write((log / "screen.txt").read_text(encoding="utf-8")); raise SystemExit(0)
raise SystemExit(1)
"""


def install_herdr(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    agent: dict[str, object],
    *,
    screen: str = "",
    read_ok: bool = False,
) -> Path:
    bindir = tmp_path / "fake-bin"
    bindir.mkdir()
    logdir = tmp_path / "fake-log"
    logdir.mkdir()
    _ = (logdir / "agents.json").write_text(json.dumps({"result": {"agents": [agent]}}))
    _ = (logdir / "agent.json").write_text(json.dumps({"result": {"agent": agent}}))
    _ = (logdir / "screen.txt").write_text(screen)
    path = bindir / "herdr"
    _ = path.write_text(HERDR)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("FAKE_LOG", str(logdir))
    monkeypatch.setenv("FAKE_READ_OK", "1" if read_ok else "0")
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}")
    real_which = shutil.which
    monkeypatch.setattr(
        "shutil.which", lambda name: None if name == "collie" else real_which(name)
    )
    return logdir


def worker(*, status: str, ready: bool, focused: bool = False) -> dict[str, object]:
    return {
        "name": WORKER,
        "pane_id": PANE,
        "agent_status": status,
        "interactive_ready": ready,
        "focused": focused,
    }


def oversee() -> dict[str, object]:
    return {
        "name": "oversee",
        "pane_id": "wOV:p1",
        "agent_status": "working",
        "interactive_ready": False,
        "focused": False,
    }


def logged(logdir: Path) -> list[list[object]]:
    path = logdir / "herdr.jsonl"
    if not path.exists():
        return []
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    return [row["argv"] for row in rows if isinstance(row.get("argv"), list)]


def run_cli(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = cli.main(list(args))
    out, err = capsys.readouterr()
    return code, out, err


def prompted(logdir: Path) -> bool:
    return any(call[:2] == ["agent", "prompt"] for call in logged(logdir))


def test_timeout_defaults_and_host_override(tmp_path: Path) -> None:
    missing = tmp_path / "missing.toml"
    assert message_receipts.timeout_minutes(0, missing) == 10
    host = tmp_path / "host.toml"
    _ = host.write_text("[message]\ntimeout_minutes = 3\n", encoding="utf-8")
    assert message_receipts.timeout_minutes(0, host) == 3
    bad = tmp_path / "bad.toml"
    _ = bad.write_text("[message\n", encoding="utf-8")
    assert message_receipts.timeout_minutes(0, bad) == 10
    _ = bad.write_bytes(b"\xff")
    assert message_receipts.timeout_minutes(0, bad) == 10


@pytest.mark.parametrize(
    ("agent", "screen", "read_ok", "needle"),
    [
        (
            worker(status="working", ready=False),
            "",
            False,
            "held until the pane is idle",
        ),
        (worker(status="drafting", ready=False), "", False, "drafting"),
        (worker(status="idle", ready=True, focused=True), "", False, "focused"),
        (
            worker(status="idle", ready=True),
            "history\n\u276f draft reply\n",
            True,
            "draft",
        ),
        (worker(status="idle", ready=True), "\u276f\n> quoted draft\n", True, "draft"),
        (worker(status="idle", ready=True), "", False, "could not be read"),
        (worker(status="idle", ready=True), "no composer here\n", True, "draft"),
        (worker(status="blocked", ready=False), "", False, "blocked"),
    ],
)
def test_idle_only_holds_unsafe_panes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    agent: dict[str, object],
    screen: str,
    read_ok: bool,
    needle: str,
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    logdir = install_herdr(tmp_path, monkeypatch, agent, screen=screen, read_ok=read_ok)
    result = send(DeliveryRequest(WORKER, SUBJECT, BODY))
    assert result.receipt_state == "held"
    assert needle in result.result.detail
    assert prompted(logdir) is False


def test_idle_cli_records_held_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    _ = install_herdr(tmp_path, monkeypatch, worker(status="working", ready=False))
    args = ("message", f"member/{PANE}", "--subject", SUBJECT, "--body", BODY, "--json")
    code, out, _err = run_cli(capsys, *args)
    payload = json.loads(out)
    assert code == 1
    assert payload["receipt_state"] == "held"
    missing = send(DeliveryRequest("no-such", SUBJECT, BODY))
    assert missing.receipt_state == "held"


def test_idle_pane_delivers_and_marks_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    idle = worker(status="idle", ready=True)
    logdir = install_herdr(
        tmp_path, monkeypatch, idle, screen="\u276f \n" + ("─" * 12), read_ok=True
    )
    cli_args = ("message", WORKER, "--subject", SUBJECT, "--body", BODY)
    code, out, _err = run_cli(capsys, *cli_args, "--timeout-minutes", "4", "--json")
    payload = json.loads(out)
    assert code == 0
    assert payload["receipt_state"] == "delivered"
    assert prompted(logdir) is True


def test_force_prompts_working_pane_even_with_collie(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    busy = worker(status="working", ready=False)
    logdir = install_herdr(tmp_path, monkeypatch, busy, screen="\u276f ", read_ok=True)
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/collie")
    result = send(DeliveryRequest(WORKER, SUBJECT, BODY), SendOptions(delivery="force"))
    assert result.receipt_state == "delivered"
    assert prompted(logdir) is True


@pytest.mark.parametrize(
    "screen",
    [
        f"\u276f {SUBJECT}\n\n{BODY}",
        "\u276f leftover draft",
        "no composer",
        QUEUED,
        QUEUED.replace(BODY, "other"),
        f"{QUEUED}\n──────\n\u276f ",
    ],
)
def test_force_holds_when_composer_stays_nonempty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, screen: str
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    busy = worker(status="working", ready=False)
    logdir = install_herdr(tmp_path, monkeypatch, busy, screen=screen, read_ok=True)
    result = send(DeliveryRequest(WORKER, SUBJECT, BODY), SendOptions(delivery="force"))
    if screen == QUEUED or screen.endswith("\n\u276f "):
        assert result.receipt_state == "delivered"
        assert prompted(logdir)
        return
    assert result.result.retryable is True
    assert result.receipt_state == "held"
    before = sum(call[:2] == ["agent", "prompt"] for call in logged(logdir))
    if "Queued" in screen:
        _ = (logdir / "screen.txt").write_text(QUEUED)
    again = send(
        DeliveryRequest(WORKER, SUBJECT, BODY),
        SendOptions("force", receipt_id=result.receipt_id),
    )
    after = sum(call[:2] == ["agent", "prompt"] for call in logged(logdir))
    assert again.receipt_state == ("delivered" if "Queued" in screen else "held")
    assert (
        after == before
        if screen == "no composer" or "Queued" in screen
        else after == before + 1
    )


@pytest.mark.parametrize("target", ["oversee", "wOV:p1"])
def test_force_oversee_still_uses_inbox_not_pty(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    target: str,
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    logdir = install_herdr(
        tmp_path, monkeypatch, oversee(), screen="\u276f ", read_ok=True
    )
    args = ("message", target, "--subject", SUBJECT, "--body", BODY)
    code, out, _err = run_cli(capsys, *args, "--delivery", "force", "--json")
    payload = json.loads(out)
    assert code == 0
    assert payload["refused_walkytalky"] is True
    assert payload["route"] == "inbox"
    assert payload["receipt_state"] == "delivered"
    assert prompted(logdir) is False
    assert briefs.list_briefs("oversee") == []
    assert handoffs.list_handoffs("oversee", inbox=True)


@pytest.mark.parametrize("inventory", ["ok", "unavailable", "ambiguous", "partial"])
def test_closed_remote_dispatch_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, inventory: str
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("FAKE_PANE_LIST", inventory.replace("partial", "ok"))
    config = message_receipts.host_file()
    config.parent.mkdir(parents=True)
    _ = config.write_text('[[offload]]\nname = "remote"\nherdr_machine = "remote"\n')
    idle = worker(status="idle", ready=True)
    logdir = install_herdr(
        tmp_path, monkeypatch, idle, screen="\u276f \n────────────", read_ok=True
    )
    folder = tmp_path / "agent-ops" / "dispatches"
    folder.mkdir(parents=True)
    record = {
        "dispatch_id": "" if inventory == "partial" else "d-20261214-0419-abcd",
        "agent": WORKER,
        "pane": PANE,
        "division": "agent-practice",
        "machine": "remote",
    }
    _ = (folder / "d-1.json").write_text(json.dumps(record))
    if inventory == "ambiguous":
        record["dispatch_id"] = "d-2"
        _ = (folder / "d-2.json").write_text(json.dumps(record))
    result = send(DeliveryRequest(PANE, SUBJECT, BODY), SendOptions(now=10))
    assert not prompted(logdir)
    if inventory != "ok":
        assert result.receipt_state == "held"
        assert not briefs.list_briefs("agent-practice")
        return
    assert (result.receipt_state, result.result.status) == ("failed", "target-gone")
    assert record["dispatch_id"] in result.result.detail
    again = send(DeliveryRequest(PANE, SUBJECT, "second message"), SendOptions(now=11))
    assert again.result.brief_id == result.result.brief_id
    scan = check_stale(now=3600)
    assert (scan.retried, scan.escalated, scan.findings) == (0, 0, ())
    (notice,) = briefs.list_briefs("agent-practice")
    assert BODY in notice.summary
    assert "second message" in notice.summary
    assert not notice.is_worker_result


@pytest.mark.parametrize("outcome", ["queued", "deferred"])
def test_check_stale_retries_then_escalates_once_per_threshold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: wake.WakeOutcome
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    if outcome != "queued":
        res = wake.WakeResult(outcome, "oversee", detail="cutover hold")
        monkeypatch.setattr(wake, "wake_agent", lambda *_a, **_k: res)
    _ = install_herdr(tmp_path, monkeypatch, worker(status="working", ready=False))
    req = DeliveryRequest(WORKER, SUBJECT, BODY)
    held = send(req, SendOptions(timeout_minutes=1, now=100.0))
    pending = message_receipts.load_receipt(held.receipt_id)
    assert pending is not None
    _ = message_receipts.update_receipt(
        pending, message_receipts.ReceiptUpdate(state="pending")
    )
    folder = tmp_path / "state" / "agent-ops" / "dispatches"
    folder.mkdir(parents=True)
    old = {"agent": WORKER, "pane": PANE, "division": "oversee"}
    record = {"agent": WORKER, "pane": PANE, "division": "agent-practice"}
    _ = (folder / "d-1.json").write_text(json.dumps(old), encoding="utf-8")
    _ = (folder / "d-2.json").write_text(json.dumps(record), encoding="utf-8")
    assert check_stale(now=100.0).retried == 1
    for step in ("retried", "leader", "owner"):
        assert check_stale(now=161.0).escalated == 1
        receipt = message_receipts.load_receipt(held.receipt_id)
        assert receipt is not None
        assert receipt.escalation_state == step
        assert receipt.division == "agent-practice"
    assert owner_division(f"ap:ao/{PANE}#live") == "agent-practice"
    assert any(
        item.severity == "blocker" for item in briefs.list_briefs("agent-practice")
    )
    assert bool(handoffs.list_handoffs("oversee", inbox=True)) == (outcome == "queued")
    assert check_stale(now=161.0).findings == ()


def test_tick_and_timeout_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import garden_providers, garden_repos
    from agent_ops.projects_root import PROJECTS_ROOT_ENV

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    # Garden intake must not scan the owner's configured repos: that ran sprawl
    # and docs checks over real repos and blew the timeout under host load.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv(PROJECTS_ROOT_ENV, str(tmp_path / "projects"))
    scanned: list[Path] = []

    def no_scan(repo: Path, *_args: object, **_kw: object) -> garden_repos.RepoScan:
        scanned.append(repo)
        raise AssertionError(f"garden scanned {repo}")

    monkeypatch.setattr(garden_repos, "scan_repo", no_scan)
    # Provider drift is not under test; its ~45 host-tool subprocesses made this
    # test take minutes under load.
    monkeypatch.setattr(garden_providers, "scan_providers", lambda _run: [])
    _ = install_herdr(tmp_path, monkeypatch, worker(status="working", ready=False))
    held = send(
        DeliveryRequest(WORKER, SUBJECT, BODY), SendOptions(timeout_minutes=1, now=50.0)
    )
    assert check_stale(now=109.0, escalate=False).findings == ()
    assert check_stale(now=110.0, escalate=False).findings
    run = Run("r-stale", "work", 1.0, 200.0, 0.0, 1, units_repo=str(tmp_path))
    opts = dispatch.TickOptions(dry_run=True)
    assert "message: stale" in dispatch.tick_summary(run, 111.0, opts)
    _ = dispatch.tick(
        tmp_path, "missing-run", 111.0, dispatch.TickOptions(dry_run=True)
    )
    from agent_ops import clean_wait, cli_parallel

    _ = garden.run_garden(GardenOptions(dry_run=True), now=111.0)
    _ = garden.run_garden(GardenOptions(), now=111.0)
    _ = clean_wait.stale_report(tmp_path / "state" / "agent-ops", 111.0)
    _ = dispatch.tick(tmp_path, "missing-run", 111.0)
    assert cli_parallel.cmd_tick("missing-run", False, False, {}, 111.0) == 1
    assert (r := message_receipts.load_receipt(held.receipt_id)) is not None
    assert r.escalation_state == "none"
    assert cli_parallel.cmd_tick("", False, False, {}, 111.0) == 0
    assert (r := message_receipts.load_receipt(held.receipt_id)) is not None
    assert r.escalation_state == "retried"
    _ = garden.run_garden(GardenOptions(), now=111.0)
    _ = clean_wait.stale_report(tmp_path / "state" / "agent-ops", 111.0)
    assert (r := message_receipts.load_receipt(held.receipt_id)) is not None
    assert r.escalation_state == "retried"
    assert cli_parallel.cmd_tick("", False, False, {}, 111.0) == 0
    assert (r := message_receipts.load_receipt(held.receipt_id)) is not None
    assert r.escalation_state == "leader"
    assert scanned == []


def test_failed_receipt_is_stale_and_check_stale_exits_after_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    busy = worker(status="working", ready=False)
    logdir = install_herdr(tmp_path, monkeypatch, busy, screen="\u276f ", read_ok=True)
    held = send(
        DeliveryRequest(WORKER, SUBJECT, BODY), SendOptions(timeout_minutes=1, now=10.0)
    )
    receipt = message_receipts.load_receipt(held.receipt_id)
    failed = message_receipts.update_receipt(
        receipt, message_receipts.ReceiptUpdate(state="failed")
    )
    idle = worker(status="idle", ready=True)
    _ = (logdir / "agents.json").write_text(json.dumps({"result": {"agents": [idle]}}))
    _ = (logdir / "agent.json").write_text(json.dumps({"result": {"agent": idle}}))
    assert check_stale(now=70.0, escalate=False).findings
    assert check_stale(now=70.0).retried == 1
    before = sum(call[:2] == ["agent", "prompt"] for call in logged(logdir))
    opts = SendOptions(timeout_minutes=1, now=10.0, receipt_id=failed.id)
    _ = send(DeliveryRequest(WORKER, SUBJECT, BODY), opts)
    assert sum(call[:2] == ["agent", "prompt"] for call in logged(logdir)) == before
    kept = _store_result(
        message_receipts.load_receipt(failed.id) or failed,
        failure(WORKER, "auto", FailureSpec("late failure")),
        root=None,
    )
    assert kept.state == "delivered"
    assert cli.main(["message", "check-stale"]) == 0
    unread = tmp_path / "state" / "agent-ops" / "messages" / "m-bad.json"
    _ = unread.write_text("{", encoding="utf-8")
    unread.chmod(0)
    assert check_stale(now=70.0, escalate=False).errors
    unread.chmod(0o644)


def test_check_stale_exits_when_scan_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    _ = install_herdr(tmp_path, monkeypatch, worker(status="working", ready=False))
    _ = send(DeliveryRequest(WORKER, SUBJECT, BODY))

    def boom(*_a: object, **_k: object) -> object:
        raise RuntimeError("boom")

    monkeypatch.setattr("agent_ops.message_stale.send", boom)
    code, _out, err = run_cli(capsys, "message", "check-stale")
    assert code == 1
    assert err
    jcode, jout, _jerr = run_cli(capsys, "message", "check-stale", "--json")
    assert jcode == 1
    assert json.loads(jout)["errors"]
