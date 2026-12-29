from __future__ import annotations

import json
import os
import shutil
import stat
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    cli,
    dispatch,
    garden,
    handoffs,
    message_hold,
    message_idle,
    message_receipts,
    wake,
)
from agent_ops.declare import Run
from agent_ops.garden_report import GardenOptions
from agent_ops.message import DeliveryRequest, FailureSpec, failure
from agent_ops.message_composer import owner_division
from agent_ops.message_delivery import SendOptions, _store_result, send
from agent_ops.message_stale import check_stale, deliver_held, finding
from agent_ops.paths import state_dir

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
    agent: dict[str, object] | None = None,
    *,
    screen: str = "",
    read_ok: bool = False,
) -> Path:
    if agent is None:
        agent = worker(status="working", ready=False)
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


def worker(
    *, status: str = "idle", ready: bool = True, focused: bool = False
) -> dict[str, object]:
    return {
        "name": WORKER,
        "pane_id": PANE,
        "agent_status": status,
        "interactive_ready": ready,
        "focused": focused,
    }


def oversee() -> dict[str, object]:
    return dict(worker(status="working", ready=False), name="oversee", pane_id="wOV:p1")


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


def prompt_count(logdir: Path) -> int:
    return sum(call[:2] == ["agent", "prompt"] for call in logged(logdir))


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
        (worker(focused=True), "", False, "focused"),
        (worker(), "history\n\u276f draft reply\n", True, "draft"),
        (worker(), "\u276f\n> quoted draft\n", True, "draft"),
        (worker(), "", False, "could not be read"),
        (worker(), "no composer here\n", True, "draft"),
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
    logdir = install_herdr(tmp_path, monkeypatch, agent, screen=screen, read_ok=read_ok)
    result = send(DeliveryRequest(WORKER, SUBJECT, BODY))
    assert result.receipt_state == "held"
    assert needle in result.result.detail
    assert prompt_count(logdir) == 0


def test_idle_cli_records_held_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _ = install_herdr(tmp_path, monkeypatch)
    args = ("message", f"member/{PANE}", "--subject", SUBJECT, "--body", BODY, "--json")
    code, out, err = run_cli(capsys, *args)
    payload = json.loads(out)
    assert (code, err, payload["receipt_state"]) == (0, "", "held")
    plain_code, plain_out, plain_err = run_cli(
        capsys, "message", f"member/{PANE}", "--subject", SUBJECT, "--body", BODY
    )
    assert (plain_code, plain_err) == (0, "")
    assert "held until the pane is idle" in plain_out
    missing_code, missing_out, missing_err = run_cli(
        capsys, "message", "no-such", "--subject", SUBJECT, "--body", BODY
    )
    assert (missing_code, missing_out) == (1, "")
    assert "could not be resolved" in missing_err
    missing_json_code, missing_json_out, _ = run_cli(
        capsys, "message", "no-such", "--subject", SUBJECT, "--body", BODY, "--json"
    )
    assert (missing_json_code, json.loads(missing_json_out)["receipt_state"]) == (
        1,
        "held",
    )
    forced_code, _forced_out, forced_err = run_cli(
        capsys,
        "message",
        "no-such",
        "--subject",
        SUBJECT,
        "--body",
        BODY,
        "--delivery",
        "force",
    )
    assert forced_code == 1
    assert "no Herdr agent matched" in forced_err


def test_idle_pane_delivers_and_marks_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    logdir = install_herdr(
        tmp_path, monkeypatch, worker(), screen="\u276f \n" + ("─" * 12), read_ok=True
    )
    cli_args = ("message", WORKER, "--subject", SUBJECT, "--body", BODY)
    code, out, _err = run_cli(capsys, *cli_args, "--timeout-minutes", "4", "--json")
    payload = json.loads(out)
    assert code == 0
    assert payload["receipt_state"] == "delivered"
    assert prompt_count(logdir) > 0


