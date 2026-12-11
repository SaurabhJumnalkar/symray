"""FastAPI backend factory and REST + URL-swap endpoints for SymRay."""

from __future__ import annotations

import concurrent.futures
import json
import tempfile
import threading
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

import httpx
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from symray.api.rate_limit import (
    SlidingWindowRateLimiter,
    enforce_rate_limit,
    extract_client_ip,
)
from symray.config import Settings, get_settings
from symray.core.analyzer import GraphAnalyzer, SymbolNotFoundError
from symray.core.models import (
    DependencyEdge,
    EdgeKind,
    HealthReport,
    ImpactResult,
    NodeKind,
    PathTrace,
    RepoMeta,
    SymbolNode,
)
from symray.core.registry import ParserRegistry
from symray.core.store import GraphStore
from symray.github.cache import LOCAL_SNAPSHOT_ID, SnapshotCache
from symray.github.fetcher import GitHubFetcher, GitHubFetchError, PullRequestInfo
from symray.github.pr_impact import PrImpactResult, analyze_pr_impact
from symray.github.url_parser import (
    GitHubTarget,
    GitHubUrlError,
    is_explicit_local_path,
    parse_github_target,
)
from symray.mcp import ToolExecutionError, get_tool_definitions, handle_jsonrpc_message
from symray.rag import (
    ByokCredentials,
    Citation,
    GraphRetriever,
    GraphVerificationSnapshot,
    LLMClient,
    LLMError,
    RagStatus,
    build_grounded_messages,
    extract_and_verify_citations,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"
INDEX_HTML = STATIC_DIR / "index.html"
FAVICON_SVG = STATIC_DIR / "favicon.svg"
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com; "
    "img-src 'self' data: blob:; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "object-src 'none'"
)
RESERVED_URL_PREFIXES = frozenset(
    {"api", "static", "docs", "redoc", "openapi.json", "favicon.ico", "mcp"}
)
MCP_MAX_BODY_BYTES = 64 * 1024
MCP_DEMO_NOTICE = (
    "Remote MCP demo — read-only access to the 3 prewarmed showcase repos. "
    "For local or private repos, install symray and run: symray mcp ."
)
MCP_DEMO_INSTRUCTIONS = (
    "SymRay Remote MCP Demo (read-only showcase repos: karpathy/nanoGPT, "
    "expressjs/express, auth0/java-jwt). Run 'symray mcp .' locally for your own repos."
)
MCP_SHOWCASE_ONLY_ERROR = (
    "Remote MCP is a demo limited to showcase repos (nanoGPT, express, java-jwt). "
    "Run 'symray mcp .' locally for your own repositories."
)


class StatusResponse(BaseModel):
    """Repository status and workspace mode payload."""

    public_mode: bool
    snapshot_id: str = LOCAL_SNAPSHOT_ID
    repo_meta: RepoMeta
    node_count: int
    edge_count: int


class HealthzResponse(BaseModel):
    """Container health and readiness check payload."""

    status: str = "ok"
    public_mode: bool
    cached_snapshots: int


class ShowcaseRepoItem(BaseModel):
    """Configured showcase repository and its current cache warmth."""

    owner: str
    repo: str
    full_name: str
    label: str
    language: str
    warm: bool
    snapshot_id: str | None = None
    node_count: int = 0
    edge_count: int = 0


class ShowcaseResponse(BaseModel):
    """List of configured showcase repositories."""

    public_mode: bool
    repos: list[ShowcaseRepoItem] = Field(default_factory=list)


class FolderCluster(BaseModel):
    """Folder-level grouping summary for optional graph clustering."""

    id: str
    folder: str
    node_ids: list[str] = Field(default_factory=list)
    file_count: int
    symbol_count: int


class GraphResponse(BaseModel):
    """Filtered graph nodes, edges, and optional folder clusters."""

    snapshot_id: str = LOCAL_SNAPSHOT_ID
    meta: RepoMeta
    nodes: list[SymbolNode] = Field(default_factory=list)
    edges: list[DependencyEdge] = Field(default_factory=list)
    clusters: list[FolderCluster] = Field(default_factory=list)


class ProofContextLine(BaseModel):
    """A single source line surrounding an edge's proof location."""

    line: int
    text: str
    is_target: bool = False


class EdgeProofResponse(BaseModel):
    """Exact file:line proof and source context for a dependency edge."""

    id: int
    source_id: str
    target_id: str
    kind: EdgeKind
    file_path: str
    source_line: int
    snippet: str
    context_lines: list[ProofContextLine] = Field(default_factory=list)


class IndexRequest(BaseModel):
    """Payload to index a local repository directory or public GitHub URL."""

    path: str | None = None
    url: str | None = None
    target: str | None = None


class IndexResponse(BaseModel):
    """Result returned after indexing a repository."""

    status: str
    snapshot_id: str = LOCAL_SNAPSHOT_ID
    repo_meta: RepoMeta
    node_count: int
    edge_count: int
    cached: bool = False


