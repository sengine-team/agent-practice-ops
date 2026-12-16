"""Maintenance finding identities and revision hashes."""

from __future__ import annotations

import json
from dataclasses import dataclass
from hashlib import sha256
from typing import Literal

type Kind = Literal[
    "issue",
    "upstream-branch",
    "upstream-release",
    "dependency-update",
    "advisory",
    "coverage-gap",
    "ci-failure",
    "ci-missing",
]
# None represents an unavailable or incomplete source.
type Snapshot[T] = tuple[T, ...] | None


def digest(*parts: object) -> str:
    encoded = json.dumps(
        parts, ensure_ascii=True, sort_keys=True, separators=(",", ":")
    )
    return sha256(encoded.encode("ascii")).hexdigest()


def finding_id(repo_id: str, kind: Kind, subject: str) -> str:
    """Identify a finding across revisions within one configured repo."""
    return digest(repo_id, kind, subject)


@dataclass(frozen=True)
class Finding:
    kind: Kind
    subject: str
    revision: str
    actionable: bool

    def id_for(self, repo_id: str) -> str:
        return finding_id(repo_id, self.kind, self.subject)
