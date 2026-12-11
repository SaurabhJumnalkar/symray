"""Offline Phase 8B tests for zero-dependency SymRay MCP server (stdio + streamable HTTP)."""

from __future__ import annotations

import io
import json
import logging
import re
import shutil
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from symray import __version__
from symray.api.app import create_app
from symray.api.rate_limit import SlidingWindowRateLimiter
from symray.cli import app as cli_app
from symray.config import Settings, ShowcaseRepo
from symray.core.models import RepoMeta
from symray.core.registry import ParserRegistry
from symray.core.store import GraphStore
from symray.github.cache import SnapshotCache
from symray.mcp.server import configure_stdio_logging, run_stdio_server

POLYGLOT_REPO = Path(__file__).parent / "fixtures" / "polyglot_repo"
SAMPLE_REPO = Path(__file__).parent / "fixtures" / "sample_repo"
JS_TS_REPO = Path(__file__).parent / "fixtures" / "js_ts_repo"


def _index_dir_to_db(repo_dir: Path, db_path: Path, repo_name: str | None = None) -> None:
    result = ParserRegistry().parse_directory(repo_dir)
    meta = RepoMeta(
        repo_name=repo_name or repo_dir.name,
        source_url=repo_dir.as_posix(),
        ref="local",
    )
    with GraphStore(db_path) as store:
        store.save_graph(meta, result)


def _make_multilang_repo(root: Path) -> Path:
    repo = root / "multi_repo"
    shutil.copytree(POLYGLOT_REPO, repo)
    # Add two duplicate function names + complexity + cycle + test to exercise every MCP tool
    (repo / "backend" / "alpha.py").write_text(
        "from . import beta\n"
        "\n"
        "def shared_helper(x: int) -> int:\n"
        "    if x > 10:\n"
        "        for i in range(x):\n"
        "            if i % 2 == 0 and i > 2:\n"
        "                x += 1\n"
        "    return x\n"
        "\n"
        "def entry_flow(val: int) -> int:\n"
        "    return shared_helper(val) + beta.leaf_step(val)\n",
        encoding="utf-8",
    )
    (repo / "backend" / "beta.py").write_text(
        "from . import alpha\n"
        "\n"
        "def shared_helper(name: str) -> str:\n"
        "    return name.strip()\n"
        "\n"
        "def leaf_step(val: int) -> int:\n"
        "    return val + 1\n",
        encoding="utf-8",
    )
    (repo / "backend" / "test_flow.py").write_text(
        "from .alpha import entry_flow\n"
        "\n"
        "def test_entry_flow() -> None:\n"
        "    assert entry_flow(1) >= 1\n",
        encoding="utf-8",
    )
    return repo


def _parse_mcp_tool_json(rpc_response: dict) -> tuple[dict, bool]:
    res = rpc_response["result"]
    text = res["content"][0]["text"]
    return json.loads(text), bool(res["isError"])


