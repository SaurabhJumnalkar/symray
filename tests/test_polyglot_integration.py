"""Offline Phase 6A integration tests for ParserRegistry, schema migration, and analyzer."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from repograph.api.app import create_app
from repograph.config import Settings
from repograph.core.analyzer import GraphAnalyzer
from repograph.core.models import RepoMeta
from repograph.core.registry import ParserRegistry
from repograph.core.store import GraphStore

JS_TS_REPO = Path(__file__).parent / "fixtures" / "js_ts_repo"
JAVA_REPO = Path(__file__).parent / "fixtures" / "java_repo"
POLYGLOT_REPO = Path(__file__).parent / "fixtures" / "polyglot_repo"


def test_parser_registry_indexes_polyglot_repo_in_single_pass(tmp_path: Path) -> None:
    registry = ParserRegistry()
    result = registry.parse_directory(POLYGLOT_REPO)

    assert result.errors == []
    nodes_by_id = {n.id: n for n in result.nodes}
    languages = {n.language for n in result.nodes}
    assert languages == {"python", "typescript", "java"}

    assert nodes_by_id["backend/app.py::greet"].language == "python"
    assert nodes_by_id["frontend/api.ts::fetchStatus"].language == "typescript"
    assert nodes_by_id["frontend/index.tsx::StatusBadge"].language == "typescript"
    assert nodes_by_id["worker/JobRunner.java::JobRunner.main"].language == "java"

    db_path = tmp_path / "poly.db"
    with GraphStore(db_path) as store:
        store.save_graph(RepoMeta(repo_name="polyglot_repo"), result)
        loaded = {n.id: n for n in store.get_nodes()}
        assert loaded["backend/app.py::greet"].language == "python"
        assert loaded["frontend/index.tsx::StatusBadge"].language == "typescript"
        assert loaded["worker/JobRunner.java::JobRunner"].language == "java"


def test_graph_store_migrates_legacy_nodes_table_without_language(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE repo_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE nodes (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            name TEXT NOT NULL,
            file_path TEXT NOT NULL,
            start_line INT NOT NULL,
            end_line INT NOT NULL,
            complexity INT DEFAULT 1,
            is_test INT DEFAULT 0,
            is_entrypoint INT DEFAULT 0,
            docstring TEXT DEFAULT ''
        );
        CREATE TABLE edges (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_id TEXT NOT NULL,
            target_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            source_line INT NOT NULL,
            snippet TEXT DEFAULT '',
            UNIQUE(source_id, target_id, kind, source_line)
        );
        INSERT INTO repo_meta(key, value) VALUES ('repo_name', 'legacy_py');
        INSERT INTO nodes(id, kind, name, file_path, start_line, end_line)
            VALUES ('app.py', 'file', 'app.py', 'app.py', 1, 10);
        """
    )
    conn.commit()
    conn.close()

    with GraphStore(db_path) as store:
        cols = {
            str(r["name"]) for r in store.conn.execute("PRAGMA table_info(nodes);").fetchall()
        }
        assert "language" in cols
        node = store.get_node("app.py")
        assert node is not None
        assert node.language == "python"


def test_analyzer_works_on_js_ts_and_java_graphs(tmp_path: Path) -> None:
    registry = ParserRegistry()

    # JS/TS graph analysis
    js_res = registry.parse_directory(JS_TS_REPO)
    js_db = tmp_path / "js.db"
    with GraphStore(js_db) as store:
        store.save_graph(RepoMeta(repo_name="js_ts_repo"), js_res)
        analyzer = GraphAnalyzer(store)

        impact = analyzer.get_impact("src/utils/index.ts::sanitize", max_depth=5)
        affected_ids = {n.id for n in impact.affected_nodes}
        assert "src/service.ts::TaskService.runAsync" in affected_ids
        assert "src/service.ts::TaskService.execute" in affected_ids
        assert "src/index.ts::main" in affected_ids
        assert "tests/service.test.ts::testTaskService" in {n.id for n in impact.affected_tests}

        trace = analyzer.trace_path("src/index.ts::main", "src/utils/index.ts::sanitize")
        assert trace.found is True
        assert trace.node_ids[0] == "src/index.ts::main"
        assert trace.node_ids[-1] == "src/utils/index.ts::sanitize"

        health = analyzer.analyze_health(complexity_threshold=10)
        assert any(
            set(c.files) == {"src/cycle_x.js", "src/cycle_y.js"} for c in health.cycles
        )
        assert any(n.id == "src/service.ts::evaluateComplex" for n in health.high_complexity)
        assert any(n.id == "src/unused.ts::orphanHelper" for n in health.dead_code)

    # Java graph analysis
    java_res = registry.parse_directory(JAVA_REPO)
    java_db = tmp_path / "java.db"
    with GraphStore(java_db) as store:
        store.save_graph(RepoMeta(repo_name="java_repo"), java_res)
        analyzer = GraphAnalyzer(store)

        user_svc = "src/main/java/com/acme/service/UserService.java"
        user_ctrl = "src/main/java/com/acme/web/UserController.java"
        app_main = "src/main/java/com/acme/AppMain.java"
        test_file = "src/test/java/com/acme/UserServiceTest.java"

        impact = analyzer.get_impact(f"{user_svc}::UserService.find(String)", max_depth=5)
        affected_ids = {n.id for n in impact.affected_nodes}
        assert f"{user_svc}::UserService.find(String,boolean)" in affected_ids
        assert f"{user_ctrl}::UserController.getUser" in affected_ids
        assert f"{app_main}::AppMain.main" in affected_ids
        assert f"{test_file}::UserServiceTest.testFindUser" in {
            n.id for n in impact.affected_tests
        }

        health = analyzer.analyze_health(complexity_threshold=10)
        assert any(
            len(c.files) == 2 and all("Cycle" in f for f in c.files) for c in health.cycles
        )
        assert any(n.id == f"{user_svc}::UserService.scoreUser" for n in health.high_complexity)
        assert any(n.id == f"{user_svc}::UserService.deadHelper" for n in health.dead_code)


def test_api_indexes_polyglot_repo_and_exposes_language_in_graph(tmp_path: Path) -> None:
    db_path = tmp_path / "api_poly.db"
    settings = Settings(public_mode=False, db_path=db_path, cache_dir=tmp_path / "cache")
    app = create_app(db_path=db_path, settings=settings)
    client = TestClient(app)

    idx_res = client.post("/api/index", json={"path": str(POLYGLOT_REPO)})
    assert idx_res.status_code == 200
    assert idx_res.json()["node_count"] >= 9

    graph = client.get("/api/graph").json()
    langs_by_id = {n["id"]: n["language"] for n in graph["nodes"]}
    assert langs_by_id["backend/app.py::greet"] == "python"
    assert langs_by_id["frontend/api.ts::fetchStatus"] == "typescript"
    assert langs_by_id["worker/JobRunner.java::JobRunner"] == "java"