class PrImpactRequest(BaseModel):
    """Payload to analyze blast radius of a GitHub Pull Request."""

    url: str | None = None
    owner: str | None = None
    repo: str | None = None
    pr_number: int | None = None
    max_depth: int = Field(default=5, ge=1, le=20)


class PurgeCacheResponse(BaseModel):
    """Result of purging cached GitHub snapshots for a repository."""

    deleted: bool
    entries_removed: int


class ByokPayload(BaseModel):
    """Ephemeral per-request BYOK LLM endpoint configuration."""

    base_url: str
    api_key: str = Field(default="", repr=False)
    model: str = ""


class AskRequest(BaseModel):
    """Payload for GraphRAG question answering."""

    question: str = Field(..., min_length=1, max_length=4000)
    snapshot_id: str | None = None
    focus_node_id: str | None = None
    max_hops: int = Field(default=2, ge=0, le=5)
    max_nodes: int = Field(default=30, ge=1, le=100)
    byok: ByokPayload | None = None


class AskSubgraph(BaseModel):
    """Bounded subgraph metadata returned alongside an `AskResponse`."""

    node_ids: list[str] = Field(default_factory=list)
    edge_ids: list[int] = Field(default_factory=list)
    seed_ids: list[str] = Field(default_factory=list)


class AskResponse(BaseModel):
    """Grounded GraphRAG answer with verified citations and subgraph IDs."""

    answer: str
    citations: list[Citation] = Field(default_factory=list)
    subgraph: AskSubgraph
    provider: str
    model: str
    latency_ms: int


def _open_store(request: Request) -> GraphStore:
    """Open a GraphStore bound to the default/local SQLite database."""
    return GraphStore(request.app.state.db_path)


@contextmanager
def _open_snapshot_store(
    request: Request,
    snapshot_id: str | None = None,
) -> Iterator[tuple[GraphStore, str]]:
    """Open a short-lived GraphStore pinned to `snapshot_id`, with safe default fallback.

    - Explicit `gh_*` snapshot IDs are resolved strictly from `SnapshotCache` under a
      reader lease; missing or expired snapshots raise HTTP 404.
    - Explicit `"local"` opens `app.state.db_path`.
    - Omitted `snapshot_id` checks `app.state.active_snapshot_id` for backward compatibility
      with single-user CLI/test callers, falling back to `app.state.db_path`.
    """
    requested = (snapshot_id or "").strip()
    cache: SnapshotCache = request.app.state.snapshot_cache

    if requested and requested != LOCAL_SNAPSHOT_ID:
        with cache.acquire_snapshot(requested) as snap:
            if snap is None:
                raise HTTPException(
                    status_code=404,
                    detail=f"Snapshot not found or expired: {requested}",
                )
            with GraphStore(snap.db_file) as store:
                yield store, snap.snapshot_id
        return

    if not requested:
        active_id: str = request.app.state.active_snapshot_id
        if active_id and active_id != LOCAL_SNAPSHOT_ID:
            with cache.acquire_snapshot(active_id) as snap:
                if snap is not None:
                    with GraphStore(snap.db_file) as store:
                        yield store, snap.snapshot_id
                    return
            request.app.state.active_snapshot_id = LOCAL_SNAPSHOT_ID

    with _open_store(request) as store:
        yield store, LOCAL_SNAPSHOT_ID


def _normalize_subdir(subdir: str) -> str:
    return subdir.replace("\\", "/").strip("/")


def _build_folder_clusters(nodes: list[SymbolNode]) -> list[FolderCluster]:
    by_folder: dict[str, list[SymbolNode]] = defaultdict(list)
    for node in nodes:
        folder = node.file_path.rsplit("/", 1)[0] if "/" in node.file_path else "."
        by_folder[folder].append(node)

    clusters: list[FolderCluster] = []
    for folder in sorted(by_folder):
        group = by_folder[folder]
        file_count = sum(1 for n in group if n.kind == NodeKind.FILE)
        symbol_count = sum(1 for n in group if n.kind != NodeKind.FILE)
        clusters.append(
            FolderCluster(
                id=f"cluster:{folder}",
                folder=folder,
                node_ids=[n.id for n in group],
                file_count=file_count,
                symbol_count=symbol_count,
            )
        )
    return clusters


def _read_local_source_lines(meta: RepoMeta, file_path: str) -> list[str] | None:
    """Safely read UTF-8 source lines from a local repository root, or return None."""
    source_url = meta.source_url.strip()
    if not source_url or source_url.lower().startswith(("http://", "https://")):
        return None
    try:
        repo_root = Path(source_url).resolve()
        if not repo_root.is_dir():
            return None
        candidate = (repo_root / file_path).resolve()
        if not candidate.is_relative_to(repo_root) or not candidate.is_file():
            return None
        return candidate.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None


