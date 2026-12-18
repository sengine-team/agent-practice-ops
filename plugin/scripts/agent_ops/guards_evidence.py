"""Ready-work acknowledgment evidence: the cited IDs and what proves them."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import argparse
    from pathlib import Path

    from agent_ops.commands import Runner


class EvidenceError(RuntimeError):
    """A store or the cited worktree could not be read."""


@dataclass(frozen=True)
class AckEvidence:
    """The dispatches and holds a leader cites with ``handoff ack``."""

    dispatched: tuple[str, ...] = ()
    holds: tuple[str, ...] = ()


NO_EVIDENCE = AckEvidence()


def add_ack_flags(cmd: argparse.ArgumentParser) -> None:
    """Add the repeatable ``--dispatched`` and ``--hold`` flags to ``handoff ack``."""
    for flag in ("--dispatched", "--hold"):
        _ = cmd.add_argument(
            flag,
            action="append",
            default=[],
            metavar="ID",
            help=f"ready-work evidence: a {flag[2:]} ID covering listed items",
        )


def evidence_from(args: argparse.Namespace) -> AckEvidence:
    """The ``--dispatched`` and ``--hold`` IDs cited on the command line."""
    raw = (getattr(args, "dispatched", None) or (), getattr(args, "hold", None) or ())
    return AckEvidence(*(tuple(map(str, ids)) for ids in raw))


def token(item: str) -> str:
    """The bare ID inside a snapshot item such as ``handoff h-1``."""
    return (item.split() or [item])[-1]


def names(text: str, item: str) -> bool:
    """Whether ``text`` names the item's ID as a whole word."""
    pattern = rf"(?<![\w-]){re.escape(token(item))}(?![\w-])"
    return re.search(pattern, text) is not None


def task_text(state: Path, dispatch_id: str) -> str:
    """The dispatch's prompt file and launch record, the only places its task lives."""
    parts: list[str] = []
    for path in (
        state / "prompts" / f"dispatch-{dispatch_id}.md",
        state / "dispatches" / f"{dispatch_id}.json",
    ):
        try:
            parts.append(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        except (OSError, UnicodeError) as exc:
            raise EvidenceError(str(exc)) from exc
    return "\n".join(parts)


def changed_files(worktree: Path, base: str, git: Runner) -> set[str]:
    """Files a dispatch worktree changes: committed since base plus uncommitted."""
    diff = git(["-C", str(worktree), "diff", "--name-only", f"{base}...HEAD"])
    status = git(["-C", str(worktree), "status", "--porcelain"])
    if diff.returncode != 0 or status.returncode != 0:
        msg = f"git failed in {worktree}: {(diff.stderr or status.stderr).strip()}"
        raise EvidenceError(msg)
    files = {ln.strip() for ln in diff.stdout.splitlines() if ln.strip()}
    for line in status.stdout.splitlines():
        files.update(p.strip() for p in line[3:].split(" -> ") if p.strip())
    return files


def detail_list(detail: str, label: str) -> list[str]:
    """The values on the ``<label>:`` line of a hold's detail."""
    for line in detail.splitlines():
        name, sep, rest = line.partition(":")
        if sep and name.strip().lower() == label:
            return [v for v in re.split(r"[\s,]+", rest) if v]
    return []
