"""`plan verify --live`: resolve the installed agent-ops binary and verify it."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

from agent_ops.verification_link_git import repository_ids
from agent_ops.verification_markdown import contract_section
from agent_ops.verification_receipt import receipts_for
from agent_ops.verification_run import owed_before
from agent_ops.verification_verify import VerifyRequest, verify_commit

_HEX_SHA = re.compile(r"^[0-9a-f]{40}$")


def resolve_live_binary(binary: Path | None = None) -> tuple[Path, str]:
    """Locate the installed agent-ops command and extract its 40-hex snapshot SHA."""
    candidates: list[Path] = []
    if binary is not None:
        candidates.append(binary)
    else:
        if bin_dir := os.environ.get("AGENT_RUNS_BIN_DIR"):
            candidates.append(Path(bin_dir) / "agent-ops")
        candidates.append(Path.home() / ".local" / "bin" / "agent-ops")
        if found := shutil.which("agent-ops"):
            candidates.append(Path(found))
    chosen = next((p for p in candidates if p.exists() or p.is_symlink()), None)
    if chosen is None:
        raise ValueError("cannot locate installed agent-ops binary")
    target = chosen.resolve()
    if not target.is_file() or not os.access(target, os.X_OK):
        raise ValueError(f"installed agent-ops binary is not executable: {chosen}")
    parts = target.parts
    if (
        len(parts) < 4
        or parts[-1] != "agent-ops"
        or parts[-2] != "scripts"
        or parts[-3] != "plugin"
        or not _HEX_SHA.match(parts[-4])
    ):
        raise ValueError(f"cannot determine installed commit from {chosen}")
    return chosen, parts[-4]


def verify_live(
    request: VerifyRequest,
    *,
    live_binary: Path | None = None,
    now: float | None = None,
) -> dict[str, object]:
    """Verify the installed agent-ops commit and run live checks against it."""
    binary, sha = resolve_live_binary(live_binary)
    return verify_commit(request, sha, "live", live_binary=binary, now=now)


def _had_contract(root: str, commit: str, plan: str) -> bool:
    """False only when ``commit`` is readable here and shows no contract in ``plan``."""

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        command = ["git", "-C", root, *args]
        return subprocess.run(command, capture_output=True, text=True, check=False)

    listed = git("ls-tree", "--name-only", commit, "--", plan)
    if listed.returncode != 0:
        return True
    if not listed.stdout.strip():
        return False
    shown = git("show", f"{commit}:{plan}")
    try:
        return shown.returncode != 0 or contract_section(shown.stdout)[0] is not None
    except ValueError:
        return True  # Malformed there, so it declared one.


def installed_verdicts(root: Path, plan: str) -> tuple[dict[str, str], str]:
    """What the build installed right now showed live; nothing else is owed.

    The second value warns that a regression in ``plan`` would go unnoticed.
    """
    try:
        installed = resolve_live_binary()[1]
    except ValueError:
        return {}, ""  # Nothing is installed yet.
    history = receipts_for(str(root), plan, repository_ids)
    proven = any(
        r.get("mode") == "live" and r.get("commit") == installed for r in history
    )
    if proven or not _had_contract(str(root), installed, plan):
        return owed_before(history, "live", installed), ""
    return {}, (
        f"{plan}: installed build {installed[:12]} has no live receipt, "
        "so a regression cannot be compared. To record one, run "
        f"`agent-ops plan verify {plan} --live` while that build is installed"
    )