def test_mcp_stdio_handshake_stdout_hygiene_and_tools(tmp_path: Path) -> None:
    repo_dir = _make_multilang_repo(tmp_path)
    db_path = tmp_path / "local.db"
    _index_dir_to_db(repo_dir, db_path)

    # Inject a root handler pointing at fake stdout to verify configure_stdio_logging redirects it
    fake_out = io.StringIO()
    leak_handler = logging.StreamHandler(fake_out)
    root_logger = logging.getLogger()
    old_handlers = list(root_logger.handlers)
    root_logger.handlers = [leak_handler]

    def _reindex() -> dict[str, object]:
        logging.getLogger("symray.test").warning("log line must go to stderr, not stdout")
        _index_dir_to_db(repo_dir, db_path)
        with GraphStore(db_path) as store:
            n_cnt, e_cnt = store.counts()
        return {
            "status": "ok",
            "repo_name": repo_dir.name,
            "node_count": n_cnt,
            "edge_count": e_cnt,
            "error_count": 0,
        }

    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05"},
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "repo_overview", "arguments": {}},
        },
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "search_symbols",
                "arguments": {"query": "shared_helper", "kind": "function", "limit": 10},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {"name": "symbol_context", "arguments": {"symbol": "shared_helper"}},
        },
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {
                "name": "symbol_context",
                "arguments": {"symbol": "backend/alpha.py::shared_helper"},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 8,
            "method": "tools/call",
            "params": {
                "name": "blast_radius",
                "arguments": {"symbol": "backend/alpha.py::shared_helper", "depth": 3},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 9,
            "method": "tools/call",
            "params": {
                "name": "trace_path",
                "arguments": {
                    "source": "backend/test_flow.py::test_entry_flow",
                    "target": "backend/beta.py::leaf_step",
                },
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {"name": "health_xray", "arguments": {"limit": 10}},
        },
        {
            "jsonrpc": "2.0",
            "id": 11,
            "method": "tools/call",
            "params": {"name": "symbol_context", "arguments": {"symbol": "missing_xyz_symbol"}},
        },
    ]

    try:
        orig_stdout = sys.stdout
        sys.stdout = fake_out
        configure_stdio_logging()
        logging.getLogger("symray.test").warning("startup warning redirected to stderr")
        stdin_buf = io.StringIO("\n".join(json.dumps(req) for req in requests) + "\n")
        run_stdio_server(
            db_path=db_path,
            reindex_fn=_reindex,
            in_stream=stdin_buf,
            out_stream=fake_out,
        )
    finally:
        sys.stdout = orig_stdout
        root_logger.handlers = old_handlers

    raw_lines = [ln for ln in fake_out.getvalue().splitlines() if ln.strip()]
    # Notification id=None produces no output -> 11 responses for 12 messages
    assert len(raw_lines) == 11
    responses = [json.loads(ln) for ln in raw_lines]  # strict stdout hygiene: every line is JSON
    by_id = {r["id"]: r for r in responses}

    init_res = by_id[1]["result"]
    assert init_res["protocolVersion"] == "2024-11-05"
    assert init_res["serverInfo"] == {"name": "symray", "version": __version__}
    assert init_res["capabilities"] == {"tools": {"listChanged": False}}

    assert by_id[2]["result"] == {}

    tool_names = [t["name"] for t in by_id[3]["result"]["tools"]]
    assert tool_names == [
        "repo_overview",
        "search_symbols",
        "symbol_context",
        "blast_radius",
        "trace_path",
        "health_xray",
        "reindex_repo",
    ]

    overview, is_err = _parse_mcp_tool_json(by_id[4])
    assert not is_err
    assert overview["counts"]["files"] >= 6
    assert set(overview["languages"]) >= {"python", "typescript", "java"}

    search_out, is_err = _parse_mcp_tool_json(by_id[5])
    assert not is_err
    assert search_out["total_matches"] == 2
    assert {s["id"] for s in search_out["symbols"]} == {
        "backend/alpha.py::shared_helper",
        "backend/beta.py::shared_helper",
    }

    ambiguous_out, is_err = _parse_mcp_tool_json(by_id[6])
    assert not is_err
    assert ambiguous_out["ambiguous"] is True
    assert len(ambiguous_out["candidates"]) == 2

    ctx_out, is_err = _parse_mcp_tool_json(by_id[7])
    assert not is_err
    assert ctx_out["symbol"]["id"] == "backend/alpha.py::shared_helper"
    assert ctx_out["parent"]["id"] == "backend/alpha.py"
    assert any(c["id"] == "backend/alpha.py::entry_flow" for c in ctx_out["callers"])

    blast_out, is_err = _parse_mcp_tool_json(by_id[8])
    assert not is_err
    assert blast_out["target"]["id"] == "backend/alpha.py::shared_helper"
    assert any(u["id"] == "backend/alpha.py::entry_flow" for u in blast_out["upstream"])
    assert "backend/test_flow.py" in blast_out["affected_test_files"]

    trace_out, is_err = _parse_mcp_tool_json(by_id[9])
    assert not is_err
    assert trace_out["found"] is True
    assert trace_out["hops"] >= 2
    assert trace_out["node_ids"][0] == "backend/test_flow.py::test_entry_flow"
    assert trace_out["node_ids"][-1] == "backend/beta.py::leaf_step"

    health_out, is_err = _parse_mcp_tool_json(by_id[10])
    assert not is_err
    assert health_out["summary"]["circular_imports"] >= 1
    assert any(
        set(c["files"]) == {"backend/alpha.py", "backend/beta.py"}
        for c in health_out["circular_imports"]
    )

    missing_res = by_id[11]["result"]
    assert missing_res["isError"] is True
    assert "Symbol not found" in missing_res["content"][0]["text"]

    # Local reindex_repo picks up newly added files
    (repo_dir / "backend" / "fresh_added.py").write_text(
        "def brand_new_symbol() -> int:\n    return 42\n",
        encoding="utf-8",
    )
    reindex_in = io.StringIO(
        "\n".join(
            [
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 20,
                        "method": "tools/call",
                        "params": {"name": "reindex_repo", "arguments": {}},
                    }
                ),
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 21,
                        "method": "tools/call",
                        "params": {
                            "name": "search_symbols",
                            "arguments": {"query": "brand_new_symbol"},
                        },
                    }
                ),
            ]
        )
        + "\n"
    )
    reindex_out = io.StringIO()
    run_stdio_server(
        db_path=db_path,
        reindex_fn=_reindex,
        in_stream=reindex_in,
        out_stream=reindex_out,
    )
    r20, r21 = [json.loads(line) for line in reindex_out.getvalue().splitlines() if line.strip()]
    reindex_payload, is_err = _parse_mcp_tool_json(r20)
    assert not is_err
    assert reindex_payload["status"] == "ok"
    found_new, is_err = _parse_mcp_tool_json(r21)
    assert not is_err
    assert any(s["id"] == "backend/fresh_added.py::brand_new_symbol" for s in found_new["symbols"])


