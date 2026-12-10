"""Offline Phase 6A integration tests for ParserRegistry, schema migration, and analyzer."""

from __future__ import annotations

import io
import sqlite3
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from symray.api.app import create_app
from symray.config import Settings
from symray.core.analyzer import GraphAnalyzer
from symray.core.models import RepoMeta
from symray.core.registry import ParserRegistry
from symray.core.store import GraphStore
from symray.github.fetcher import (
    GitHubFetchError,
    PullRequestFile,
    PullRequestInfo,
    safe_extract_zip,
)
from symray.github.pr_impact import analyze_pr_impact
from symray.rag import (
    GraphRetriever,
    GraphVerificationSnapshot,
    extract_and_verify_citations,
)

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

    # Verify Phase 6B UI markers exist without breaking existing shell
    html = client.get("/").text
    assert 'id="lang-filter-group"' in html
    js = client.get("/static/app.js").text
    assert "formatLangBadge" in js
    assert "isPolyglotGraph" in js
    assert "symbol-card-badges" in js


def test_safe_extract_zip_multilang_configs_and_security_guards(tmp_path: Path) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "acme-poly-sha1/tsconfig.json",
            '{"compilerOptions":{"paths":{"@/*":["src/*"]}}}',
        )
        zf.writestr("acme-poly-sha1/package.json", '{"name":"poly","bin":"src/cli.js"}')
        zf.writestr("acme-poly-sha1/src/cli.js", "export function run() {}\n")
        zf.writestr("acme-poly-sha1/src/app.ts", "import { run } from './cli';\nrun();\n")
        zf.writestr("acme-poly-sha1/src/Main.java", "public class Main {}\n")
        zf.writestr("acme-poly-sha1/node_modules/pkg/index.js", "module.exports = {};\n")
        zf.writestr("acme-poly-sha1/assets/logo.png", b"\x89PNG\r\n\x1a\n")
        zf.writestr("acme-poly-sha1/bin/tool.exe", b"MZ\x90\x00")
        zf.writestr("acme-poly-sha1/out/Main.class", b"\xca\xfe\xba\xbe")

    # Configs excluded from source file cap (`max_py_files=3` allows 3 sources + 2 configs)
    dest = tmp_path / "extracted"
    scan_root = safe_extract_zip(buf.getvalue(), dest, max_py_files=3)
    assert (scan_root / "tsconfig.json").is_file()
    assert (scan_root / "package.json").is_file()
    assert (scan_root / "src" / "cli.js").is_file()
    assert (scan_root / "src" / "app.ts").is_file()
    assert (scan_root / "src" / "Main.java").is_file()
    assert not (scan_root / "node_modules" / "pkg" / "index.js").exists()
    assert not (scan_root / "assets" / "logo.png").exists()
    assert not (scan_root / "bin" / "tool.exe").exists()
    assert not (scan_root / "out" / "Main.class").exists()

    # Source file cap still blocks when > max_py_files source files exist
    with pytest.raises(GitHubFetchError) as cap_exc:
        safe_extract_zip(buf.getvalue(), tmp_path / "over_cap", max_py_files=2)
    assert cap_exc.value.status_code == 413

    # Zip-slip traversal & symlink guards still apply to non-Python files
    slip_buf = io.BytesIO()
    with zipfile.ZipFile(slip_buf, "w") as zf:
        zf.writestr("wrap/../../evil.ts", "export const x = 1;\n")
    with pytest.raises(GitHubFetchError) as slip_exc:
        safe_extract_zip(slip_buf.getvalue(), tmp_path / "slip")
    assert slip_exc.value.status_code == 400

    sym_buf = io.BytesIO()
    with zipfile.ZipFile(sym_buf, "w") as zf:
        info = zipfile.ZipInfo("wrap/link.java")
        info.external_attr = (0o120777 & 0xFFFF) << 16
        zf.writestr(info, "/etc/passwd")
    with pytest.raises(GitHubFetchError) as sym_exc:
        safe_extract_zip(sym_buf.getvalue(), tmp_path / "sym")
    assert sym_exc.value.status_code == 400


