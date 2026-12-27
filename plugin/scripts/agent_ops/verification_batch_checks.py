"""Execute exact full batch checks and prepare a verified recovery commit."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops.verification_scratch import command, scratch_checkout

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops.verification_batch import Batch, Member

from agent_ops.verification_merge_checks import merge_limit as merge_limit
from agent_ops.verification_merge_checks import verify as verify


def _git_identity(batch: Batch) -> tuple[str, str]:
    """Resolve effective repo/global git identity before entering empty scratch HOME."""
    code_n, name = batch.run("config", "--get", "user.name")
    code_e, email = batch.run("config", "--get", "user.email")
    return (
        name if code_n == 0 and name else "agent-ops",
        email if code_e == 0 and email else "agent-ops@localhost",
    )


def _revert_commit(batch: Batch, members: list[Member]) -> str | None:
    failed = members[-1].merge
    name, email = _git_identity(batch)
    with scratch_checkout(batch.repo, failed) as scratch:

        def run(*args: str) -> tuple[int | None, str]:
            code, output, _ = command(["git", *args], scratch, 120)
            return code, output.strip()

        for member in reversed(members):
            if run("revert", "--no-commit", "-m", "1", member.merge)[0] != 0:
                return None
        if (
            run(
                "-c",
                f"user.name={name}",
                "-c",
                f"user.email={email}",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "--allow-empty",
                "-m",
                f"Revert failed verification batch {failed}",
            )[0]
            != 0
        ):
            return None
        if run("rev-parse", "HEAD^{tree}") != run(
            "rev-parse", f"{members[0].previous}^{{tree}}"
        ):
            return None
        code, sha = run("rev-parse", "HEAD")
        if code != 0 or not sha:
            return None
        # Keep the recovery commit reachable before removing its scratch checkout.
        if run("update-ref", _rollback_ref(failed), sha, "")[0] != 0:
            return None
        return sha


def _rollback_ref(failed: str) -> str:
    return f"refs/agent-ops/batch-recovery/{failed}"


def rollback_tip(batch: Batch, failed: str) -> str:
    code, sha = batch.run("rev-parse", "--verify", "-q", _rollback_ref(failed))
    return sha if code == 0 else ""


def revert(
    batch: Batch,
    members: list[Member],
    *,
    permit: Callable[[], bool] | None = None,
) -> str | None:
    """Verify the whole revert and recheck permission before advancing master."""
    failed = members[-1].merge
    sha = rollback_tip(batch, failed)
    if batch.tip() not in (failed, sha) or (permit is not None and not permit()):
        return None
    sha = sha or _revert_commit(batch, members) or ""
    if not sha or not restores_pre_batch_tree(batch, members[0].previous, failed, sha):
        return None
    if not verify(batch, sha).passed or (permit is not None and not permit()):
        return None
    return _advance_revert(batch, failed, sha)


def clean_target(batch: Batch) -> bool:
    return batch.run("symbolic-ref", "HEAD") == (0, batch.ref) and batch.run(
        "status", "--porcelain"
    ) == (0, "")


def _advance_revert(batch: Batch, failed: str, sha: str) -> str | None:
    if not clean_target(batch):
        return None
    if (tip := batch.tip()) == sha:
        return sha
    if tip != failed or batch.run("merge", "--ff-only", sha)[0] != 0:
        return None
    return sha if batch.tip() == sha else None


def restores_pre_batch_tree(
    batch: Batch, base: str, failed: str, recovered: str
) -> bool:
    code, tree = batch.run("rev-parse", f"{base}^{{tree}}")
    return code == 0 and batch.run(
        "rev-parse", f"{recovered}^1", f"{recovered}^{{tree}}"
    ) == (0, f"{failed}\n{tree}")
