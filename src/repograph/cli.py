"""Typer CLI entry point for RepoGraph."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import typer

from repograph.config import get_settings
from repograph.core.models import RepoMeta
from repograph.core.python_parser import PythonAstParser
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
    """Parse a local Python repository and persist its graph to SQLite."""
    settings = get_settings()
    target = path.resolve()
    if not target.is_dir():
        typer.secho(f"Error: directory not found: {path}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1)

    db_path = db if db is not None else settings.db_path
    parser = PythonAstParser()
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


if __name__ == "__main__":
    app()
