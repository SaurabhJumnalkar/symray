"""Worker module exercising relative imports and hub calls."""

from __future__ import annotations

import hub

from .. import core_util
from .helper import compute_value


def run_worker(name: str, amount: int) -> dict[str, object]:
    """Combine relative helper, parent util, and root hub calls."""
    scaled = compute_value(amount)
    label = core_util.format_label("job", name)
    metric = hub.record_metric(label, scaled)
    return {"label": label, "metric": metric}