def test_mcp_http_local_mode_and_security_guards(tmp_path: Path) -> None:
    db_path = tmp_path / "http_local.db"
    _index_dir_to_db(SAMPLE_REPO, db_path, repo_name="sample_repo")
    settings = Settings(public_mode=False, db_path=db_path, cache_dir=tmp_path / "cache")
    client = TestClient(create_app(db_path=db_path, settings=settings))

    disco = client.get("/mcp")
    assert disco.status_code == 200
    disco_data = disco.json()
    assert disco_data["name"] == "symray"
    assert disco_data["transport"] == "streamable-http"
    assert disco_data["mode"] == "local"
    assert "reindex_repo" not in disco_data["tools"]

    init = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "1999-01-01"},
        },
    )
    assert init.status_code == 200
    assert init.json()["result"]["protocolVersion"] == "2025-03-26"

    notif = client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert notif.status_code == 202
    assert notif.content == b""

    tools_list = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert tools_list.status_code == 200
    listed = [t["name"] for t in tools_list.json()["result"]["tools"]]
    assert "reindex_repo" not in listed

    rejected_reindex = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "reindex_repo", "arguments": {}},
        },
    )
    assert rejected_reindex.status_code == 200
    assert rejected_reindex.json()["result"]["isError"] is True

    overview = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "repo_overview", "arguments": {}},
        },
    )
    assert overview.status_code == 200
    # Compact JSON (no pretty whitespace outside string content)
    assert b"\n" not in overview.content
    payload, is_err = _parse_mcp_tool_json(overview.json())
    assert not is_err
    assert payload["repo_name"] == "sample_repo"

    oversized = client.post(
        "/mcp",
        content=b"{" + b" " * (65 * 1024) + b"}",
        headers={"Content-Type": "application/json"},
    )
    assert oversized.status_code == 413


