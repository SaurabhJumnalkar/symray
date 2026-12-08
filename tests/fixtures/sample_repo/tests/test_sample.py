"""Tests inside the sample fixture repository."""

from __future__ import annotations

from hub import HubService, normalize_token
from pkg.sub.worker import run_worker


def test_hub_normalize() -> None:
    """Verify token normalization."""
    assert normalize_token("  Hello ") == "hello"


def test_worker_pipeline() -> None:
    """Verify worker integrates with hub."""
    svc = HubService()
    assert svc.process("RUN") == "run"
    result = run_worker("alpha", 5)
    assert result["label"] == "job:alpha"