def _read_context_lines(
    meta: RepoMeta,
    file_path: str,
    source_line: int,
    snippet: str,
    radius: int = 3,
) -> list[ProofContextLine]:
    """Read safe surrounding source lines for a local repository proof location."""
    lines = _read_local_source_lines(meta, file_path)
    if lines is not None and 1 <= source_line <= len(lines):
        start = max(1, source_line - radius)
        end = min(len(lines), source_line + radius)
        return [
            ProofContextLine(
                line=ln,
                text=lines[ln - 1],
                is_target=(ln == source_line),
            )
            for ln in range(start, end + 1)
        ]

    if source_line > 0 and snippet:
        return [ProofContextLine(line=source_line, text=snippet, is_target=True)]
    return []


def _parse_directory_with_timeout(
    scan_root: Path,
    *,
    max_files: int,
    timeout_seconds: int,
):
    parser = ParserRegistry()
    if timeout_seconds <= 0:
        return parser.parse_directory(scan_root, max_files=max_files)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(parser.parse_directory, scan_root, max_files)
        try:
            return future.result(timeout=timeout_seconds)
        except concurrent.futures.TimeoutError as exc:
            raise HTTPException(
                status_code=504,
                detail=f"Repository parsing timed out after {timeout_seconds}s.",
            ) from exc


def _resolve_index_target(raw_target: str, public_mode: bool) -> GitHubTarget | None:
    """Determine whether `raw_target` is a GitHub target or local path.

    In `public_mode=True`, local paths are blocked with 403 without touching the host
    filesystem. In `public_mode=False`, existing local directories take precedence over
    `owner/repo` shorthand.
    """
    lowered = raw_target.lower()
    has_url_prefix = (
        lowered.startswith(("http://", "https://", "github.com/", "www.github.com/"))
        or "://" in raw_target
    )

    if public_mode:
        if is_explicit_local_path(raw_target):
            raise HTTPException(
                status_code=403,
                detail="Local filesystem indexing is disabled in public mode.",
            )
        if not has_url_prefix:
            try:
                return parse_github_target(raw_target)
            except GitHubUrlError as exc:
                raise HTTPException(
                    status_code=403,
                    detail="Local filesystem indexing is disabled in public mode.",
                ) from exc
        try:
            return parse_github_target(raw_target)
        except GitHubUrlError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    if has_url_prefix:
        try:
            return parse_github_target(raw_target)
        except GitHubUrlError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    if is_explicit_local_path(raw_target):
        return None

    candidate_dir = Path(raw_target).expanduser()
    if candidate_dir.is_dir():
        return None

    try:
        return parse_github_target(raw_target)
    except GitHubUrlError:
        return None


def _index_github_target(
    request: Request,
    target: GitHubTarget,
    *,
    resolved_ref: str | None = None,
    commit_sha: str | None = None,
    pr_info: PullRequestInfo | None = None,
) -> tuple[RepoMeta, int, int, bool, str]:
    app_settings: Settings = request.app.state.settings
    cache: SnapshotCache = request.app.state.snapshot_cache
    db_lock: threading.Lock = request.app.state.db_lock
    fetcher = GitHubFetcher(app_settings, client=request.app.state.github_client)

    try:
        if commit_sha is None or resolved_ref is None:
            resolved_ref, commit_sha, pr_info = fetcher.resolve_snapshot_metadata(target)

        hit = cache.get_cached_snapshot(
            owner=target.owner,
            repo=target.repo,
            commit_sha=commit_sha,
            subdir=target.subdir,
        )
        if hit is not None:
            snap, meta, node_count, edge_count = hit
            request.app.state.active_snapshot_id = snap.snapshot_id
            return meta, node_count, edge_count, True, snap.snapshot_id

        enforce_rate_limit(
            request,
            bucket="index",
            limit=app_settings.rate_limit_index_per_10m,
            detail=(
                "Rate limit exceeded for indexing new GitHub repositories. "
                "Please wait and try again, or load a cached snapshot."
            ),
        )

        with fetcher.checkout_archive(
            target,
            resolved_ref=resolved_ref,
            commit_sha=commit_sha,
            pr_info=pr_info,
        ) as checkout:
            result = _parse_directory_with_timeout(
                checkout.scan_root,
                max_files=app_settings.max_py_files,
                timeout_seconds=app_settings.parse_timeout_seconds,
            )
            with tempfile.TemporaryDirectory(prefix="symray_idx_") as tmp_dir:
                temp_db_path = Path(tmp_dir) / "snapshot.db"
                with GraphStore(temp_db_path) as store:
                    store.save_graph(checkout.meta, result)
                    node_count, edge_count = store.counts()
                stored = cache.store_snapshot(
                    owner=target.owner,
                    repo=target.repo,
                    commit_sha=commit_sha,
                    subdir=target.subdir,
                    source_db_path=temp_db_path,
                )
            if stored is not None:
                request.app.state.active_snapshot_id = stored.snapshot_id
                return checkout.meta, node_count, edge_count, False, stored.snapshot_id

            with db_lock, _open_store(request) as store:
                store.save_graph(checkout.meta, result)
                node_count, edge_count = store.counts()
            request.app.state.active_snapshot_id = LOCAL_SNAPSHOT_ID
            return checkout.meta, node_count, edge_count, False, LOCAL_SNAPSHOT_ID
    except GitHubFetchError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


