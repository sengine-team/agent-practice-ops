"""Host provider parity, skill-size, and old-copy detectors for ``agent_ops.garden``."""

from __future__ import annotations

import json
import os
import re
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.commands import NOT_FOUND
from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from agent_ops.garden_host import ExecFn

_HEX40 = "[0-9a-f]" * 40
_REV_IN_RE = re.compile(r"(?:^|/)([0-9a-f]{40})(?:/|$)")
_SKILL_WARN = 22_800
_MKT = "agent-practice-ops-local"
_HOSTS = (
    ("claude", "marketplace list --json", _MKT, "installLocation"),
    ("grok", "list --json", "agent-ops", "source"),
    ("agy", "list --json", "agent-ops", "source"),
)
type _Ctx = tuple[dict[str, bytes], str, set[str]]
type _CodexCtx = tuple[dict[str, bytes], dict[str, bytes], Path, str]


def _command_snapshot() -> tuple[str, Path] | None:
    base = os.environ.get("AGENT_RUNS_BIN_DIR") or f"{Path.home()}/.local/bin"
    try:
        target = (link := Path(base).expanduser() / "agent-ops").resolve(strict=True)
        snap = target.parents[2]
    except (OSError, IndexError):
        return None
    tail = (link.is_symlink(), target.parts[-3:], bool(_REV_IN_RE.fullmatch(snap.name)))
    ok = tail == (True, ("plugin", "scripts", "agent-ops"), True)
    return (snap.name, snap) if ok else None


def _run_json(run: ExecFn, argv: list[str]) -> tuple[int, object]:
    res = run(argv, None)
    if res.returncode != 0:
        return res.returncode, None
    try:
        return 0, json.loads(res.stdout, object_pairs_hook=JsonObject)
    except ValueError:
        return 1, None


def _digest(root: Path, skip: str) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    try:
        for p in root.rglob("*"):
            is_f, rel = p.is_file(follow_symlinks=False), p.relative_to(root).as_posix()
            if all((is_f, "__pycache__" not in p.parts, rel != skip)):
                out[rel] = p.read_bytes()
    except OSError:
        return {}
    return out


def _check_host(run: ExecFn, spec: tuple[str, str, str, str], ctx: _Ctx) -> str | None:
    host, cmd, want, key = spec
    snap_f, rev, used = ctx
    code, data = _run_json(run, [host, "plugin", *cmd.split()])
    if code == NOT_FOUND:
        return None
    if code != 0 or not is_list(data):
        return f"providers: {host} unreadable"
    by_name = {str(r.get("name")): r for r in data if isinstance(r, JsonObject)}
    if (row := by_name.get(want)) is None:
        return f"providers: {host} at missing (expected {rev[:12]})"
    if m := _REV_IN_RE.search(f"{row.get(key, '')}/{row.get('path', '')}"):
        used.add(got := m.group(1))
        msg = f"providers: {host} at {got[:12]} (expected {rev[:12]})"
        return (msg, None)[got == rev]
    path = raw if isinstance(raw := row.get("path"), str) else ""
    if all((host == "agy", bool(path))) and _digest(Path(path), "") == snap_f:
        return None
    return f"providers: {host} differs from {rev[:12]}"


def _codex_pair(m: object, ctx: _CodexCtx) -> tuple[bool, bool] | None:
    snap_f, skills_f, root, rev = ctx
    if not isinstance(m, JsonObject):
        return None
    if not (name := str(m.get("name", ""))).startswith(_MKT):
        return None
    m_root = Path(str(m.get("root") or root / "codex" / name))
    got = _digest(m_root / "plugin", ".codex-plugin/plugin.json")
    is_sk = "-skills-" in name
    matched = (all((got, got.items() <= snap_f.items())), got == skills_f)[is_sk]
    return is_sk, any((name.endswith(f"-{rev}"), matched))


def _check_codex(run: ExecFn, ctx: _CodexCtx) -> str | None:
    code, data = _run_json(run, ["codex", "plugin", "marketplace", "list", "--json"])
    if code == NOT_FOUND:
        return None
    markets = data.get("marketplaces") if isinstance(data, JsonObject) else None
    if code != 0 or not is_list(markets):
        return "providers: codex unreadable"
    seen = set(filter(None, (_codex_pair(m, ctx) for m in markets)))
    skills_ok = any(((True, True) in seen, (True, False) not in seen))
    ok = all(((False, True) in seen, skills_ok))
    return (f"providers: codex differs from {ctx[3][:12]}", None)[ok]


def _scan_old_copies(root: Path, used: set[str]) -> list[str]:
    fs = chain(root.glob(_HEX40), (root / "agy").glob(_HEX40))
    old = [p for p in fs if all((p.is_dir(follow_symlinks=False), p.name not in used))]
    if not old:
        return []
    n_s = sum(p.parent == root for p in old)
    paths = chain.from_iterable(p.rglob("*") for p in old)
    tot = sum(p.stat().st_size for p in paths if p.is_file(follow_symlinks=False))
    u = (f"{tot / 1024:.1f} KB", f"{tot / 1_048_576:.1f} MB")[tot >= 1_048_576]
    msg = f"providers: {n_s} old snapshot(s), {len(old) - n_s} old agy bundle(s) ({u})"
    return [msg]


def scan_providers(run: ExecFn) -> list[str]:
    """Flag host provider drift, oversized installed skills, and unused provider copies."""
    if (cur := _command_snapshot()) is None:
        return []
    rev, snap = cur
    xdg = os.environ.get("XDG_DATA_HOME") or f"{Path.home()}/.local/share"
    root = Path(xdg).expanduser() / "agent-practices/host-providers/agent-practice-ops"
    used, snap_f = {rev}, _digest(snap / "plugin", "hooks/hooks.json")
    skills_f = {k: v for k, v in snap_f.items() if k.startswith("skills/")}
    out = [_check_host(run, s, (snap_f, rev, used)) for s in _HOSTS]
    out.append(_check_codex(run, (snap_f, skills_f, root, rev)))
    sk = [
        f"skills: {p.parent.name}/SKILL.md is {sz:,} bytes (>{_SKILL_WARN:,}; 95% of 24,000)"
        for p in sorted((snap / "plugin/skills").glob("*/SKILL.md"))
        if (sz := p.stat().st_size) > _SKILL_WARN
    ]
    return [*filter(None, out), *sk, *_scan_old_copies(root, used)]
