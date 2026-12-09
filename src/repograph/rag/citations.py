"""Grounded prompt builder and deterministic citation verification."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

from pydantic import BaseModel

from repograph.core.models import DependencyEdge, NodeKind, SymbolNode
from repograph.core.registry import SUPPORTED_EXTENSIONS
from repograph.core.store import GraphStore
from repograph.rag.retriever import GraphContextPack

_EXT_ALT = "|".join(re.escape(ext.lstrip(".")) for ext in SUPPORTED_EXTENSIONS)
_BRACKET_CIT_RE = re.compile(r"\[((?:[^\[\]\n]|\[[^\[\]\n]*\]){1,200})\](?!\()")
_SYMBOL_ID_RE = re.compile(
    rf"(?<![A-Za-z0-9_.\-/])([A-Za-z0-9_.\-/]+\.(?:{_EXT_ALT})::[A-Za-z0-9_.,()\[\]#]+(?<![.,]))"
)
_FILE_LINE_RE = re.compile(
    rf"(?<![A-Za-z0-9_.\-/])([A-Za-z0-9_.\-/]+\.(?:{_EXT_ALT})):(\d+)(?:-\d+)?(?![A-Za-z0-9_])"
)
_FILE_LINE_PARSED_RE = re.compile(
    rf"^([A-Za-z0-9_.\-/]+\.(?:{_EXT_ALT})):(\d+)(?:-\d+)?$"
)


class Citation(BaseModel):
    """A single citation extracted from an LLM answer and verified against the graph."""

    raw: str
    verified: bool
    node_id: str | None = None
    file_path: str | None = None
    line_no: int | None = None


@dataclass(slots=True)
class GraphVerificationSnapshot:
    """In-memory snapshot of nodes and edges used to verify LLM citations without holding SQLite."""

    nodes_by_id: dict[str, SymbolNode] = field(default_factory=dict)
    nodes_by_file: dict[str, list[SymbolNode]] = field(default_factory=dict)
    file_nodes: dict[str, SymbolNode] = field(default_factory=dict)
    nodes_by_exact_name: dict[str, list[SymbolNode]] = field(default_factory=dict)
    nodes_by_leaf_name: dict[str, list[SymbolNode]] = field(default_factory=dict)
    edges_by_file_line: dict[tuple[str, int], list[DependencyEdge]] = field(default_factory=dict)
    file_max_line: dict[str, int] = field(default_factory=dict)

    @classmethod
    def from_store(cls, store: GraphStore) -> GraphVerificationSnapshot:
        """Load all nodes and edges into memory before closing SQLite."""
        return cls.from_graph(store.get_nodes(), store.get_edges())

    @classmethod
    def from_graph(
        cls,
        nodes: list[SymbolNode],
        edges: list[DependencyEdge],
    ) -> GraphVerificationSnapshot:
        """Construct a verification snapshot from in-memory node and edge lists."""
        nodes_by_id: dict[str, SymbolNode] = {}
        nodes_by_file: dict[str, list[SymbolNode]] = defaultdict(list)
        file_nodes: dict[str, SymbolNode] = {}
        nodes_by_exact_name: dict[str, list[SymbolNode]] = defaultdict(list)
        nodes_by_leaf_name: dict[str, list[SymbolNode]] = defaultdict(list)
        edges_by_file_line: dict[tuple[str, int], list[DependencyEdge]] = defaultdict(list)
        file_max_line: dict[str, int] = defaultdict(int)

        for node in nodes:
            nodes_by_id[node.id] = node
            nodes_by_file[node.file_path].append(node)
            if node.end_line > file_max_line[node.file_path]:
                file_max_line[node.file_path] = node.end_line
            if node.kind == NodeKind.FILE:
                file_nodes[node.file_path] = node
            else:
                nodes_by_exact_name[node.name].append(node)
                leaf = node.name.rsplit(".", 1)[-1]
                nodes_by_leaf_name[leaf].append(node)

        for file_nodes_list in nodes_by_file.values():
            file_nodes_list.sort(
                key=lambda n: (
                    1 if n.kind == NodeKind.FILE else 0,
                    n.end_line - n.start_line,
                    n.start_line,
                    n.id,
                )
            )

        for edge in edges:
            src_node = nodes_by_id.get(edge.source_id)
            src_file = (
                src_node.file_path
                if src_node is not None
                else edge.source_id.split("::", 1)[0]
            )
            edges_by_file_line[(src_file, edge.source_line)].append(edge)
            if edge.source_line > file_max_line[src_file]:
                file_max_line[src_file] = edge.source_line

        return cls(
            nodes_by_id=nodes_by_id,
            nodes_by_file=dict(nodes_by_file),
            file_nodes=file_nodes,
            nodes_by_exact_name=dict(nodes_by_exact_name),
            nodes_by_leaf_name=dict(nodes_by_leaf_name),
            edges_by_file_line=dict(edges_by_file_line),
            file_max_line=dict(file_max_line),
        )


def build_grounded_messages(
    question: str,
    context_pack: GraphContextPack,
    *,
    focus_node_id: str | None = None,
) -> list[dict[str, str]]:
    """Build grounded system and user chat messages from a `GraphContextPack`."""
    system_prompt = (
        "You are RepoGraph Assistant, a precise codebase architecture analyst.\n"
        "Answer the user's question concisely using ONLY the provided dependency graph context.\n"
        "Rules:\n"
        "1. Do NOT invent files, symbols, dependencies, or line numbers outside the context.\n"
        "2. Cite supporting evidence inline using exact `[<symbol_id>]` or `<file_path>:<line>` "
        "references copied from the context.\n"
        "3. If the provided context does not contain enough information to answer completely, "
        "state clearly what is unknown."
    )
    focus_line = f"Focus Symbol: [{focus_node_id}]\n" if focus_node_id else ""
    user_prompt = (
        f"Question: {question.strip()}\n"
        f"{focus_line}\n"
        f"Graph Context:\n{context_pack.context_text}"
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]


def _normalize_candidate(raw: str) -> str:
    return raw.strip().strip("`").replace("\\", "/").lstrip("./")


def _overlaps(span: tuple[int, int], occupied: list[tuple[int, int]]) -> bool:
    start, end = span
    return any(not (end <= occ_start or start >= occ_end) for occ_start, occ_end in occupied)


def _extract_candidates(answer: str) -> list[str]:
    occupied: list[tuple[int, int]] = []
    candidates: list[str] = []
    seen_norm: set[str] = set()

    for match in _BRACKET_CIT_RE.finditer(answer):
        inner = match.group(1).strip().strip("`")
        if not inner or inner.isdigit() or any(ch.isspace() for ch in inner):
            continue
        occupied.append(match.span())
        norm = _normalize_candidate(inner)
        if norm and norm not in seen_norm:
            seen_norm.add(norm)
            candidates.append(inner)

    for match in _SYMBOL_ID_RE.finditer(answer):
        if _overlaps(match.span(), occupied):
            continue
        raw = match.group(1)
        occupied.append(match.span())
        norm = _normalize_candidate(raw)
        if norm and norm not in seen_norm:
            seen_norm.add(norm)
            candidates.append(raw)

    for match in _FILE_LINE_RE.finditer(answer):
        if _overlaps(match.span(), occupied):
            continue
        raw = match.group(0)
        occupied.append(match.span())
        norm = _normalize_candidate(raw)
        if norm and norm not in seen_norm:
            seen_norm.add(norm)
            candidates.append(raw)

    return candidates


def verify_citation(raw: str, snapshot: GraphVerificationSnapshot) -> Citation:
    """Verify a single extracted citation string against `snapshot`."""
    norm = _normalize_candidate(raw)

    # 1. Exact node ID match
    exact_node = snapshot.nodes_by_id.get(norm)
    if exact_node is not None:
        return Citation(
            raw=raw,
            verified=True,
            node_id=exact_node.id,
            file_path=exact_node.file_path,
            line_no=exact_node.start_line,
        )

    # 2. file_path:line match
    file_line_match = _FILE_LINE_PARSED_RE.match(norm)
    if file_line_match is not None:
        file_path = file_line_match.group(1)
        line_no = int(file_line_match.group(2))
        if file_path not in snapshot.nodes_by_file:
            return Citation(
                raw=raw,
                verified=False,
                node_id=None,
                file_path=file_path,
                line_no=line_no,
            )

        # Prefer innermost non-file symbol containing line_no
        for node in snapshot.nodes_by_file[file_path]:
            if node.kind != NodeKind.FILE and node.start_line <= line_no <= node.end_line:
                return Citation(
                    raw=raw,
                    verified=True,
                    node_id=node.id,
                    file_path=file_path,
                    line_no=line_no,
                )

        # Next check edge proof lines at (file_path, line_no)
        edges_at_line = snapshot.edges_by_file_line.get((file_path, line_no), [])
        if edges_at_line:
            src_node = snapshot.nodes_by_id.get(edges_at_line[0].source_id)
            target_node_id = (
                src_node.id
                if src_node is not None
                else (
                    snapshot.file_nodes[file_path].id
                    if file_path in snapshot.file_nodes
                    else None
                )
            )
            return Citation(
                raw=raw,
                verified=target_node_id is not None,
                node_id=target_node_id,
                file_path=file_path,
                line_no=line_no,
            )

        # Fall back to file node if line_no is within file line bounds
        max_line = snapshot.file_max_line.get(file_path, 0)
        file_node = snapshot.file_nodes.get(file_path)
        if file_node is not None and 1 <= line_no <= max_line:
            return Citation(
                raw=raw,
                verified=True,
                node_id=file_node.id,
                file_path=file_path,
                line_no=line_no,
            )

        return Citation(
            raw=raw,
            verified=False,
            node_id=None,
            file_path=file_path,
            line_no=line_no,
        )

    # 3. Unique symbol name match (exact symbol name, then unique leaf name)
    exact_matches = snapshot.nodes_by_exact_name.get(norm, [])
    if len(exact_matches) == 1:
        node = exact_matches[0]
        return Citation(
            raw=raw,
            verified=True,
            node_id=node.id,
            file_path=node.file_path,
            line_no=node.start_line,
        )

    if len(exact_matches) == 0:
        leaf_matches = snapshot.nodes_by_leaf_name.get(norm, [])
        if len(leaf_matches) == 1:
            node = leaf_matches[0]
            return Citation(
                raw=raw,
                verified=True,
                node_id=node.id,
                file_path=node.file_path,
                line_no=node.start_line,
            )

    return Citation(raw=raw, verified=False, node_id=None)


def extract_and_verify_citations(
    answer: str,
    snapshot: GraphVerificationSnapshot,
) -> list[Citation]:
    """Extract and verify all symbol and file:line citations from an LLM answer."""
    return [verify_citation(cand, snapshot) for cand in _extract_candidates(answer)]
