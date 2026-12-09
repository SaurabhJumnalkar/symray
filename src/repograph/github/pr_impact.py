"""GitHub Pull Request blast-radius computation over indexed graph snapshots."""

from __future__ import annotations

from pydantic import BaseModel, Field

from repograph.core.analyzer import GraphAnalyzer
from repograph.core.models import CycleIssue, RepoMeta, SymbolNode
from repograph.core.registry import SUPPORTED_EXTENSIONS
from repograph.core.store import GraphStore
from repograph.github.fetcher import PullRequestFile, PullRequestInfo


class PrMeta(BaseModel):
    """Summary metadata for an analyzed GitHub Pull Request."""

    number: int
    title: str
    html_url: str
    state: str
    owner: str
    repo: str
    head_ref: str
    base_ref: str
    head_sha: str


class PrChangedFile(BaseModel):
    """Changed Python file within a pull request and its matched graph node count."""

    filename: str
    status: str
    previous_filename: str = ""
    additions: int = 0
    deletions: int = 0
    matched_node_count: int = 0


class PrImpactResult(BaseModel):
    """Aggregated blast radius, affected tests, and cycles for a GitHub PR."""

    snapshot_id: str = "local"
    pr_meta: PrMeta
    repo_meta: RepoMeta
    node_count: int
    edge_count: int
    cached: bool = False
    changed_files: list[PrChangedFile] = Field(default_factory=list)
    changed_symbols: list[SymbolNode] = Field(default_factory=list)
    blast_radius: list[SymbolNode] = Field(default_factory=list)
    depth_map: dict[str, int] = Field(default_factory=dict)
    affected_tests: list[SymbolNode] = Field(default_factory=list)
    new_cycles: list[CycleIssue] = Field(default_factory=list)


def analyze_pr_impact(
    store: GraphStore,
    *,
    owner: str,
    repo: str,
    pr_info: PullRequestInfo,
    pr_files: list[PullRequestFile],
    cached: bool = False,
    max_depth: int = 5,
    snapshot_id: str = "local",
) -> PrImpactResult:
    """Map PR changed Python files to indexed nodes and aggregate upstream blast radius."""
    meta = store.get_meta()
    node_count, edge_count = store.counts()
    analyzer = GraphAnalyzer(store)

    nodes_by_file: dict[str, list[SymbolNode]] = {}
    for node in analyzer.nodes:
        nodes_by_file.setdefault(node.file_path, []).append(node)

    changed_file_models: list[PrChangedFile] = []
    changed_symbols_map: dict[str, SymbolNode] = {}

    for pr_file in pr_files:
        if not pr_file.filename.lower().endswith(
            SUPPORTED_EXTENSIONS
        ) and not pr_file.previous_filename.lower().endswith(SUPPORTED_EXTENSIONS):
            continue
        matched = nodes_by_file.get(pr_file.filename, []) if pr_file.status != "removed" else []
        for sym in matched:
            changed_symbols_map[sym.id] = sym
        changed_file_models.append(
            PrChangedFile(
                filename=pr_file.filename,
                status=pr_file.status,
                previous_filename=pr_file.previous_filename,
                additions=pr_file.additions,
                deletions=pr_file.deletions,
                matched_node_count=len(matched),
            )
        )

    changed_symbols = sorted(
        changed_symbols_map.values(),
        key=lambda n: (n.file_path, n.start_line, n.id),
    )
    changed_ids = set(changed_symbols_map)

    depth_map: dict[str, int] = {}
    impacted_nodes_map: dict[str, SymbolNode] = {}
    affected_tests_map: dict[str, SymbolNode] = {}

    for sym in changed_symbols:
        if sym.is_test:
            affected_tests_map[sym.id] = sym
        impact = analyzer.get_impact(sym.id, max_depth=max_depth)
        for affected in impact.affected_nodes:
            if affected.id in changed_ids:
                continue
            hop = impact.depth_map.get(affected.id, 1)
            prev = depth_map.get(affected.id)
            if prev is None or hop < prev:
                depth_map[affected.id] = hop
            impacted_nodes_map[affected.id] = affected
        for test_node in impact.affected_tests:
            affected_tests_map[test_node.id] = test_node

    blast_radius = sorted(
        impacted_nodes_map.values(),
        key=lambda n: (depth_map.get(n.id, 999), n.file_path, n.start_line, n.id),
    )
    affected_tests = sorted(
        affected_tests_map.values(),
        key=lambda n: (depth_map.get(n.id, 0), n.file_path, n.start_line, n.id),
    )

    health = analyzer.analyze_health()

    return PrImpactResult(
        snapshot_id=snapshot_id,
        pr_meta=PrMeta(
            number=pr_info.number,
            title=pr_info.title,
            html_url=pr_info.html_url,
            state=pr_info.state,
            owner=owner,
            repo=repo,
            head_ref=pr_info.head_ref,
            base_ref=pr_info.base_ref,
            head_sha=pr_info.head_sha,
        ),
        repo_meta=meta,
        node_count=node_count,
        edge_count=edge_count,
        cached=cached,
        changed_files=changed_file_models,
        changed_symbols=changed_symbols,
        blast_radius=blast_radius,
        depth_map=depth_map,
        affected_tests=affected_tests,
        new_cycles=health.cycles,
    )
