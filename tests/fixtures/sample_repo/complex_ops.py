"""Module containing a deliberately high-complexity decision function."""

from __future__ import annotations


def evaluate_rules(records: list[dict[str, int]], threshold: int = 10) -> list[str]:
    """Evaluate records through many branches to exceed standard complexity thresholds."""
    results: list[str] = []
    filtered = [r for r in records if r.get("score", 0) > 0 and r.get("active", 1) == 1]

    for item in filtered:
        score = item.get("score", 0)
        kind = item.get("kind", 0)
        try:
            if score >= threshold * 2 and kind == 1:
                results.append("critical")
            elif score >= threshold or kind == 2:
                if item.get("flagged", 0):
                    results.append("flagged")
                else:
                    results.append("elevated")
            elif score == 5:
                results.append("neutral")
            elif score == 3:
                results.append("low")
            else:
                label = "ok" if kind == 0 else "other"
                results.append(label)
        except KeyError:
            results.append("error")

    while len(results) > 100:
        results.pop()

    return results
