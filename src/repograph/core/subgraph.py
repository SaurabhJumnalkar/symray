"""Bounded k-hop subgraph extraction for GraphRAG and MCP tools."""

from __future__ import annotations

from collections import defaultdict, deque

from repograph.core.analyzer import SymbolNotFoundError
from repograph.core.models import DependencyEdge, EdgeKind, SubgraphResult, SymbolNode
from repograph.core.store import GraphStore


class SubgraphExtractor:
    """Extracts a bounded k-hop context neighborhood around a symbol."""

    def __init__(self, store: GraphStore) -> None:
        self.store = store
        self.nodes_by_id: dict[str, SymbolNode] = {n.id: n for n in store.get_nodes()}
        self.edges: list[DependencyEdge] = store.get_edges()

    def extract(
        self,
        symbol_id: str,
        hops: int = 2,
        max_nodes: int = 30,
    ) -> SubgraphResult:
        """Extract up to `max_nodes` within `hops` of `symbol_id`.

        Traverses both incoming and outgoing `calls`/`imports` edges first,
        then `contains` edges, so callers and callees are prioritized over
        structural containment siblings.
        """
        if symbol_id not in self.nodes_by_id:
            raise SymbolNotFoundError(f"Symbol not found: {symbol_id}")
        if max_nodes < 1:
            raise ValueError("max_nodes must be >= 1")
        if hops < 0:
            raise ValueError("hops must be >= 0")

        dep_neighbors: dict[str, list[str]] = defaultdict(list)
        contains_neighbors: dict[str, list[str]] = defaultdict(list)

        for edge in self.edges:
            if edge.source_id == edge.target_id:
                continue
            if edge.kind in {EdgeKind.CALLS, EdgeKind.IMPORTS}:
                dep_neighbors[edge.source_id].append(edge.target_id)
                dep_neighbors[edge.target_id].append(edge.source_id)
            elif edge.kind == EdgeKind.CONTAINS:
                contains_neighbors[edge.source_id].append(edge.target_id)
                contains_neighbors[edge.target_id].append(edge.source_id)

        visited_depth: dict[str, int] = {symbol_id: 0}
        queue: deque[tuple[str, int]] = deque([(symbol_id, 0)])
        truncated = False

        while queue:
            current_id, depth = queue.popleft()
            if depth >= hops:
                continue

            ordered_candidates = [
                *sorted(set(dep_neighbors.get(current_id, ()))),
                *sorted(set(contains_neighbors.get(current_id, ()))),
            ]
            for neighbor_id in ordered_candidates:
                if neighbor_id in visited_depth or neighbor_id not in self.nodes_by_id:
                    continue
                if len(visited_depth) >= max_nodes:
                    truncated = True
                    break
                visited_depth[neighbor_id] = depth + 1
                queue.append((neighbor_id, depth + 1))

            if truncated:
                break

        selected_ids = set(visited_depth)
        selected_nodes = sorted(
            (self.nodes_by_id[nid] for nid in selected_ids),
            key=lambda n: (visited_depth[n.id], n.file_path, n.start_line, n.id),
        )
        induced_edges = [
            e
            for e in self.edges
            if e.source_id in selected_ids and e.target_id in selected_ids
        ]

        return SubgraphResult(
            center_id=symbol_id,
            hops=hops,
            max_nodes=max_nodes,
            truncated=truncated,
            nodes=selected_nodes,
            edges=induced_edges,
        )
