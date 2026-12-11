"""Offline FastAPI TestClient tests for Phase 3A REST endpoints and static UI shell."""

from __future__ import annotations

import asyncio
import re
import subprocess
import sys
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from symray.api.app import create_app
from symray.cli import app as cli_app
from symray.config import Settings
from symray.core.models import (
    DependencyEdge,
    EdgeKind,
    NodeKind,
    ParseResult,
    RepoMeta,
    SymbolNode,
)
from symray.core.store import GraphStore

SAMPLE_REPO = Path(__file__).parent / "fixtures" / "sample_repo"


def _make_client(tmp_path: Path, public_mode: bool = False) -> tuple[TestClient, Path]:
    db_path = tmp_path / "api_test.db"
    cache_dir = tmp_path / "cache"
    settings = Settings(public_mode=public_mode, db_path=db_path, cache_dir=cache_dir)
    app = create_app(db_path=db_path, settings=settings)
    return TestClient(app), db_path


def test_static_ui_shell_routes(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)

    root_res = client.get("/")
    assert root_res.status_code == 200
    assert "text/html" in root_res.headers["content-type"]
    html = root_res.text
    assert 'id="graph-svg"' in html
    assert 'id="left-sidebar"' in html
    assert 'id="right-drawer"' in html
    assert "/static/theme-init.js" in html
    assert "/static/d3.min.js" in html
    assert "cdn.jsdelivr.net" not in html
    assert "/static/styles.css" in html
    assert "/static/app.js" in html

    theme_res = client.get("/static/theme-init.js")
    assert theme_res.status_code == 200
    assert "symray_theme" in theme_res.text

    d3_res = client.get("/static/d3.min.js")
    assert d3_res.status_code == 200
    assert len(d3_res.content) > 100_000

    css_res = client.get("/static/styles.css")
    assert css_res.status_code == 200
    assert "--chrome-bg: #FAF9F6" in css_res.text
    assert '[data-theme="dark"]' in css_res.text

    js_res = client.get("/static/app.js")
    assert js_res.status_code == 200
    assert "symray_theme" in js_res.text
    assert "/api/status" in js_res.text
    assert "/api/graph" in js_res.text
    assert "/api/impact/" in js_res.text
    assert "/api/path" in js_res.text
    assert "/api/health" in js_res.text
    assert "encodePathSegments" in js_res.text
    assert "graph-edge-hit" in js_res.text
    assert "clearSelection" in js_res.text


def test_empty_database_endpoints(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)

    status_res = client.get("/api/status")
    assert status_res.status_code == 200
    status_data = status_res.json()
    assert status_data["public_mode"] is False
    assert status_data["node_count"] == 0
    assert status_data["edge_count"] == 0
    assert status_data["repo_meta"]["repo_name"] == ""

    graph_res = client.get("/api/graph")
    assert graph_res.status_code == 200
    assert graph_res.json()["nodes"] == []
    assert graph_res.json()["edges"] == []
    assert graph_res.json()["clusters"] == []

    health_res = client.get("/api/health")
    assert health_res.status_code == 200
    health_data = health_res.json()
    assert health_data["summary"]["total_nodes"] == 0
    assert health_data["summary"]["circular_imports"] == 0
    assert health_data["cycles"] == []


def test_index_and_graph_filtering_endpoints(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)

    idx_res = client.post("/api/index", json={"path": str(SAMPLE_REPO)})
    assert idx_res.status_code == 200
    idx_data = idx_res.json()
    assert idx_data["status"] == "ok"
    assert idx_data["cached"] is False
    assert idx_data["repo_meta"]["repo_name"] == "sample_repo"
    assert idx_data["node_count"] > 0
    assert idx_data["edge_count"] > 0

    status_res = client.get("/api/status")
    assert status_res.status_code == 200
    assert status_res.json()["node_count"] == idx_data["node_count"]
    assert status_res.json()["edge_count"] == idx_data["edge_count"]

    full_graph = client.get("/api/graph").json()
    assert any(n["is_test"] for n in full_graph["nodes"])

    no_tests = client.get("/api/graph", params={"hide_tests": True}).json()
    no_test_ids = {n["id"] for n in no_tests["nodes"]}
    assert not any(n["is_test"] for n in no_tests["nodes"])
    assert all(
        e["source_id"] in no_test_ids and e["target_id"] in no_test_ids
        for e in no_tests["edges"]
    )

    subdir_graph = client.get("/api/graph", params={"subdir": r"pkg\sub", "cluster": True}).json()
    assert subdir_graph["nodes"]
    assert all(n["file_path"].startswith("pkg/sub/") for n in subdir_graph["nodes"])
    subdir_ids = {n["id"] for n in subdir_graph["nodes"]}
    assert all(
        e["source_id"] in subdir_ids and e["target_id"] in subdir_ids
        for e in subdir_graph["edges"]
    )
    assert len(subdir_graph["clusters"]) == 1
    assert subdir_graph["clusters"][0]["folder"] == "pkg/sub"


