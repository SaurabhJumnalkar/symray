"""Offline Phase 4 tests for GitHub ingestion, zip-slip guards, caching, URL-swap, and PR impact."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from symray.api.app import create_app
from symray.config import Settings
from symray.core.models import NodeKind, ParseResult, RepoMeta, SymbolNode
from symray.core.store import GraphStore
from symray.github.cache import SnapshotCache
from symray.github.fetcher import GitHubFetcher, GitHubFetchError, safe_extract_zip
from symray.github.url_parser import (
    GitHubUrlError,
    is_explicit_local_path,
    parse_github_target,
)

SAMPLE_REPO = Path(__file__).parent / "fixtures" / "sample_repo"


def _build_sample_zip(wrapper_root: str = "acme-demo-abc1234", subdir_prefix: str = "") -> bytes:
    """Package `tests/fixtures/sample_repo` into an in-memory GitHub-style zipball."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(SAMPLE_REPO.rglob("*")):
            if path.is_dir() or "__pycache__" in path.parts:
                continue
            rel = path.relative_to(SAMPLE_REPO).as_posix()
            inner = f"{subdir_prefix}/{rel}" if subdir_prefix else rel
            arcname = f"{wrapper_root}/{inner}" if wrapper_root else inner
            zf.write(path, arcname=arcname)
    return buf.getvalue()


