"""Typer CLI entry point for SymRay."""

from __future__ import annotations

import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import httpx
import typer

from symray import __version__
from symray.config import (
    Settings,
    get_settings,
    resolve_cache_dir,
    resolve_db_path_env,
    resolve_local_db_path,
)
from symray.core.analyzer import GraphAnalyzer
from symray.core.models import ParseResult, RepoMeta
from symray.core.registry import ParserRegistry
from symray.core.store import GraphStore
from symray.github.cache import SnapshotCache
from symray.github.fetcher import GitHubFetcher, GitHubFetchError
from symray.github.url_parser import GitHubUrlError, parse_github_target

app = typer.Typer(
    name="symray",
    help="Deterministic codebase dependency graph, health X-Ray, and GraphRAG CLI.",
    no_args_is_help=True,
)


@dataclass(frozen=True, slots=True)
class PrewarmItemResult:
    """Outcome for a single repository processed by `prewarm_showcase_cache`."""

    repo: str
    status: str  # "warmed" | "cached" | "failed"
    snapshot_id: str = ""
    node_count: int = 0
    edge_count: int = 0
    error: str = ""


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"symray {__version__}")
        raise typer.Exit()


def _index_local_directory(
    target: Path,
    db_path: Path,
    settings: Settings,
) -> tuple[RepoMeta, ParseResult, int, int]:
    """Parse a local directory and persist its dependency graph into `db_path`."""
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
    return meta, result, node_count, edge_count


def prewarm_showcase_cache(
    settings: Settings,
    *,
    repos: Sequence[str] | None = None,
    fetcher: GitHubFetcher | None = None,
    github_client: httpx.Client | None = None,
) -> list[PrewarmItemResult]:
    """Download and index configured showcase repositories into `SnapshotCache`."""
    targets = (
        [r.strip() for r in repos if r.strip()]
        if repos
        else [item.full_name for item in settings.showcase_repos]
    )
    cache = SnapshotCache(
        settings.cache_dir,
        ttl_seconds=settings.cache_ttl_seconds,
        max_bytes=settings.cache_max_bytes,
    )
    active_fetcher = fetcher or GitHubFetcher(settings, client=github_client)
    parser = ParserRegistry()
    outcomes: list[PrewarmItemResult] = []

    for slug in targets:
        try:
            target = parse_github_target(slug)
            resolved_ref, commit_sha, pr_info = active_fetcher.resolve_snapshot_metadata(target)
            hit = cache.get_cached_snapshot(
                owner=target.owner,
                repo=target.repo,
                commit_sha=commit_sha,
                subdir=target.subdir,
            )
            if hit is not None:
                snap, _meta, node_count, edge_count = hit
                outcomes.append(
                    PrewarmItemResult(
                        repo=target.full_name,
                        status="cached",
                        snapshot_id=snap.snapshot_id,
                        node_count=node_count,
                        edge_count=edge_count,
                    )
                )
                continue

            with active_fetcher.checkout_archive(
                target,
                resolved_ref=resolved_ref,
                commit_sha=commit_sha,
                pr_info=pr_info,
            ) as checkout:
                result = parser.parse_directory(
                    checkout.scan_root,
                    max_files=settings.max_py_files,
                )
                with tempfile.TemporaryDirectory(prefix="symray_prewarm_") as tmp_dir:
                    temp_db = Path(tmp_dir) / "snapshot.db"
                    with GraphStore(temp_db) as store:
                        store.save_graph(checkout.meta, result)
                        node_count, edge_count = store.counts()
                    stored = cache.store_snapshot(
                        owner=target.owner,
                        repo=target.repo,
                        commit_sha=commit_sha,
                        subdir=target.subdir,
                        source_db_path=temp_db,
                    )
                outcomes.append(
                    PrewarmItemResult(
                        repo=target.full_name,
                        status="warmed",
                        snapshot_id=stored.snapshot_id if stored is not None else "",
                        node_count=node_count,
                        edge_count=edge_count,
                    )
                )
        except (GitHubUrlError, GitHubFetchError, OSError, RuntimeError) as exc:
            outcomes.append(
                PrewarmItemResult(
                    repo=slug,
                    status="failed",
                    error=str(exc),
                )
            )

    return outcomes


@app.callback()
def _root_callback(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            "-V",
            callback=_version_callback,
            is_eager=True,
            help="Show the SymRay version and exit.",
        ),
    ] = False,
) -> None:
    """SymRay CLI root."""
    _ = version


