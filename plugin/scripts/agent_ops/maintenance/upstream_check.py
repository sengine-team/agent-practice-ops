"""Compare one upstream branch and its latest stable release."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .core import Release, Upstream, UpstreamSnapshot, compare_upstream
from .http import SourceError
from .jsonutil import JsonMap

if TYPE_CHECKING:
    from .draft import Draft
    from .store import CheckRecord, FindingRecord


def check_upstreams(draft: Draft) -> None:
    """Check every configured upstream. A failed source stays incomplete."""
    for upstream in draft.config.upstream:
        _one_upstream(draft, upstream)


def _one_upstream(draft: Draft, upstream: Upstream) -> None:
    key = f"upstream:{upstream.repo}"
    try:
        current = draft.github.upstream(upstream.repo, upstream.branch)
        previous = _previous_upstream(draft.previous.checks.get(key))
    except (SourceError, ValueError):
        draft.mark_incomplete(key)
        return
    changes = compare_upstream(upstream, previous, current)
    if changes is None:
        draft.mark_incomplete(key)
        return
    branch_subject = f"{upstream.repo}:{upstream.branch}"
    changed = {item.kind for item in changes}

    def owned(row: FindingRecord) -> bool:
        if row.kind not in changed:
            return False
        same_branch = row.kind == "upstream-branch" and row.subject == branch_subject
        same_release = row.kind == "upstream-release" and row.subject == upstream.repo
        return same_branch or same_release

    draft.drop(owned)
    draft.add(changes)
    draft.mark_ok(key, _dump_upstream(current))


def _previous_upstream(record: CheckRecord | None) -> UpstreamSnapshot | None:
    if record is None or record.snapshot is None:
        return None
    snap = record.snapshot
    if not isinstance(snap, JsonMap):
        raise ValueError("upstream snapshot")
    sha = snap.get("branch_sha")
    release = snap.get("release")
    if not isinstance(sha, str):
        raise ValueError("upstream snapshot")
    if release is None:
        return UpstreamSnapshot(sha, None)
    parsed = _release(release)
    if parsed is None:
        raise ValueError("upstream snapshot")
    return UpstreamSnapshot(sha, parsed)


def _release(value: object) -> Release | None:
    if not isinstance(value, JsonMap):
        return None
    ident, tag, peeled = value.get("id"), value.get("tag"), value.get("peeled_sha")
    if (
        not isinstance(ident, str)
        or not isinstance(tag, str)
        or not isinstance(peeled, str)
    ):
        return None
    return Release(ident, tag, peeled)


def _dump_upstream(snapshot: UpstreamSnapshot) -> dict[str, object]:
    release = snapshot.release
    body = (
        None
        if release is None
        else {"id": release.id, "peeled_sha": release.peeled_sha, "tag": release.tag}
    )
    return {"branch_sha": snapshot.branch_sha, "release": body}