def _list_warm_showcase_snapshots(
    cache: SnapshotCache,
    settings: Settings,
) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    for repo_cfg in settings.showcase_repos:
        latest = cache.find_latest_for_repo(repo_cfg.owner, repo_cfg.repo)
        if latest is not None:
            items.append(
                {
                    "repo": repo_cfg.full_name,
                    "snapshot_id": latest.snapshot_id,
                    "language": repo_cfg.language,
                }
            )
    return items


@contextmanager
def _open_mcp_snapshot_store(
    request: Request,
    requested_snapshot_id: str | None,
) -> Iterator[GraphStore]:
    """Open a lease-pinned `GraphStore` for remote MCP `tools/call`."""
    app_settings: Settings = request.app.state.settings
    cache: SnapshotCache = request.app.state.snapshot_cache
    requested = (requested_snapshot_id or "").strip()

    if app_settings.public_mode:
        showcase_slugs = {r.full_name.lower() for r in app_settings.showcase_repos}
        warm_showcases = _list_warm_showcase_snapshots(cache, app_settings)

        if requested == LOCAL_SNAPSHOT_ID:
            raise ToolExecutionError(MCP_SHOWCASE_ONLY_ERROR)

        target_id = requested
        if not target_id:
            if not warm_showcases:
                configured = ", ".join(r.full_name for r in app_settings.showcase_repos)
                raise ToolExecutionError(
                    "No showcase snapshots are currently cached (list_snapshots: []). "
                    f"Configured showcase repos: {configured}. "
                    "Run 'symray mcp .' locally for your own repositories."
                )
            target_id = warm_showcases[0]["snapshot_id"]

        with cache.acquire_snapshot(target_id) as snap:
            if snap is None:
                hint = (
                    ", ".join(f"{item['repo']}={item['snapshot_id']}" for item in warm_showcases)
                    or "none"
                )
                raise ToolExecutionError(
                    f"Snapshot not found or expired: {target_id}. "
                    f"Available showcase snapshots (list_snapshots): {hint}."
                )
            slug = f"{snap.owner}/{snap.repo}".lower()
            if slug not in showcase_slugs:
                raise ToolExecutionError(MCP_SHOWCASE_ONLY_ERROR)
            with GraphStore(snap.db_file) as store:
                yield store
        return

    if requested and requested != LOCAL_SNAPSHOT_ID:
        with cache.acquire_snapshot(requested) as snap:
            if snap is None:
                raise ToolExecutionError(f"Snapshot not found or expired: {requested}")
            with GraphStore(snap.db_file) as store:
                yield store
        return

    if not requested:
        active_id: str = request.app.state.active_snapshot_id
        if active_id and active_id != LOCAL_SNAPSHOT_ID:
            with cache.acquire_snapshot(active_id) as snap:
                if snap is not None:
                    with GraphStore(snap.db_file) as store:
                        yield store
                    return
            request.app.state.active_snapshot_id = LOCAL_SNAPSHOT_ID

    with _open_store(request) as store:
        yield store