def main() -> None:
    """Console script entry point for `symray`."""
    app()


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

    db_path = resolve_local_db_path(db_override=db, target_path=target)
    meta, result, node_count, edge_count = _index_local_directory(target, db_path, settings)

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
    """Run Codebase Health X-Ray analysis on an indexed SymRay database."""
    db_path = resolve_local_db_path(db_override=db, target_path=Path.cwd())
    env_db = resolve_db_path_env()
    if not db_path.exists() and db is None and not env_db:
        fallback = get_settings().db_path
        if fallback.exists():
            db_path = fallback
    if not db_path.exists():
        typer.secho(
            f"Error: database not found: {db_path}. Run 'symray index <path>' first.",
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
    path: Annotated[
        Path | None,
        typer.Argument(
            help="Optional local repository directory to index and serve immediately.",
        ),
    ] = None,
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
    """Start the SymRay FastAPI server and interactive web UI."""
    import uvicorn

    from symray.api.app import create_app

    base_settings = get_settings()
    resolved_cache = resolve_cache_dir()
    target_dir: Path | None = None

    if path is not None:
        target_dir = path.resolve()
        if not target_dir.is_dir():
            typer.secho(f"Error: directory not found: {path}", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=1)

    db_path = resolve_local_db_path(db_override=db, target_path=target_dir)
    settings = replace(base_settings, db_path=db_path, cache_dir=resolved_cache)

    if target_dir is not None:
        meta, _result, node_count, edge_count = _index_local_directory(
            target_dir, db_path, settings
        )
        typer.echo(
            f"Indexed '{meta.repo_name}' -> {db_path} ({node_count} nodes, {edge_count} edges)"
        )

    web_app = create_app(db_path=db_path, settings=settings)
    typer.echo(f"Serving SymRay at http://{host}:{port} (db: {db_path})")
    uvicorn.run(web_app, host=host, port=port, log_level="info")


@app.command("prewarm")
def prewarm_command(
    cache_dir: Annotated[
        Path | None,
        typer.Option("--cache-dir", help="SnapshotCache directory to populate."),
    ] = None,
    repo: Annotated[
        list[str] | None,
        typer.Option("--repo", "-r", help="Override showcase repo (owner/repo); repeatable."),
    ] = None,
) -> None:
    """Pre-populate SnapshotCache with configured showcase repositories."""
    base_settings = get_settings()
    resolved_cache = resolve_cache_dir(cache_override=cache_dir)
    settings = replace(base_settings, cache_dir=resolved_cache)

    outcomes = prewarm_showcase_cache(settings, repos=repo)
    failures = 0
    for item in outcomes:
        if item.status == "failed":
            failures += 1
            typer.secho(f"  [FAILED] {item.repo}: {item.error}", fg=typer.colors.RED, err=True)
        else:
            typer.echo(
                f"  [{item.status.upper()}] {item.repo} "
                f"(snapshot={item.snapshot_id}, {item.node_count} nodes, {item.edge_count} edges)"
            )
    if failures:
        raise typer.Exit(code=1)


@app.command("mcp")
def mcp_command(
    path: Annotated[
        Path,
        typer.Argument(help="Local repository directory to expose over MCP stdio."),
    ] = Path("."),
    db: Annotated[
        Path | None,
        typer.Option("--db", "-d", help="SQLite database path override."),
    ] = None,
    reindex: Annotated[
        bool,
        typer.Option("--reindex", help="Force fresh parse before starting the MCP loop."),
    ] = False,
) -> None:
    """Start the lightweight zero-dependency MCP stdio server for AI coding agents."""
    from symray.mcp.server import configure_stdio_logging, run_stdio_server

    configure_stdio_logging()
    target_dir = path.resolve()
    if not target_dir.is_dir():
        typer.secho(f"Error: directory not found: {path}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1)

    settings = get_settings()
    db_path = resolve_local_db_path(db_override=db, target_path=target_dir)

    if reindex or not db_path.exists():
        _index_local_directory(target_dir, db_path, settings)

    def _reindex() -> dict[str, object]:
        meta, result, node_count, edge_count = _index_local_directory(
            target_dir, db_path, settings
        )
        return {
            "status": "ok",
            "repo_name": meta.repo_name,
            "node_count": node_count,
            "edge_count": edge_count,
            "error_count": len(result.errors),
        }

    run_stdio_server(db_path=db_path, reindex_fn=_reindex)


if __name__ == "__main__":
    main()
