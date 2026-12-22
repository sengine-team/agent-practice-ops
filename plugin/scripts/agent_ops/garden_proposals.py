"""Group and render the read-only proposal digest."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, NamedTuple

from agent_ops.garden_intake import Request
from agent_ops.garden_intake import scan as scan

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from pathlib import Path


def _safe(text: str) -> str:
    return re.sub(r"([\\`*_{}\[\]()<>#+!|~&])", r"\\\1", " ".join(text.split()))


@dataclass
class Group:
    items: dict[str, tuple[Request, Path]] = field(default_factory=dict)
    errors: dict[Path, str] = field(default_factory=dict)

    def collect(
        self, repo: Path, result: list[Request] | str, resolved: set[str]
    ) -> None:
        if isinstance(result, str):
            self.errors[repo] = result
            return
        for row in result:
            if row.key not in resolved:
                self.items.setdefault(row.key, (row, repo))

    def summary(self, name: str) -> str:
        unknown = sum(item.days is None for item, _ in self.items.values())
        old = len(self.items) - unknown
        gap = f", {len(self.errors)} unavailable (incomplete)" if self.errors else ""
        return f"Proposed backlog — {_safe(name)}: {old} aged 7+ days, {unknown} unknown age{gap}"

    def details(self, name: str) -> list[str]:
        lines = [f"## {self.summary(name)}", ""]
        for repo, message in sorted(self.errors.items()):
            lines.append(f"- Unavailable — {_safe(str(repo))} — {_safe(message)}")
        ordered = sorted(
            self.items.values(), key=lambda pair: (-(pair[0].days or 0), pair[0].key)
        )
        for req, repo in ordered:
            age = "unknown age" if req.days is None else f"{req.days} days"
            text = " — ".join(
                map(_safe, [req.key, req.title, age, str(repo), req.source, name])
            )
            lines.append(f"- {text}")
        return lines


type Checkout = tuple[Path, set[str], str, list[Request] | str]


def group(
    scans: Iterable[Checkout], resolved: set[str], allowed: frozenset[str] | None
) -> dict[str, Group]:
    groups: dict[str, Group] = {}
    for repo, owners, _, result in scans:
        for name in owners if allowed is None else owners.intersection(allowed):
            groups.setdefault(name, Group()).collect(repo, result, resolved)
    return groups


def render(
    groups: dict[str, Group], day: str, output: Path
) -> tuple[dict[str, str], str]:
    lines = [f"# Proposed requests on {day} UTC", ""]
    summaries: dict[str, str] = {}
    for name, bucket in sorted(groups.items()):
        if bucket.items or bucket.errors:
            summaries[name] = (
                f"{bucket.summary(name)} — [full list]({output.absolute().as_uri()})"
            )
            lines.extend([*bucket.details(name), ""])
    return summaries, "\n".join(lines)


class Digest(NamedTuple):
    summaries: dict[str, str]
    full: str

    def publish(
        self,
        output: Path,
        by_div: dict[str, list[str]],
        write: Callable[[Path, str], None],
    ) -> None:
        if self.summaries or output.exists():
            write(output, self.full)
        for name, line in self.summaries.items():
            by_div.setdefault(name, []).insert(0, line)

    def appendix(self, preview: bool) -> str:
        if not self.summaries:
            return ""
        if preview:
            return "\n" + self.full
        return "\n## Proposed requests\n\n" + "".join(
            f"- {s}\n" for s in self.summaries.values()
        )


def digest(
    scans: Iterable[Checkout],
    allowed: frozenset[str] | None,
    day: str,
    output: Path,
    dispositions: Callable[[], set[str]],
) -> Digest:
    try:
        resolved = dispositions()
    except (ValueError, OSError):
        warning = "Proposed backlog — incomplete (decision history unavailable)"
        affected = {
            name
            for _, owners, _, _ in scans
            for name in owners
            if allowed is None or name in allowed
        }
        return Digest(dict.fromkeys(affected, warning), warning + "\n")
    return Digest(*render(group(scans, resolved, allowed), day, output))
