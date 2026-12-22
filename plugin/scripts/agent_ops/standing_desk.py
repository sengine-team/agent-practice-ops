"""Clear a standing leader desk's inherited Agent Ops identity."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

from agent_ops.commands import make_runner
from agent_ops.divisions_io import is_oversee_workspace, live_workspace_label
from agent_ops.runs import ENV_RUN_ID, SESSION_ENVS

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping, MutableMapping


_INHERITED_BINDINGS = (*SESSION_ENVS, ENV_RUN_ID)
_WORKER_ENVS = ("AGENT_OPS_DISPATCH_ID", "AGENT_OPS_INTERACTIVE", "AGENT_RUNS_UNIT")
_WORKSPACE_LABEL_TIMEOUT_S = 1.0


@contextmanager
def detached_bindings(
    environ: MutableMapping[str, str], *, enabled: bool = True
) -> Generator[None]:
    """Temporarily clear inherited session and run identifiers for a leader desk."""
    if not enabled:
        yield
        return
    label = _standing_desk_label(environ)
    if label is None or not is_oversee_workspace(label):
        yield
        return

    removed: dict[str, str] = {}
    for key in _INHERITED_BINDINGS:
        value = environ.get(key, "")
        if value.strip():
            removed[key] = environ.pop(key)
    try:
        yield
    finally:
        environ.update(removed)


def _standing_desk_label(environ: Mapping[str, str]) -> str | None:
    if environ.get("HERDR_ENV") != "1" or any(
        environ.get(key, "").strip() for key in _WORKER_ENVS
    ):
        return None
    if not any(environ.get(key, "").strip() for key in _INHERITED_BINDINGS):
        return None
    workspace = environ.get("HERDR_WORKSPACE_ID", "").strip()
    if not workspace:
        return None
    label = _lookup_workspace_label(workspace)
    return label if isinstance(label, str) else None


def _lookup_workspace_label(workspace: str) -> object:
    herdr = make_runner("herdr", seconds=_WORKSPACE_LABEL_TIMEOUT_S)
    return live_workspace_label(herdr, workspace)