def _make_zip_from_entries(entries: list[tuple[str, bytes, int | None]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content, mode in entries:
            info = zipfile.ZipInfo(name)
            if mode is not None:
                info.external_attr = (mode & 0xFFFF) << 16
            zf.writestr(info, content)
    return buf.getvalue()


def test_github_url_parser_valid_and_rejected() -> None:
    t1 = parse_github_target("https://github.com/octocat/Hello-World")
    assert t1.owner == "octocat"
    assert t1.repo == "Hello-World"
    assert t1.kind == "repo"
    assert t1.canonical_url == "https://github.com/octocat/Hello-World"

    t2 = parse_github_target("https://github.com/octocat/Hello-World.git")
    assert t2.repo == "Hello-World"

    t3 = parse_github_target("github.com/psf/requests/tree/main/src/requests")
    assert t3.kind == "tree"
    assert t3.ref == "main"
    assert t3.subdir == "src/requests"

    t4 = parse_github_target("octocat/Hello-World")
    assert t4.full_name == "octocat/Hello-World"
    assert t4.kind == "repo"

    t5 = parse_github_target("https://github.com/octocat/Hello-World/pull/42/files")
    assert t5.kind == "pull"
    assert t5.pr_number == 42

    assert is_explicit_local_path(r"C:\repo\proj")
    assert is_explicit_local_path("./local")
    assert is_explicit_local_path("/tmp/repo")
    assert not is_explicit_local_path("octocat/Hello-World")

    for bad in [
        "",
        "https://evil.com/octocat/Hello-World",
        "http://127.0.0.1:8000/octocat/Hello-World",
        "https://user:pass@github.com/octocat/Hello-World",
        "https://github.com:8443/octocat/Hello-World",
        "ftp://github.com/octocat/Hello-World",
        "octocat/../Hello-World",
        "octocat/Hello-World/tree/main/../../etc",
        "octocat/Hello-World/pull/notanumber",
        "tests/fixtures/sample_repo",
        r"C:\Users\dev\repo",
    ]:
        with pytest.raises(GitHubUrlError):
            parse_github_target(bad)


def test_safe_extract_zip_protects_zip_slip_symlinks_and_caps(tmp_path: Path) -> None:
    # 1. Valid extraction with wrapper stripping and subdir selection
    zip_bytes = _build_sample_zip(wrapper_root="acme-demo-deadbeef", subdir_prefix="backend")
    scan_root = safe_extract_zip(zip_bytes, tmp_path / "ok", subdir="backend")
    assert (scan_root / "hub.py").is_file()
    assert (scan_root / "pkg" / "sub" / "worker.py").is_file()

    with pytest.raises(GitHubFetchError) as missing_sub:
        safe_extract_zip(zip_bytes, tmp_path / "missing_sub", subdir="nonexistent")
    assert missing_sub.value.status_code == 404

    # 2. Zip-slip traversal & absolute paths
    for bad_name in [
        "../escape.py",
        "wrap/../../escape.py",
        "/etc/passwd.py",
        "wrap\\..\\escape.py",
        "C:/evil.py",
    ]:
        evil_zip = _make_zip_from_entries([(bad_name, b"x = 1\n", None)])
        with pytest.raises(GitHubFetchError) as exc:
            safe_extract_zip(evil_zip, tmp_path / "slip")
        assert exc.value.status_code == 400

    # 3. Symlink entry blocked
    symlink_zip = _make_zip_from_entries([("wrap/link.py", b"/etc/passwd", 0o120777)])
    with pytest.raises(GitHubFetchError) as sym_exc:
        safe_extract_zip(symlink_zip, tmp_path / "sym")
    assert sym_exc.value.status_code == 400

    # 4. Decompressed zip-bomb byte limit
    bomb_zip = _make_zip_from_entries([("wrap/big.py", b"a = 1\n" * 500, None)])
    with pytest.raises(GitHubFetchError) as bomb_exc:
        safe_extract_zip(bomb_zip, tmp_path / "bomb", max_decompressed_bytes=128)
    assert bomb_exc.value.status_code == 413

    # 5. Max .py file count limit
    many_zip = _make_zip_from_entries(
        [(f"wrap/mod_{i}.py", b"x = 1\n", None) for i in range(5)]
    )
    with pytest.raises(GitHubFetchError) as count_exc:
        safe_extract_zip(many_zip, tmp_path / "count", max_py_files=3)
    assert count_exc.value.status_code == 413

    # 6. Per-file uncompressed byte cap (even when total cap is high)
    big_single_zip = _make_zip_from_entries([("wrap/single.py", b"x = 1\n" * 100, None)])
    with pytest.raises(GitHubFetchError) as file_cap_exc:
        safe_extract_zip(
            big_single_zip,
            tmp_path / "per_file_cap",
            max_decompressed_bytes=10 * 1024 * 1024,
            max_file_bytes=128,
        )
    assert file_cap_exc.value.status_code == 413

    # 7. Config-file flood protection
    many_cfg_zip = _make_zip_from_entries(
        [(f"wrap/pkg_{i}/package.json", b'{"name":"x"}', None) for i in range(5)]
    )
    with pytest.raises(GitHubFetchError) as cfg_cap_exc:
        safe_extract_zip(many_cfg_zip, tmp_path / "cfg_cap", max_config_files=3)
    assert cfg_cap_exc.value.status_code == 413


def test_fetcher_ssrf_redirects_token_and_temp_cleanup(tmp_path: Path) -> None:
    zip_bytes = _build_sample_zip("acme-demo-sha1111")
    seen_auth_headers: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_auth_headers.append((str(request.url), request.headers.get("Authorization")))
        host = request.url.host
        path = request.url.path

        if host == "api.github.com" and path == "/repos/acme/ssrf":
            return httpx.Response(200, json={"default_branch": "main", "private": False})
        if host == "api.github.com" and path == "/repos/acme/ssrf/commits/main":
            return httpx.Response(200, json={"sha": "sha1111"})
        if host == "api.github.com" and path == "/repos/acme/ssrf/zipball/sha1111":
            return httpx.Response(302, headers={"Location": "https://evil.internal/archive.zip"})

        if host == "api.github.com" and path == "/repos/acme/demo":
            return httpx.Response(200, json={"default_branch": "main", "private": False})
        if host == "api.github.com" and path == "/repos/acme/demo/commits/main":
            return httpx.Response(200, json={"sha": "sha1111"})
        if host == "api.github.com" and path == "/repos/acme/demo/zipball/sha1111":
            return httpx.Response(
                302,
                headers={"Location": "https://codeload.github.com/acme/demo/zip/sha1111"},
            )
        if host == "codeload.github.com" and path == "/acme/demo/zip/sha1111":
            return httpx.Response(200, content=zip_bytes)

        if host == "api.github.com" and path == "/repos/acme/ratelimited":
            return httpx.Response(403, headers={"X-RateLimit-Remaining": "0"})
        if host == "api.github.com" and path == "/repos/acme/missing":
            return httpx.Response(404)
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    client = httpx.Client(transport=transport, follow_redirects=False)
    settings = Settings(github_token="ghp_secret_test_token", max_download_bytes=10 * 1024 * 1024)
    fetcher = GitHubFetcher(settings, client=client)

    # SSRF redirect blocked
    ssrf_target = parse_github_target("acme/ssrf")
    ref, sha, _ = fetcher.resolve_snapshot_metadata(ssrf_target)
    with (
        pytest.raises(GitHubFetchError) as ssrf_exc,
        fetcher.checkout_archive(ssrf_target, resolved_ref=ref, commit_sha=sha),
    ):
        pass
    assert ssrf_exc.value.status_code == 400

    # Rate limit & 404 mapping
    with pytest.raises(GitHubFetchError) as rl_exc:
        fetcher.resolve_snapshot_metadata(parse_github_target("acme/ratelimited"))
    assert rl_exc.value.status_code == 429

    with pytest.raises(GitHubFetchError) as nf_exc:
        fetcher.resolve_snapshot_metadata(parse_github_target("acme/missing"))
    assert nf_exc.value.status_code == 404

    # Successful checkout strips token on codeload redirect and cleans up temp dir on exit
    demo_target = parse_github_target("acme/demo")
    ref, sha, _ = fetcher.resolve_snapshot_metadata(demo_target)
    extracted_root: Path | None = None
    with fetcher.checkout_archive(demo_target, resolved_ref=ref, commit_sha=sha) as checkout:
        extracted_root = checkout.repo_root
        assert (checkout.scan_root / "hub.py").is_file()
    assert extracted_root is not None
    assert not extracted_root.parent.exists()

    codeload_headers = [auth for url, auth in seen_auth_headers if "codeload.github.com" in url]
    assert codeload_headers == [None]
    api_headers = [auth for url, auth in seen_auth_headers if "api.github.com" in url]
    assert all(h == "Bearer ghp_secret_test_token" for h in api_headers)

    # Download size cap enforced
    small_settings = Settings(max_download_bytes=50)
    small_fetcher = GitHubFetcher(small_settings, client=client)
    with (
        pytest.raises(GitHubFetchError) as size_exc,
        small_fetcher.checkout_archive(demo_target, resolved_ref=ref, commit_sha=sha),
    ):
        pass
    assert size_exc.value.status_code == 413


def test_snapshot_cache_ttl_lru_and_purge(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    src_db = tmp_path / "active.db"
    dst_db = tmp_path / "hydrated.db"

    def write_db(path: Path, name: str) -> None:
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

    cache = SnapshotCache(cache_dir, ttl_seconds=60, max_bytes=10 * 1024 * 1024)
    write_db(src_db, "acme/one")
    snap1 = cache.store_snapshot(
        owner="acme",
        repo="one",
        commit_sha="sha111",
        subdir="",
        source_db_path=src_db,
        now=1000.0,
    )
    assert snap1 is not None and snap1.db_file.is_file()

    # Cache hit hydrates destination DB cleanly via SQLite backup()
    hit = cache.hydrate_if_cached(
        owner="acme",
        repo="one",
        commit_sha="sha111",
        subdir="",
        dest_db_path=dst_db,
        now=1010.0,
    )
    assert hit is not None
    meta, n_cnt, e_cnt = hit
    assert meta.repo_name == "acme/one"
    assert n_cnt == 1 and e_cnt == 0

    # TTL expiration evicts entry
    expired = cache.hydrate_if_cached(
        owner="acme",
        repo="one",
        commit_sha="sha111",
        subdir="",
        dest_db_path=dst_db,
        now=2000.0,
    )
    assert expired is None
    assert not snap1.db_file.is_file()

    # LRU quota eviction keeps newest snapshot
    tiny_cache = SnapshotCache(tmp_path / "tiny_cache", ttl_seconds=600, max_bytes=1)
    write_db(src_db, "acme/old")
    old_snap = tiny_cache.store_snapshot(
        owner="acme", repo="old", commit_sha="oldsha", subdir="", source_db_path=src_db, now=10.0
    )
    write_db(src_db, "acme/new")
    new_snap = tiny_cache.store_snapshot(
        owner="acme", repo="new", commit_sha="newsha", subdir="", source_db_path=src_db, now=20.0
    )
    assert old_snap is not None and new_snap is not None
    assert not old_snap.db_file.is_file()
    assert new_snap.db_file.is_file()
    assert tiny_cache.purge("acme", "new") == 1
    assert not new_snap.db_file.is_file()


def test_api_github_index_caching_purge_url_swap_and_pr_impact(tmp_path: Path) -> None:
    zip_bytes = _build_sample_zip("acme-sample-headsha99")
    zipball_downloads = 0
    pr_file_pages_fetched: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal zipball_downloads
        url_str = str(request.url)
        path = request.url.path

        if path == "/repos/acme/sample":
            return httpx.Response(200, json={"default_branch": "main", "private": False})
        if path == "/repos/acme/sample/commits/main":
            return httpx.Response(200, json={"sha": "headsha99"})
        if path == "/repos/acme/sample/pulls/42":
            return httpx.Response(
                200,
                json={
                    "number": 42,
                    "title": "Refactor token normalizer",
                    "html_url": "https://github.com/acme/sample/pull/42",
                    "state": "open",
                    "head": {
                        "sha": "headsha99",
                        "ref": "feat/normalize",
                        "repo": {"full_name": "contributor/sample"},
                    },
                    "base": {"ref": "main"},
                },
            )
        if path == "/repos/acme/sample/pulls/42/files":
            page = int(request.url.params.get("page", "1"))
            pr_file_pages_fetched.append(page)
            if page == 1:
                # Simulate 100 items on page 1 so pagination fetches page 2
                items = [
                    {
                        "filename": "hub.py",
                        "status": "modified",
                        "additions": 5,
                        "deletions": 2,
                    }
                ] + [
                    {"filename": f"docs/note_{i}.md", "status": "modified"}
                    for i in range(99)
                ]
                return httpx.Response(200, json=items)
            return httpx.Response(
                200,
                json=[{"filename": "pkg/core_util.py", "status": "modified"}],
            )
        # Simulate fork-PR where base repo zipball 404s and head fork succeeds
        if path == "/repos/acme/sample/zipball/headsha99":
            return httpx.Response(404)
        if path == "/repos/contributor/sample/zipball/headsha99":
            zipball_downloads += 1
            return httpx.Response(
                302,
                headers={"Location": "https://codeload.github.com/contributor/sample/zip/headsha99"},
            )
        if url_str == "https://codeload.github.com/contributor/sample/zip/headsha99":
            return httpx.Response(200, content=zip_bytes)

        # Standard repo index zipball for main
        if path == "/repos/acme/repo/commits/main":
            return httpx.Response(200, json={"sha": "mainsha11"})
        if path == "/repos/acme/repo":
            return httpx.Response(200, json={"default_branch": "main", "private": False})
        if path == "/repos/acme/repo/zipball/mainsha11":
            zipball_downloads += 1
            return httpx.Response(200, content=zip_bytes)
        return httpx.Response(404)

    mock_client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    db_path = tmp_path / "public_api.db"
    cache_dir = tmp_path / "public_cache"
    settings = Settings(public_mode=True, db_path=db_path, cache_dir=cache_dir)
    app = create_app(db_path=db_path, settings=settings, github_client=mock_client)
    client = TestClient(app)

    # 1. URL-swap deep routes serve index.html without breaking /api or /static
    for swap_route in [
        "/acme/repo",
        "/acme/repo/tree/main",
        "/acme/repo/tree/main/pkg/sub",
        "/acme/sample/pull/42",
    ]:
        res = client.get(swap_route)
        assert res.status_code == 200
        assert "text/html" in res.headers["content-type"]
        assert 'id="graph-svg"' in res.text
        assert res.headers.get("cache-control") == "no-store"

    assert client.get("/api/does-not-exist").status_code == 404
    assert client.get("/static/app.js").status_code == 200

    # 2. Public mode blocks local paths with 403 and non-GitHub URLs with 400
    assert client.post("/api/index", json={"path": str(SAMPLE_REPO)}).status_code == 403
    assert client.post("/api/index", json={"path": "tests/fixtures/sample_repo"}).status_code == 403
    assert (
        client.post("/api/index", json={"url": "https://gitlab.com/acme/repo"}).status_code == 400
    )

    # 3. GitHub shorthand indexing + cache hit on repeat
    first = client.post("/api/index", json={"target": "acme/repo"})
    assert first.status_code == 200, first.text
    first_data = first.json()
    assert first_data["cached"] is False
    assert first_data["repo_meta"]["repo_name"] == "acme/repo"
    assert first_data["repo_meta"]["commit_sha"] == "mainsha11"
    assert first_data["node_count"] > 0
    assert zipball_downloads == 1

    second = client.post("/api/index", json={"url": "https://github.com/acme/repo"})
    assert second.status_code == 200
    assert second.json()["cached"] is True
    assert zipball_downloads == 1

    # 4. Purge cache forces fresh download
    purge = client.delete("/api/cache/acme/repo")
    assert purge.status_code == 200
    assert purge.json() == {"deleted": True, "entries_removed": 1}

    third = client.post("/api/index", json={"url": "https://github.com/acme/repo"})
    assert third.status_code == 200
    assert third.json()["cached"] is False
    assert zipball_downloads == 2

    # 5. PR Blast Radius with pagination + fork-PR fallback + repeat cache hit
    pr_res = client.post(
        "/api/pr-impact",
        json={"url": "https://github.com/acme/sample/pull/42"},
    )
    assert pr_res.status_code == 200, pr_res.text
    pr_data = pr_res.json()
    assert pr_file_pages_fetched == [1, 2]
    assert pr_data["cached"] is False
    assert pr_data["pr_meta"]["number"] == 42
    assert pr_data["pr_meta"]["head_sha"] == "headsha99"
    changed_ids = {n["id"] for n in pr_data["changed_symbols"]}
    assert "hub.py::normalize_token" in changed_ids
    assert "pkg/core_util.py" in changed_ids
    blast_ids = {n["id"] for n in pr_data["blast_radius"]}
    assert "routes.py" in blast_ids or "routes.py::get_items" in blast_ids
    test_ids = {n["id"] for n in pr_data["affected_tests"]}
    assert "tests/test_sample.py::test_hub_normalize" in test_ids
    assert any(c["files"] == ["cycle_a.py", "cycle_b.py"] for c in pr_data["new_cycles"])

    # Repeat PR impact hits cached snapshot
    pr_cached = client.post(
        "/api/pr-impact",
        json={"owner": "acme", "repo": "sample", "pr_number": 42},
    )
    assert pr_cached.status_code == 200
    assert pr_cached.json()["cached"] is True
    assert zipball_downloads == 3