def test_edge_proof_impact_path_and_health_endpoints(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)
    assert client.post("/api/index", json={"path": str(SAMPLE_REPO)}).status_code == 200

    graph = client.get("/api/graph").json()
    call_edge = next(e for e in graph["edges"] if e["kind"] == "calls")

    proof_res = client.get(f"/api/edge/{call_edge['id']}/proof")
    assert proof_res.status_code == 200
    proof = proof_res.json()
    assert proof["id"] == call_edge["id"]
    assert proof["source_line"] == call_edge["source_line"]
    assert proof["context_lines"]
    assert any(
        line["line"] == call_edge["source_line"] and line["is_target"]
        for line in proof["context_lines"]
    )

    assert client.get("/api/edge/999999/proof").status_code == 404

    impact_res = client.get("/api/impact/hub.py::normalize_token")
    assert impact_res.status_code == 200
    impact = impact_res.json()
    assert impact["target"]["id"] == "hub.py::normalize_token"
    affected_ids = {n["id"] for n in impact["affected_nodes"]}
    assert "hub.py::HubService.process" in affected_ids
    assert any(
        t["id"] == "tests/test_sample.py::test_hub_normalize"
        for t in impact["affected_tests"]
    )

    assert client.get("/api/impact/missing.py::nope").status_code == 404

    path_res = client.get(
        "/api/path",
        params={"from": "cli_entry.py::dispatch", "to": "hub.py::normalize_token"},
    )
    assert path_res.status_code == 200
    path_data = path_res.json()
    assert path_data["found"] is True
    assert path_data["hops"] == 2
    assert path_data["node_ids"] == [
        "cli_entry.py::dispatch",
        "hub.py::record_metric",
        "hub.py::normalize_token",
    ]
    assert len(path_data["edge_ids"]) == 2

    no_path = client.get(
        "/api/path",
        params={"from": "unused.py::orphan_function", "to": "hub.py::normalize_token"},
    )
    assert no_path.status_code == 200
    assert no_path.json()["found"] is False
    assert client.get("/api/path").status_code == 422

    health_res = client.get("/api/health", params={"complexity_threshold": 10})
    assert health_res.status_code == 200
    health = health_res.json()
    assert health["summary"]["circular_imports"] >= 1
    assert any(c["files"] == ["cycle_a.py", "cycle_b.py"] for c in health["cycles"])
    assert any(h["file_path"] == "hub.py" for h in health["hub_files"])
    assert any(fn["id"] == "complex_ops.py::evaluate_rules" for fn in health["high_complexity"])
    assert any(sym["id"] == "unused.py::orphan_function" for sym in health["dead_code"])


def test_index_error_and_public_mode_guards(tmp_path: Path) -> None:
    local_client, _ = _make_client(tmp_path, public_mode=False)

    assert local_client.post("/api/index", json={}).status_code == 400
    missing_res = local_client.post("/api/index", json={"path": str(tmp_path / "missing")})
    assert missing_res.status_code == 400
    bad_url_res = local_client.post(
        "/api/index",
        json={"url": "https://evil.example.com/octocat/Hello-World"},
    )
    assert bad_url_res.status_code == 400

    public_client, _ = _make_client(tmp_path / "public", public_mode=True)
    assert public_client.get("/api/status").json()["public_mode"] is True
    assert public_client.post("/api/index", json={"path": str(SAMPLE_REPO)}).status_code == 403
    assert (
        public_client.post("/api/index", json={"path": "tests/fixtures/sample_repo"}).status_code
        == 403
    )


def test_edge_proof_fallback_without_local_source(tmp_path: Path) -> None:
    db_path = tmp_path / "detached.db"
    result = ParseResult(
        nodes=[
            SymbolNode(
                id="a.py",
                kind=NodeKind.FILE,
                name="a.py",
                file_path="a.py",
                start_line=1,
                end_line=5,
            ),
            SymbolNode(
                id="b.py",
                kind=NodeKind.FILE,
                name="b.py",
                file_path="b.py",
                start_line=1,
                end_line=5,
            ),
        ],
        edges=[
            DependencyEdge(
                source_id="a.py",
                target_id="b.py",
                kind=EdgeKind.IMPORTS,
                source_line=2,
                snippet="import b",
            )
        ],
    )
    with GraphStore(db_path) as store:
        store.save_graph(
            RepoMeta(repo_name="detached", source_url=str(tmp_path / "gone"), ref="local"),
            result,
        )
        edge_id = store.get_edges()[0].id

    app = create_app(db_path=db_path, settings=Settings(db_path=db_path))
    client = TestClient(app)
    res = client.get(f"/api/edge/{edge_id}/proof")
    assert res.status_code == 200
    data = res.json()
    assert data["file_path"] == "a.py"
    assert data["context_lines"] == [{"line": 2, "text": "import b", "is_target": True}]


def test_cli_serve_help() -> None:
    runner = CliRunner()
    res = runner.invoke(
        cli_app,
        ["serve", "--help"],
        env={"NO_COLOR": "1", "TERM": "dumb"},
    )
    assert res.exit_code == 0, res.output
    clean_output = re.sub(r"\x1b\[[0-9;]*m", "", res.output)
    assert "--db" in clean_output
    assert "--host" in clean_output
    assert "--port" in clean_output


def test_python_module_entrypoint() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "symray", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    clean_stdout = re.sub(r"\x1b\[[0-9;]*m", "", proc.stdout)
    assert "symray" in clean_stdout.lower()
    assert "serve" in clean_stdout


def test_concurrent_requests_thread_safety(tmp_path: Path) -> None:
    db_path = tmp_path / "concurrent.db"
    app = create_app(db_path=db_path, settings=Settings(db_path=db_path))

    client = TestClient(app)
    assert client.post("/api/index", json={"path": str(SAMPLE_REPO)}).status_code == 200

    async def burst() -> list[int]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            urls = [
                "/api/status",
                "/api/graph",
                "/api/health?complexity_threshold=10",
                "/api/impact/pkg/sub/helper.py",
                "/api/impact/hub.py::normalize_token",
                "/api/path?from=cli_entry.py::dispatch&to=hub.py::normalize_token",
            ] * 4
            responses = await asyncio.gather(*(ac.get(url) for url in urls))
            return [r.status_code for r in responses]

    statuses = asyncio.run(burst())
    assert all(code == 200 for code in statuses), statuses
