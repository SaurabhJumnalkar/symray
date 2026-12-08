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