def create_app(
    db_path: Path | str | None = None,
    settings: Settings | None = None,
    github_client: httpx.Client | None = None,
    llm_client: httpx.Client | None = None,
    rate_limiter: SlidingWindowRateLimiter | None = None,
    mcp_rate_limiter: SlidingWindowRateLimiter | None = None,
) -> FastAPI:
    """Create and configure the SymRay FastAPI application."""
    resolved_settings = settings or get_settings()
    resolved_db = Path(db_path) if db_path is not None else resolved_settings.db_path

    application = FastAPI(
        title="SymRay",
        description="Deterministic codebase dependency graph and intelligence API.",
        version="0.1.0",
    )
    application.state.settings = resolved_settings
    application.state.db_path = resolved_db
    application.state.db_lock = threading.Lock()
    application.state.active_snapshot_id = LOCAL_SNAPSHOT_ID
    application.state.github_client = github_client
    application.state.llm_client = llm_client
    application.state.rate_limiter = rate_limiter or SlidingWindowRateLimiter(
        window_seconds=resolved_settings.rate_limit_window_seconds
    )
    application.state.mcp_rate_limiter = mcp_rate_limiter or SlidingWindowRateLimiter(
        window_seconds=60
    )
    application.state.snapshot_cache = SnapshotCache(
        resolved_settings.cache_dir,
        ttl_seconds=resolved_settings.cache_ttl_seconds,
        max_bytes=resolved_settings.cache_max_bytes,
        seed_cache_dir=resolved_settings.seed_cache_dir,
    )

    application.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    application.add_middleware(GZipMiddleware, minimum_size=500)

    @application.middleware("http")
    async def security_and_cache_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault(
            "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
        )
        response.headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
        if request.url.path == "/" or request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @application.get("/", include_in_schema=False)
    def serve_index() -> FileResponse:
        return FileResponse(
            INDEX_HTML,
            media_type="text/html",
            headers={"Cache-Control": "no-store"},
        )

    @application.get("/favicon.ico", include_in_schema=False)
    def serve_favicon() -> FileResponse:
        return FileResponse(FAVICON_SVG, media_type="image/svg+xml")

    @application.get("/api/healthz", response_model=HealthzResponse)
    def api_healthz(request: Request) -> HealthzResponse:
        cache: SnapshotCache = request.app.state.snapshot_cache
        return HealthzResponse(
            status="ok",
            public_mode=bool(request.app.state.settings.public_mode),
            cached_snapshots=cache.count_fresh(),
        )

    @application.get("/api/showcase", response_model=ShowcaseResponse)
    def api_showcase(request: Request) -> ShowcaseResponse:
        app_settings: Settings = request.app.state.settings
        cache: SnapshotCache = request.app.state.snapshot_cache
        items: list[ShowcaseRepoItem] = []
        for repo_cfg in app_settings.showcase_repos:
            latest = cache.find_latest_for_repo(repo_cfg.owner, repo_cfg.repo)
            if latest is not None:
                node_count = 0
                edge_count = 0
                with cache.acquire_snapshot(latest.snapshot_id) as pinned:
                    if pinned is not None:
                        with GraphStore(pinned.db_file) as store:
                            node_count, edge_count = store.counts()
                items.append(
                    ShowcaseRepoItem(
                        owner=repo_cfg.owner,
                        repo=repo_cfg.repo,
                        full_name=repo_cfg.full_name,
                        label=repo_cfg.label or repo_cfg.repo,
                        language=repo_cfg.language,
                        warm=True,
                        snapshot_id=latest.snapshot_id,
                        node_count=node_count,
                        edge_count=edge_count,
                    )
                )
            else:
                items.append(
                    ShowcaseRepoItem(
                        owner=repo_cfg.owner,
                        repo=repo_cfg.repo,
                        full_name=repo_cfg.full_name,
                        label=repo_cfg.label or repo_cfg.repo,
                        language=repo_cfg.language,
                        warm=False,
                    )
                )
        return ShowcaseResponse(
            public_mode=bool(app_settings.public_mode),
            repos=items,
        )

    @application.get("/api/status", response_model=StatusResponse)
    def api_status(
        request: Request,
        snapshot_id: Annotated[str | None, Query()] = None,
    ) -> StatusResponse:
        with _open_snapshot_store(request, snapshot_id) as (store, resolved_id):
            meta = store.get_meta()
            node_count, edge_count = store.counts()
        return StatusResponse(
            public_mode=bool(request.app.state.settings.public_mode),
            snapshot_id=resolved_id,
            repo_meta=meta,
            node_count=node_count,
            edge_count=edge_count,
        )

    @application.get("/api/graph", response_model=GraphResponse)
    def api_graph(
        request: Request,
        hide_tests: Annotated[bool, Query()] = False,
        subdir: Annotated[str, Query()] = "",
        cluster: Annotated[bool, Query()] = False,
        snapshot_id: Annotated[str | None, Query()] = None,
    ) -> GraphResponse:
        with _open_snapshot_store(request, snapshot_id) as (store, resolved_id):
            meta = store.get_meta()
            nodes = store.get_nodes(hide_tests=hide_tests)

            norm_subdir = _normalize_subdir(subdir)
            if norm_subdir:
                prefix = f"{norm_subdir}/"
                nodes = [
                    n
                    for n in nodes
                    if n.file_path == norm_subdir or n.file_path.startswith(prefix)
                ]

            allowed_ids = {n.id for n in nodes}
            edges = [
                e
                for e in store.get_edges(hide_tests=hide_tests)
                if e.source_id in allowed_ids and e.target_id in allowed_ids
            ]
        clusters = _build_folder_clusters(nodes) if cluster else []

        return GraphResponse(
            snapshot_id=resolved_id,
            meta=meta,
            nodes=nodes,
            edges=edges,
            clusters=clusters,
        )

    @application.get("/api/edge/{edge_id}/proof", response_model=EdgeProofResponse)
    def api_edge_proof(
        edge_id: int,
        request: Request,
        snapshot_id: Annotated[str | None, Query()] = None,
    ) -> EdgeProofResponse:
        with _open_snapshot_store(request, snapshot_id) as (store, _resolved_id):
            edge = store.get_edge(edge_id)
            if edge is None or edge.id is None:
                raise HTTPException(status_code=404, detail=f"Edge not found: {edge_id}")

            source_node = store.get_node(edge.source_id)
            file_path = (
                source_node.file_path
                if source_node is not None
                else edge.source_id.split("::", 1)[0]
            )
            meta = store.get_meta()

        context_lines = _read_context_lines(
            meta=meta,
            file_path=file_path,
            source_line=edge.source_line,
            snippet=edge.snippet,
        )
        return EdgeProofResponse(
            id=edge.id,
            source_id=edge.source_id,
            target_id=edge.target_id,
            kind=edge.kind,
            file_path=file_path,
            source_line=edge.source_line,
            snippet=edge.snippet,
            context_lines=context_lines,
        )

    @application.get("/api/impact/{symbol_id:path}", response_model=ImpactResult)
    def api_impact(
        symbol_id: str,
        request: Request,
        max_depth: Annotated[int, Query(ge=1, le=20)] = 5,
        snapshot_id: Annotated[str | None, Query()] = None,
    ) -> ImpactResult:
        with _open_snapshot_store(request, snapshot_id) as (store, _resolved_id):
            try:
                return GraphAnalyzer(store).get_impact(symbol_id, max_depth=max_depth)
            except SymbolNotFoundError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc

    @application.get("/api/path", response_model=PathTrace)
    def api_path(
        request: Request,
        source_id: Annotated[str, Query(alias="from", min_length=1)],
        target_id: Annotated[str, Query(alias="to", min_length=1)],
        snapshot_id: Annotated[str | None, Query()] = None,
    ) -> PathTrace:
        with _open_snapshot_store(request, snapshot_id) as (store, _resolved_id):
            return GraphAnalyzer(store).trace_path(source_id, target_id)

    @application.get("/api/health", response_model=HealthReport)
    def api_health(
        request: Request,
        complexity_threshold: Annotated[int, Query(ge=1, le=200)] = 10,
        snapshot_id: Annotated[str | None, Query()] = None,
    ) -> HealthReport:
        with _open_snapshot_store(request, snapshot_id) as (store, _resolved_id):
            return GraphAnalyzer(store).analyze_health(complexity_threshold=complexity_threshold)

    @application.post("/api/index", response_model=IndexResponse)
    def api_index(payload: IndexRequest, request: Request) -> IndexResponse:
        app_settings: Settings = request.app.state.settings
        raw_target = (payload.path or payload.url or payload.target or "").strip()
        if not raw_target:
            raise HTTPException(
                status_code=400,
                detail="Provide a local repository path or public GitHub URL to index.",
            )

        gh_target = _resolve_index_target(raw_target, app_settings.public_mode)
        if gh_target is not None:
            meta, node_count, edge_count, cached, snapshot_id = _index_github_target(
                request, gh_target
            )
            return IndexResponse(
                status="ok",
                snapshot_id=snapshot_id,
                repo_meta=meta,
                node_count=node_count,
                edge_count=edge_count,
                cached=cached,
            )

        target_dir = Path(raw_target).expanduser().resolve()
        if not target_dir.is_dir():
            raise HTTPException(
                status_code=400,
                detail=f"Directory not found: {raw_target}",
            )

        result = _parse_directory_with_timeout(
            target_dir,
            max_files=app_settings.max_py_files,
            timeout_seconds=app_settings.parse_timeout_seconds,
        )
        meta = RepoMeta(
            repo_name=target_dir.name,
            source_url=target_dir.as_posix(),
            ref="local",
            commit_sha="",
            subdir="",
            indexed_at=datetime.now(UTC).isoformat(),
        )
        with request.app.state.db_lock, _open_store(request) as store:
            store.save_graph(meta, result)
            node_count, edge_count = store.counts()
        request.app.state.active_snapshot_id = LOCAL_SNAPSHOT_ID
        return IndexResponse(
            status="ok",
            snapshot_id=LOCAL_SNAPSHOT_ID,
            repo_meta=meta,
            node_count=node_count,
            edge_count=edge_count,
            cached=False,
        )

    @application.post("/api/pr-impact", response_model=PrImpactResult)
    def api_pr_impact(payload: PrImpactRequest, request: Request) -> PrImpactResult:
        raw_url = (payload.url or "").strip()
        try:
            if raw_url:
                target = parse_github_target(raw_url)
            elif payload.owner and payload.repo and payload.pr_number is not None:
                target = parse_github_target(
                    f"{payload.owner.strip()}/{payload.repo.strip()}/pull/{payload.pr_number}"
                )
            else:
                raise HTTPException(
                    status_code=400,
                    detail="Provide a GitHub pull request URL or owner/repo/pr_number.",
                )
        except GitHubUrlError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if target.kind != "pull" or target.pr_number is None:
            raise HTTPException(
                status_code=400,
                detail="PR impact requires a GitHub pull request URL (/pull/<id>).",
            )

        app_settings: Settings = request.app.state.settings
        fetcher = GitHubFetcher(app_settings, client=request.app.state.github_client)
        try:
            pr_info, pr_files = fetcher.fetch_pr_files(
                target.owner,
                target.repo,
                target.pr_number,
            )
        except GitHubFetchError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

        _, _, _, cached, snapshot_id = _index_github_target(
            request,
            target,
            resolved_ref=pr_info.head_ref,
            commit_sha=pr_info.head_sha,
            pr_info=pr_info,
        )
        with _open_snapshot_store(request, snapshot_id) as (store, resolved_id):
            return analyze_pr_impact(
                store,
                owner=target.owner,
                repo=target.repo,
                pr_info=pr_info,
                pr_files=pr_files,
                cached=cached,
                max_depth=payload.max_depth,
                snapshot_id=resolved_id,
            )

    @application.delete("/api/cache/{owner}/{repo}", response_model=PurgeCacheResponse)
    def api_purge_cache(owner: str, repo: str, request: Request) -> PurgeCacheResponse:
        try:
            target = parse_github_target(f"{owner}/{repo}")
        except GitHubUrlError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        cache: SnapshotCache = request.app.state.snapshot_cache
        removed = cache.purge(target.owner, target.repo)
        return PurgeCacheResponse(deleted=removed > 0, entries_removed=removed)

    @application.get("/api/rag/status", response_model=RagStatus)
    def api_rag_status(request: Request) -> RagStatus:
        app_settings: Settings = request.app.state.settings
        llm = LLMClient(app_settings, client=request.app.state.llm_client)
        return llm.check_status()

    @application.post("/api/ask", response_model=AskResponse)
    def api_ask(payload: AskRequest, request: Request) -> AskResponse:
        question = payload.question.strip()
        if not question:
            raise HTTPException(status_code=400, detail="Question must not be empty.")

        app_settings: Settings = request.app.state.settings
        enforce_rate_limit(
            request,
            bucket="ask",
            limit=app_settings.rate_limit_ask_per_10m,
            detail="Rate limit exceeded for Ask GraphRAG queries. Please wait and try again.",
        )

        llm = LLMClient(app_settings, client=request.app.state.llm_client)
        byok_creds = (
            ByokCredentials(
                base_url=payload.byok.base_url,
                api_key=payload.byok.api_key,
                model=payload.byok.model,
            )
            if payload.byok is not None
            else None
        )
        try:
            llm.resolve_target(byok=byok_creds)
        except LLMError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

        # Open SQLite strictly to retrieve context and citation snapshot; close before HTTP call.
        with _open_snapshot_store(request, payload.snapshot_id) as (store, _resolved_id):
            node_count, _ = store.counts()
            if node_count == 0:
                raise HTTPException(
                    status_code=400,
                    detail="No repository is currently indexed. Index a repository first.",
                )
            context_pack = GraphRetriever().retrieve(
                store,
                question,
                focus_node_id=payload.focus_node_id,
                max_hops=payload.max_hops,
                max_nodes=payload.max_nodes,
                public_mode=app_settings.public_mode,
            )
            snapshot = GraphVerificationSnapshot.from_store(store)

        messages = build_grounded_messages(
            question,
            context_pack,
            focus_node_id=payload.focus_node_id,
        )
        try:
            chat_result = llm.chat(messages, byok=byok_creds)
        except LLMError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

        citations = extract_and_verify_citations(chat_result.answer, snapshot)
        return AskResponse(
            answer=chat_result.answer,
            citations=citations,
            subgraph=AskSubgraph(
                node_ids=[n.id for n in context_pack.nodes],
                edge_ids=[e.id for e in context_pack.edges if e.id is not None],
                seed_ids=context_pack.seed_ids,
            ),
            provider=chat_result.provider,
            model=chat_result.model,
            latency_ms=chat_result.latency_ms,
        )

    @application.get("/mcp")
    def mcp_discovery(request: Request) -> dict[str, Any]:
        app_settings: Settings = request.app.state.settings
        if not app_settings.enable_remote_mcp:
            raise HTTPException(
                status_code=503,
                detail="Remote MCP is disabled. Install symray and run 'symray mcp .' locally.",
            )
        tool_names = [tool["name"] for tool in get_tool_definitions(include_reindex=False)]
        if app_settings.public_mode:
            cache: SnapshotCache = request.app.state.snapshot_cache
            return {
                "name": "symray",
                "protocol": "mcp",
                "transport": "streamable-http",
                "endpoint": "/mcp",
                "mode": "demo",
                "notice": MCP_DEMO_NOTICE,
                "showcase_snapshots": _list_warm_showcase_snapshots(cache, app_settings),
                "tools": tool_names,
            }
        return {
            "name": "symray",
            "protocol": "mcp",
            "transport": "streamable-http",
            "endpoint": "/mcp",
            "mode": "local",
            "tools": tool_names,
        }

    @application.post("/mcp")
    async def mcp_endpoint(
        request: Request,
        snapshot_id: Annotated[str | None, Query()] = None,
    ) -> Response:
        app_settings: Settings = request.app.state.settings
        if not app_settings.enable_remote_mcp:
            raise HTTPException(
                status_code=503,
                detail="Remote MCP is disabled. Install symray and run 'symray mcp .' locally.",
            )

        if app_settings.effective_rate_limit_enabled and app_settings.mcp_rate_limit_per_min > 0:
            mcp_limiter: SlidingWindowRateLimiter = request.app.state.mcp_rate_limiter
            client_ip = extract_client_ip(request, trust_proxy=app_settings.trust_proxy)
            decision = mcp_limiter.check_and_consume(
                "mcp", client_ip, app_settings.mcp_rate_limit_per_min
            )
            if not decision.allowed:
                raise HTTPException(
                    status_code=429,
                    detail=(
                        "Rate limit exceeded for remote MCP requests. Please wait and try again."
                    ),
                    headers={"Retry-After": str(decision.retry_after_seconds)},
                )

        content_length_raw = request.headers.get("content-length")
        if content_length_raw:
            try:
                if int(content_length_raw) > MCP_MAX_BODY_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail="MCP request body exceeds 64 KB limit.",
                    )
            except ValueError:
                pass

        raw_body = await request.body()
        if len(raw_body) > MCP_MAX_BODY_BYTES:
            raise HTTPException(
                status_code=413,
                detail="MCP request body exceeds 64 KB limit.",
            )

        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            err_body = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "Parse error: invalid JSON."},
                },
                separators=(",", ":"),
            )
            return Response(content=err_body, media_type="application/json")

        resolved_snapshot_id = (snapshot_id or "").strip() or None
        sanitized_payload = payload
        if isinstance(payload, dict) and payload.get("method") == "tools/call":
            params = payload.get("params")
            if isinstance(params, dict):
                args = params.get("arguments")
                if isinstance(args, dict) and "snapshot_id" in args:
                    if resolved_snapshot_id is None and isinstance(args["snapshot_id"], str):
                        resolved_snapshot_id = args["snapshot_id"].strip() or None
                    clean_args = {k: v for k, v in args.items() if k != "snapshot_id"}
                    sanitized_payload = {
                        **payload,
                        "params": {**params, "arguments": clean_args},
                    }

        instructions = MCP_DEMO_INSTRUCTIONS if app_settings.public_mode else None

        def _dispatch() -> tuple[dict[str, Any] | None, bool]:
            return handle_jsonrpc_message(
                sanitized_payload,
                store_factory=lambda: _open_mcp_snapshot_store(request, resolved_snapshot_id),
                public_mode=app_settings.public_mode,
                reindex_fn=None,
                instructions=instructions,
                compact_json=True,
            )

        resp, is_notification = await run_in_threadpool(_dispatch)
        if is_notification or resp is None:
            return Response(status_code=202)
        return Response(
            content=json.dumps(resp, separators=(",", ":")),
            media_type="application/json",
        )

    def _serve_url_swap_shell(owner: str, repo: str) -> FileResponse:
        if owner.lower() in RESERVED_URL_PREFIXES:
            raise HTTPException(status_code=404, detail="Not found")
        try:
            parse_github_target(f"{owner}/{repo}")
        except GitHubUrlError as exc:
            raise HTTPException(status_code=404, detail="Not found") from exc
        return FileResponse(
            INDEX_HTML,
            media_type="text/html",
            headers={"Cache-Control": "no-store"},
        )

    @application.get("/{owner}/{repo}/pull/{pr_number:int}", include_in_schema=False)
    def serve_url_swap_pr(owner: str, repo: str, pr_number: int) -> FileResponse:
        if pr_number < 1:
            raise HTTPException(status_code=404, detail="Not found")
        return _serve_url_swap_shell(owner, repo)

    @application.get("/{owner}/{repo}/tree/{ref}/{subdir:path}", include_in_schema=False)
    def serve_url_swap_tree_subdir(owner: str, repo: str, ref: str, subdir: str) -> FileResponse:
        if not ref.strip():
            raise HTTPException(status_code=404, detail="Not found")
        return _serve_url_swap_shell(owner, repo)

    @application.get("/{owner}/{repo}/tree/{ref}", include_in_schema=False)
    def serve_url_swap_tree(owner: str, repo: str, ref: str) -> FileResponse:
        if not ref.strip():
            raise HTTPException(status_code=404, detail="Not found")
        return _serve_url_swap_shell(owner, repo)

    @application.get("/{owner}/{repo}", include_in_schema=False)
    def serve_url_swap_repo(owner: str, repo: str) -> FileResponse:
        return _serve_url_swap_shell(owner, repo)

    return application


app = create_app()
