"""Dead code module with unused class and function."""

from __future__ import annotations


class UnusedService:
    """Class that is never instantiated or imported."""

    def dormant(self) -> int:
        """Unused method."""
        return 42


def orphan_function(x: int) -> int:
    """Top-level function with zero incoming references."""
    return x + 1
