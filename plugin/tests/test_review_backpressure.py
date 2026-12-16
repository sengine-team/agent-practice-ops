"""Tests for ``agent_ops.review_backpressure`` config parsing and counting."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import review_backpressure as bp

if TYPE_CHECKING:
    import pytest

NOW, BASE, HEAD, COMMIT = 1_700_100_000.0, "a" * 40, "b" * 40, "c" * 40


def _w(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = payload if isinstance(payload, str) else json.dumps(payload)
    _ = path.write_text(body, encoding="utf-8")


def _wt(root: Path, did: str, **kw: object) -> dict[str, object]:
    repo = kw["repo"] if isinstance(kw.get("repo"), Path) else root / "repo"
    wt = repo / ".worktrees" / did
    if kw.get("exists", True):
        wt.mkdir(parents=True, exist_ok=True)
    age = kw["age"] if isinstance(kw.get("age"), float) else 1.0
    r: dict[str, object] = {"dispatch_id": did, "division": kw.get("div", "ap")}
    r |= {"repo": str(repo), "worktree": str(wt), "branch": f"dispatch/{did}"}
    r |= {"base_commit": BASE, "agent": kw.get("agent", "")}
    return r | {"created_at": NOW - age * 3600.0, "status": kw.get("st", "active")}


def _br(bid: str, run: str = "", **kw: object) -> dict[str, object]:
    age = kw["age"] if isinstance(kw.get("age"), float) else 1.0
    r: dict[str, object] = {"id": bid, "division": kw.get("div", "ap"), "title": "t"}
    r |= {"summary": kw.get("body", "rev"), "severity": kw.get("sev", "decision")}
    r |= {"run_id": run, "created": NOW - age * 3600.0, "resolved": kw.get("resolved")}
    return r | (kw["extra"] if isinstance(kw.get("extra"), dict) else {})


def _git(repo: Path, refs: dict[str, str], packed: str = "") -> Path:
    gd = repo / ".git"
    _w(gd / "HEAD", "ref: refs/heads/master\n")
    for name, sha in ({"master": HEAD} | refs).items():
        _w(gd / "refs/heads" / name, f"{sha}\n")
    if packed:
        _w(gd / "packed-refs", packed)
    return repo


def test_load_config_defaults_overrides_and_invalid_values(tmp_path: Path) -> None:
    missing = bp.load_config(tmp_path / "missing.toml")
    assert (missing, missing.limit_for("ap")) == (bp.BackpressureConfig(5, {}), 5)
    _w(tmp_path / "b.toml", "[backpressure\nmax_pending_review = ")
    assert bp.load_config(tmp_path / "b.toml").default_limit == 5
    txt = "[backpressure]\nmax_pending_review = 4\n[backpressure.divisions]\nap = 2\nsys = 0\nb = true\nn = -1\n[backpressure.media]\nmax_pending_review = 7\n"
    _w(tmp_path / "c.toml", txt)
    g = bp.load_config(tmp_path / "c.toml")
    keys = ("ap", "sys", "media", "b", "n", "x")
    assert (g.default_limit, [g.limit_for(k) for k in keys]) == (4, [2, 0, 7, 4, 4, 4])


def test_count_pending_review_active_holds_and_live_agents(tmp_path: Path) -> None:
    st = tmp_path / "s"
    pack = f"{COMMIT} refs/heads/dispatch/d-pack\n"
    repo = _git(tmp_path / "g", {"dispatch/d-base": BASE}, pack)
    wts = [_wt(tmp_path, d) for d in ("d-fly", "d-hb", "d-done")]
    wts += [_wt(tmp_path, "d-conf", st="conflict"), _wt(tmp_path, "d-m", st="merged")]
    wts += [_wt(tmp_path, "d-held", age=48.0), _wt(tmp_path, "d-pack", repo=repo)]
    wts += [_wt(tmp_path, "d-stop", age=6.0), _wt(tmp_path, "d-sys", div="sys")]
    wts += [_wt(tmp_path, "d-live", age=6.0, agent="ao-1")]
    wts += [_wt(tmp_path, "d-base", repo=repo), _wt(tmp_path, "d-fail", st="failed")]
    _w(st / "dispatch-worktrees.json", wts)
    _w(st / "merge-holds.json", [{"key": "d-held", "released": None, "reason": "wait"}])
    _w(st / "stop-held.json", [{"dispatch_id": "d-stop"}])
    hb = "Worker d-hb ended a turn without filing a manual brief. Completion is unconfirmed."
    brows = [_br("b-hb", "d-hb", sev="info", body=hb), _br("b-dec")]
    brows += [_br("b-dup", "d-conf", sev="blocker"), _br("b-blk", sev="blocker")]
    brows += [_br(f"b-{d}", d, sev="info") for d in ("d-done", "d-held", "d-pack")]
    brows += [_br(f"b-{d}", d, sev="blocker") for d in ("d-base", "d-fail")]
    brows += [_br("b-i", sev="info"), _br("b-x", resolved=NOW)]
    _w(st / "briefs/ap.json", brows)
    c = bp.count_pending_review("ap", state_dir=st, now=NOW, live_agents={"ao-1"})
    assert (c, c.total) == (bp.PendingReviewCounts(4, 4, 4), 12)
    assert bp.count_pending_review("sys", state_dir=st, now=NOW).total == 1


def test_stale_historical_records_do_not_trigger_backpressure(tmp_path: Path) -> None:
    st = tmp_path / "s"
    repo = _git(tmp_path / "g", {"dispatch/d-head": HEAD, "dispatch/d-base": BASE})
    done = ("d-miss", "d-old", "d-rel", "d-supd", "d-suph")
    done = (*done, "d-nobr", "d-head", "d-base")
    aged = (("d-old", 30.0), ("d-rel", 30.0), ("d-oldfly", 5.0), ("d-suph", 30.0))
    wts = [_wt(tmp_path, "d-miss", exists=False), _wt(tmp_path, "d-reap", st="reaped")]
    wts += [_wt(tmp_path, d, age=a) for d, a in aged]
    wts += [_wt(tmp_path, d, repo=repo) for d in ("d-nobr", "d-head", "d-base")]
    wts += [_wt(tmp_path, d) for d in ("d-supd", "d-supf")]
    _w(st / "dispatch-worktrees.json", wts)
    for d in ("d-supd", "d-supf"):
        _w(st / f"dispatches/{d}.json", {"status": "superseded"})
    h2 = {"key": "d-suph", "released": None, "reason": "superseded by d-new"}
    _w(st / "merge-holds.json", [{"key": "d-rel", "released": NOW - 5}, h2])
    decs = [{"id": "b-clr", "cleared": 1}, {"id": "b-loc", "local_disposition": "ok"}]
    _w(st / "decisions.json", decs)
    _w(st / "archive/decisions.jsonl", '{"id":"b-arch","cleared":1}\n')
    _w(st / "sprawl-approvals.json", [{"decision": "b-app", "verdict": "approve"}])
    brows = [_br(f"b-{d}", d, sev="info") for d in done]
    brows += [_br("b-old", age=30.0), _br("b-sup", extra={"status": "superseded"})]
    brows += [_br(b) for b in ("b-clr", "b-loc", "b-arch", "b-app")]
    brows += [_br(f"b-{d}", d, sev="blocker") for d in ("d-reap", "d-miss", "d-suph")]
    _w(st / "briefs/ap.json", brows)
    got = bp.count_pending_review("ap", state_dir=st, now=NOW, live_agents={"", "  "})
    cfg = bp.BackpressureConfig(1)
    v = bp.check_backpressure("ap", state_dir=st, config=cfg, now=NOW)
    assert (got.total, v.admitted) == (0, True)


def test_check_backpressure_blocks_resumes_and_disables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    txt = "[backpressure]\nmax_pending_review = 2\n[backpressure.divisions]\ndis = 0\n"
    _w(tmp_path / "c/agent-ops/config.toml", txt)
    st = tmp_path / "s"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "c"))
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(st))
    wts = [_wt(tmp_path, "d-a"), _wt(tmp_path, "d-b", st="conflict")]
    wts += [_wt(tmp_path, "d-c", div="dis"), _wt(tmp_path, "d-d", div="dis")]
    _w(st / "dispatch-worktrees.json", wts)
    held = bp.check_backpressure("ap", now=NOW)
    assert (held.admitted, held.counts.total) == (False, 2)
    dis = bp.check_backpressure("dis", now=NOW)
    assert (dis.admitted, dis.limit, "disabled" in dis.reason()) == (True, 0, True)
    _w(st / "dispatch-worktrees.json", [_wt(tmp_path, "d-a", st="merged"), wts[1]])
    res = bp.check_backpressure("ap", now=NOW)
    assert (res.admitted, res.counts.total) == (True, 1)
    r1, r2 = held.reason(), res.reason()
    assert ("held ap: 2/2" in r1, "ok for ap: 1/2" in r2) == (True, True)
