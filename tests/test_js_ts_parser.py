"""Offline unit tests for JavaScriptTypeScriptParser."""

from __future__ import annotations

from pathlib import Path

from repograph.core.js_ts_parser import JavaScriptTypeScriptParser
from repograph.core.models import EdgeKind, NodeKind, RepoMeta
from repograph.core.parser_base import MAX_SNIPPET_LEN
from repograph.core.store import GraphStore

JS_TS_REPO = Path(__file__).parent / "fixtures" / "js_ts_repo"


def test_js_ts_parser_symbols_languages_and_posix_ids() -> None:
    parser = JavaScriptTypeScriptParser()
    result = parser.parse_directory(JS_TS_REPO)

    assert result.errors == []
    nodes_by_id = {n.id: n for n in result.nodes}

    for node in result.nodes:
        assert "\\" not in node.id
        assert "\\" not in node.file_path
        assert not Path(node.file_path).is_absolute()

    expected_ids = {
        "src/types.ts",
        "src/types.ts::Runner",
        "src/types.ts::Status",
        "src/types.ts::RunnerConfig",
        "src/types.ts::formatId",
        "src/types.ts::BaseRunner",
        "src/types.ts::BaseRunner.label",
        "src/types.ts::BaseRunner.tag",
        "src/utils/index.ts",
        "src/utils/index.ts::sanitize",
        "src/service.ts",
        "src/service.ts::TaskService",
        "src/service.ts::TaskService.runAsync",
        "src/service.ts::TaskService.execute",
        "src/service.ts::evaluateComplex",
        "src/legacy.cjs",
        "src/legacy.cjs::legacyRun",
        "src/cli.js",
        "src/cli.js::runCli",
        "src/index.ts",
        "src/index.ts::main",
        "src/unused.ts",
        "src/unused.ts::orphanHelper",
        "tests/service.test.ts",
        "tests/service.test.ts::testTaskService",
    }
    assert expected_ids.issubset(nodes_by_id)

    assert nodes_by_id["src/types.ts"].language == "typescript"
    assert nodes_by_id["src/legacy.cjs"].language == "javascript"
    assert nodes_by_id["src/cli.js"].language == "javascript"
    assert nodes_by_id["src/types.ts::Runner"].kind == NodeKind.CLASS
    assert nodes_by_id["src/types.ts::Status"].kind == NodeKind.CLASS
    assert nodes_by_id["src/types.ts::RunnerConfig"].kind == NodeKind.CLASS
    assert nodes_by_id["src/utils/index.ts::sanitize"].kind == NodeKind.FUNCTION
    assert nodes_by_id["src/service.ts::TaskService.runAsync"].kind == NodeKind.FUNCTION


def test_js_ts_imports_calls_heritage_complexity_and_flags() -> None:
    parser = JavaScriptTypeScriptParser()
    result = parser.parse_directory(JS_TS_REPO)
    nodes_by_id = {n.id: n for n in result.nodes}
    edge_triples = {(e.source_id, e.target_id, e.kind) for e in result.edges}

    # Relative ES imports, tsconfig `@/*` alias, directory index resolution, CJS require, re-export
    assert ("src/service.ts", "src/types.ts::BaseRunner", EdgeKind.IMPORTS) in edge_triples
    assert ("src/service.ts", "src/types.ts::Runner", EdgeKind.IMPORTS) in edge_triples
    assert ("src/service.ts", "src/types.ts::formatId", EdgeKind.IMPORTS) in edge_triples
    assert ("src/service.ts", "src/utils/index.ts::sanitize", EdgeKind.IMPORTS) in edge_triples
    assert ("src/utils/index.ts", "src/types.ts::formatId", EdgeKind.IMPORTS) in edge_triples
    assert ("src/legacy.cjs", "src/utils/index.ts::sanitize", EdgeKind.IMPORTS) in edge_triples
    assert ("src/cli.js", "src/legacy.cjs::legacyRun", EdgeKind.IMPORTS) in edge_triples

    # Heritage (extends / implements)
    assert (
        "src/service.ts::TaskService",
        "src/types.ts::BaseRunner",
        EdgeKind.CALLS,
    ) in edge_triples
    assert (
        "src/service.ts::TaskService",
        "src/types.ts::Runner",
        EdgeKind.CALLS,
    ) in edge_triples

    # Method, arrow, constructor, and CJS calls
    assert (
        "src/service.ts::TaskService.execute",
        "src/service.ts::TaskService.runAsync",
        EdgeKind.CALLS,
    ) in edge_triples
    assert (
        "src/service.ts::TaskService.execute",
        "src/types.ts::formatId",
        EdgeKind.CALLS,
    ) in edge_triples
    assert (
        "src/service.ts::TaskService.runAsync",
        "src/utils/index.ts::sanitize",
        EdgeKind.CALLS,
    ) in edge_triples
    assert ("src/index.ts::main", "src/service.ts::TaskService", EdgeKind.CALLS) in edge_triples
    assert (
        "src/index.ts::main",
        "src/service.ts::TaskService.execute",
        EdgeKind.CALLS,
    ) in edge_triples
    assert (
        "src/legacy.cjs::legacyRun",
        "src/utils/index.ts::sanitize",
        EdgeKind.CALLS,
    ) in edge_triples

    # Complexity & snippet limits
    assert nodes_by_id["src/service.ts::evaluateComplex"].complexity >= 10
    for edge in result.edges:
        assert len(edge.snippet) <= MAX_SNIPPET_LEN

    # Entrypoint & test flags
    assert nodes_by_id["src/index.ts"].is_entrypoint is True
    assert nodes_by_id["src/cli.js"].is_entrypoint is True
    assert nodes_by_id["src/service.ts"].is_entrypoint is False
    assert nodes_by_id["tests/service.test.ts"].is_test is True
    assert nodes_by_id["tests/service.test.ts::testTaskService"].is_test is True
    assert nodes_by_id["src/service.ts"].is_test is False


def test_js_ts_duplicate_overloads_invalid_tsconfig_and_syntax_error(tmp_path: Path) -> None:
    (tmp_path / "tsconfig.json").write_text("{invalid jsonc content", encoding="utf-8")
    (tmp_path / "overloads.ts").write_text(
        "export function combine(a: string): string;\n"
        "export function combine(a: number): number;\n"
        "export function combine(a: string | number): string | number {\n"
        "  if (typeof a === 'number') return a + 1;\n"
        "  return a;\n"
        "}\n"
        "export const longCall = () => combine('x'.repeat(250));\n",
        encoding="utf-8",
    )
    (tmp_path / "broken.js").write_text(
        "function broken( { return 1; }\nfunction ok() { return 2; }\n",
        encoding="utf-8",
    )

    parser = JavaScriptTypeScriptParser()
    result = parser.parse_directory(tmp_path)

    # Syntax errors recorded non-fatally while valid symbols are still extracted
    assert len(result.errors) == 1
    assert result.errors[0].file_path == "broken.js"
    node_ids = [n.id for n in result.nodes]
    assert len(node_ids) == len(set(node_ids))
    assert "overloads.ts::combine" in set(node_ids)
    assert "overloads.ts::longCall" in set(node_ids)

    # Concrete implementation supersedes overload stubs
    combine_node = next(n for n in result.nodes if n.id == "overloads.ts::combine")
    assert combine_node.complexity == 2

    # SQLite persistence never raises IntegrityError
    with GraphStore(tmp_path / "jsts.db") as store:
        store.save_graph(RepoMeta(repo_name="jsts"), result)
        nc, ec = store.counts()
        assert nc == len(set(node_ids))
        assert ec > 0
