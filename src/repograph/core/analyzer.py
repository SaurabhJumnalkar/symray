"""NetworkX-backed graph analyzer for blast radius, path tracing, and Health X-Ray."""

from __future__ import annotations

from collections import defaultdict, deque

import networkx as nx

from repograph.core.models import (
    CycleIssue,
    DependencyEdge,
    EdgeKind,
    HealthReport,
    HealthSummary,
    HubFile,
    ImpactResult,
    NodeKind,
    PathTrace,
    SymbolNode,
)
from repograph.core.store import GraphStore

MAX_CYCLE_LENGTH = 8
MAX_CYCLES = 100
DEFAULT_HUB_MIN_FAN_IN = 2


class SymbolNotFoundError(KeyError):
    """Raised when a requested symbol ID is not present in the graph store."""


def _is_dunder_name(name: str) -> bool:
    leaf = name.rsplit(".", 1)[-1]
    return len(leaf) >= 4 and leaf.startswith("__") and leaf.endswith("__")


def _is_init_file(file_path: str) -> bool:
    return file_path == "__init__.py" or file_path.endswith("/__init__.py")


def _edge_priority(edge: DependencyEdge) -> tuple[int, int, int]:
    kind_rank = {
        EdgeKind.CALLS: 0,
        EdgeKind.IMPORTS: 1,
        EdgeKind.CONTAINS: 2,
    }[edge.kind]
    return (kind_rank, edge.source_line, edge.id or 0)


