"""Tests for ``agent_ops.review_backpressure`` config parsing and counting."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import review_backpressure as bp

if TYPE_CHECKING:
    import pytest

type R = dict[str, object]
NOW, BASE, HEAD, COMMIT = 1_700_100_000.0, "a" * 40, "b" * 40, "c" * 40
EXT = "external-dep beats-custom=true license=compatible health=ok spend=0"
D, INF, B, P = "decision", "info", "blocker", bp.PendingReviewCounts


def _w(p: Path, v: object) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    _ = p.write_text(v if isinstance(v, str) else json.dumps(v), encoding="utf-8")


def _wt(t: Path, did: str, a: float = 1.0, st: str = "active", **kw: object) -> R:
    repo = kw["repo"] if isinstance(kw.get("repo"), Path) else t / "repo"
    wt = repo / ".worktrees" / did
    _ = kw.pop("exists", True) and wt.mkdir(parents=True, exist_ok=True)
    r: R = {"dispatch_id": did, "division": "ap", "status": st, "worktree": str(wt)}
    r |= {"branch": f"dispatch/{did}", "base_commit": BASE}
    return r | {"created_at": NOW - a * 3600} | kw | {"repo": str(repo)}


def _br(i: str, run: str = "", sev: str = D, a: float = 1.0, **k: object) -> R:
    r: R = {"id": i, "division": "ap", "title": "t", "summary": "rev", "severity": sev}
    return r | {"run_id": run, "resolved": None, "created": NOW - a * 3600.0} | k


def _git(repo: Path, refs: dict[str, str]) -> None:
    _w(repo / ".git/HEAD", "ref: refs/heads/master\n")
    for n, s in ({"master": HEAD} | refs).items():
        _w(repo / ".git/refs/heads" / n, f"{s}\n")


def test_config_and_gating(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    t, st, lc = tmp_path, tmp_path / "s", bp.load_config
    _w(t / "b.toml", "[backpressure\nmax_pending_review = ")
    assert (lc(t / "m.toml").limit_for("ap"), lc(t / "b.toml").default_limit) == (0, 0)
    txt = "[backpressure]\nmax_pending_review = 4\n[backpressure.divisions]\nap = 2\ndis = 0\nb = true\nn = -1\n[backpressure.media]\nmax_pending_review = 7\n"
    _w(t / "c/agent-ops/config.toml", txt)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(t / "c"))
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(st))
    g, ks = lc(), ("ap", "dis", "media", "b", "n", "x")
    assert (g.default_limit, [g.limit_for(k) for k in ks]) == (4, [2, 0, 7, 4, 4, 4])
    wts = [_wt(t, "d-a"), _wt(t, "d-b", st="conflict"), _wt(t, "d-c", division="dis")]
    _w(st / "dispatch-worktrees.json", wts)
    h, d = bp.check_backpressure("ap", now=NOW), bp.check_backpressure("dis", now=NOW)
    _w(st / "dispatch-worktrees.json", [_wt(t, "d-a", st="merged"), wts[1]])
    r = bp.check_backpressure("ap", now=NOW)
    assert (h.admitted, h.counts.total, r.admitted, r.counts.total) == (0, 2, 1, 1)
    assert (d.admitted, d.limit, "disabled" in d.reason()) == (True, 0, True)
    assert ("held ap: 2/2" in h.reason(), "ok for ap: 1/2" in r.reason()) == (1, 1)


def test_count_pending_review_active_holds_and_live_agents(tmp_path: Path) -> None:
    t, st, fn = tmp_path, tmp_path / "s", bp.count_pending_review
    _git(repo := t / "g", {"dispatch/bs": BASE})
    _w(repo / ".git/packed-refs", f"{COMMIT} refs/heads/dispatch/pk\n")
    wts = [_wt(t, d) for d in ("fly", "hb", "dn", "gf", "rc")]
    wts += [_wt(t, d, repo=repo) for d in ("pk", "bs")] + [_wt(t, "s", division="sys")]
    wts += [_wt(t, f"d-{s[0]}", st=s) for s in ("conflict", "merged", "failed")]
    wts += [_wt(t, "hl", 48.0), _wt(t, "sp", 6.0), _wt(t, "lv", 6.0, agent="ao-1")]
    _w(st / "dispatch-worktrees.json", wts)
    _w(st / "merge-holds.json", [{"key": "hl", "released": None, "reason": "ok"}])
    _w(st / "stop-held.json", [{"dispatch_id": "sp"}])
    _w(st / "archive/briefs/ap.jsonl", f"{json.dumps(_br('b-hl', 'hl', INF))}\n")
    hb = "Worker hb ended a turn without filing a manual brief. Completion is unconfirmed."
    bs = [_br("b-hb", "hb", INF, summary=hb), _br("b-x", resolved=NOW)]
    bs += [_br("b-d", title="Use audit-in-CI"), _br("b-i", "", INF)]
    bs += [_br(f"b-{d}", d, B) for d in ("", "d-c", "bs", "d-f")]
    bs += [_br(f"f-{d}", d, B, 2.0, title="gate: fail") for d in ("gf", "rc")]
    bs += [_br(d, d, INF, 0.5, title="gate: pass") for d in ("dn", "pk", "rc")]
    _w(st / "briefs/ap.json", bs)
    c = fn("ap", state_dir=st, now=NOW, live_agents={"ao-1"})
    assert (c, c.total, fn("sys", state_dir=st, now=NOW).total) == (P(5, 4, 5), 14, 1)


def test_stale_fulfilled_and_non_actionable_excluded(tmp_path: Path) -> None:
    t, st, rp, sc, es = tmp_path, tmp_path / "s", "/r", "edge:m", "external-dep:p->q"
    dlg = '[backpressure]\nmax_pending_review = 5\n[[sprawl_delegations]]\ndivision = "ap"\nkinds = ["edge", "external-dep"]\nevidence = "bd"\n[[sprawl_delegations]]\ndivision = "ap"\nrepo = ""\nkinds = ["redesign"]\nevidence = "bd"\n'
    _w(t / "c", dlg)
    _git(r := t / "g", {"dispatch/h": HEAD, "dispatch/b": BASE})
    wts = [_wt(t, "m", exists=False), _wt(t, "rp", st="reaped"), _wt(t, "fly", 5)]
    wts += [_wt(t, d, 7) for d in "orfz"] + [_wt(t, d) for d in ("sd", "fl")]
    wts += [_wt(t, d, repo=r) for d in "nhb"] + [_wt(t, "w", superseded_by="n")]
    b0 = {"repo": rp, "overseer": "ap", "verdict": "approve", "delegation": "bd"}
    gs = [("edge", "m", "b-ap", "b-exp"), (es[:12], "p->q", "e1", "b-e2")]
    gs += [("redesign", "m", "un", "b-exp"), (es[:12], "p->q", "e2", "b-e3")]
    ks = ("kind", "target", "decision", "expert_opinion")
    h2 = {"key": "z", "released": None, "reason": "hold; superseded by d-new"}
    jl = '{bad\n{"id":"b-arch","cleared":1}\n{"id":"b-loc","local_disposition":"ok"}\n'
    bs = [_br(d, d, INF) for d in ("m", "o", "r", "sd", "w", "n", "h", "b")]
    bs += [_br(f"x-{d}", d, B) for d in ("rp", "m", "z", "fl")]
    bs += [_br("bf", "f", B, 7, title="gate: fail"), _br("bd", "", INF, resolved=1)]
    bs += [_br(s, status=s) for s in ("superseded", "fulfilled")] + [_br("b0", a=30)]
    bs += [_br("k", kind="audit"), _br("a1", title="Audit:"), _br("i1", title="Info:")]
    bs += [_br(b, repo=rp) for b in ("b-clr", "b-loc", "b-arch", "b-cx")]
    bs += [_br("b-ap", repo=rp, title="b-r b-cx", summary=sc), _br("on", "o", B, 1)]
    rs = (("e1", D, es), ("e2", D, es), ("un", D, "redesign:m"), ("b-r", D, "sprawl"))
    rs += (("b-exp", INF, sc), ("b-e3", INF, es), ("b-e2", INF, f"{es}\n{EXT}"))
    bs += [_br(i, "", v, repo=rp, summary=s) for i, v, s in rs] + [_br("q", "o", B, 7)]
    _w(st / "dispatch-worktrees.json", wts)
    _w(st / "dispatches/sd.json", {"status": "superseded"})
    _w(st / "dispatches/fl.json", {"agent_kind": "failed"})
    _w(st / "merge-holds.json", [{"key": "r", "released": NOW - 5}, h2])
    _w(st / "decisions.json", [{"id": "b-clr", "cleared": 1}])
    _w(st / "archive/decisions.jsonl", jl)
    _w(st / "sprawl-approvals.json", [b0 | dict(zip(ks, x, strict=True)) for x in gs])
    _w(st / "briefs/ap.json", bs)
    v = bp.check_backpressure("ap", config_path=t / "c", state_dir=st, now=NOW)
    assert (v.counts, v.admitted) == (P(0, 0, 4), True)


def test_git_state_uses_merge_base_ancestor_fallback(tmp_path: Path) -> None:
    import subprocess

    from agent_ops import review_backpressure_io as io

    repo = tmp_path / "real-repo"
    wt = repo / ".worktrees" / "d-1"
    wt.mkdir(parents=True)

    def git(*args: str) -> str:
        proc = subprocess.run(
            ["git", "-C", str(repo), *args],
            check=True,
            capture_output=True,
            text=True,
        )
        return proc.stdout.strip()

    _ = subprocess.run(["git", "init", "-q", "-b", "master", str(repo)], check=True)
    _ = git("config", "user.name", "Test")
    _ = git("config", "user.email", "test@example.invalid")
    _w(repo / "a.txt", "1\n")
    _ = git("add", "a.txt")
    _ = git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")

    _ = git("checkout", "-qb", "dispatch/d-merged")
    _w(repo / "a.txt", "2\n")
    _ = git("commit", "-qam", "merged work")
    _ = git("checkout", "-q", "master")
    _ = git("merge", "--no-ff", "-qm", "merge branch", "dispatch/d-merged")
    _w(repo / "b.txt", "3\n")
    _ = git("add", "b.txt")
    _ = git("commit", "-qm", "master moves ahead")

    _ = git("checkout", "-qb", "dispatch/d-unmerged", base)
    _w(repo / "c.txt", "4\n")
    _ = git("add", "c.txt")
    _ = git("commit", "-qm", "unmerged work")
    _ = git("checkout", "-q", "master")

    merged_row = {
        "worktree": str(wt),
        "repo": str(repo),
        "branch": "dispatch/d-merged",
        "base_commit": base,
    }
    unmerged_row = {
        "worktree": str(wt),
        "repo": str(repo),
        "branch": "dispatch/d-unmerged",
        "base_commit": base,
    }
    assert io.git_state(merged_row) == "merged"
    assert io.git_state(unmerged_row) == "unmerged"
