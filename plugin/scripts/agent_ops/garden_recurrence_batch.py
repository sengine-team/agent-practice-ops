"""Queue division summaries for recurring repair classes."""

from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
from typing import TYPE_CHECKING

from agent_ops import garden_repos, paths, runs, wake

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence, Set

    from agent_ops.garden_escalate import Entry


def _rank(line: str) -> tuple[int, str]:
    label, _, evidence = line.rpartition(" | commits ")
    revisions = evidence.partition(";")[0].split(", ") if evidence else []
    last = revisions[-1] if revisions else ""
    more = last[1:].removesuffix(" more") if last.startswith("+") else ""
    count = len(revisions) - 1 + int(more) if more.isdigit() else len(revisions)
    return -count, (label or line).partition("] ")[2]


def _queue_review(owner: str, line: str, now: float) -> str:
    """Queue one review per material revision using durable handoff receipts."""
    digest = sha256(line.encode()).hexdigest()
    title = line.partition(" [")[0]
    return wake.queue_handoff(
        wake.HandoffInput(owner, title, line, priority="normal"),
        now=now,
        receipt=f"h-garden-esc-review-{digest[:32]}",
    ).id


def queue_reviews(
    entries: Sequence[Entry],
    paused: Set[str],
    now: float,
    owner_for: Callable[[str], str],
) -> list[Entry]:
    """Queue detector reviews and return findings handled by the pass counter."""
    regular: list[Entry] = []
    recurrence: dict[str, list[str]] = defaultdict(list)
    for entry in entries:
        if owner := owner_for(entry.text):
            if owner in paused:
                continue
            if entry.text.startswith(garden_repos.REPAIR_PREFIX):
                recurrence[owner].append(entry.text)
            else:
                _ = _queue_review(owner, entry.text, now)
        else:
            regular.append(entry)
    for owner, findings in sorted(recurrence.items()):
        _queue_batch(owner, findings, now)
    return regular


def _label(line: str) -> str:
    """The repo and path of a finding, without its commit evidence."""
    return line.rpartition(" | commits ")[0] or line


def _queue_batch(owner: str, findings: Sequence[str], now: float) -> None:
    ranked = sorted(findings, key=_rank)
    labels = "\n".join(sorted({_label(line) for line in ranked}))
    receipt = sha256(f"{owner}\n{labels}".encode()).hexdigest()[:32]
    title = f"Class-Level Architecture Findings ({len(ranked)})"
    markdown = f"# {title} for {owner}\n\n" + "".join(f"- {line}\n" for line in ranked)
    digest = sha256(markdown.encode()).hexdigest()[:32]
    path = paths.state_dir() / "garden" / "recurrence" / f"{digest}.md"
    if not path.is_file():
        runs.atomic_write(path, markdown)
    preview = [
        f"- {label} ({-count} fix commits)" for count, label in map(_rank, ranked[:5])
    ]
    body = "\n".join([*preview, "", f"Full digest: {path}"])
    _ = wake.queue_handoff(
        wake.HandoffInput(owner, title, body, priority="normal"),
        now=now,
        receipt=f"h-garden-esc-recurrence-{receipt}",
    )
