"""Shared hub module imported and called across multiple components."""

from __future__ import annotations


class HubService:
    """Central coordination service."""

    def process(self, item: str) -> str:
        """Normalize and process an item."""
        return normalize_token(item)


def normalize_token(value: str) -> str:
    """Strip and lowercase a token."""
    return value.strip().lower()


def record_metric(name: str, count: int = 1) -> dict[str, int | str]:
    """Return a structured metric payload."""
    return {"name": normalize_token(name), "count": count}
