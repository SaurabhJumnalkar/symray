"""Second half of a circular import pair."""

from __future__ import annotations

import cycle_a


def step_b(recurse: bool) -> str:
    """Execute step B and optionally call back into step A."""
    if recurse:
        return cycle_a.step_a(False)
    return "beta"
