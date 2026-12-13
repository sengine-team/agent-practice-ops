"""Interactive tab label predicates."""

from __future__ import annotations

INTERACTIVE_PREFIX = "int:"


def is_interactive_label(label: str) -> bool:
    """True for legacy ``int:<slug>`` or workspace-prefixed ``<desk>-int-<slug>``."""
    return (
        label.startswith((INTERACTIVE_PREFIX, "oversee-int-", "chat-int-"))
        or ":ovr-int-" in label
        or (label.startswith("ovr:") and "-int-" in label)
    )