def test_force_prompts_working_pane_even_with_collie(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    logdir = install_herdr(tmp_path, monkeypatch, screen="\u276f ", read_ok=True)
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/collie")
    result = send(DeliveryRequest(WORKER, SUBJECT, BODY), SendOptions(delivery="force"))
    assert result.receipt_state == "delivered"
    assert prompt_count(logdir) > 0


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
    marked = f"{BODY}\n\n  [notice m-composer]"
    shown = screen.replace(BODY, marked) if "Queued" in screen else screen
    logdir = install_herdr(tmp_path, monkeypatch, screen=shown, read_ok=True)
    result = send(
        DeliveryRequest(WORKER, SUBJECT, BODY),
        SendOptions("force", receipt_id="m-composer"),
    )
    if screen == QUEUED or screen.endswith("\n\u276f "):
        assert result.receipt_state == "delivered"
        assert prompt_count(logdir)
        return
    assert result.result.retryable is True
    assert result.receipt_state == "held"
    before = prompt_count(logdir)
    if "Queued" in screen:
        _ = (logdir / "screen.txt").write_text(
            QUEUED.replace(BODY, marked), encoding="utf-8"
        )
    again = send(
        DeliveryRequest(WORKER, SUBJECT, BODY),
        SendOptions("force", receipt_id=result.receipt_id),
    )
    after = prompt_count(logdir)
    assert again.receipt_state == ("delivered" if "Queued" in screen else "held")
    retried = screen != "no composer" and "Queued" not in screen
    assert after == before + int(retried)


@pytest.mark.parametrize("target", ["oversee", "wOV:p1"])
def test_force_oversee_still_uses_inbox_not_pty(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    target: str,
) -> None:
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
    assert prompt_count(logdir) == 0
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
    logdir = install_herdr(
        tmp_path, monkeypatch, worker(), screen="\u276f \n────────────", read_ok=True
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
    assert not prompt_count(logdir)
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
    if outcome != "queued":
        res = wake.WakeResult(outcome, "oversee", detail="cutover hold")
        monkeypatch.setattr(wake, "wake_agent", lambda *_a, **_k: res)
    _ = install_herdr(tmp_path, monkeypatch)
    req = DeliveryRequest(WORKER, SUBJECT, BODY)
    held = send(req, SendOptions(timeout_minutes=1, now=100.0))
    pending = message_receipts.load_receipt(held.receipt_id)
    assert pending is not None
    _ = message_receipts.update_receipt(
        pending, message_receipts.ReceiptUpdate(state="pending")
    )
    folder = state_dir() / "dispatches"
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
    _ = install_herdr(tmp_path, monkeypatch)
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
    _ = clean_wait.stale_report(state_dir(), 111.0)
    _ = dispatch.tick(tmp_path, "missing-run", 111.0)
    assert cli_parallel.cmd_tick("missing-run", False, False, {}, 111.0) == 1
    assert (r := message_receipts.load_receipt(held.receipt_id)) is not None
    assert r.escalation_state == "none"
    assert cli_parallel.cmd_tick("", False, False, {}, 111.0) == 0
    assert (r := message_receipts.load_receipt(held.receipt_id)) is not None
    assert r.escalation_state == "retried"
    _ = garden.run_garden(GardenOptions(), now=111.0)
    _ = clean_wait.stale_report(state_dir(), 111.0)
    assert (r := message_receipts.load_receipt(held.receipt_id)) is not None
    assert r.escalation_state == "retried"
    assert cli_parallel.cmd_tick("", False, False, {}, 111.0) == 0
    assert (r := message_receipts.load_receipt(held.receipt_id)) is not None
    assert r.escalation_state == "leader"
    assert scanned == []


def test_failed_receipt_is_stale_and_check_stale_exits_after_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    logdir = install_herdr(tmp_path, monkeypatch, screen="\u276f ", read_ok=True)
    held = send(
        DeliveryRequest(WORKER, SUBJECT, BODY), SendOptions(timeout_minutes=1, now=10.0)
    )
    receipt = message_receipts.load_receipt(held.receipt_id)
    failed = message_receipts.update_receipt(
        receipt, message_receipts.ReceiptUpdate(state="failed")
    )
    idle = worker()
    _ = (logdir / "agents.json").write_text(json.dumps({"result": {"agents": [idle]}}))
    _ = (logdir / "agent.json").write_text(json.dumps({"result": {"agent": idle}}))
    assert check_stale(now=70.0, escalate=False).findings
    assert check_stale(now=70.0).retried == 1
    before = prompt_count(logdir)
    opts = SendOptions(timeout_minutes=1, now=10.0, receipt_id=failed.id)
    _ = send(DeliveryRequest(WORKER, SUBJECT, BODY), opts)
    assert prompt_count(logdir) == before
    kept = _store_result(
        message_receipts.load_receipt(failed.id) or failed,
        failure(WORKER, "auto", FailureSpec("late failure")),
        root=None,
    )
    assert kept.state == "delivered"
    assert cli.main(["message", "check-stale"]) == 0
    unread = state_dir() / "messages" / "m-bad.json"
    _ = unread.write_text("{", encoding="utf-8")
    unread.chmod(0)
    assert check_stale(now=70.0, escalate=False).errors
    unread.chmod(0o644)


def test_check_stale_exits_when_scan_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _ = install_herdr(tmp_path, monkeypatch)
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


def _prompt_fails(tmp_path: Path, *, code: int = 124, error: str = "") -> None:
    """Make the fake herdr fail every prompt; 124 is a timeout."""
    fake = tmp_path / "fake-bin" / "herdr"
    old = 'if args[:2] == ["agent", "prompt"]:\n    raise SystemExit(0)'
    failing = old.replace(
        "raise SystemExit(0)",
        f"sys.stderr.write({error!r}); raise SystemExit({code})",
    )
    text = fake.read_text(encoding="utf-8")
    assert old in text
    _ = fake.write_text(text.replace(old, failing), encoding="utf-8")


def _screen(logdir: Path, screen: str, receipt_id: str = "") -> None:
    text = screen.replace("MARK", f"[notice {receipt_id}]")
    _ = (logdir / "screen.txt").write_text(text, encoding="utf-8")


TYPED = f"\u276f {SUBJECT}\n\n  {BODY}\n\n  MARK\n\u25cf On it.\n\u276f "


@pytest.mark.parametrize("delivery", ["force", "idle-only"])
@pytest.mark.parametrize(
    ("screen", "read_ok", "state"),
    [
        (TYPED, True, "delivered"),
        (QUEUED.replace(BODY, f"{BODY}\n\nMARK"), True, "delivered"),
        ("\u276f ", True, "held"),
        (TYPED.replace("MARK", "and more"), True, "held"),
        (f"\u276f {SUBJECT}\n\n{BODY}\n\nMARK", True, "held"),
        ("", False, "held"),
    ],
)
def test_timed_out_prompt_is_never_sent_again(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    delivery: str,
    screen: str,
    read_ok: bool,
    state: str,
) -> None:
    agent = worker(status="idle", ready=True)
    logdir = install_herdr(tmp_path, monkeypatch, agent, screen="\u276f ", read_ok=True)
    _prompt_fails(tmp_path)
    request = DeliveryRequest(WORKER, SUBJECT, BODY)
    first = send(request, SendOptions(delivery, direct_idle=True))
    assert (first.receipt_state, first.result.status) == ("held", "uncertain")
    sent = prompt_count(logdir)
    _screen(logdir, screen, first.receipt_id)
    monkeypatch.setenv("FAKE_READ_OK", "1" if read_ok else "0")
    again = send(
        request, SendOptions(delivery, receipt_id=first.receipt_id, direct_idle=True)
    )
    assert again.receipt_state == state
    assert prompt_count(logdir) == sent == 1
    stored = message_receipts.load_receipt(first.receipt_id)
    assert stored is not None
    if state == "held":
        assert stored.status == "uncertain"
        assert "not resent" in finding(stored)


@pytest.mark.parametrize("delivery", ["force", "idle-only"])
@pytest.mark.parametrize(
    ("code", "error", "status"),
    [
        (127, "", ""),
        *(
            (1, json.dumps({"id": "c", "error": {"code": name, "message": "m"}}), "")
            for name in (
                "empty_agent_prompt",
                "agent_blocked",
                "agent_not_ready",
                "agent_not_found",
                "agent_target_ambiguous",
            )
        ),
        (1, '{"id":"c","error":{"code":"timeout","message":"m"}}', "uncertain"),
        (1, '{"error":{"code":"agent_prompt_failed","message":"m"}}', "uncertain"),
        (1, '{"error":"agent_blocked"}', "uncertain"),
        (1, "not json", "uncertain"),
    ],
)
def test_only_a_refusal_before_typing_stays_retryable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    delivery: str,
    code: int,
    error: str,
    status: str,
) -> None:
    agent = worker(status="idle", ready=True)
    logdir = install_herdr(tmp_path, monkeypatch, agent, screen="\u276f ", read_ok=True)
    _prompt_fails(tmp_path, code=code, error=error)
    request = DeliveryRequest(WORKER, SUBJECT, BODY)
    first = send(request, SendOptions(delivery, direct_idle=True))
    assert first.receipt_state == "held"
    stored = message_receipts.load_receipt(first.receipt_id)
    assert stored is not None
    assert stored.status == status
    _ = send(
        request, SendOptions(delivery, receipt_id=first.receipt_id, direct_idle=True)
    )
    assert prompt_count(logdir) == (1 if status else 2)


def test_accepted_prompt_with_an_unreadable_pane_is_not_retyped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    logdir = install_herdr(tmp_path, monkeypatch, screen="", read_ok=False)
    request = DeliveryRequest(WORKER, SUBJECT, BODY)
    first = send(request, SendOptions("force"))
    assert (first.receipt_state, first.result.status) == ("held", "uncertain")
    _screen(logdir, "\u276f ")
    monkeypatch.setenv("FAKE_READ_OK", "1")
    _ = send(request, SendOptions("force", receipt_id=first.receipt_id))
    assert prompt_count(logdir) == 1


@pytest.mark.parametrize("delivery", ["force", "idle-only"])
def test_a_kill_while_typing_leaves_the_receipt_uncertain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, delivery: str
) -> None:
    agent = worker(status="idle", ready=True)
    logdir = install_herdr(tmp_path, monkeypatch, agent, screen="\u276f ", read_ok=True)
    typed: list[str] = []

    def killed(_herdr: object, _name: str, text: str) -> str:
        typed.append(text)
        raise KeyboardInterrupt

    monkeypatch.setattr(message_hold, "prompt_agent", killed)
    monkeypatch.setattr(message_idle, "prompt_agent", killed)
    request = DeliveryRequest(WORKER, SUBJECT, BODY)
    options = SendOptions(delivery, receipt_id="m-killed", direct_idle=True)
    with pytest.raises(KeyboardInterrupt):
        _ = send(request, options)
    again = send(request, options)
    assert (again.receipt_state, again.result.status) == ("held", "uncertain")
    assert len(typed) == 1
    assert typed[0].endswith("\n\n[notice m-killed]")
    assert prompt_count(logdir) == 0


