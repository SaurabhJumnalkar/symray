"""Offline unit tests for GraphAnalyzer, SubgraphExtractor, and CLI analyze."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from repograph.cli import app
from repograph.core.analyzer import GraphAnalyzer, SymbolNotFoundError
from repograph.core.models import (
    DependencyEdge,
    EdgeKind,
    NodeKind,
    ParseResult,
    RepoMeta,
    SymbolNode,
)
from repograph.core.python_parser import PythonAstParser
from repograph.core.store import GraphStore
from repograph.core.subgraph import SubgraphExtractor

SAMPLE_REPO = Path(__file__).parent / "fixtures" / "sample_repo"


def _index_sample_repo(db_path: Path) -> None:
    parsed = PythonAstParser().parse_directory(SAMPLE_REPO)
    meta = RepoMeta(repo_name="sample_repo", ref="main")
    with GraphStore(db_path) as store:
        store.save_graph(meta, parsed)


def test_impact_analysis_and_depth_zero_exclusion(tmp_path: Path) -> None:
    db_path = tmp_path / "impact.db"
    _index_sample_repo(db_path)

    with GraphStore(db_path) as store:
        analyzer = GraphAnalyzer(store)

        # Symbol-level blast radius
        impact = analyzer.get_impact("hub.py::normalize_token", max_depth=5)
        affected_ids = {n.id for n in impact.affected_nodes}
        test_ids = {n.id for n in impact.affected_tests}

        assert "hub.py::normalize_token" not in affected_ids
        assert "hub.py::HubService.process" in affected_ids
        assert "routes.py::health_check" in affected_ids
        assert "pkg/sub/worker.py::run_worker" in affected_ids
        assert "cli_entry.py::dispatch" in affected_ids
        assert impact.depth_map["hub.py::HubService.process"] == 1
        assert impact.depth_map["routes.py::health_check"] == 2
        assert "tests/test_sample.py::test_hub_normalize" in test_ids
        assert "tests/test_sample.py::test_worker_pipeline" in test_ids

        # Depth limit respected
        shallow = analyzer.get_impact("hub.py::normalize_token", max_depth=1)
        assert all(d == 1 for d in shallow.depth_map.values())
        assert "routes.py::health_check" not in shallow.depth_map

        # File-level blast radius must exclude depth-0 internal `contains` children
        file_impact = analyzer.get_impact("hub.py", max_depth=5)
        file_affected_ids = {n.id for n in file_impact.affected_nodes}
        assert "hub.py" not in file_affected_ids
        assert "hub.py::HubService" not in file_affected_ids
        assert "hub.py::HubService.process" not in file_affected_ids
        assert "hub.py::normalize_token" not in file_affected_ids
        assert "hub.py::record_metric" not in file_affected_ids
        assert "routes.py::health_check" in file_affected_ids
        assert "pkg/sub/worker.py::run_worker" in file_affected_ids

        with pytest.raises(SymbolNotFoundError):
            analyzer.get_impact("does/not/exist.py")


def test_trace_path_directed_and_edge_cases(tmp_path: Path) -> None:
    db_path = tmp_path / "path.db"
    _index_sample_repo(db_path)

    with GraphStore(db_path) as store:
        analyzer = GraphAnalyzer(store)

        trace = analyzer.trace_path("cli_entry.py::dispatch", "hub.py::normalize_token")
        assert trace.found is True
        assert trace.node_ids == [
            "cli_entry.py::dispatch",
            "hub.py::record_metric",
            "hub.py::normalize_token",
        ]
        assert trace.hops == 2
        assert len(trace.edge_ids) == 2

        # File-to-function pure imports -> calls trace (2 hops)
        file_trace = analyzer.trace_path("cli_entry.py", "pkg/sub/helper.py::compute_value")
        assert file_trace.found is True
        assert file_trace.node_ids == [
            "cli_entry.py",
            "pkg/sub/worker.py::run_worker",
            "pkg/sub/helper.py::compute_value",
        ]
        assert file_trace.hops == 2
        assert len(file_trace.edge_ids) == 2

        # File-to-function contains -> calls fallback (3 hops)
        fallback_trace = analyzer.trace_path("routes.py", "hub.py::normalize_token")
        assert fallback_trace.found is True
        assert fallback_trace.node_ids == [
            "routes.py",
            "routes.py::health_check",
            "hub.py::HubService.process",
            "hub.py::normalize_token",
        ]
        assert fallback_trace.hops == 3
        assert len(fallback_trace.edge_ids) == 3

        # Same source and target
        same = analyzer.trace_path("hub.py::normalize_token", "hub.py::normalize_token")
        assert same.found is True
        assert same.hops == 0
        assert same.node_ids == ["hub.py::normalize_token"]
        assert same.edge_ids == []

        # Unknown IDs and unreachable pair
        assert analyzer.trace_path("unknown.py", "hub.py").found is False
        assert analyzer.trace_path("hub.py", "unknown.py").found is False
        assert analyzer.trace_path("unused.py::orphan_function", "hub.py").found is False


def test_health_xray_cycles_hubs_complexity_and_dead_code(tmp_path: Path) -> None:
    db_path = tmp_path / "health.db"
    _index_sample_repo(db_path)

    with GraphStore(db_path) as store:
        analyzer = GraphAnalyzer(store)
        report = analyzer.analyze_health(complexity_threshold=10)

        # Deduplicated canonical cycle
        assert len(report.cycles) == 1
        assert report.cycles[0].files == ["cycle_a.py", "cycle_b.py"]
        assert report.cycles[0].length == 2

        # Hub files
        assert len(report.hub_files) >= 1
        top_hub = report.hub_files[0]
        assert top_hub.file_path == "hub.py"
        assert top_hub.fan_in >= 4
        assert "routes.py" in top_hub.incoming_files
        assert "pkg/sub/worker.py" in top_hub.incoming_files

        # High complexity
        high_ids = {n.id for n in report.high_complexity}
        assert "complex_ops.py::evaluate_rules" in high_ids
        strict = analyzer.analyze_health(complexity_threshold=50)
        assert strict.high_complexity == []

        # Dead code includes unused symbols and excludes entrypoints & tests
        dead_ids = {n.id for n in report.dead_code}
        assert {
            "unused.py::UnusedService",
            "unused.py::UnusedService.dormant",
            "unused.py::orphan_function",
        }.issubset(dead_ids)
        assert "routes.py::health_check" not in dead_ids
        assert "routes.py::evaluate_endpoint" not in dead_ids
        assert "cli_entry.py::dispatch" not in dead_ids
        assert "tests/test_sample.py::test_hub_normalize" not in dead_ids


def test_dead_code_exclusions_and_self_recursion_and_cycle_bound(tmp_path: Path) -> None:
    repo = tmp_path / "synthetic"
    pkg = repo / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text(
        "def package_export():\n    return 1\n",
        encoding="utf-8",
    )
    (pkg / "mod.py").write_text(
        "class Widget:\n"
        "    def __init__(self):\n"
        "        self.x = 1\n"
        "    def __repr__(self):\n"
        "        return 'Widget'\n\n"
        "def recursive_orphan(n: int) -> int:\n"
        "    if n <= 0:\n"
        "        return 0\n"
        "    return recursive_orphan(n - 1)\n",
        encoding="utf-8",
    )

    db_path = tmp_path / "synthetic.db"
    parsed = PythonAstParser().parse_directory(repo)
    with GraphStore(db_path) as store:
        store.save_graph(RepoMeta(repo_name="synthetic"), parsed)
        analyzer = GraphAnalyzer(store)
        report = analyzer.analyze_health()
        dead_ids = {n.id for n in report.dead_code}

        # __init__.py symbols and dunder methods excluded
        assert "pkg/__init__.py::package_export" not in dead_ids
        assert "pkg/mod.py::Widget.__init__" not in dead_ids
        assert "pkg/mod.py::Widget.__repr__" not in dead_ids
        # Self-recursive orphan still caught as dead code
        assert "pkg/mod.py::recursive_orphan" in dead_ids

    # Verify cycle length_bound=8 ignores a 10-file cycle
    long_cycle_db = tmp_path / "long_cycle.db"
    nodes = [
        SymbolNode(
            id=f"m{i}.py",
            kind=NodeKind.FILE,
            name=f"m{i}.py",
            file_path=f"m{i}.py",
            start_line=1,
            end_line=2,
        )
        for i in range(10)
    ]
    edges = [
        DependencyEdge(
            source_id=f"m{i}.py",
            target_id=f"m{(i + 1) % 10}.py",
            kind=EdgeKind.IMPORTS,
            source_line=1,
            snippet=f"import m{(i + 1) % 10}",
        )
        for i in range(10)
    ]
    with GraphStore(long_cycle_db) as store:
        store.save_graph(RepoMeta(repo_name="long_cycle"), ParseResult(nodes=nodes, edges=edges))
        bounded_report = GraphAnalyzer(store).analyze_health()
        assert bounded_report.cycles == []


def test_subgraph_extractor_bidirectional_and_max_nodes(tmp_path: Path) -> None:
    db_path = tmp_path / "subgraph.db"
    _index_sample_repo(db_path)

    with GraphStore(db_path) as store:
        extractor = SubgraphExtractor(store)

        # 1-hop around HubService.process must include both incoming caller and outgoing callee
        sub = extractor.extract("hub.py::HubService.process", hops=1, max_nodes=30)
        sub_ids = {n.id for n in sub.nodes}
        assert sub.center_id == "hub.py::HubService.process"
        assert sub.truncated is False
        assert "routes.py::health_check" in sub_ids
        assert "hub.py::normalize_token" in sub_ids
        assert len(sub.edges) >= 2

        # Enforce max_nodes cap and dependency-over-contains priority
        capped = extractor.extract("hub.py::HubService.process", hops=2, max_nodes=3)
        assert len(capped.nodes) == 3
        assert capped.truncated is True
        capped_ids = {n.id for n in capped.nodes}
        # First hop dependency neighbors prioritized before structural containment
        assert "hub.py::normalize_token" in capped_ids
        assert "routes.py::health_check" in capped_ids

        with pytest.raises(SymbolNotFoundError):
            extractor.extract("missing.py")


def test_cli_analyze_command(tmp_path: Path) -> None:
    db_path = tmp_path / "cli_analyze.db"
    _index_sample_repo(db_path)

    runner = CliRunner()
    res = runner.invoke(
        app,
        ["analyze", "--db", str(db_path), "--complexity-threshold", "10"],
    )
    assert res.exit_code == 0, res.output
    assert "Health X-Ray for 'sample_repo'" in res.output
    assert "Circular Imports:" in res.output
    assert "cycle_a.py -> cycle_b.py -> cycle_a.py" in res.output
    assert "hub.py" in res.output
    assert "complex_ops.py::evaluate_rules" in res.output
    assert "unused.py::orphan_function" in res.output

    missing_res = runner.invoke(app, ["analyze", "--db", str(tmp_path / "missing.db")])
    assert missing_res.exit_code == 1
