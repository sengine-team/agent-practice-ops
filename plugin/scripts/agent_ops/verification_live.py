"""`plan verify --live`: resolve the installed agent-ops binary and verify it."""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

from agent_ops.verification_link_git import repository_ids
from agent_ops.verification_receipt import last_verdicts, receipts_for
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


def latest_live_verdicts(root: Path, plan: str) -> dict[str, str]:
    """Verdicts on the installed commit; a rolled-back install left later ones."""
    try:
        installed = resolve_live_binary()[1]
    except ValueError:
        installed = ""  # Nothing is installed yet.
    live = [
        row
        for row in receipts_for(str(root), plan, repository_ids)
        if row.get("mode") == "live"
    ]
    # Stop at the installed commit's last receipt: later ones are refused tries.
    # Earlier ones still answer for a unit the installed commit could not check.
    ran = [i for i, row in enumerate(live) if row.get("commit") == installed]
    return last_verdicts(live[: ran[-1] + 1] if ran else live)
