"""FastAPI backend factory and Phase 3 REST endpoints for RepoGraph."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from repograph.config import Settings, get_settings
from repograph.core.analyzer import GraphAnalyzer, SymbolNotFoundError
from repograph.core.models import (
    DependencyEdge,
    EdgeKind,
    HealthReport,
    ImpactResult,
    NodeKind,
    PathTrace,
    RepoMeta,
    SymbolNode,
)
from repograph.core.python_parser import PythonAstParser
from repograph.core.store import GraphStore

STATIC_DIR = Path(__file__).resolve().parent / "static"
INDEX_HTML = STATIC_DIR / "index.html"


class StatusResponse(BaseModel):
    """Repository status and workspace mode payload."""

    public_mode: bool
    repo_meta: RepoMeta
    node_count: int
    edge_count: int


class FolderCluster(BaseModel):
    """Folder-level grouping summary for optional graph clustering."""

    id: str
    folder: str
    node_ids: list[str] = Field(default_factory=list)
    file_count: int
    symbol_count: int


class GraphResponse(BaseModel):
    """Filtered graph nodes, edges, and optional folder clusters."""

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
    """Payload to index a local repository directory (or URL in Phase 4)."""

    path: str | None = None
    url: str | None = None
    target: str | None = None


class IndexResponse(BaseModel):
    """Result returned after indexing a repository."""

    status: str
    repo_meta: RepoMeta
    node_count: int
    edge_count: int
    cached: bool = False


def _open_store(request: Request) -> GraphStore:
    """Open a GraphStore bound to the active request's worker thread."""
    return GraphStore(request.app.state.db_path)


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


def create_app(
    db_path: Path | str | None = None,
    settings: Settings | None = None,
) -> FastAPI:
    """Create and configure the RepoGraph FastAPI application."""
    resolved_settings = settings or get_settings()
    resolved_db = Path(db_path) if db_path is not None else resolved_settings.db_path

    application = FastAPI(
        title="RepoGraph",
        description="Deterministic codebase dependency graph and intelligence API.",
        version="0.1.0",
    )
    application.state.settings = resolved_settings
    application.state.db_path = resolved_db

    application.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @application.middleware("http")
    async def no_store_shell_assets(request: Request, call_next):
        response = await call_next(request)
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

    @application.get("/api/status", response_model=StatusResponse)
    def api_status(request: Request) -> StatusResponse:
        with _open_store(request) as store:
            meta = store.get_meta()
            node_count, edge_count = store.counts()
        return StatusResponse(
            public_mode=bool(request.app.state.settings.public_mode),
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
    ) -> GraphResponse:
        with _open_store(request) as store:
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
            meta=meta,
            nodes=nodes,
            edges=edges,
            clusters=clusters,
        )

    @application.get("/api/edge/{edge_id}/proof", response_model=EdgeProofResponse)
    def api_edge_proof(edge_id: int, request: Request) -> EdgeProofResponse:
        with _open_store(request) as store:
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
    ) -> ImpactResult:
        with _open_store(request) as store:
            try:
                return GraphAnalyzer(store).get_impact(symbol_id, max_depth=max_depth)
            except SymbolNotFoundError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc

    @application.get("/api/path", response_model=PathTrace)
    def api_path(
        request: Request,
        source_id: Annotated[str, Query(alias="from", min_length=1)],
        target_id: Annotated[str, Query(alias="to", min_length=1)],
    ) -> PathTrace:
        with _open_store(request) as store:
            return GraphAnalyzer(store).trace_path(source_id, target_id)

    @application.get("/api/health", response_model=HealthReport)
    def api_health(
        request: Request,
        complexity_threshold: Annotated[int, Query(ge=1, le=200)] = 10,
    ) -> HealthReport:
        with _open_store(request) as store:
            return GraphAnalyzer(store).analyze_health(complexity_threshold=complexity_threshold)

    @application.post("/api/index", response_model=IndexResponse)
    def api_index(payload: IndexRequest, request: Request) -> IndexResponse:
        app_settings: Settings = request.app.state.settings
        raw_target = (payload.path or payload.url or payload.target or "").strip()
        if not raw_target:
            raise HTTPException(
                status_code=400,
                detail="Provide a local repository path to index.",
            )

        lowered = raw_target.lower()
        if lowered.startswith(("http://", "https://", "github.com/")):
            raise HTTPException(
                status_code=501,
                detail="Public GitHub URL indexing will be enabled in Phase 4.",
            )

        if app_settings.public_mode:
            raise HTTPException(
                status_code=403,
                detail="Local filesystem indexing is disabled in public mode.",
            )

        target_dir = Path(raw_target).expanduser().resolve()
        if not target_dir.is_dir():
            raise HTTPException(
                status_code=400,
                detail=f"Directory not found: {raw_target}",
            )

        result = PythonAstParser().parse_directory(
            target_dir,
            max_files=app_settings.max_py_files,
        )
        meta = RepoMeta(
            repo_name=target_dir.name,
            source_url=target_dir.as_posix(),
            ref="local",
            commit_sha="",
            subdir="",
            indexed_at=datetime.now(UTC).isoformat(),
        )
        with _open_store(request) as store:
            store.save_graph(meta, result)
            node_count, edge_count = store.counts()
        return IndexResponse(
            status="ok",
            repo_meta=meta,
            node_count=node_count,
            edge_count=edge_count,
            cached=False,
        )

    return application


app = create_app()
