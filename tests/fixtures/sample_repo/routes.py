"""Framework-style route entrypoints."""

from __future__ import annotations

from complex_ops import evaluate_rules
from hub import HubService


class _RouteRegistry:
    def get(self, path: str):
        return lambda fn: fn

    def post(self, path: str):
        return lambda fn: fn


app = _RouteRegistry()
router = _RouteRegistry()


@app.get("/health")
def health_check() -> dict[str, str]:
    """HTTP GET route entrypoint."""
    svc = HubService()
    return {"status": svc.process("OK")}


@router.post("/evaluate")
def evaluate_endpoint(payload: list[dict[str, int]]) -> list[str]:
    """HTTP POST route entrypoint."""
    return evaluate_rules(payload)
