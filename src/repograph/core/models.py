"""Typed domain models for RepoGraph."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field


class NodeKind(StrEnum):
    """Supported symbol node types."""

    FILE = "file"
    CLASS = "class"
    FUNCTION = "function"


class EdgeKind(StrEnum):
    """Supported dependency edge types."""

    CONTAINS = "contains"
    IMPORTS = "imports"
    CALLS = "calls"


class SymbolNode(BaseModel):
    """A normalized file, class, or function node in the dependency graph."""

    id: str
    kind: NodeKind
    name: str
    file_path: str
    start_line: int
    end_line: int
    complexity: int = 1
    is_test: bool = False
    is_entrypoint: bool = False
    docstring: str = ""
    language: str = "python"


class DependencyEdge(BaseModel):
    """A directed, proof-backed dependency edge between two symbol nodes."""

    id: int | None = None
    source_id: str
    target_id: str
    kind: EdgeKind
    source_line: int
    snippet: str = ""


class ParseError(BaseModel):
    """Error recorded when a source file cannot be parsed."""

    file_path: str
    error: str


class ParseResult(BaseModel):
    """Output produced by a language parser over a file or repository."""

    nodes: list[SymbolNode] = Field(default_factory=list)
    edges: list[DependencyEdge] = Field(default_factory=list)
    errors: list[ParseError] = Field(default_factory=list)


class RepoMeta(BaseModel):
    """Metadata describing the currently indexed repository snapshot."""

    repo_name: str
    source_url: str = ""
    ref: str = ""
    commit_sha: str = ""
    subdir: str = ""
    indexed_at: str = ""


class ImpactResult(BaseModel):
    """Upstream blast-radius analysis result for a symbol."""

    target: SymbolNode
    affected_nodes: list[SymbolNode] = Field(default_factory=list)
    affected_tests: list[SymbolNode] = Field(default_factory=list)
    depth_map: dict[str, int] = Field(default_factory=dict)


class PathTrace(BaseModel):
    """Shortest directed path result between two symbols."""

    found: bool
    node_ids: list[str] = Field(default_factory=list)
    edge_ids: list[int] = Field(default_factory=list)
    hops: int = 0


class CycleIssue(BaseModel):
    """A canonicalized file-level circular import."""

    files: list[str]
    length: int


class HubFile(BaseModel):
    """A highly depended-upon file ranked by external fan-in."""

    file_path: str
    fan_in: int
    incoming_files: list[str] = Field(default_factory=list)
    symbol_count: int = 0


class HealthSummary(BaseModel):
    """Summary counts for the Codebase Health X-Ray."""

    total_nodes: int
    total_edges: int
    circular_imports: int
    hub_files: int
    high_complexity: int
    dead_code: int


class HealthReport(BaseModel):
    """Full Codebase Health X-Ray report."""

    summary: HealthSummary
    cycles: list[CycleIssue] = Field(default_factory=list)
    hub_files: list[HubFile] = Field(default_factory=list)
    high_complexity: list[SymbolNode] = Field(default_factory=list)
    dead_code: list[SymbolNode] = Field(default_factory=list)


class SubgraphResult(BaseModel):
    """Bounded k-hop subgraph context around a focal symbol."""

    center_id: str
    hops: int
    max_nodes: int
    truncated: bool = False
    nodes: list[SymbolNode] = Field(default_factory=list)
    edges: list[DependencyEdge] = Field(default_factory=list)
