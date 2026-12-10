"""Release grants: the tags and pushes a dispatcher allows, and how they reach the worker."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping

RELEASE_AUTH_ENV = "AGENT_OPS_RELEASE_AUTH"
_PROJECTS_ROOT = Path("/mnt/work/projects")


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
                "pushes": [{"remote": p.remote, "ref": p.ref} for p in self.pushes],
            },
            separators=(",", ":"),
        )


def _str_pairs(raw: object, keys: tuple[str, str]) -> list[tuple[str, str]]:
    rows = [row for row in raw if isinstance(row, JsonObject)] if is_list(raw) else []
    pairs = [(row.get(keys[0]), row.get(keys[1])) for row in rows]
    return [(a, b) for a, b in pairs if isinstance(a, str) and isinstance(b, str)]


def grants_from_env(environ: Mapping[str, str]) -> ReleaseGrants:
    """Read release grants from the worker env; malformed input grants nothing."""
    data = loads_object(environ.get(RELEASE_AUTH_ENV, "") or "{}")
    if data is None:
        return ReleaseGrants()
    tags = _str_pairs(data.get("tags"), ("name", "commit"))
    pushes = _str_pairs(data.get("pushes"), ("remote", "ref"))
    return ReleaseGrants(
        tuple(TagGrant(n, c.lower()) for n, c in tags if n and c),
        tuple(PushGrant(r, f) for r, f in pushes if r and f),
    )


def resolve_repo_root(environ: Mapping[str, str], cwd: str) -> Path:
    """The dispatched worker's assigned repo, from ``AGENT_OPS_REPO`` or ``cwd``."""
    repo_raw = environ.get("AGENT_OPS_REPO", "").strip()
    if "/" in repo_raw:
        return Path(repo_raw).resolve()
    candidate = _PROJECTS_ROOT / repo_raw
    if repo_raw and candidate.is_dir():
        return candidate.resolve()
    return Path(cwd).resolve()
