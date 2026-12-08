"""First half of a circular import pair."""

from __future__ import annotations

import cycle_b
from hub import normalize_token


def step_a(flag: bool) -> str:
    """Execute step A and optionally delegate to step B."""
    cleaned = normalize_token("ALPHA")
    if flag:
        return cycle_b.step_b(False)
    return cleaned