def test_pr_impact_computes_blast_radius_for_js_ts_and_java(tmp_path: Path) -> None:
    registry = ParserRegistry()

    # 1. JS/TS PR impact
    js_db = tmp_path / "js_pr.db"
    js_res = registry.parse_directory(JS_TS_REPO)
    with GraphStore(js_db) as store:
        store.save_graph(RepoMeta(repo_name="acme/js-ts"), js_res)
        pr_info = PullRequestInfo(
            number=12,
            title="Update sanitize helper",
            html_url="https://github.com/acme/js-ts/pull/12",
            state="open",
            head_sha="abc1234",
            head_ref="feat/sanitize",
            base_ref="main",
        )
        pr_files = [
            PullRequestFile(filename="src/utils/index.ts", status="modified", additions=4),
            PullRequestFile(filename="README.md", status="modified", additions=2),
        ]
        result = analyze_pr_impact(
            store,
            owner="acme",
            repo="js-ts",
            pr_info=pr_info,
            pr_files=pr_files,
        )

    assert [f.filename for f in result.changed_files] == ["src/utils/index.ts"]
    blast_ids = {n.id for n in result.blast_radius}
    test_ids = {n.id for n in result.affected_tests}
    assert "src/service.ts::TaskService.runAsync" in blast_ids
    assert "src/service.ts::TaskService.execute" in blast_ids
    assert "tests/service.test.ts::testTaskService" in test_ids

    # 2. Java PR impact
    java_db = tmp_path / "java_pr.db"
    java_res = registry.parse_directory(JAVA_REPO)
    with GraphStore(java_db) as store:
        store.save_graph(RepoMeta(repo_name="acme/java-app"), java_res)
        java_pr_info = PullRequestInfo(
            number=77,
            title="Update UserService.find",
            html_url="https://github.com/acme/java-app/pull/77",
            state="open",
            head_sha="def5678",
            head_ref="fix/user-find",
            base_ref="main",
        )
        java_pr_files = [
            PullRequestFile(
                filename="src/main/java/com/acme/service/UserService.java",
                status="modified",
                additions=5,
            )
        ]
        java_result = analyze_pr_impact(
            store,
            owner="acme",
            repo="java-app",
            pr_info=java_pr_info,
            pr_files=java_pr_files,
        )

    assert len(java_result.changed_files) == 1
    java_blast_ids = {n.id for n in java_result.blast_radius}
    java_test_ids = {n.id for n in java_result.affected_tests}
    assert (
        "src/main/java/com/acme/web/UserController.java::UserController.getUser"
        in java_blast_ids
    )
    assert "src/main/java/com/acme/AppMain.java::AppMain.main" in java_blast_ids
    assert (
        "src/test/java/com/acme/UserServiceTest.java::UserServiceTest.testFindUser"
        in java_test_ids
    )


def test_graphrag_retrieval_and_multilang_citations_with_java_overloads(tmp_path: Path) -> None:
    registry = ParserRegistry()

    # TS retrieval + citations
    ts_db = tmp_path / "ts_rag.db"
    with GraphStore(ts_db) as store:
        store.save_graph(RepoMeta(repo_name="acme/js-ts"), registry.parse_directory(JS_TS_REPO))
        pack = GraphRetriever().retrieve(
            store,
            "How does TaskService.execute use sanitize?",
            focus_node_id="src/service.ts::TaskService.execute",
            public_mode=True,
        )
        assert "(function, typescript)" in pack.context_text
        ts_snapshot = GraphVerificationSnapshot.from_store(store)

    ts_answer = (
        "Method [src/service.ts::TaskService.execute] delegates to [src/utils/index.ts::sanitize] "
        "and src/service.ts:10. Ignore fake [src/missing.ts::nope] and src/service.ts:9999."
    )
    ts_cits = {c.raw: c for c in extract_and_verify_citations(ts_answer, ts_snapshot)}
    assert ts_cits["src/service.ts::TaskService.execute"].verified is True
    assert ts_cits["src/utils/index.ts::sanitize"].verified is True
    assert ts_cits["src/service.ts:10"].verified is True
    assert ts_cits["src/service.ts:10"].node_id == "src/service.ts::TaskService.execute"
    assert ts_cits["src/missing.ts::nope"].verified is False
    assert ts_cits["src/service.ts:9999"].verified is False

    # Java retrieval + overloaded method citations (commas + String[])
    java_db = tmp_path / "java_rag.db"
    user_svc = "src/main/java/com/acme/service/UserService.java"
    with GraphStore(java_db) as store:
        store.save_graph(RepoMeta(repo_name="acme/java-app"), registry.parse_directory(JAVA_REPO))
        java_pack = GraphRetriever().retrieve(
            store,
            "Explain UserService.find and batch overloads",
            focus_node_id=f"{user_svc}::UserService.find(String,boolean)",
            public_mode=True,
        )
        assert "(function, java)" in java_pack.context_text
        java_snapshot = GraphVerificationSnapshot.from_store(store)

    java_answer = (
        f"Controller calls [{user_svc}::UserService.find(String,boolean)] which delegates at "
        f"{user_svc}:28, while [{user_svc}::UserService.batch(Map,String[])] handles varargs, "
        f"and unbracketed {user_svc}::UserService.find(String) handles single lookups. "
        f"Ignore [{user_svc}::UserService.missing(String[])] and com/acme/Ghost.java:10."
    )
    java_cits = {c.raw: c for c in extract_and_verify_citations(java_answer, java_snapshot)}
    assert java_cits[f"{user_svc}::UserService.find(String,boolean)"].verified is True
    assert (
        java_cits[f"{user_svc}::UserService.find(String,boolean)"].node_id
        == f"{user_svc}::UserService.find(String,boolean)"
    )
    assert java_cits[f"{user_svc}::UserService.batch(Map,String[])"].verified is True
    assert (
        java_cits[f"{user_svc}::UserService.batch(Map,String[])"].node_id
        == f"{user_svc}::UserService.batch(Map,String[])"
    )
    assert java_cits[f"{user_svc}::UserService.find(String)"].verified is True
    assert java_cits[f"{user_svc}:28"].verified is True
    assert java_cits[f"{user_svc}:28"].node_id == f"{user_svc}::UserService.find(String,boolean)"
    assert java_cits[f"{user_svc}::UserService.missing(String[])"].verified is False
    assert java_cits["com/acme/Ghost.java:10"].verified is False


