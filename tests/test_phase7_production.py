"""Offline Phase 7A tests: snapshot isolation, rate limiting, showcase/prewarm, and packaging."""

from __future__ import annotations

import asyncio
import io
import json
import sqlite3
import tomllib
import zipfile
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from symray import __version__
from symray.api.app import STATIC_DIR, create_app
from symray.api.rate_limit import SlidingWindowRateLimiter
from symray.cli import app as cli_app
from symray.cli import prewarm_showcase_cache
from symray.config import Settings, ShowcaseRepo, resolve_local_db_path
from symray.core.models import NodeKind, ParseResult, RepoMeta, SymbolNode
from symray.core.store import GraphStore
from symray.github.cache import LOCAL_SNAPSHOT_ID, SnapshotCache

SAMPLE_REPO = Path(__file__).parent / "fixtures" / "sample_repo"
JS_TS_REPO = Path(__file__).parent / "fixtures" / "js_ts_repo"


def _zip_directory(directory: Path, wrapper_root: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(directory.rglob("*")):
            if path.is_dir() or "__pycache__" in path.parts:
                continue
            rel = path.relative_to(directory).as_posix()
            zf.write(path, arcname=f"{wrapper_root}/{rel}")
    return buf.getvalue()


def _write_minimal_db(path: Path, name: str) -> None:
    with GraphStore(path) as store:
        store.save_graph(
            RepoMeta(repo_name=name, commit_sha="sha1"),
            ParseResult(
                nodes=[
                    SymbolNode(
                        id="a.py",
                        kind=NodeKind.FILE,
                        name="a.py",
                        file_path="a.py",
                        start_line=1,
                        end_line=2,
                    )
                ]
            ),
        )


def _make_multi_repo_github_client(
    repos: dict[str, tuple[str, bytes]],
) -> tuple[httpx.Client, dict[str, int]]:
    """Build an offline MockTransport client serving `(sha, zip_bytes)` per `owner/repo`."""
    downloads: dict[str, int] = {slug.lower(): 0 for slug in repos}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        for slug, (sha, zip_bytes) in repos.items():
            owner, repo = slug.split("/", 1)
            if path == f"/repos/{owner}/{repo}":
                return httpx.Response(200, json={"default_branch": "main", "private": False})
            if path == f"/repos/{owner}/{repo}/commits/main":
                return httpx.Response(200, json={"sha": sha})
            if path == f"/repos/{owner}/{repo}/zipball/{sha}":
                downloads[slug.lower()] += 1
                return httpx.Response(200, content=zip_bytes)
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    return client, downloads


def test_multi_user_snapshot_isolation_and_interleaved_reads(tmp_path: Path) -> None:
    alpha_zip = _zip_directory(SAMPLE_REPO, "acme-alpha-aaa1111")
    beta_zip = _zip_directory(JS_TS_REPO, "acme-beta-bbb2222")
    gh_client, _ = _make_multi_repo_github_client(
        {
            "acme/alpha": ("aaa1111", alpha_zip),
            "acme/beta": ("bbb2222", beta_zip),
        }
    )

    def llm_handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        user_msg = payload["messages"][-1]["content"]
        if "hub.py" in user_msg:
            answer = "Python helper hub at hub.py:1."
        elif "service.ts" in user_msg:
            answer = "TypeScript service at src/service.ts:1."
        else:
            answer = "Repository summary."
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": answer}}]},
        )

    llm_client = httpx.Client(transport=httpx.MockTransport(llm_handler))
    settings = Settings(
        public_mode=True,
        db_path=tmp_path / "default.db",
        cache_dir=tmp_path / "cache",
        rate_limit_enabled=False,
    )
    app = create_app(
        db_path=settings.db_path,
        settings=settings,
        github_client=gh_client,
        llm_client=llm_client,
    )
    client = TestClient(app)

    res_a = client.post("/api/index", json={"url": "acme/alpha"})
    assert res_a.status_code == 200, res_a.text
    snap_a = res_a.json()["snapshot_id"]
    assert snap_a.startswith("gh_")

    # User B indexes a completely different repo concurrently
    res_b = client.post("/api/index", json={"url": "acme/beta"})
    assert res_b.status_code == 200, res_b.text
    snap_b = res_b.json()["snapshot_id"]
    assert snap_b.startswith("gh_")
    assert snap_a != snap_b

    # User A pinned to snap_a still sees acme/alpha even though snap_b was indexed last
    status_a = client.get("/api/status", params={"snapshot_id": snap_a}).json()
    status_b = client.get("/api/status", params={"snapshot_id": snap_b}).json()
    assert status_a["repo_meta"]["repo_name"] == "acme/alpha"
    assert status_a["snapshot_id"] == snap_a
    assert status_b["repo_meta"]["repo_name"] == "acme/beta"
    assert status_b["snapshot_id"] == snap_b

    graph_a = client.get("/api/graph", params={"snapshot_id": snap_a}).json()
    graph_b = client.get("/api/graph", params={"snapshot_id": snap_b}).json()
    ids_a = {n["id"] for n in graph_a["nodes"]}
    ids_b = {n["id"] for n in graph_b["nodes"]}
    assert "hub.py" in ids_a and "src/service.ts" not in ids_a
    assert "src/service.ts" in ids_b and "hub.py" not in ids_b

    # Impact, path, edge proof, health, and ask respect snapshot_id
    impact_a = client.get(
        "/api/impact/hub.py::normalize_token", params={"snapshot_id": snap_a}
    )
    assert impact_a.status_code == 200
    assert client.get(
        "/api/impact/hub.py::normalize_token", params={"snapshot_id": snap_b}
    ).status_code == 404

    health_a = client.get("/api/health", params={"snapshot_id": snap_a}).json()
    health_b = client.get("/api/health", params={"snapshot_id": snap_b}).json()
    assert any(c["files"] == ["cycle_a.py", "cycle_b.py"] for c in health_a["cycles"])
    assert any("src/cycle_x.js" in c["files"] for c in health_b["cycles"])

    edge_a_id = graph_a["edges"][0]["id"]
    proof_a = client.get(
        f"/api/edge/{edge_a_id}/proof", params={"snapshot_id": snap_a}
    ).json()
    assert proof_a["source_id"] == graph_a["edges"][0]["source_id"]

    byok = {"base_url": "https://api.openai.com/v1", "api_key": "k", "model": "m"}
    ask_a = client.post(
        "/api/ask",
        json={
            "question": "Explain hub.py",
            "snapshot_id": snap_a,
            "focus_node_id": "hub.py",
            "byok": byok,
        },
    )
    assert ask_a.status_code == 200, ask_a.text
    assert "hub.py" in ask_a.json()["answer"]

    # Missing / expired gh_* snapshot returns 404 instead of falling back
    missing = client.get("/api/graph", params={"snapshot_id": "gh_0000000000000000"})
    assert missing.status_code == 404

    # Interleaved async burst across both snapshots has zero cross-talk
    async def burst() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            tasks = []
            for _ in range(5):
                tasks.append(ac.get("/api/status", params={"snapshot_id": snap_a}))
                tasks.append(ac.get("/api/status", params={"snapshot_id": snap_b}))
            responses = await asyncio.gather(*tasks)
            for idx, resp in enumerate(responses):
                assert resp.status_code == 200
                expected = "acme/alpha" if idx % 2 == 0 else "acme/beta"
                assert resp.json()["repo_meta"]["repo_name"] == expected

    asyncio.run(burst())


