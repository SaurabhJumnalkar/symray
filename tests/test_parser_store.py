"""Offline unit tests for PythonAstParser, GraphStore, and CLI indexing."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from repograph.cli import app
from repograph.core.models import (
    DependencyEdge,
    EdgeKind,
    NodeKind,
    ParseResult,
    RepoMeta,
    SymbolNode,
)
from repograph.core.python_parser import MAX_SNIPPET_LEN, PythonAstParser
from repograph.core.store import GraphStore

SAMPLE_REPO = Path(__file__).parent / "fixtures" / "sample_repo"


def test_parse_sample_repo_nodes_and_posix_ids() -> None:
    parser = PythonAstParser()
    result = parser.parse_directory(SAMPLE_REPO)

    assert result.errors == []
    node_ids = {node.id for node in result.nodes}

    # Verify normalized POSIX IDs with zero Windows backslashes
    for node in result.nodes:
        assert "\\" not in node.id
        assert "\\" not in node.file_path
        assert not Path(node.file_path).is_absolute()

    expected_ids = {
        "hub.py",
        "hub.py::HubService",
        "hub.py::HubService.process",
        "hub.py::normalize_token",
        "hub.py::record_metric",
        "cycle_a.py",
        "cycle_b.py",
        "complex_ops.py",
        "complex_ops.py::evaluate_rules",
        "pkg/core_util.py",
        "pkg/core_util.py::format_label",
        "pkg/sub/helper.py",
        "pkg/sub/helper.py::compute_value",
        "pkg/sub/worker.py",
        "pkg/sub/worker.py::run_worker",
        "routes.py",
        "routes.py::health_check",
        "routes.py::evaluate_endpoint",
        "cli_entry.py",
        "cli_entry.py::dispatch",
        "unused.py",
        "unused.py::UnusedService",
        "unused.py::orphan_function",
        "tests/test_sample.py",
        "tests/test_sample.py::test_hub_normalize",
        "tests/test_sample.py::test_worker_pipeline",
    }
    assert expected_ids.issubset(node_ids)


def test_parse_sample_repo_edges_relative_imports_and_calls() -> None:
    parser = PythonAstParser()
    result = parser.parse_directory(SAMPLE_REPO)
    edge_triples = {(e.source_id, e.target_id, e.kind) for e in result.edges}

    # Circular imports
    assert ("cycle_a.py", "cycle_b.py", EdgeKind.IMPORTS) in edge_triples
    assert ("cycle_b.py", "cycle_a.py", EdgeKind.IMPORTS) in edge_triples

    # Relative imports in pkg/sub/worker.py
    assert (
        "pkg/sub/worker.py",
        "pkg/sub/helper.py::compute_value",
        EdgeKind.IMPORTS,
    ) in edge_triples
    assert ("pkg/sub/worker.py", "pkg/core_util.py", EdgeKind.IMPORTS) in edge_triples
    assert ("pkg/sub/worker.py", "hub.py", EdgeKind.IMPORTS) in edge_triples

    # Cross-file and local-instance calls
    assert (
        "pkg/sub/worker.py::run_worker",
        "pkg/sub/helper.py::compute_value",
        EdgeKind.CALLS,
    ) in edge_triples
    assert (
        "pkg/sub/worker.py::run_worker",
        "pkg/core_util.py::format_label",
        EdgeKind.CALLS,
    ) in edge_triples
    assert (
        "pkg/sub/worker.py::run_worker",
        "hub.py::record_metric",
        EdgeKind.CALLS,
    ) in edge_triples
    assert ("routes.py::health_check", "hub.py::HubService", EdgeKind.CALLS) in edge_triples
    assert (
        "routes.py::health_check",
        "hub.py::HubService.process",
        EdgeKind.CALLS,
    ) in edge_triples
    assert (
        "hub.py::HubService.process",
        "hub.py::normalize_token",
        EdgeKind.CALLS,
    ) in edge_triples

    # True dead code has no incoming imports or calls
    incoming_unused = [
        e
        for e in result.edges
        if e.target_id in {"unused.py", "unused.py::UnusedService", "unused.py::orphan_function"}
        and e.kind in {EdgeKind.IMPORTS, EdgeKind.CALLS}
    ]
    assert incoming_unused == []


def test_complexity_entrypoints_and_tests_flags() -> None:
    parser = PythonAstParser()
    result = parser.parse_directory(SAMPLE_REPO)
    by_id = {n.id: n for n in result.nodes}

    assert by_id["complex_ops.py::evaluate_rules"].complexity >= 10
    assert by_id["hub.py::normalize_token"].complexity == 1

    # Framework-decorated & __main__ entrypoints
    assert by_id["routes.py::health_check"].is_entrypoint is True
    assert by_id["routes.py::evaluate_endpoint"].is_entrypoint is True
    assert by_id["cli_entry.py::dispatch"].is_entrypoint is True
    assert by_id["cli_entry.py"].is_entrypoint is True
    assert by_id["unused.py::orphan_function"].is_entrypoint is False

    # Test flags
    assert by_id["tests/test_sample.py"].is_test is True
    assert by_id["tests/test_sample.py::test_hub_normalize"].is_test is True
    assert by_id["hub.py::normalize_token"].is_test is False


def test_edge_snippet_trimmed_to_200_chars() -> None:
    long_call = "helper(" + ", ".join(f"arg_{i}={i}" for i in range(40)) + ")"
    source = (
        "def helper(**kwargs):\n"
        "    return kwargs\n\n"
        "def caller():\n"
        f"    return {long_call}\n"
    )
    parser = PythonAstParser()
    result = parser.parse_file("mod.py", source)
    call_edges = [e for e in result.edges if e.kind == EdgeKind.CALLS]

    assert len(call_edges) == 1
    assert call_edges[0].source_line == 5
    assert len(call_edges[0].snippet) == MAX_SNIPPET_LEN
    assert call_edges[0].snippet.endswith("...")


def test_syntax_error_and_max_files_and_symlink_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "good.py").write_text("def ok():\n    return 1\n", encoding="utf-8")
    (tmp_path / "broken.py").write_text("def bad(:\n    pass\n", encoding="utf-8")

    parser = PythonAstParser()
    result = parser.parse_directory(tmp_path)
    assert any(n.id == "good.py" for n in result.nodes)
    assert len(result.errors) == 1
    assert result.errors[0].file_path == "broken.py"

    with pytest.raises(ValueError, match="maximum Python file limit"):
        parser.parse_directory(tmp_path, max_files=1)

    # Verify symlinks are skipped during directory traversal regardless of OS privilege
    real_scandir = os.scandir

    def fake_scandir(path: Path):
        entries = list(real_scandir(path))
        symlink_entry = SimpleNamespace(
            name="secret_link.py",
            path=str(Path(path) / "secret_link.py"),
            is_symlink=lambda: True,
            is_dir=lambda follow_symlinks=False: False,
            is_file=lambda follow_symlinks=False: True,
        )
        return [*entries, symlink_entry]

    monkeypatch.setattr(os, "scandir", fake_scandir)
    sym_result = parser.parse_directory(tmp_path)
    assert all(n.file_path != "secret_link.py" for n in sym_result.nodes)


def test_graph_store_schema_wal_dedup_and_queries(tmp_path: Path) -> None:
    db_path = tmp_path / "test_repo.db"
    parser = PythonAstParser()
    parsed = parser.parse_directory(SAMPLE_REPO)

    # Inject a duplicate edge to verify UNIQUE constraint + INSERT OR IGNORE
    dup_edge = DependencyEdge(
        source_id=parsed.edges[0].source_id,
        target_id=parsed.edges[0].target_id,
        kind=parsed.edges[0].kind,
        source_line=parsed.edges[0].source_line,
        snippet=parsed.edges[0].snippet,
    )
    with_dup = ParseResult(
        nodes=parsed.nodes,
        edges=[*parsed.edges, dup_edge],
        errors=parsed.errors,
    )

    meta = RepoMeta(repo_name="sample_repo", ref="main", commit_sha="abc123")
    with GraphStore(db_path) as store:
        store.save_graph(meta, with_dup)
        loaded_meta = store.get_meta()
        assert loaded_meta.repo_name == "sample_repo"
        assert loaded_meta.commit_sha == "abc123"

        node_count, edge_count = store.counts()
        assert node_count == len(parsed.nodes)
        assert edge_count == len(parsed.edges)

        non_test_nodes = store.get_nodes(hide_tests=True)
        assert all(not n.is_test for n in non_test_nodes)

        fn_nodes = store.get_nodes(kind=NodeKind.FUNCTION)
        assert len(fn_nodes) > 0
        assert all(n.kind == NodeKind.FUNCTION for n in fn_nodes)

        non_test_edges = store.get_edges(hide_tests=True)
        assert len(non_test_edges) < edge_count

        hub_node = store.get_node("hub.py")
        assert hub_node is not None
        assert hub_node.name == "hub.py"

    # Verify raw SQLite schema, indexes, and WAL mode directly
    conn = sqlite3.connect(str(db_path))
    try:
        journal = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert journal.lower() == "wal"

        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table';"
            ).fetchall()
        }
        assert {"repo_meta", "nodes", "edges"}.issubset(tables)

        indexes = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index';"
            ).fetchall()
        }
        assert {
            "idx_nodes_file_path",
            "idx_nodes_kind",
            "idx_edges_source",
            "idx_edges_target",
        }.issubset(indexes)
    finally:
        conn.close()


def test_cli_index_command(tmp_path: Path) -> None:
    db_path = tmp_path / "cli_index.db"
    runner = CliRunner()
    res = runner.invoke(app, ["index", str(SAMPLE_REPO), "--db", str(db_path)])

    assert res.exit_code == 0, res.output
    assert "Indexed 'sample_repo'" in res.output
    assert db_path.exists()

    with GraphStore(db_path) as store:
        node_count, edge_count = store.counts()
        assert node_count > 10
        assert edge_count > 10
        assert store.get_meta().repo_name == "sample_repo"


def test_duplicate_symbol_ids_overloads_properties_and_conditionals(tmp_path: Path) -> None:
    source = '''import typing
import typing as t

def helper_a(x: int) -> int:
    return x + 1

def helper_b(x: int) -> int:
    return x + 2

@typing.overload
def parse_item(val: int) -> int: ...

@t.overload
def parse_item(val: str) -> str: ...

def parse_item(val):
    """Concrete parser implementation."""
    if isinstance(val, int):
        return helper_a(val)
    return val

class ConfigBox:
    def __init__(self, raw: int) -> None:
        self._val = raw

    @property
    def value(self) -> int:
        """Current configured value."""
        return self._val

    @value.setter
    def value(self, new_val: int) -> None:
        if new_val < 0:
            self._val = helper_a(new_val)
        else:
            self._val = new_val

    @value.deleter
    def value(self) -> None:
        self._val = 0

if True:
    def conditional_fn(x: int) -> int:
        """First branch doc."""
        return helper_a(x)
else:
    def conditional_fn(x: int) -> int:
        if x > 0:
            return helper_b(x)
        return 0
'''
    parser = PythonAstParser()
    result = parser.parse_file("pkg/overloaded.py", source)

    # Zero duplicate node IDs emitted
    node_ids = [n.id for n in result.nodes]
    assert len(node_ids) == len(set(node_ids))

    by_id = {n.id: n for n in result.nodes}

    # Concrete parse_item supersedes @overload stubs
    concrete = by_id["pkg/overloaded.py::parse_item"]
    assert concrete.start_line == 16
    assert concrete.docstring == "Concrete parser implementation."
    assert concrete.complexity == 2

    # @property + @value.setter + @value.deleter merged into one node and preserves setter call
    prop_node = by_id["pkg/overloaded.py::ConfigBox.value"]
    assert prop_node.docstring == "Current configured value."
    assert prop_node.complexity == 2

    # Conditional if/else function merged into one node with max complexity & doc
    cond_node = by_id["pkg/overloaded.py::conditional_fn"]
    assert cond_node.docstring == "First branch doc."
    assert cond_node.complexity == 2

    call_pairs = {(e.source_id, e.target_id) for e in result.edges if e.kind == EdgeKind.CALLS}
    assert ("pkg/overloaded.py::parse_item", "pkg/overloaded.py::helper_a") in call_pairs
    assert ("pkg/overloaded.py::ConfigBox.value", "pkg/overloaded.py::helper_a") in call_pairs
    assert ("pkg/overloaded.py::conditional_fn", "pkg/overloaded.py::helper_a") in call_pairs
    assert ("pkg/overloaded.py::conditional_fn", "pkg/overloaded.py::helper_b") in call_pairs

    # Store-level safety net: duplicate SymbolNodes never raise sqlite3.IntegrityError
    manual_dup = ParseResult(
        nodes=[
            *result.nodes,
            SymbolNode(
                id="pkg/overloaded.py::parse_item",
                kind=NodeKind.FUNCTION,
                name="parse_item",
                file_path="pkg/overloaded.py",
                start_line=16,
                end_line=20,
            ),
        ],
        edges=result.edges,
    )
    db_path = tmp_path / "overload_safe.db"
    with GraphStore(db_path) as store:
        store.save_graph(RepoMeta(repo_name="overload_test"), manual_dup)
        node_count, _ = store.counts()
        assert node_count == len(result.nodes)
