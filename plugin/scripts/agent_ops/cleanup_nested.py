"""Spot work that removing a worktree would destroy without any trace in its branch."""

from __future__ import annotations

from agent_ops.dispatch_worktree_readiness import (
    holds_nested_repo as holds_nested_repo,
)