def test_five_language_polyglot_api_health_blast_radius_and_mcp_overview(tmp_path: Path) -> None:
    import json
    import shutil

    repo = tmp_path / "five_lang_repo"
    shutil.copytree(POLYGLOT_REPO, repo)

    # Add Go service + test
    (repo / "go_svc").mkdir()
    (repo / "go.mod").write_text("module example.com/five\n", encoding="utf-8")
    (repo / "go_svc" / "calc.go").write_text(
        "package go_svc\n"
        "\n"
        "func Compute(x int) int {\n"
        "    if x > 0 {\n"
        "        return x * 2\n"
        "    }\n"
        "    return 0\n"
        "}\n",
        encoding="utf-8",
    )
    (repo / "go_svc" / "calc_test.go").write_text(
        "package go_svc\n"
        "import \"testing\"\n"
        "func TestCompute(t *testing.T) { _ = Compute(3) }\n",
        encoding="utf-8",
    )

    # Add Rust crate + test
    (repo / "rs_svc" / "src").mkdir(parents=True)
    (repo / "rs_svc" / "src" / "lib.rs").write_text(
        "pub struct Worker;\n"
        "impl Worker {\n"
        "    pub fn work(&self) -> i32 { 7 }\n"
        "}\n"
        "#[cfg(test)]\n"
        "mod tests {\n"
        "    use super::*;\n"
        "    #[test]\n"
        "    fn test_work() { let _ = Worker.work(); }\n"
        "}\n",
        encoding="utf-8",
    )

    db_path = tmp_path / "five.db"
    settings = Settings(public_mode=False, db_path=db_path, cache_dir=tmp_path / "cache")
    app = create_app(db_path=db_path, settings=settings)
    client = TestClient(app)

    idx_res = client.post("/api/index", json={"path": str(repo)})
    assert idx_res.status_code == 200, idx_res.text

    graph = client.get("/api/graph").json()
    languages = {n["language"] for n in graph["nodes"]}
    assert {"python", "typescript", "java", "go", "rust"}.issubset(languages)

    health = client.get("/api/health").json()
    assert health["summary"]["total_nodes"] == len(graph["nodes"])

    go_impact = client.get("/api/impact/go_svc/calc.go::Compute").json()
    assert any(t["id"] == "go_svc/calc_test.go::TestCompute" for t in go_impact["affected_tests"])

    rs_impact = client.get("/api/impact/rs_svc/src/lib.rs::Worker.work").json()
    assert any(
        t["id"] == "rs_svc/src/lib.rs::tests::test_work" for t in rs_impact["affected_tests"]
    )

    mcp_res = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "repo_overview", "arguments": {}},
        },
    )
    assert mcp_res.status_code == 200
    overview = json.loads(mcp_res.json()["result"]["content"][0]["text"])
    assert {"python", "typescript", "java", "go", "rust"}.issubset(set(overview["languages"]))

    # Confirm Go and Rust filter metadata is shipped in the UI assets
    js = client.get("/static/app.js").text
    css = client.get("/static/styles.css").text
    assert 'go: { badge: "GO", label: "Go" }' in js
    assert 'rust: { badge: "RS", label: "Rust" }' in js
    assert '.lang-badge[data-lang="go"]' in css
    assert '.lang-badge[data-lang="rust"]' in css