def test_mcp_http_public_demo_mode_snapshot_isolation_and_leases(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    cache = SnapshotCache(cache_dir)

    snap_a_db = tmp_path / "nano.db"
    snap_b_db = tmp_path / "express.db"
    snap_other_db = tmp_path / "private_other.db"
    _index_dir_to_db(SAMPLE_REPO, snap_a_db, repo_name="karpathy/nanoGPT")
    _index_dir_to_db(JS_TS_REPO, snap_b_db, repo_name="expressjs/express")
    _index_dir_to_db(POLYGLOT_REPO, snap_other_db, repo_name="evil/non-showcase")

    snap_a = cache.store_snapshot(
        owner="karpathy",
        repo="nanoGPT",
        commit_sha="aaa1111",
        subdir="",
        source_db_path=snap_a_db,
    )
    snap_b = cache.store_snapshot(
        owner="expressjs",
        repo="express",
        commit_sha="bbb2222",
        subdir="",
        source_db_path=snap_b_db,
    )
    snap_other = cache.store_snapshot(
        owner="evil",
        repo="non-showcase",
        commit_sha="ccc3333",
        subdir="",
        source_db_path=snap_other_db,
    )
    assert snap_a and snap_b and snap_other

    settings = Settings(
        public_mode=True,
        db_path=tmp_path / "default.db",
        cache_dir=cache_dir,
        rate_limit_enabled=False,
        showcase_repos=(
            ShowcaseRepo("karpathy", "nanoGPT", "nanoGPT", "Python"),
            ShowcaseRepo("expressjs", "express", "express", "JavaScript"),
            ShowcaseRepo("auth0", "java-jwt", "java-jwt", "Java"),
        ),
    )
    app = create_app(db_path=settings.db_path, settings=settings)
    client = TestClient(app)

    disco = client.get("/mcp")
    assert disco.status_code == 200
    disco_json = disco.json()
    assert disco_json["mode"] == "demo"
    assert "symray mcp ." in disco_json["notice"]
    assert len(disco_json["showcase_snapshots"]) == 2

    init = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-03-26"},
        },
    )
    assert init.status_code == 200
    assert "SymRay Remote MCP Demo" in init.json()["result"]["instructions"]

    # Query snapshot A via ?snapshot_id=
    res_a = client.post(
        f"/mcp?snapshot_id={snap_a.snapshot_id}",
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "search_symbols", "arguments": {"query": "normalize_token"}},
        },
    )
    data_a, err_a = _parse_mcp_tool_json(res_a.json())
    assert not err_a
    assert any(s["id"] == "hub.py::normalize_token" for s in data_a["symbols"])
    assert app.state.snapshot_cache.active_lease_count(snap_a.snapshot_id) == 0

    # Query snapshot B via arguments.snapshot_id (no cross-talk)
    res_b = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "search_symbols",
                "arguments": {"query": "normalize_token", "snapshot_id": snap_b.snapshot_id},
            },
        },
    )
    data_b, err_b = _parse_mcp_tool_json(res_b.json())
    assert not err_b
    assert data_b["total_matches"] == 0
    assert app.state.snapshot_cache.active_lease_count(snap_b.snapshot_id) == 0

    # Omitted snapshot_id defaults to first warm showcase (karpathy/nanoGPT)
    res_default = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "repo_overview", "arguments": {}},
        },
    )
    data_def, err_def = _parse_mcp_tool_json(res_default.json())
    assert not err_def
    assert data_def["repo_name"] == "karpathy/nanoGPT"

    # Non-showcase cached snapshot_id is rejected with the exact demo-only message
    res_denied = client.post(
        f"/mcp?snapshot_id={snap_other.snapshot_id}",
        json={
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "repo_overview", "arguments": {}},
        },
    )
    denied_res = res_denied.json()["result"]
    assert denied_res["isError"] is True
    assert denied_res["content"][0]["text"] == (
        "Remote MCP is a demo limited to showcase repos (nanoGPT, express, java-jwt). "
        "Run 'symray mcp .' locally for your own repositories."
    )
    # Lease is actively held during tools/call and released immediately after
    observed_leases: list[int] = []
    orig_overview = app.state.snapshot_cache.acquire_snapshot

    from contextlib import contextmanager

    @contextmanager
    def _spy_acquire(sid: str, *args, **kwargs):
        with orig_overview(sid, *args, **kwargs) as snap:
            observed_leases.append(app.state.snapshot_cache.active_lease_count(sid))
            yield snap

    app.state.snapshot_cache.acquire_snapshot = _spy_acquire  # type: ignore[method-assign]
    spy_res = client.post(
        f"/mcp?snapshot_id={snap_a.snapshot_id}",
        json={
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {"name": "repo_overview", "arguments": {}},
        },
    )
    assert spy_res.status_code == 200
    assert observed_leases == [1]
    assert app.state.snapshot_cache.active_lease_count(snap_a.snapshot_id) == 0

    # Empty showcase cache in public_mode=True returns helpful list_snapshots hint
    empty_settings = Settings(
        public_mode=True,
        db_path=tmp_path / "empty.db",
        cache_dir=tmp_path / "empty_cache",
        rate_limit_enabled=False,
    )
    empty_client = TestClient(create_app(db_path=empty_settings.db_path, settings=empty_settings))
    empty_call = empty_client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": "repo_overview", "arguments": {}},
        },
    )
    empty_result = empty_call.json()["result"]
    assert empty_result["isError"] is True
    assert "list_snapshots" in empty_result["content"][0]["text"]


