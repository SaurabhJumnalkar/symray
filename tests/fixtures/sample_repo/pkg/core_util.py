"""Package-level utility imported via relative parent import."""

from __future__ import annotations


def format_label(prefix: str, name: str) -> str:
    """Build a standardized label string."""
    return f"{prefix}:{name}"
