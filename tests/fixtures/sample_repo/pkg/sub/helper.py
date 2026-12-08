"""Sibling helper imported via single-dot relative import."""

from __future__ import annotations


def compute_value(base: int, multiplier: int = 2) -> int:
    """Multiply a base integer."""
    return base * multiplier