class GraphAnalyzer:
    """Deterministic graph intelligence engine built over `GraphStore` and NetworkX."""

    def __init__(self, store: GraphStore) -> None:
        self.store = store
        self.nodes: list[SymbolNode] = store.get_nodes()
        self.edges: list[DependencyEdge] = store.get_edges()
        self.nodes_by_id: dict[str, SymbolNode] = {n.id: n for n in self.nodes}

    def get_impact(self, symbol_id: str, max_depth: int = 5) -> ImpactResult:
        """Compute upstream blast radius, affected tests, and hop depths for `symbol_id`."""
        target = self.nodes_by_id.get(symbol_id)
        if target is None:
            raise SymbolNotFoundError(f"Symbol not found: {symbol_id}")

        contains_children: dict[str, list[str]] = defaultdict(list)
        reverse_deps: dict[str, list[str]] = defaultdict(list)

        for edge in self.edges:
            if edge.kind == EdgeKind.CONTAINS:
                contains_children[edge.source_id].append(edge.target_id)
            elif edge.kind in {EdgeKind.IMPORTS, EdgeKind.CALLS} and (
                edge.source_id != edge.target_id
            ):
                reverse_deps[edge.target_id].append(edge.source_id)

        # Seed depth 0 with target and (for files/classes) its contained symbols
        seed_ids: set[str] = {symbol_id}
        if target.kind in {NodeKind.FILE, NodeKind.CLASS}:
            seed_queue = deque([symbol_id])
            while seed_queue:
                cur = seed_queue.popleft()
                for child_id in contains_children.get(cur, ()):
                    if child_id not in seed_ids:
                        seed_ids.add(child_id)
                        seed_queue.append(child_id)

        depth_map: dict[str, int] = {}
        queue: deque[tuple[str, int]] = deque((sid, 0) for sid in sorted(seed_ids))

        while queue:
            current_id, depth = queue.popleft()
            if depth >= max_depth:
                continue
            for upstream_id in sorted(reverse_deps.get(current_id, ())):
                if upstream_id in seed_ids or upstream_id in depth_map:
                    continue
                next_depth = depth + 1
                depth_map[upstream_id] = next_depth
                queue.append((upstream_id, next_depth))

        affected_nodes = sorted(
            (self.nodes_by_id[nid] for nid in depth_map if nid in self.nodes_by_id),
            key=lambda n: (depth_map[n.id], n.file_path, n.start_line, n.id),
        )
        affected_tests = [n for n in affected_nodes if n.is_test]

        return ImpactResult(
            target=target,
            affected_nodes=affected_nodes,
            affected_tests=affected_tests,
            depth_map=depth_map,
        )

    def trace_path(self, source_id: str, target_id: str) -> PathTrace:
        """Find the shortest directed dependency path from `source_id` to `target_id`."""
        if source_id not in self.nodes_by_id or target_id not in self.nodes_by_id:
            return PathTrace(found=False)
        if source_id == target_id:
            return PathTrace(found=True, node_ids=[source_id], edge_ids=[], hops=0)

        dep_graph = self._build_directed_graph(include_contains=False)
        node_path: list[str] | None = None
        chosen_graph = dep_graph

        if dep_graph.has_node(source_id) and dep_graph.has_node(target_id):
            try:
                node_path = nx.shortest_path(dep_graph, source=source_id, target=target_id)
            except nx.NetworkXNoPath:
                node_path = None

        if node_path is None:
            full_graph = self._build_directed_graph(include_contains=True)
            chosen_graph = full_graph
            if full_graph.has_node(source_id) and full_graph.has_node(target_id):
                try:
                    node_path = nx.shortest_path(full_graph, source=source_id, target=target_id)
                except nx.NetworkXNoPath:
                    node_path = None

        if not node_path:
            return PathTrace(found=False)

        edge_ids = [
            int(chosen_graph[u][v]["edge_id"])
            for u, v in zip(node_path[:-1], node_path[1:], strict=True)
        ]
        return PathTrace(
            found=True,
            node_ids=list(node_path),
            edge_ids=edge_ids,
            hops=len(node_path) - 1,
        )

    def analyze_health(
        self,
        complexity_threshold: int = 10,
        hub_min_fan_in: int = DEFAULT_HUB_MIN_FAN_IN,
    ) -> HealthReport:
        """Run the deterministic Health X-Ray across imports, hubs, complexity, and dead code."""
        cycles = self._find_circular_imports()
        hub_files = self._find_hub_files(min_fan_in=hub_min_fan_in)
        high_complexity = self._find_high_complexity(complexity_threshold)
        dead_code = self._find_dead_code()

        summary = HealthSummary(
            total_nodes=len(self.nodes),
            total_edges=len(self.edges),
            circular_imports=len(cycles),
            hub_files=len(hub_files),
            high_complexity=len(high_complexity),
            dead_code=len(dead_code),
        )
        return HealthReport(
            summary=summary,
            cycles=cycles,
            hub_files=hub_files,
            high_complexity=high_complexity,
            dead_code=dead_code,
        )

    def _build_directed_graph(self, include_contains: bool) -> nx.DiGraph:
        graph = nx.DiGraph()
        for node in self.nodes:
            graph.add_node(node.id)

        best_edges: dict[tuple[str, str], DependencyEdge] = {}
        allowed = (
            {EdgeKind.CALLS, EdgeKind.IMPORTS, EdgeKind.CONTAINS}
            if include_contains
            else {EdgeKind.CALLS, EdgeKind.IMPORTS}
        )

        for edge in self.edges:
            if edge.kind not in allowed or edge.id is None:
                continue
            key = (edge.source_id, edge.target_id)
            existing = best_edges.get(key)
            if existing is None or _edge_priority(edge) < _edge_priority(existing):
                best_edges[key] = edge

        for (u, v), edge in best_edges.items():
            graph.add_edge(u, v, edge_id=edge.id, kind=edge.kind.value)
        return graph

    def _find_circular_imports(self) -> list[CycleIssue]:
        import_graph = nx.DiGraph()
        for edge in self.edges:
            if edge.kind != EdgeKind.IMPORTS:
                continue
            src_node = self.nodes_by_id.get(edge.source_id)
            tgt_node = self.nodes_by_id.get(edge.target_id)
            if src_node is None or tgt_node is None:
                continue
            if src_node.file_path != tgt_node.file_path:
                import_graph.add_edge(src_node.file_path, tgt_node.file_path)

        seen: set[tuple[str, ...]] = set()
        cycles: list[CycleIssue] = []

        for raw_cycle in nx.simple_cycles(import_graph, length_bound=MAX_CYCLE_LENGTH):
            if len(raw_cycle) < 2:
                continue
            min_idx = min(range(len(raw_cycle)), key=raw_cycle.__getitem__)
            canonical = tuple(raw_cycle[min_idx:] + raw_cycle[:min_idx])
            if canonical in seen:
                continue
            seen.add(canonical)
            cycles.append(CycleIssue(files=list(canonical), length=len(canonical)))
            if len(cycles) >= MAX_CYCLES:
                break

        cycles.sort(key=lambda c: (c.length, c.files))
        return cycles

    def _find_hub_files(self, min_fan_in: int) -> list[HubFile]:
        incoming_by_file: dict[str, set[str]] = defaultdict(set)
        symbol_counts: dict[str, int] = defaultdict(int)
        file_is_test: dict[str, bool] = {}

        for node in self.nodes:
            if node.kind == NodeKind.FILE:
                file_is_test[node.file_path] = node.is_test
            else:
                symbol_counts[node.file_path] += 1

        for edge in self.edges:
            if edge.kind not in {EdgeKind.IMPORTS, EdgeKind.CALLS}:
                continue
            src = self.nodes_by_id.get(edge.source_id)
            tgt = self.nodes_by_id.get(edge.target_id)
            if src is None or tgt is None:
                continue
            if src.is_test or src.file_path == tgt.file_path:
                continue
            incoming_by_file[tgt.file_path].add(src.file_path)

        hubs: list[HubFile] = []
        for file_path, callers in incoming_by_file.items():
            if file_is_test.get(file_path, False):
                continue
            fan_in = len(callers)
            if fan_in >= min_fan_in:
                hubs.append(
                    HubFile(
                        file_path=file_path,
                        fan_in=fan_in,
                        incoming_files=sorted(callers),
                        symbol_count=symbol_counts.get(file_path, 0),
                    )
                )

        hubs.sort(key=lambda h: (-h.fan_in, h.file_path))
        return hubs

    def _find_high_complexity(self, complexity_threshold: int) -> list[SymbolNode]:
        items = [
            n
            for n in self.nodes
            if n.kind == NodeKind.FUNCTION
            and not n.is_test
            and n.complexity >= complexity_threshold
        ]
        items.sort(key=lambda n: (-n.complexity, n.file_path, n.start_line, n.id))
        return items

    def _find_dead_code(self) -> list[SymbolNode]:
        incoming_non_self: set[str] = set()
        class_methods: dict[str, list[str]] = defaultdict(list)
        method_parent_class: dict[str, str] = {}

        for edge in self.edges:
            if edge.kind == EdgeKind.CONTAINS:
                src = self.nodes_by_id.get(edge.source_id)
                tgt = self.nodes_by_id.get(edge.target_id)
                if src and tgt and src.kind == NodeKind.CLASS and tgt.kind == NodeKind.FUNCTION:
                    class_methods[src.id].append(tgt.id)
                    method_parent_class[tgt.id] = src.id
            elif (
                edge.kind in {EdgeKind.IMPORTS, EdgeKind.CALLS}
                and edge.source_id != edge.target_id
            ):
                incoming_non_self.add(edge.target_id)

        live_classes: set[str] = {
            cid
            for cid, methods in class_methods.items()
            if cid in incoming_non_self or any(m_id in incoming_non_self for m_id in methods)
        }

        dead: list[SymbolNode] = []
        for node in self.nodes:
            if node.kind == NodeKind.FILE:
                continue
            if node.is_test or node.is_entrypoint:
                continue
            if _is_dunder_name(node.name) or _is_init_file(node.file_path):
                continue
            if node.id in incoming_non_self:
                continue
            if (
                node.language in {"javascript", "typescript"}
                and node.name.endswith(".constructor")
                and method_parent_class.get(node.id) in live_classes
            ):
                continue
            if node.kind == NodeKind.CLASS and node.id in live_classes:
                continue
            dead.append(node)

        dead.sort(key=lambda n: (n.file_path, n.start_line, n.id))
        return dead
