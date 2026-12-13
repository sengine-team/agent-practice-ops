"""``agent-ops chat SUBJECT`` and ``agent-ops chat list``."""

from __future__ import annotations

import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from agent_ops import chat, divisions, interactive
from agent_ops.commands import make_runner
from agent_ops.dispatch_worker import options_from_args, resolve_repo

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence

    from agent_ops.commands import Runner
    from agent_ops.dispatch_worker import PermFn


def new_subject(
    raw: str, repos: Sequence[Path], division: str, *, state_dir: Path | None = None
) -> chat.Subject:
    """Build the row for ``raw``, keeping created time and pane of any stored row."""
    slug = interactive.normalize_slug(raw)
    hp = interactive.handoff_path(slug, state_dir=state_dir, kind=chat.WORKSPACE)
    old = next((s for s in chat.load_subjects(state_dir) if s.subject == slug), None)
    base = old or chat.Subject(slug, raw.strip() or slug, created=time.time())
    paths = tuple(str(r) for r in repos) or base.repos
    div = division or base.division
    return replace(base, repos=paths, division=div, handoff_path=str(hp))


def list_lines(herdr: Runner, *, state_dir: Path | None = None) -> list[str]:
    """One line per subject: title, repos, division, agent, live and handoff state."""
    live = chat.live_panes(herdr)
    out: list[str] = []
    for s in chat.load_subjects(state_dir):
        state = "unknown" if live is None else ("live" if s.pane_id in live else "idle")
        pending = bool(chat.text_of(Path(s.handoff_path)))
        repos = ",".join(Path(r).name for r in s.repos) or "-"
        out.append(
            f"{s.subject}\t{s.title}\trepos={repos}\tdivision={s.division or '-'}\t"
            f"agent={s.agent or '-'}\tpane={s.pane_id or '-'}\t{state}"
            + ("\thandoff pending" if pending else "")
        )
    return out


class _SubParsers(Protocol):
    def add_parser(self, name: str, *, help: str) -> argparse.ArgumentParser: ...


def register(commands: _SubParsers) -> None:
    """Register ``agent-ops chat``."""
    cmd = commands.add_parser("chat", help="open an owner chat tab, or list chats")
    _ = cmd.add_argument("subject", help="what the chat is about, or 'list'")
    _ = cmd.add_argument("--repo", action="append", default=[], dest="repos")
    _ = cmd.add_argument("--division", default="", help="bind to this division")
    _ = cmd.add_argument("--mode", choices=chat.MODES, default="investigate")
    _ = cmd.add_argument("--kind", default="", help="agent host, such as claude")
    _ = cmd.add_argument("--task", default="", help="extra text for the first prompt")
    _ = cmd.add_argument("--no-focus", action="store_true", help="keep focus")


def cmd_args(
    args: argparse.Namespace,
    perm_fn: PermFn,
    herdr: Runner | None = None,
) -> int:
    """Run ``agent-ops chat`` and return its exit status."""
    run = herdr or make_runner("herdr")
    raw = str(args.subject)
    if raw == "list":
        lines = list_lines(run)
        print("\n".join(lines) if lines else "no chat subjects")
        return 0
    raw_repos: list[str] = args.repos
    try:
        repos = [resolve_repo(r) for r in raw_repos]
    except ValueError as exc:
        print(f"chat: {exc}", file=sys.stderr)
        return 1
    known = divisions.load_divisions()
    div = chat.bind_division(repos, str(args.division), known)
    row = new_subject(raw, repos, div)
    chat.save_subject(row)
    got = chat.open_chat(row, options_from_args(args, perm_fn), run)
    if got.row is None or got.error:
        print(f"chat: {got.error}", file=sys.stderr)
        return 1
    tab = interactive.interactive_tab_label(chat.WORKSPACE, got.row.subject)
    verb = "reused" if got.reused else "opened"
    print(f"{verb} {tab} agent={got.row.agent} pane={got.row.pane_id}")
    if not args.no_focus and got.row.agent:
        _ = run(["agent", "focus", got.row.agent])
    return 0
