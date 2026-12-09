"""Typer CLI entry point for RepoGraph."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import typer

from repograph.config import get_settings
from repograph.core.analyzer import GraphAnalyzer
from repograph.core.models import RepoMeta
from repograph.core.registry import ParserRegistry
from repograph.core.store import GraphStore

app = typer.Typer(
    name="repograph",
    help="Deterministic codebase dependency graph, health X-Ray, and GraphRAG CLI.",
    no_args_is_help=True,
)


@app.callback()
def main() -> None:
    """RepoGraph CLI root."""


@app.command("index")
def index_repo(
    path: Annotated[
        Path,
        typer.Argument(help="Local repository directory to parse and index."),
    ],
    db: Annotated[
        Path | None,
        typer.Option("--db", "-d", help="SQLite database output path."),
    ] = None,
) -> None:
    """Parse a local repository (Python, JS/TS, Java) and persist its graph to SQLite."""
    settings = get_settings()
    target = path.resolve()
    if not target.is_dir():
        typer.secho(f"Error: directory not found: {path}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1)

    db_path = db if db is not None else settings.db_path
    parser = ParserRegistry()
    result = parser.parse_directory(target, max_files=settings.max_py_files)

    meta = RepoMeta(
        repo_name=target.name,
        source_url=target.as_posix(),
        ref="local",
        commit_sha="",
        subdir="",
        indexed_at=datetime.now(UTC).isoformat(),
    )

    with GraphStore(db_path) as store:
        store.save_graph(meta, result)
        node_count, edge_count = store.counts()

    typer.echo(
        f"Indexed '{meta.repo_name}' -> {db_path} "
        f"({node_count} nodes, {edge_count} edges, {len(result.errors)} errors)"
    )
    if result.errors:
        for err in result.errors:
            typer.secho(f"  Warning [{err.file_path}]: {err.error}", fg=typer.colors.YELLOW)


@app.command("analyze")
def analyze_repo(
    db: Annotated[
        Path | None,
        typer.Option("--db", "-d", help="SQLite database path to analyze."),
    ] = None,
    complexity_threshold: Annotated[
        int,
        typer.Option("--complexity-threshold", "-c", help="Minimum cyclomatic complexity to flag."),
    ] = 10,
) -> None:
    """Run Codebase Health X-Ray analysis on an indexed RepoGraph database."""
    settings = get_settings()
    db_path = db if db is not None else settings.db_path
    if not db_path.exists():
        typer.secho(
            f"Error: database not found: {db_path}. Run 'repograph index <path>' first.",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=1)

    with GraphStore(db_path) as store:
        meta = store.get_meta()
        report = GraphAnalyzer(store).analyze_health(
            complexity_threshold=complexity_threshold
        )

    s = report.summary
    typer.echo(
        f"Health X-Ray for '{meta.repo_name or db_path}' "
        f"({s.total_nodes} nodes, {s.total_edges} edges)"
    )
    typer.echo(
        f"  Circular Imports: {s.circular_imports} | "
        f"Hub Files: {s.hub_files} | "
        f"High Complexity (>={complexity_threshold}): {s.high_complexity} | "
        f"Dead Code: {s.dead_code}"
    )

    if report.cycles:
        typer.echo("\nCircular Imports:")
        for cycle in report.cycles:
            chain = " -> ".join([*cycle.files, cycle.files[0]])
            typer.echo(f"  - [{cycle.length}] {chain}")

    if report.hub_files:
        typer.echo("\nHub Files:")
        for hub in report.hub_files:
            typer.echo(
                f"  - {hub.file_path} (fan-in={hub.fan_in}, symbols={hub.symbol_count})"
            )

    if report.high_complexity:
        typer.echo(f"\nHigh Complexity (>={complexity_threshold}):")
        for fn in report.high_complexity:
            typer.echo(f"  - {fn.id} (complexity={fn.complexity}, L{fn.start_line}-{fn.end_line})")

    if report.dead_code:
        typer.echo("\nDead Code Candidates:")
        for sym in report.dead_code:
            typer.echo(f"  - {sym.id} ({sym.kind.value}, L{sym.start_line})")


@app.command("serve")
def serve_web(
    db: Annotated[
        Path | None,
        typer.Option("--db", "-d", help="SQLite database path to serve."),
    ] = None,
    host: Annotated[
        str,
        typer.Option("--host", "-h", help="Bind host for the web server."),
    ] = "127.0.0.1",
    port: Annotated[
        int,
        typer.Option("--port", "-p", help="Bind port for the web server."),
    ] = 8000,
) -> None:
    """Start the local RepoGraph FastAPI server and interactive web UI."""
    import uvicorn

    from repograph.api.app import create_app

    settings = get_settings()
    db_path = db if db is not None else settings.db_path
    web_app = create_app(db_path=db_path, settings=settings)
    typer.echo(f"Serving RepoGraph at http://{host}:{port} (db: {db_path})")
    uvicorn.run(web_app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    app()
