"""Outcome metrics (revert rate and responsiveness) for ``agent_ops.garden``."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import chain
from typing import TYPE_CHECKING

from agent_ops import briefs, divisions

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_ops.garden_host import ExecFn

_SEVS = frozenset({"decision", "blocker"})
type _Win = tuple[float, float | None]


@dataclass(frozen=True)
class OutcomeScope:
    """Inputs defining which repos, divisions, and time window to summarize."""

    repos: Sequence[Path]
    state_dir: Path
    cutoff: float
    now: float | None = None
    allowed: frozenset[str] | None = None


def _span(a: object, b: object, win: _Win) -> float | None:
    if isinstance(a, bool) or isinstance(b, bool):
        return None
    if not isinstance(a, (int, float)) or not isinstance(b, (int, float)):
        return None
    lo, hi = win
    return None if b < lo or (hi is not None and b > hi) else max(0.0, float(b - a))


def _dur(s: float) -> str:
    d, u = (1.0, "s") if s < 60 else (60.0, "m") if s < 3600 else (3600.0, "h")
    return f"{s:.0f}s" if u == "s" else f"{s / d:.1f}{u}".replace(f".0{u}", u)


def _stat(lbl: str, vs: list[float]) -> str:
    if not vs:
        return ""
    s, n = sorted(vs), len(vs) - 1
    q5, q9 = n * 0.5, n * 0.9
    i5, i9 = int(q5), int(q9)
    p50 = s[i5] + (s[min(i5 + 1, n)] - s[i5]) * (q5 - i5)
    p90 = s[i9] + (s[min(i9 + 1, n)] - s[i9]) * (q9 - i9)
    return f"{lbl} p50={_dur(p50)} p90={_dur(p90)} (n={n + 1})"


def _repo_line(repo: Path, cutoff: float, run: ExecFn) -> str | None:
    if not (repo / ".git").exists():
        return None
    g = ["git", "-C", str(repo)]
    r = run([*g, "symbolic-ref", "--short", "refs/remotes/origin/HEAD"], repo)
    orig = r.stdout.strip() * (r.returncode == 0)
    ref = "HEAD"
    for c in filter(None, (orig.removeprefix("origin/"), orig, "master", "main")):
        if run([*g, "rev-parse", "--verify", "--quiet", c], repo).returncode == 0:
            ref = c
            break
    cmd = [*g, "log", ref, "--no-merges", f"--since=@{int(cutoff)}", "--format=%s"]
    log = run(cmd, repo)
    subs = [ln for ln in log.stdout.splitlines() if ln.strip()] * (log.returncode == 0)
    if not subs:
        return None
    rev = sum(s.startswith('Revert "') for s in subs)
    pct = rev / len(subs) * 100.0
    return f"- repo {repo.name}: revert rate {rev}/{len(subs)} ({pct:.1f}%)"


def _brief_times(scope: OutcomeScope) -> dict[str, list[float]]:
    br: dict[str, list[float]] = {}
    win, ok = (scope.cutoff, scope.now), scope.allowed
    for b in briefs.list_briefs(
        include_resolved=True, include_archived=True, state_dir=scope.state_dir
    ):
        if b.severity not in _SEVS or (ok is not None and b.division not in ok):
            continue
        if (dt := _span(b.created, b.resolved, win)) is not None:
            br.setdefault(b.division, []).append(dt)
    return br


def _handoff_times(
    scope: OutcomeScope,
) -> tuple[dict[str, list[float]], dict[str, list[float]]]:
    hd, hc = dict[str, list[float]](), dict[str, list[float]]()
    win, ok = (scope.cutoff, scope.now), scope.allowed
    root = scope.state_dir / "handoffs"
    js = sorted(
        chain(
            root.glob("*.json"),
            (
                p
                for p in (root / "inbox").glob("*.json")
                if not p.name.endswith(".delivery.json")
            ),
        )
    )
    ar = sorted((scope.state_dir / "archive/handoffs").glob("*.jsonl"))
    j_rows = chain.from_iterable(divisions.read_json_list(p) for p in js)
    a_rows = chain.from_iterable(divisions.read_json_lines(p) for p in ar)
    for row in chain(j_rows, a_rows):
        div = row.get("division")
        if not isinstance(div, str) or not div or (ok is not None and div not in ok):
            continue
        if (dt := _span(row.get("created"), row.get("delivered"), win)) is not None:
            hd.setdefault(div, []).append(dt)
        if (dt := _span(row.get("delivered"), row.get("done"), win)) is not None:
            hc.setdefault(div, []).append(dt)
    return hd, hc


def _div_lines(scope: OutcomeScope) -> list[str]:
    br = _brief_times(scope)
    hd, hc = _handoff_times(scope)
    specs = (("briefs", br), ("handoff delivery", hd), ("handoff done", hc))
    return [
        f"- division {d}: "
        + "; ".join(p for k, m in specs if (p := _stat(k, m.get(d, []))))
        for d in sorted({*br, *hd, *hc})
    ]


def append_markdown(markdown: str, scope: OutcomeScope, run: ExecFn) -> str:
    """Append ``## Outcomes`` when repo or division metrics exist."""
    uniq = list({r.resolve(): r for r in scope.repos}.values())
    r_lines = [ln for r in uniq if (ln := _repo_line(r, scope.cutoff, run))]
    lines = [*r_lines, *_div_lines(scope)]
    if not lines:
        return markdown
    return "\n".join([markdown.rstrip("\n"), "", "## Outcomes", "", *lines]) + "\n"