def test_snapshot_cache_lease_protection_and_schema_migration(tmp_path: Path) -> None:
    # 1. Verify legacy cache_index.db without snapshot_id migrates automatically
    legacy_dir = tmp_path / "legacy_cache"
    (legacy_dir / "snapshots").mkdir(parents=True, exist_ok=True)
    snap_file = legacy_dir / "snapshots" / "acme__legacy__sha1__e3b0c44298.db"
    _write_minimal_db(snap_file, "acme/legacy")
    conn = sqlite3.connect(str(legacy_dir / "cache_index.db"))
    with conn:
        conn.execute(
            """
            CREATE TABLE snapshots (
                cache_key TEXT PRIMARY KEY,
                owner TEXT NOT NULL,
                repo TEXT NOT NULL,
                commit_sha TEXT NOT NULL,
                subdir TEXT NOT NULL,
                db_file TEXT NOT NULL,
                size_bytes INT NOT NULL,
                created_at REAL NOT NULL,
                last_accessed_at REAL NOT NULL
            );
            """
        )
        conn.execute(
            """
            INSERT INTO snapshots(
                cache_key, owner, repo, commit_sha, subdir, db_file,
                size_bytes, created_at, last_accessed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            ("acme/legacy@sha1:", "acme", "legacy", "sha1", "", str(snap_file), 100, 1e12, 1e12),
        )
    conn.close()

    migrated = SnapshotCache(legacy_dir)
    expected_id = SnapshotCache.make_snapshot_id_for("acme", "legacy", "sha1", "")
    with migrated.acquire_snapshot(expected_id, now=1e12) as pinned:
        assert pinned is not None
        assert pinned.snapshot_id == expected_id
        assert pinned.db_file == snap_file

    # 2. Active reader lease prevents LRU eviction and defers purge unlink until released
    tiny_cache = SnapshotCache(tmp_path / "tiny_lease", ttl_seconds=600, max_bytes=1)
    src_db = tmp_path / "src.db"
    _write_minimal_db(src_db, "acme/one")
    snap1 = tiny_cache.store_snapshot(
        owner="acme", repo="one", commit_sha="sha1", subdir="", source_db_path=src_db, now=10.0
    )
    assert snap1 is not None

    with tiny_cache.acquire_snapshot(snap1.snapshot_id, now=15.0) as leased:
        assert leased is not None
        assert tiny_cache.active_lease_count(snap1.snapshot_id) == 1

        _write_minimal_db(src_db, "acme/two")
        snap2 = tiny_cache.store_snapshot(
            owner="acme",
            repo="two",
            commit_sha="sha2",
            subdir="",
            source_db_path=src_db,
            now=20.0,
        )
        assert snap2 is not None
        # Because snap1 is pinned, LRU eviction must not delete its DB file
        assert snap1.db_file.is_file()

        # Purging while pinned removes DB index entry but defers file unlink until lease ends
        assert tiny_cache.purge("acme", "one") == 1
        assert snap1.db_file.is_file()

    # Once lease exits, deferred file is cleaned up and snapshot_id is gone
    assert not snap1.db_file.is_file()
    with tiny_cache.acquire_snapshot(snap1.snapshot_id, now=25.0) as after:
        assert after is None
    assert LOCAL_SNAPSHOT_ID == "local"


def test_rate_limiter_cache_hit_exemption_and_trust_proxy(tmp_path: Path) -> None:
    alpha_zip = _zip_directory(SAMPLE_REPO, "acme-alpha-sha1")
    beta_zip = _zip_directory(SAMPLE_REPO, "acme-beta-sha2")
    gamma_zip = _zip_directory(SAMPLE_REPO, "acme-gamma-sha3")
    gh_client, downloads = _make_multi_repo_github_client(
        {
            "acme/alpha": ("sha1", alpha_zip),
            "acme/beta": ("sha2", beta_zip),
            "acme/gamma": ("sha3", gamma_zip),
        }
    )

    now = [1000.0]
    limiter = SlidingWindowRateLimiter(window_seconds=600, clock=lambda: now[0])
    settings = Settings(
        public_mode=True,
        db_path=tmp_path / "rl.db",
        cache_dir=tmp_path / "rl_cache",
        rate_limit_index_per_10m=2,
        rate_limit_ask_per_10m=2,
        trust_proxy=False,
    )
    llm_client = httpx.Client(
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})
        )
    )
    app = create_app(
        db_path=settings.db_path,
        settings=settings,
        github_client=gh_client,
        llm_client=llm_client,
        rate_limiter=limiter,
    )
    client = TestClient(app)

    # 1. Two uncached repos succeed; trust_proxy=False ignores spoofed X-Forwarded-For
    assert (
        client.post(
            "/api/index",
            json={"url": "acme/alpha"},
            headers={"X-Forwarded-For": "203.0.113.10"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/index",
            json={"url": "acme/beta"},
            headers={"X-Forwarded-For": "203.0.113.11"},
        ).status_code
        == 200
    )

    # 2. Cached hit does NOT fail or consume quota even when uncached limit is reached
    cached_hit = client.post("/api/index", json={"url": "acme/alpha"})
    assert cached_hit.status_code == 200
    assert cached_hit.json()["cached"] is True
    assert downloads["acme/alpha"] == 1

    # 3. Third uncached repo hits 429 + Retry-After
    blocked = client.post(
        "/api/index",
        json={"url": "acme/gamma"},
        headers={"X-Forwarded-For": "203.0.113.99"},
    )
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) >= 1

    # 4. Advancing clock past 10m window restores quota
    now[0] += 601.0
    unblocked = client.post("/api/index", json={"url": "acme/gamma"})
    assert unblocked.status_code == 200

    # 5. trust_proxy=True isolates rate limits by X-Real-IP / rightmost X-Forwarded-For
    trusted_limiter = SlidingWindowRateLimiter(window_seconds=600, clock=lambda: now[0])
    trusted_settings = Settings(
        public_mode=True,
        db_path=tmp_path / "rl_trusted.db",
        cache_dir=tmp_path / "rl_trusted_cache",
        rate_limit_index_per_10m=1,
        rate_limit_ask_per_10m=2,
        trust_proxy=True,
    )
    trusted_app = create_app(
        db_path=trusted_settings.db_path,
        settings=trusted_settings,
        github_client=gh_client,
        llm_client=llm_client,
        rate_limiter=trusted_limiter,
    )
    trusted_client = TestClient(trusted_app)
    assert (
        trusted_client.post(
            "/api/index",
            json={"url": "acme/alpha"},
            headers={"X-Real-IP": "198.51.100.1"},
        ).status_code
        == 200
    )
    # Same IP blocked on uncached beta
    assert (
        trusted_client.post(
            "/api/index",
            json={"url": "acme/beta"},
            headers={"X-Real-IP": "198.51.100.1"},
        ).status_code
        == 429
    )
    # Different real IP succeeds
    assert (
        trusted_client.post(
            "/api/index",
            json={"url": "acme/beta"},
            headers={"X-Forwarded-For": "1.2.3.4, 198.51.100.2"},
        ).status_code
        == 200
    )

    # 6. /api/ask enforces rate_limit_ask_per_10m
    byok = {"base_url": "https://api.openai.com/v1", "api_key": "k", "model": "m"}
    assert (
        trusted_client.post(
            "/api/ask",
            json={"question": "q1", "byok": byok},
            headers={"X-Real-IP": "198.51.100.1"},
        ).status_code
        == 200
    )
    assert (
        trusted_client.post(
            "/api/ask",
            json={"question": "q2", "byok": byok},
            headers={"X-Real-IP": "198.51.100.1"},
        ).status_code
        == 200
    )
    ask_blocked = trusted_client.post(
        "/api/ask",
        json={"question": "q3", "byok": byok},
        headers={"X-Real-IP": "198.51.100.1"},
    )
    assert ask_blocked.status_code == 429
    assert int(ask_blocked.headers["retry-after"]) >= 1


def test_healthz_showcase_and_offline_prewarm(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    nano_zip = _zip_directory(SAMPLE_REPO, "karpathy-nanoGPT-sha_py")
    express_zip = _zip_directory(JS_TS_REPO, "expressjs-express-sha_js")
    gh_client, downloads = _make_multi_repo_github_client(
        {
            "karpathy/nanoGPT": ("sha_py", nano_zip),
            "expressjs/express": ("sha_js", express_zip),
        }
    )

    def fail_on_network(_req: httpx.Request) -> httpx.Response:
        raise AssertionError("GET /api/showcase must not trigger outbound network requests")

    settings = Settings(
        public_mode=True,
        db_path=tmp_path / "showcase.db",
        cache_dir=tmp_path / "showcase_cache",
        showcase_repos=(
            ShowcaseRepo("karpathy", "nanoGPT", "nanoGPT", "Python"),
            ShowcaseRepo("expressjs", "express", "express", "JavaScript"),
        ),
    )
    app = create_app(
        db_path=settings.db_path,
        settings=settings,
        github_client=httpx.Client(transport=httpx.MockTransport(fail_on_network)),
    )
    client = TestClient(app)

    healthz = client.get("/api/healthz")
    assert healthz.status_code == 200
    assert healthz.json() == {"status": "ok", "public_mode": True, "cached_snapshots": 0}

    cold_showcase = client.get("/api/showcase")
    assert cold_showcase.status_code == 200
    cold_data = cold_showcase.json()
    assert cold_data["public_mode"] is True
    assert [r["full_name"] for r in cold_data["repos"]] == [
        "karpathy/nanoGPT",
        "expressjs/express",
    ]
    assert all(r["warm"] is False for r in cold_data["repos"])

    # Prewarm offline via helper
    first_run = prewarm_showcase_cache(settings, github_client=gh_client)
    assert [r.status for r in first_run] == ["warmed", "warmed"]
    assert downloads["karpathy/nanogpt"] == 1
    assert downloads["expressjs/express"] == 1

    # Second run detects warm cache without re-downloading zipballs
    second_run = prewarm_showcase_cache(settings, github_client=gh_client)
    assert [r.status for r in second_run] == ["cached", "cached"]
    assert downloads["karpathy/nanogpt"] == 1

    # Now /api/healthz and /api/showcase reflect the warm cache
    assert client.get("/api/healthz").json()["cached_snapshots"] == 2
    warm_showcase = client.get("/api/showcase").json()
    assert all(r["warm"] is True for r in warm_showcase["repos"])
    assert all(r["snapshot_id"].startswith("gh_") for r in warm_showcase["repos"])
    assert all(r["node_count"] > 0 for r in warm_showcase["repos"])

    # CLI `symray prewarm` works cleanly
    monkeypatch.setattr("symray.cli.prewarm_showcase_cache", lambda *_a, **_kw: first_run)
    runner = CliRunner()
    cli_res = runner.invoke(cli_app, ["prewarm", "--cache-dir", str(settings.cache_dir)])
    assert cli_res.exit_code == 0, cli_res.output
    assert "karpathy/nanoGPT" in cli_res.output


def test_config_env_aliases_and_pypi_cwd_cli_readiness(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    defaults = Settings()
    assert [r.full_name for r in defaults.showcase_repos] == [
        "karpathy/nanoGPT",
        "expressjs/express",
        "auth0/java-jwt",
    ]
    assert [r.language for r in defaults.showcase_repos] == ["Python", "JavaScript", "Java"]

    monkeypatch.setenv("SYMRAY_GITHUB_TOKEN", "ghp_symray_pref")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_fallback")
    monkeypatch.setenv("SYMRAY_MAX_FILES", "777")
    monkeypatch.setenv("SYMRAY_MAX_PY_FILES", "500")
    monkeypatch.setenv(
        "SYMRAY_SHOWCASE_REPOS",
        "octocat/Hello-World:Hello:Python,vercel/next.js",
    )
    loaded = Settings.from_env()
    assert loaded.github_token == "ghp_symray_pref"
    assert loaded.max_py_files == 777
    assert len(loaded.showcase_repos) == 2
    assert loaded.showcase_repos[0].label == "Hello"
    assert loaded.showcase_repos[1].full_name == "vercel/next.js"

    # PyPI pyproject.toml checks
    repo_root = Path(__file__).resolve().parent.parent
    pyproject = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["name"] == "symray"
    assert pyproject["project"]["scripts"]["symray"] == "symray.cli:main"
    assert pyproject["project"]["license"] == "MIT"
    assert pyproject["project"]["readme"] == "README.md"
    assert (repo_root / "README.md").is_file()
    assert "api/static/*" in pyproject["tool"]["setuptools"]["package-data"]["symray"]
    assert (STATIC_DIR / "index.html").is_file()
    assert (STATIC_DIR / "styles.css").is_file()
    assert (STATIC_DIR / "app.js").is_file()

    # --version flag
    runner = CliRunner()
    ver_res = runner.invoke(cli_app, ["--version"])
    assert ver_res.exit_code == 0
    assert __version__ in ver_res.output

    # CWD-safe `symray serve <path>` writes DB to OS user cache, not target repo or CWD
    monkeypatch.delenv("SYMRAY_DB_PATH", raising=False)
    monkeypatch.delenv("REPOGRAPH_DB_PATH", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local_appdata"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg_cache"))
    resolved_db = resolve_local_db_path(target_path=SAMPLE_REPO)
    assert not resolved_db.is_relative_to(SAMPLE_REPO)

    served_calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        "uvicorn.run",
        lambda app_obj, host, port, log_level: served_calls.append(
            {"host": host, "port": port, "db": app_obj.state.db_path}
        ),
    )
    cwd_dir = tmp_path / "random_cwd"
    cwd_dir.mkdir()
    monkeypatch.chdir(cwd_dir)
    serve_res = runner.invoke(cli_app, ["serve", str(SAMPLE_REPO), "--port", "9010"])
    assert serve_res.exit_code == 0, serve_res.output
    assert len(served_calls) == 1
    assert served_calls[0]["port"] == 9010
    assert Path(served_calls[0]["db"]).is_file()
    assert not (cwd_dir / ".symray.db").exists()
    assert not (SAMPLE_REPO / ".symray.db").exists()


def test_frontend_snapshot_pinning_showcase_and_deploy_invariants(tmp_path: Path) -> None:
    settings = Settings(
        public_mode=True,
        db_path=tmp_path / "ui.db",
        cache_dir=tmp_path / "ui_cache",
    )
    app = create_app(db_path=settings.db_path, settings=settings)
    client = TestClient(app)

    html = client.get("/").text
    assert 'id="showcase-bar"' in html
    assert 'id="showcase-chips"' in html
    assert 'id="showcase-local-link"' in html
    assert "https://github.com/SaurabhJumnalkar/symray#local-cli" in html
    assert "/static/theme-init.js?v=17" in html
    assert "/static/styles.css?v=17" in html
    assert "/static/d3.min.js?v=17" in html
    assert "/static/app.js?v=17" in html
    assert "cdn.jsdelivr.net" not in html
    assert "<script>" not in html
    assert 'id="export-png-btn"' in html
    assert 'id="copy-pr-md-btn"' in html
    assert 'id="copy-impact-md-btn"' in html

    css = client.get("/static/styles.css").text
    assert ".showcase-bar" in css
    assert ".showcase-chip" in css
    assert ".showcase-local-link" in css
    assert ".node-label.is-label-hidden" in css
    assert ".symbol-card-doc.is-clamped" in css
    assert ".doc-toggle-btn" in css
    assert ".section-actions" in css

    js = client.get("/static/app.js").text
    assert "snapshotId" in js
    assert "appendSnapshotQuery" in js
    assert "handleExpiredSnapshot" in js
    assert "/api/showcase" in js
    assert 'params.get("repo")' in js
    assert "loadShowcaseRepo" in js
    assert "applyLargeGraphAutoGuard" in js
    assert "pinnedNodeIds" in js
    assert "pinFocusSubgraph" in js
    assert "isNodeVisibleByGlobalFilters" in js
    assert "updateNodeLabelVisibility" in js
    assert "velocityDecay(0.58).alphaDecay(0.04).alphaMin(0.0025)" in js
    assert "easeCubicOut" in js
    assert "formatDocstring" in js
    assert "exportPng" in js
    assert "symray-graph.png" in js
    assert "copyPrMarkdown" in js
    assert "copyImpactMarkdown" in js

    repo_root = Path(__file__).resolve().parent.parent
    dockerfile = (repo_root / "Dockerfile").read_text(encoding="utf-8")
    assert "python:3.12-slim" in dockerfile
    assert "USER symray" in dockerfile
    assert "/api/healthz" in dockerfile
    assert "os.environ.get('PORT', '8000')" in dockerfile
    assert "${PORT:-8000}" in dockerfile
    assert "--factory" in dockerfile
    assert "--workers 1" in dockerfile
    assert "SYMRAY_SEED_CACHE_DIR=/opt/symray/seed_cache" in dockerfile
    assert "ARG PREWARM_SHOWCASE=true" in dockerfile

    dockerignore = (repo_root / ".dockerignore").read_text(encoding="utf-8")
    for excluded in (".venv/", ".git/", "tests/", ".env"):
        assert excluded in dockerignore

    compose = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")
    assert 'SYMRAY_PUBLIC_MODE: "true"' in compose
    assert 'SYMRAY_TRUST_PROXY: "true"' in compose
    assert 'SYMRAY_MAX_FILES: "800"' in compose
    assert "symray_cache:/data/cache" in compose
    assert "caddy:2-alpine" in compose
    assert "80:80" in compose
    assert "443:443" in compose

    caddyfile = (repo_root / "Caddyfile").read_text(encoding="utf-8")
    assert "reverse_proxy symray:8000" in caddyfile
    assert "header_up X-Real-IP {remote_host}" in caddyfile

    assert (repo_root / ".env.example").is_file()
    deploy_doc = (repo_root / "docs" / "DEPLOY_ORACLE.md").read_text(encoding="utf-8")
    assert "symray prewarm" in deploy_doc
    assert "netfilter-persistent save" in deploy_doc


def test_javadoc_and_jsdoc_normalization_preserves_generics() -> None:
    from symray.core.java_parser import JavaParser
    from symray.core.js_ts_parser import JavaScriptTypeScriptParser

    java_source = """
package com.example;

/**
 * <h2>Gson Usage</h2>
 * <p>Converts Java objects via <i>TypeAdapter&lt;T&gt;</i> and {@code Map<String, T>}
 * or {@link #fromJson(String, Class) fromJson helper} and {@linkplain TypeAdapter} or Foo<A>.</p>
 * <pre>{@code
 * Gson gson = new Gson();
 * TypeAdapter<?> adapter = gson.getAdapter(String.class);
 * }</pre>
 */
public class DemoGson<T> {
    /**
     * <p>Reads a <code>TypeAdapter&lt;T&gt;</code> entry.</p>
     */
    public void read() {}
}
"""
    java_res = JavaParser().parse_file("src/DemoGson.java", java_source)
    cls_node = next(n for n in java_res.nodes if n.name == "DemoGson")
    doc = cls_node.docstring
    for raw_tag in ("<h2>", "</h2>", "<p>", "</p>", "<pre>", "</pre>", "<i>", "</i>", "{@code"):
        assert raw_tag not in doc
    assert "Gson Usage" in doc
    assert "TypeAdapter<T>" in doc
    assert "Map<String, T>" in doc
    assert "fromJson helper" in doc
    assert "TypeAdapter<?>" in doc
    assert "Foo<A>" in doc
    assert "Gson gson = new Gson();" in doc

    ts_source = """
/**
 * <p>Creates a <b>client</b> using {@code Record<string, T>} and {@link ClientOpts}.</p>
 */
export function createClient(): void {}
"""
    ts_res = JavaScriptTypeScriptParser().parse_file("src/client.ts", ts_source)
    fn_node = next(n for n in ts_res.nodes if n.name == "createClient")
    assert "<p>" not in fn_node.docstring
    assert "<b>" not in fn_node.docstring
    assert "{@code" not in fn_node.docstring
    assert "Record<string, T>" in fn_node.docstring
    assert "ClientOpts" in fn_node.docstring


def test_gzip_middleware_compresses_large_graph_payloads(tmp_path: Path) -> None:
    db_path = tmp_path / "gzip.db"
    cache_dir = tmp_path / "gzip_cache"
    app = create_app(
        db_path=db_path,
        settings=Settings(public_mode=False, db_path=db_path, cache_dir=cache_dir),
    )
    client = TestClient(app)

    idx = client.post("/api/index", json={"path": str(SAMPLE_REPO)})
    assert idx.status_code == 200

    res = client.get("/api/graph", headers={"Accept-Encoding": "gzip"})
    assert res.status_code == 200
    assert res.headers.get("content-encoding") == "gzip"
    assert len(res.json()["nodes"]) > 0


def test_snapshot_cache_seed_dir_hydration_and_non_overwrite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import shutil

    seed_dir = tmp_path / "seed_cache"
    target_dir = tmp_path / "mounted_volume_cache"
    src_db = tmp_path / "seed_src.db"
    _write_minimal_db(src_db, "karpathy/nanoGPT")

    seed_cache = SnapshotCache(seed_dir)
    seeded = seed_cache.store_snapshot(
        owner="karpathy",
        repo="nanoGPT",
        commit_sha="seedsha123",
        subdir="",
        source_db_path=src_db,
    )
    assert seeded is not None
    assert (seed_dir / "cache_index.db").is_file()

    # Verify Settings.from_env() reads SYMRAY_SEED_CACHE_DIR
    monkeypatch.setenv("SYMRAY_SEED_CACHE_DIR", str(seed_dir))
    env_settings = Settings.from_env()
    assert env_settings.seed_cache_dir == seed_dir

    # Hydrate into empty target_dir, then remove seed_dir to prove copied files are self-contained
    hydrated = SnapshotCache(target_dir, seed_cache_dir=seed_dir)
    shutil.rmtree(seed_dir)

    assert (target_dir / "cache_index.db").is_file()
    with hydrated.acquire_snapshot(seeded.snapshot_id) as pinned:
        assert pinned is not None
        assert pinned.db_file.is_file()
        assert pinned.db_file.resolve().is_relative_to(target_dir.resolve())
        with GraphStore(pinned.db_file) as store:
            assert store.get_meta().repo_name == "karpathy/nanoGPT"
            assert store.counts() == (1, 0)

    # Re-initializing on an already-populated cache_dir must NOT overwrite existing entries
    other_seed_dir = tmp_path / "other_seed"
    other_src = tmp_path / "other_src.db"
    _write_minimal_db(other_src, "expressjs/express")
    other_seed = SnapshotCache(other_seed_dir).store_snapshot(
        owner="expressjs",
        repo="express",
        commit_sha="othersha999",
        subdir="",
        source_db_path=other_src,
    )
    assert other_seed is not None

    existing = SnapshotCache(target_dir, seed_cache_dir=other_seed_dir)
    with existing.acquire_snapshot(seeded.snapshot_id) as still_here:
        assert still_here is not None
    with existing.acquire_snapshot(other_seed.snapshot_id) as should_not_overwrite:
        assert should_not_overwrite is None


def test_favicon_and_open_graph_social_assets(tmp_path: Path) -> None:
    import struct

    settings = Settings(
        public_mode=True,
        db_path=tmp_path / "og.db",
        cache_dir=tmp_path / "og_cache",
    )
    app = create_app(db_path=settings.db_path, settings=settings)
    client = TestClient(app)

    fav_static = client.get("/static/favicon.svg")
    assert fav_static.status_code == 200
    assert "image/svg+xml" in fav_static.headers["content-type"]
    assert "<svg" in fav_static.text

    fav_ico = client.get("/favicon.ico", follow_redirects=False)
    assert fav_ico.status_code in {200, 302, 307, 308}

    og_res = client.get("/static/og-image.png")
    assert og_res.status_code == 200
    assert "image/png" in og_res.headers["content-type"]
    assert og_res.content[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = struct.unpack(">II", og_res.content[16:24])
    assert (width, height) == (1200, 630)
    assert len(og_res.content) < 250 * 1024

    html = client.get("/").text
    assert "/static/favicon.svg?v=17" in html
    assert 'property="og:image"' in html
    assert "https://symray.up.railway.app/static/og-image.png" in html
    assert 'name="twitter:card"' in html


def test_symray_env_precedence_and_legacy_repograph_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_keys = (
        "SYMRAY_PUBLIC_MODE",
        "REPOGRAPH_PUBLIC_MODE",
        "SYMRAY_TRUST_PROXY",
        "REPOGRAPH_TRUST_PROXY",
        "SYMRAY_CACHE_DIR",
        "REPOGRAPH_CACHE_DIR",
        "SYMRAY_SEED_CACHE_DIR",
        "REPOGRAPH_SEED_CACHE_DIR",
        "SYMRAY_DB_PATH",
        "REPOGRAPH_DB_PATH",
        "SYMRAY_MAX_FILES",
        "SYMRAY_MAX_PY_FILES",
        "REPOGRAPH_MAX_FILES",
        "REPOGRAPH_MAX_PY_FILES",
        "SYMRAY_GITHUB_TOKEN",
        "REPOGRAPH_GITHUB_TOKEN",
        "GITHUB_TOKEN",
        "SYMRAY_SHOWCASE_REPOS",
        "REPOGRAPH_SHOWCASE_REPOS",
        "SYMRAY_DOMAIN",
        "REPOGRAPH_DOMAIN",
    )
    for key in env_keys:
        monkeypatch.delenv(key, raising=False)

    # 1. Legacy REPOGRAPH_* works transparently when SYMRAY_* is unset
    legacy_cache = tmp_path / "legacy_cache"
    legacy_seed = tmp_path / "legacy_seed"
    legacy_db = tmp_path / "legacy.db"
    monkeypatch.setenv("REPOGRAPH_PUBLIC_MODE", "true")
    monkeypatch.setenv("REPOGRAPH_TRUST_PROXY", "true")
    monkeypatch.setenv("REPOGRAPH_CACHE_DIR", str(legacy_cache))
    monkeypatch.setenv("REPOGRAPH_SEED_CACHE_DIR", str(legacy_seed))
    monkeypatch.setenv("REPOGRAPH_DB_PATH", str(legacy_db))
    monkeypatch.setenv("REPOGRAPH_MAX_FILES", "420")
    monkeypatch.setenv("REPOGRAPH_GITHUB_TOKEN", "ghp_legacy_token")
    monkeypatch.setenv("REPOGRAPH_SHOWCASE_REPOS", "octocat/Hello-World")
    monkeypatch.setenv("REPOGRAPH_DOMAIN", "legacy.example.com")

    legacy_loaded = Settings.from_env()
    assert legacy_loaded.public_mode is True
    assert legacy_loaded.trust_proxy is True
    assert legacy_loaded.cache_dir == legacy_cache
    assert legacy_loaded.seed_cache_dir == legacy_seed
    assert legacy_loaded.db_path == legacy_db
    assert legacy_loaded.max_py_files == 420
    assert legacy_loaded.github_token == "ghp_legacy_token"
    assert [r.full_name for r in legacy_loaded.showcase_repos] == ["octocat/Hello-World"]
    assert legacy_loaded.domain == "legacy.example.com"
    assert resolve_local_db_path() == legacy_db

    # 2. SYMRAY_* takes precedence over legacy REPOGRAPH_* when both are present
    primary_cache = tmp_path / "primary_cache"
    primary_seed = tmp_path / "primary_seed"
    primary_db = tmp_path / "primary.db"
    monkeypatch.setenv("SYMRAY_PUBLIC_MODE", "false")
    monkeypatch.setenv("SYMRAY_TRUST_PROXY", "false")
    monkeypatch.setenv("SYMRAY_CACHE_DIR", str(primary_cache))
    monkeypatch.setenv("SYMRAY_SEED_CACHE_DIR", str(primary_seed))
    monkeypatch.setenv("SYMRAY_DB_PATH", str(primary_db))
    monkeypatch.setenv("SYMRAY_MAX_FILES", "950")
    monkeypatch.setenv("SYMRAY_GITHUB_TOKEN", "ghp_symray_token")
    monkeypatch.setenv("SYMRAY_SHOWCASE_REPOS", "karpathy/nanoGPT:nanoGPT:Python")
    monkeypatch.setenv("SYMRAY_DOMAIN", "symray.up.railway.app")

    primary_loaded = Settings.from_env()
    assert primary_loaded.public_mode is False
    assert primary_loaded.trust_proxy is False
    assert primary_loaded.cache_dir == primary_cache
    assert primary_loaded.seed_cache_dir == primary_seed
    assert primary_loaded.db_path == primary_db
    assert primary_loaded.max_py_files == 950
    assert primary_loaded.github_token == "ghp_symray_token"
    assert [r.full_name for r in primary_loaded.showcase_repos] == ["karpathy/nanoGPT"]
    assert primary_loaded.domain == "symray.up.railway.app"
    assert resolve_local_db_path() == primary_db


def test_security_headers_vendored_d3_and_byok_session_storage(tmp_path: Path) -> None:
    settings = Settings(
        public_mode=True,
        db_path=tmp_path / "sec.db",
        cache_dir=tmp_path / "sec_cache",
    )
    app = create_app(db_path=settings.db_path, settings=settings)
    client = TestClient(app)

    for path in ("/", "/api/healthz"):
        res = client.get(path)
        assert res.status_code == 200
        assert res.headers.get("x-content-type-options") == "nosniff"
        assert res.headers.get("referrer-policy") == "no-referrer"
        assert res.headers.get("x-frame-options") == "DENY"
        assert "camera=()" in (res.headers.get("permissions-policy") or "")
        csp = res.headers.get("content-security-policy") or ""
        assert "default-src 'self'" in csp
        assert "script-src 'self'" in csp
        assert "unsafe-inline" not in csp
        assert "img-src 'self' data: blob:" in csp
        assert "connect-src 'self'" in csp
        assert "frame-ancestors 'none'" in csp
        assert "base-uri 'self'" in csp
        assert "object-src 'none'" in csp

    html = client.get("/").text
    assert "/static/d3.min.js?v=17" in html
    assert "cdn.jsdelivr.net" not in html
    assert "sessionStorage" in html

    d3_res = client.get("/static/d3.min.js")
    assert d3_res.status_code == 200
    assert "7.9.0" in d3_res.text[:200]

    js = client.get("/static/app.js").text
    assert 'BYOK_KEY_STORAGE_KEY = "symray_byok_key"' in js
    assert "sessionStorage.setItem(BYOK_KEY_STORAGE_KEY" in js
    assert "sessionStorage.getItem(BYOK_KEY_STORAGE_KEY)" in js
    assert "sessionStorage.removeItem(BYOK_KEY_STORAGE_KEY)" in js
    assert '"api_key" in parsed' in js
