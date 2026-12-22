"""Run scoped verification evidence in scratch for merge admission."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

from agent_ops.verification_tier import (
    PolicyError,
    TierDecision,
    classify_diff,
)
from agent_ops.verification_tier_policy import load_policy

__all__ = [
    "SCHEMA_VERSION",
    "EvidenceOutcome",
    "EvidenceRequest",
    "load_evidence",
    "render_evidence_summary",
    "run_merge_evidence",
]

SCHEMA_VERSION = 1
_TIER_RANK = {"docs": 0, "localized": 1, "full": 2}


@dataclass(frozen=True)
class EvidenceRequest:
    repo: Path
    base: str
    target: str
    candidate: str
    run_id: str
    unit_id: str = ""
    state_dir: Path | None = None
    force_full: bool = False


@dataclass(frozen=True)
class EvidenceOutcome:
    status: Literal["not-enrolled", "pass", "fail", "hold"]
    detail: str
    summary: str = ""
    result_id: str = ""
    merge_commit: str = ""
    decision: TierDecision | None = None


def _state_root(state_dir: Path | None) -> Path:
    if state_dir is not None:
        return state_dir / "verification"
    env_dir = os.environ.get("AGENT_OPS_STATE_DIR")
    if env_dir:
        return Path(env_dir) / "verification"
    xdg = os.environ.get("XDG_STATE_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "state"
    return base / "agent-ops" / "verification"


def render_evidence_summary(
    decision: TierDecision, merge_commit: str, result_id: str
) -> str:
    """Render the canonical gate-brief summary for a merge evidence run."""
    lines = [
        f"Tier: {decision.tier}",
        f"Base: {decision.base}",
        f"Target: {decision.target}",
        f"Candidate: {decision.candidate}",
        f"Merge: {merge_commit}",
        f"Recipe: v{decision.policy_version}:{decision.recipe_digest}",
    ]
    for i, cmd in enumerate(decision.commands):
        prefix = "Commands: " if i == 0 else "          "
        lines.append(f"{prefix}{' '.join(cmd)}")
    lines.append(f"Result: {result_id}")
    return "\n".join(lines)


def _stricter(a: TierDecision, b: TierDecision) -> TierDecision:
    return b if _TIER_RANK.get(b.tier, 2) > _TIER_RANK.get(a.tier, 2) else a


def _git_env() -> dict[str, str]:
    env = dict(os.environ)
    env.setdefault("GIT_AUTHOR_NAME", "agent-ops")
    env.setdefault("GIT_AUTHOR_EMAIL", "agent-ops@localhost")
    env.setdefault("GIT_COMMITTER_NAME", "agent-ops")
    env.setdefault("GIT_COMMITTER_EMAIL", "agent-ops@localhost")
    return env


def _run_commands(
    scratch: Path, commands: tuple[tuple[str, ...], ...], log_path: Path
) -> tuple[int, str]:
    wait_cmd = shutil.which("wait-for-cpu")
    if wait_cmd:
        _ = subprocess.run([wait_cmd], check=False)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    chunks: list[str] = []
    exit_code = 0
    for cmd in commands:
        res = subprocess.run(
            list(cmd),
            cwd=str(scratch),
            capture_output=True,
            text=True,
            check=False,
        )
        chunks.append(f"$ {' '.join(cmd)}\n{res.stdout}{res.stderr}\n")
        if res.returncode != 0:
            exit_code = res.returncode
            break
    _ = log_path.write_text("".join(chunks), encoding="utf-8")
    return exit_code, "".join(chunks)


def _append_record(root: Path, record: dict[str, object]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    path = root / "evidence.jsonl"
    with path.open("a", encoding="utf-8") as fh:
        _ = fh.write(json.dumps(record, sort_keys=True) + "\n")


def load_evidence(state_dir: Path | None = None) -> list[dict[str, object]]:
    """Load valid evidence records, ignoring unfamiliar schema versions."""
    path = _state_root(state_dir) / "evidence.jsonl"
    if not path.is_file():
        return []
    out: list[dict[str, object]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            obj: object = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            rec = cast("dict[str, object]", obj)
            if rec.get("schema_version") == SCHEMA_VERSION:
                out.append(rec)
    return out


def run_merge_evidence(req: EvidenceRequest) -> EvidenceOutcome:
    """Build a scratch merge, run its tiered recipe, and record structured evidence."""
    repo, base, target, candidate = req.repo, req.base, req.target, req.candidate
    run_id, unit_id, state_dir = req.run_id, req.unit_id, req.state_dir
    try:
        pol = load_policy(repo, target)
    except PolicyError as err:
        return EvidenceOutcome("hold", f"invalid verification policy: {err}")
    if pol is None:
        return EvidenceOutcome("not-enrolled", "repository has no verification policy")

    scratch = Path(tempfile.mkdtemp(prefix="agent-ops-verify-merge-"))
    try:
        add = subprocess.run(
            [
                "git",
                "-C",
                str(repo),
                "worktree",
                "add",
                "--detach",
                str(scratch),
                target,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if add.returncode != 0:
            return EvidenceOutcome("hold", "merge-preview-unavailable")
        merged = subprocess.run(
            ["git", "-C", str(scratch), "merge", "--no-ff", "--no-edit", candidate],
            capture_output=True,
            text=True,
            env=_git_env(),
            check=False,
        )
        if merged.returncode != 0:
            return EvidenceOutcome("hold", "merge-preview-unavailable")
        head = subprocess.run(
            ["git", "-C", str(scratch), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
        merge_commit = head.stdout.strip()
        cand_dec = classify_diff(
            repo, base, candidate, target, force_full=req.force_full
        )
        merge_dec = classify_diff(repo, target, merge_commit, target)
        decision = _stricter(cand_dec, merge_dec)

        result_id = f"ev-{int(time.time())}-{secrets.token_hex(4)}"
        root = _state_root(state_dir)
        log_path = root / "logs" / f"{result_id}.log"
        exit_code, _ = _run_commands(scratch, decision.commands, log_path)
        passed = exit_code == 0
        record: dict[str, object] = {
            "base": decision.base,
            "candidate": candidate,
            "commands": [list(c) for c in decision.commands],
            "exit_code": exit_code,
            "log_path": str(log_path),
            "merge_commit": merge_commit,
            "passed": passed,
            "policy_version": decision.policy_version,
            "reason": decision.reason,
            "recipe_digest": decision.recipe_digest,
            "repo": str(repo),
            "result_id": result_id,
            "run_id": run_id,
            "schema_version": SCHEMA_VERSION,
            "selectors": list(decision.selectors),
            "target": target,
            "tier": decision.tier,
            "timestamp": time.time(),
            "unit_id": unit_id,
        }
        _append_record(root, record)
        summary = render_evidence_summary(decision, merge_commit, result_id)
        if passed:
            return EvidenceOutcome(
                "pass",
                "scoped verification passed",
                summary,
                result_id,
                merge_commit,
                decision,
            )
        return EvidenceOutcome(
            "fail",
            f"scoped verification failed (exit {exit_code}, result {result_id})",
            summary,
            result_id,
            merge_commit,
            decision,
        )
    finally:
        _ = subprocess.run(
            ["git", "-C", str(repo), "worktree", "remove", "--force", str(scratch)],
            capture_output=True,
            text=True,
            check=False,
        )
        shutil.rmtree(scratch, ignore_errors=True)
