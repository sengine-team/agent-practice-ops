"""Verify worker receipts and apply reversible, field-only history changes."""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import brief_audit_git, brief_records, briefs, divisions_io
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Mapping


from agent_ops.brief_audit_restore import digest as digest
from agent_ops.brief_audit_restore import read as read
from agent_ops.brief_audit_restore import receipt_path as _receipt_path
from agent_ops.brief_audit_restore import source as source
from agent_ops.brief_audit_restore import undo as undo

_UNCERTAIN = re.compile(
    r"\b(?:next|still|should|requires?|later|not (?:yet|installed|run|deployed)|"
    r"remains?|fails|reinstall|unverified|unavailable|until|except|"
    r"holds?|blocked|please|do not|open|needs?|revisit|separate|must|"
    r"follow[- ]?on|out of scope|waiting|left to|to do)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class _Proposal:
    division: str
    expected: str
    evidence: briefs.WorkEvidence
    merged: Mapping[tuple[str, str], str]
    edits: Mapping[str, JsonObject]


def _proof(item: briefs.Brief, row: JsonObject, repo: str, sha: str) -> JsonObject:
    review = bool(_UNCERTAIN.search(f"{item.title} {item.summary}"))
    return JsonObject(
        repo=repo,
        commit=sha,
        dispatch=item.run_id,
        before=digest(row),
        review=review
        or not re.match(r"^gate: pass\b", item.title, re.IGNORECASE)
        or not item.is_worker_result,
    )


def inspect_rows(
    rows: Mapping[str, JsonObject],
    evidence: briefs.WorkEvidence,
    merged: Mapping[tuple[str, str], str],
    only: frozenset[str] | None = None,
    preview_cache: JsonObject | None = None,
) -> dict[str, JsonObject]:
    proofs: dict[str, JsonObject] = {}
    for key, row in rows.items():
        item = briefs.brief_from_json(row)
        if item is None or (only is not None and item.run_id not in only):
            continue
        repo = merged.get((item.division, item.run_id))
        if not repo or not all(
            (
                item.repo in (repo, Path(repo).name),
                item.severity == "info",
                row.get("resolved") is None,
                row.get("entries") in (None, []),
                row.get("handoff_id") in (None, ""),
                not item.merged_into,
                not item.handoff_id,
                item.work in ("", "history"),
                item.resolved is None,
                item.id not in evidence.protected,
                item.run_id not in evidence.protected,
                not evidence.incomplete,
            )
        ):
            continue
        if sha := brief_records.receipt_commit(item):
            proofs[key] = _proof(item, row, repo, sha)
    brief_audit_git.verify(proofs, preview_cache)
    return proofs


def changes(
    rows: Mapping[str, JsonObject], proofs: Mapping[str, JsonObject]
) -> dict[str, JsonObject]:
    return {
        k: v
        for k, v in proofs.items()
        if v["ancestry"] == "on master" and not v["review"] and "work" not in rows[k]
    }


def _edits(
    rows: Mapping[str, JsonObject],
    evidence: briefs.WorkEvidence,
    merged: Mapping[tuple[str, str], str],
    only: frozenset[str] | None,
) -> dict[str, JsonObject]:
    return changes(rows, inspect_rows(rows, evidence, merged, only))


def _apply(
    root: Path,
    path: Path,
    proposal: _Proposal,
) -> str:
    if not proposal.edits or digest(proposal.edits) != proposal.expected:
        raise ValueError("empty or changed history proposal")
    with divisions_io.file_lock(path):
        current = read(path)
        if proposal.evidence != briefs.work_evidence(
            root
        ) or proposal.merged != briefs.merged_dispatches(root):
            raise ValueError("work evidence changed")
        for key, proof in proposal.edits.items():
            row = current.get(key)
            if not isinstance(row, JsonObject) or digest(row) != proof.get("before"):
                raise ValueError("brief changed")
            row["work"] = "history"
        token = uuid.uuid4().hex
        receipt = _receipt_path(root, proposal.division, token)
        if receipt.exists() or receipt.is_symlink():
            raise ValueError("duplicate audit receipt")
        record = JsonObject(
            version=1,
            edits=JsonObject(proposal.edits),
            edits_digest=proposal.expected,
            division=proposal.division,
            token=token,
        )
        divisions_io.atomic_write(receipt, json.dumps(record, separators=(",", ":")))
        divisions_io.write_json_list(path, list(current.values()))
    return token


def apply(
    root: Path, division: str, expected: str, only: frozenset[str] | None = None
) -> str:
    path = source(root, division)
    rows = read(path)
    evidence = briefs.work_evidence(root)
    merged = briefs.merged_dispatches(root)
    proposal = _Proposal(
        division, expected, evidence, merged, _edits(rows, evidence, merged, only)
    )
    return _apply(root, path, proposal)


def _merge_history_eligible(
    item: briefs.Brief,
    row: JsonObject,
    repo: str,
    evidence: briefs.WorkEvidence,
) -> bool:
    return all(
        (
            not item.repo or item.repo in (repo, Path(repo).name),
            item.severity == "info",
            row.get("resolved") is None,
            item.resolved is None,
            row.get("handoff_id") in (None, ""),
            not item.handoff_id,
            not item.merged_into,
            not item.has_hold,
            not item.work,
            "work" not in row,
            item.id not in evidence.protected,
            item.run_id not in evidence.protected,
        )
    )


def _after_merge_edits(
    rows: Mapping[str, JsonObject],
    evidence: briefs.WorkEvidence,
    merged: Mapping[tuple[str, str], str],
    ids: frozenset[str],
) -> dict[str, JsonObject]:
    """Mark non-hold info briefs of merged dispatches as history."""
    if evidence.incomplete:
        return {}
    commit_proofs: dict[str, JsonObject] = {}
    plain_edits: dict[str, JsonObject] = {}
    for key, row in rows.items():
        item = briefs.brief_from_json(row)
        repo = merged.get((item.division, item.run_id)) if item else None
        if item is None or not repo or item.run_id not in ids:
            continue
        if not _merge_history_eligible(item, row, repo, evidence):
            continue
        if sha := brief_records.receipt_commit(item):
            commit_proofs[key] = _proof(item, row, repo, sha)
        else:
            plain_edits[key] = JsonObject(
                repo=repo, dispatch=item.run_id, before=digest(row)
            )
    if commit_proofs:
        brief_audit_git.verify(commit_proofs)
        plain_edits.update(
            {
                key: proof
                for key, proof in commit_proofs.items()
                if proof.get("ancestry") == "on master"
            }
        )
    return plain_edits


def after_merge(root: Path, ids: frozenset[str]) -> None:
    """A completed merge stays complete even if the receipt needs manual review."""
    try:
        merged = briefs.merged_dispatches(root)
        targets = {div for div, did in merged if did in ids}
        if not targets:
            return
        evidence = briefs.work_evidence(root)
    except (OSError, ValueError, KeyError):
        return
    for division in targets:
        try:
            path = source(root, division)
            rows = read(path)
            edits = _after_merge_edits(rows, evidence, merged, ids)
            if edits:
                proposal = _Proposal(division, digest(edits), evidence, merged, edits)
                _ = _apply(root, path, proposal)
        except (OSError, ValueError, KeyError):
            continue