def test_mcp_remote_kill_switch_and_rate_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "rl.db"
    _index_dir_to_db(SAMPLE_REPO, db_path)

    # 1. Kill-switch via SYMRAY_ENABLE_REMOTE_MCP=false returns 503 on GET & POST /mcp
    monkeypatch.setenv("SYMRAY_ENABLE_REMOTE_MCP", "false")
    disabled_settings = Settings.from_env()
    assert disabled_settings.enable_remote_mcp is False
    disabled_client = TestClient(create_app(db_path=db_path, settings=disabled_settings))
    assert disabled_client.get("/mcp").status_code == 503
    assert (
        disabled_client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code
        == 503
    )
    monkeypatch.delenv("SYMRAY_ENABLE_REMOTE_MCP", raising=False)

    # 2. Dedicated per-minute MCP rate limit returns 429 once exceeded
    monkeypatch.setenv("SYMRAY_MCP_RATE_LIMIT_PER_MIN", "2")
    monkeypatch.setenv("SYMRAY_PUBLIC_MODE", "true")
    monkeypatch.setenv("SYMRAY_DB_PATH", str(db_path))
    monkeypatch.setenv("SYMRAY_CACHE_DIR", str(tmp_path / "rl_cache"))
    rl_settings = Settings.from_env()
    assert rl_settings.mcp_rate_limit_per_min == 2

    now = [100.0]
    mcp_limiter = SlidingWindowRateLimiter(window_seconds=60, clock=lambda: now[0])
    rl_client = TestClient(
        create_app(db_path=db_path, settings=rl_settings, mcp_rate_limiter=mcp_limiter)
    )

    ok1 = rl_client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
    ok2 = rl_client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "ping"})
    assert ok1.status_code == 200
    assert ok2.status_code == 200
    blocked = rl_client.post("/mcp", json={"jsonrpc": "2.0", "id": 3, "method": "ping"})
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) >= 1


def test_mcp_cli_help_and_auto_index_without_repo_clutter(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = CliRunner()
    help_res = runner.invoke(
        cli_app,
        ["mcp", "--help"],
        env={"NO_COLOR": "1", "TERM": "dumb"},
    )
    assert help_res.exit_code == 0, help_res.output
    clean_help = re.sub(r"\x1b\[[0-9;]*m", "", help_res.output)
    assert "--reindex" in clean_help
    assert "--db" in clean_help

    # Running `symray mcp <repo>` writes SQLite to OS user cache, never inside <repo>
    target_repo = tmp_path / "clean_repo"
    shutil.copytree(SAMPLE_REPO, target_repo)
    monkeypatch.delenv("SYMRAY_DB_PATH", raising=False)
    monkeypatch.delenv("REPOGRAPH_DB_PATH", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local_appdata"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg_cache"))

    captured_runs: list[Path] = []
    monkeypatch.setattr(
        "symray.mcp.server.run_stdio_server",
        lambda *, db_path, reindex_fn=None, **_kw: captured_runs.append(db_path),
    )
    res = runner.invoke(cli_app, ["mcp", str(target_repo)])
    assert res.exit_code == 0, res.output
    assert res.stdout == ""
    assert len(captured_runs) == 1
    assert captured_runs[0].is_file()
    assert not captured_runs[0].is_relative_to(target_repo)
    assert not (target_repo / ".symray.db").exists()
