"""CLI entrypoint decorated in Typer/Click style plus __main__ guard."""

from __future__ import annotations

from hub import record_metric
from pkg.sub.worker import run_worker


class _CliRegistry:
    def command(self):
        return lambda fn: fn


cli = _CliRegistry()


@cli.command()
def dispatch(job_name: str = "daily") -> dict[str, object]:
    """CLI command entrypoint."""
    record_metric("cli_start")
    return run_worker(job_name, 3)


if __name__ == "__main__":
    dispatch()
