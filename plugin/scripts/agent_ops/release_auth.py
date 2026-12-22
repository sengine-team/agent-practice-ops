"""Release grants: the tags and pushes a dispatcher allows, and how they reach the worker."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from itertools import dropwhile
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

RELEASE_AUTH_ENV = "AGENT_OPS_RELEASE_AUTH"


@dataclass(frozen=True)
class TagGrant:
    """One tag the dispatcher authorized: exact name at an exact commit."""

    name: str
    commit: str


@dataclass(frozen=True)
class PushGrant:
    """One push the dispatcher authorized: exact remote and ref, never forced."""

    remote: str
    ref: str
    commit: str = ""


@dataclass(frozen=True)
class ReleaseGrants:
    """Everything a ``--mode release`` worker may tag or push."""

    tags: tuple[TagGrant, ...] = ()
    pushes: tuple[PushGrant, ...] = ()

    def to_env(self) -> str:
        """Encode the grants for the worker's ``AGENT_OPS_RELEASE_AUTH``."""
        return json.dumps(
            {
                "tags": [{"name": t.name, "commit": t.commit} for t in self.tags],
                "pushes": [
                    {
                        "remote": p.remote,
                        "ref": p.ref,
                        **({"commit": p.commit} if p.commit else {}),
                    }
                    for p in self.pushes
                ],
            },
            separators=(",", ":"),
        )


def _str_pairs(raw: object, keys: tuple[str, str]) -> list[tuple[str, str]]:
    from agent_ops.jsontypes import JsonObject, is_list

    rows = [row for row in raw if isinstance(row, JsonObject)] if is_list(raw) else []
    pairs = [(row.get(keys[0]), row.get(keys[1])) for row in rows]
    return [(a, b) for a, b in pairs if isinstance(a, str) and isinstance(b, str)]


def grants_from_env(environ: Mapping[str, str]) -> ReleaseGrants:
    """Read release grants from the worker env; malformed input grants nothing."""
    from agent_ops.jsontypes import JsonObject, is_list, loads_object

    data = loads_object(environ.get(RELEASE_AUTH_ENV, "") or "{}")
    if data is None:
        return ReleaseGrants()
    tags = _str_pairs(data.get("tags"), ("name", "commit"))
    raw = data.get("pushes")
    pushes = (
        [
            PushGrant(str(row["remote"]), str(row["ref"]), str(row.get("commit", "")))
            for row in raw
            if isinstance(row, JsonObject)
            and isinstance(row.get("remote"), str)
            and row.get("remote")
            and isinstance(row.get("ref"), str)
            and row.get("ref")
        ]
        if is_list(raw)
        else []
    )
    return ReleaseGrants(
        tuple(TagGrant(n, c.lower()) for n, c in tags if n and c),
        tuple(pushes),
    )


def resolve_repo_root(environ: Mapping[str, str], cwd: str) -> Path:
    """The dispatched worker's assigned repo, from ``AGENT_OPS_REPO`` or ``cwd``."""
    repo_raw = environ.get("AGENT_OPS_REPO", "").strip()
    if "/" in repo_raw:
        return Path(repo_raw).resolve()
    from agent_ops.projects_root import projects_root

    candidate = projects_root(environ) / repo_raw
    if repo_raw and candidate.is_dir():
        return candidate.resolve()
    return Path(cwd).resolve()


_SUB_SEPS = frozenset({"(", ")", "<(", ">(", "}"})
_PREFIX_RE = re.compile(
    r"^(?:if|then|elif|else|while|until|do|\{|!|command|exec|time|builtin|env|[A-Za-z_]\w*=.*)$"
)
_OUTER_RE = re.compile(r"'[^']*'|\"((?:\\.|[^\"\\])*)\"|`([^`]+)`")
_SUBST_RE = re.compile(r"\$\(((?:[^()]|\([^()]*\))+)\)|`([^`]+)`")


def _split_sub(seg: Sequence[str]) -> list[list[str]]:
    chunks: list[list[str]] = [[]]
    for tok in seg:
        chunks.append([]) if tok in _SUB_SEPS else chunks[-1].append(tok)
    return [w for c in chunks if (w := list(dropwhile(_PREFIX_RE.match, c)))]


def _embedded(command: str) -> list[str]:
    return [
        s.group(1) or s.group(2)
        for m in _OUTER_RE.finditer(command)
        if m.group(1) or m.group(2)
        for s in (_SUBST_RE.finditer(m.group(1)) if m.group(1) else (m,))
    ]


def extract_subcommands(
    command: str,
    split_fn: Callable[[str], list[list[str]] | None],
    *,
    depth: int = 0,
) -> list[list[str]] | None:
    """Split ``command`` into normalized subcommand word lists, or None if unparseable."""
    segments = split_fn(command)
    if segments is None:
        return None
    out = [w for seg in segments for w in _split_sub(seg)]
    if depth >= 2:
        return out
    for inner in _embedded(command):
        if nested := extract_subcommands(inner, split_fn, depth=depth + 1):
            out.extend(nested)
    return out