def test_a_new_body_under_an_uncertain_key_is_typed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    logdir = install_herdr(tmp_path, monkeypatch, screen="\u276f ", read_ok=True)
    _prompt_fails(tmp_path)
    options = SendOptions("force", receipt_id="m-keyed")
    _ = send(DeliveryRequest(WORKER, SUBJECT, BODY), options)
    newer = DeliveryRequest(WORKER, SUBJECT, "a different body for the worker")
    second = send(newer, options)
    third = send(newer, options)
    assert second.receipt_id == third.receipt_id != "m-keyed"
    assert prompt_count(logdir) == 2
    old = message_receipts.load_receipt("m-keyed")
    assert old is not None
    assert (old.body, old.status) == (BODY, "uncertain")


def test_uncertain_receipt_is_reported_and_escalated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    agent = worker(status="idle", ready=True)
    _ = install_herdr(tmp_path, monkeypatch, agent, screen="\u276f ", read_ok=True)
    _prompt_fails(tmp_path)
    request = DeliveryRequest(WORKER, SUBJECT, BODY)
    first = send(request, SendOptions(direct_idle=True, now=0.0))
    assert deliver_held("", 1.0) == 1
    assert first.receipt_id in capsys.readouterr().err
    _ = check_stale(now=3600.0)
    _ = check_stale(now=3660.0)
    filed = briefs.list_briefs(owner_division(WORKER))
    assert any("not resent" in item.summary for item in filed)
