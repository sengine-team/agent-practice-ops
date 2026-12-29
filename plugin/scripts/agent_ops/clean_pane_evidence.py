"""Evidence that a finished worker pane is idle and its checkout is clean."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import clean_checkout, dispatch_worktree, stop_defer
from agent_ops.commands import git_common_dir

if TYPE_CHECKING:
    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree import DispatchWorktree

_PROMPTS = {"claude": "\u276f", "codex": "\u203a"}
_CODEX_HINT = "\u203a Ask Codex to do anything"


def _quiet_footer(footer: list[str]) -> bool:
    last = footer[0] if len(footer) == 1 else ""
    return not footer or last == "? for shortcuts" or last.startswith("⏵⏵ bypass ")


def _empty_divided_prompt(lines: list[str], prompt: str | None) -> bool:
    dividers = [i for i, line in enumerate(lines) if set(line) == {"─"}]
    if prompt is None or len(dividers) < 2:
        return False
    before, after = dividers[-2:]
    return lines[before + 1 : after] == [prompt] and _quiet_footer(lines[after + 1 :])


def idle_screen(herdr: Runner, pid: str, provider: str) -> bool:
    """The visible screen is a known empty composer with no background work."""
    result = herdr(["agent", "read", pid, "--source", "visible"])
    if result.returncode or stop_defer.shows_background_work(result.stdout):
        return False
    lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if provider == "codex" and lines[-3:-2] == [_CODEX_HINT]:
        return " · " in lines[-2] and lines[-1] == "← for agents · ? for shortcuts"
    return _empty_divided_prompt(lines, _PROMPTS.get(provider))


def _inside(tree: Path, cwds: tuple[str, ...]) -> bool:
    if not cwds or not tree.is_dir() or tree.is_symlink():
        return False
    root = tree.resolve()
    return all(Path(cwd).resolve(strict=True).is_relative_to(root) for cwd in cwds)


def _linked(git: Runner, rec: DispatchWorktree, tree: Path) -> bool:
    common = git_common_dir(Path(rec.repo), git)
    if common is None or git_common_dir(tree, git) != common:
        return False
    show = ("--show-toplevel", "--symbolic-full-name", "HEAD")
    identity = git(["-C", rec.worktree, "rev-parse", *show])
    expected = [str(tree.resolve()), f"refs/heads/{rec.branch}"]
    return not identity.returncode and identity.stdout.splitlines() == expected


def checkout_tip(
    git: Runner, rec: DispatchWorktree | None, cwds: tuple[str, ...], repo: str
) -> str | None:
    """The clean linked branch tip, empty for a read-only primary checkout, else None."""
    if rec is None:
        return "" if repo and clean_checkout.primary_checkout(git, repo, cwds) else None
    members = dispatch_worktree.pending_batch_dispatch_ids(Path(rec.repo), git)
    tree = Path(rec.worktree)
    if members is None or rec.dispatch_id in members or not _inside(tree, cwds):
        return None
    if not _linked(git, rec, tree) or clean_checkout.worktree_reason(git, rec):
        return None
    tip = git(["-C", rec.worktree, "rev-parse", "--verify", "HEAD^{commit}"])
    return (tip.stdout.strip() or None) if not tip.returncode else None
