"""Offline Phase 5A tests for GraphRAG config, retriever, LLM/SSRF guards, citations, and API."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from symray.api.app import create_app
from symray.config import Settings
from symray.core.models import ParseResult, RepoMeta
from symray.core.python_parser import PythonAstParser
from symray.core.store import GraphStore
from symray.rag import (
    PUBLIC_BYOK_ALLOWED_HOSTS,
    ByokCredentials,
    GraphRetriever,
    GraphVerificationSnapshot,
    LLMClient,
    LLMError,
    extract_and_verify_citations,
    validate_byok_base_url,
)

SAMPLE_REPO = Path(__file__).parent / "fixtures" / "sample_repo"


def _seed_store(db_path: Path, *, remote_snapshot: bool = False) -> None:
    parser = PythonAstParser()
    result: ParseResult = parser.parse_directory(SAMPLE_REPO)
    meta = RepoMeta(
        repo_name="acme/sample_repo" if remote_snapshot else "sample_repo",
        source_url=(
            "https://github.com/acme/sample_repo"
            if remote_snapshot
            else SAMPLE_REPO.as_posix()
        ),
        ref="main" if remote_snapshot else "local",
        commit_sha="deadbeef1234" if remote_snapshot else "",
        subdir="",
        indexed_at="2026-01-01T00:00:00Z",
    )
    with GraphStore(db_path) as store:
        store.save_graph(meta, result)


def test_settings_llm_defaults_and_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "SYMRAY_LLM_PROVIDER",
        "REPOGRAPH_LLM_PROVIDER",
        "OLLAMA_BASE_URL",
        "OLLAMA_MODEL",
        "OPENAI_BASE_URL",
        "SYMRAY_LLM_BASE_URL",
        "REPOGRAPH_LLM_BASE_URL",
        "OPENAI_API_KEY",
        "SYMRAY_LLM_API_KEY",
        "REPOGRAPH_LLM_API_KEY",
        "OPENAI_MODEL",
        "SYMRAY_LLM_MODEL",
        "REPOGRAPH_LLM_MODEL",
        "SYMRAY_LLM_TIMEOUT_SECONDS",
        "REPOGRAPH_LLM_TIMEOUT_SECONDS",
    ):
        monkeypatch.delenv(var, raising=False)

    defaults = Settings.from_env()
    assert defaults.llm_provider == "ollama"
    assert defaults.ollama_base_url == "http://127.0.0.1:11434"
    assert defaults.ollama_model == "llama3.1"
    assert defaults.openai_base_url == "https://api.openai.com/v1"
    assert defaults.openai_api_key == ""
    assert defaults.openai_model == "gpt-4o-mini"
    assert defaults.llm_timeout_seconds == 60

    monkeypatch.setenv("SYMRAY_LLM_PROVIDER", "OpenAI")
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11435")
    monkeypatch.setenv("OLLAMA_MODEL", "qwen2.5-coder:7b")
    monkeypatch.setenv("SYMRAY_LLM_BASE_URL", "https://api.groq.com/openai/v1")
    monkeypatch.setenv("SYMRAY_LLM_API_KEY", "sk-secret-value-12345")
    monkeypatch.setenv("SYMRAY_LLM_MODEL", "llama-3.3-70b-versatile")
    monkeypatch.setenv("SYMRAY_LLM_TIMEOUT_SECONDS", "45")

    overridden = Settings.from_env()
    assert overridden.llm_provider == "openai"
    assert overridden.ollama_base_url == "http://127.0.0.1:11435"
    assert overridden.ollama_model == "qwen2.5-coder:7b"
    assert overridden.openai_base_url == "https://api.groq.com/openai/v1"
    assert overridden.openai_api_key == "sk-secret-value-12345"
    assert overridden.openai_model == "llama-3.3-70b-versatile"
    assert overridden.llm_timeout_seconds == 45
    assert "sk-secret-value-12345" not in repr(overridden)


def test_retriever_remote_snapshot_health_and_budget(tmp_path: Path) -> None:
    db_path = tmp_path / "remote_rag.db"
    _seed_store(db_path, remote_snapshot=True)

    retriever = GraphRetriever()
    with GraphStore(db_path) as store:
        pack = retriever.retrieve(
            store,
            "How does run_worker use HubService and what circular imports or hubs exist?",
            focus_node_id="pkg/sub/worker.py::run_worker",
            max_hops=2,
            max_nodes=25,
            max_context_chars=12000,
            public_mode=True,
        )
        assert pack.used_local_files is False
        assert pack.seed_ids[0] == "pkg/sub/worker.py::run_worker"
        assert len(pack.nodes) <= 25
        assert pack.health_summary != ""
        assert "HEALTH X-RAY SUMMARY" in pack.context_text
        assert "Circular imports:" in pack.context_text
        assert "DEPENDENCY EDGES (WITH LINE PROOFS)" in pack.context_text

        # Fallback to hubs/entrypoints when no lexical match exists, and ignore invalid focus ID
        fallback_pack = retriever.retrieve(
            store,
            "qwertyuiop zxcvbnm",
            focus_node_id="nonexistent.py::ghost",
            max_context_chars=1200,
            public_mode=True,
        )
        assert fallback_pack.seed_ids
        assert "nonexistent.py::ghost" not in fallback_pack.seed_ids
        assert len(fallback_pack.context_text) <= 1200


def test_retriever_local_enhancement_when_not_public(tmp_path: Path) -> None:
    db_path = tmp_path / "local_rag.db"
    _seed_store(db_path, remote_snapshot=False)

    with GraphStore(db_path) as store:
        pack = GraphRetriever().retrieve(
            store,
            "Explain normalize_token in hub.py",
            focus_node_id="hub.py::normalize_token",
            public_mode=False,
        )
        assert pack.used_local_files is True
        assert "LOCAL SOURCE EXCERPTS:" in pack.context_text
        assert "value.strip().lower()" in pack.context_text


def test_citation_extraction_and_verification(tmp_path: Path) -> None:
    db_path = tmp_path / "citations.db"
    _seed_store(db_path, remote_snapshot=True)

    with GraphStore(db_path) as store:
        snapshot = GraphVerificationSnapshot.from_store(store)

    answer = (
        "The worker [pkg/sub/worker.py::run_worker] calls [record_metric] at "
        "pkg/sub/worker.py:15 and uses hub.py:16. "
        "Ignore hallucinated [fake_module.py::missing_fn], missing.py:42, and hub.py:9999."
    )
    citations = extract_and_verify_citations(answer, snapshot)
    by_raw = {c.raw: c for c in citations}

    assert by_raw["pkg/sub/worker.py::run_worker"].verified is True
    assert by_raw["pkg/sub/worker.py::run_worker"].node_id == "pkg/sub/worker.py::run_worker"

    assert by_raw["record_metric"].verified is True
    assert by_raw["record_metric"].node_id == "hub.py::record_metric"

    assert by_raw["pkg/sub/worker.py:15"].verified is True
    assert by_raw["pkg/sub/worker.py:15"].node_id == "pkg/sub/worker.py::run_worker"
    assert by_raw["pkg/sub/worker.py:15"].line_no == 15

    assert by_raw["hub.py:16"].verified is True
    assert by_raw["hub.py:16"].node_id == "hub.py::normalize_token"

    assert by_raw["fake_module.py::missing_fn"].verified is False
    assert by_raw["fake_module.py::missing_fn"].node_id is None

    assert by_raw["missing.py:42"].verified is False
    assert by_raw["missing.py:42"].node_id is None

    assert by_raw["hub.py:9999"].verified is False
    assert by_raw["hub.py:9999"].node_id is None


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "http://api.openai.com/v1",
        "https://user:secret@api.openai.com/v1",
        "https://api.openai.com:8443/v1",
        "https://127.0.0.1/v1",
        "https://localhost/v1",
        "https://[::1]/v1",
        "https://10.0.0.1/v1",
        "https://192.168.1.10/v1",
        "https://172.16.0.5/v1",
        "https://169.254.169.254/latest/meta-data",
        "https://metadata.google.internal/computeMetadata/v1",
        "https://api.openai.com/v1?token=leak",
    ],
)
def test_byok_ssrf_rejections(bad_url: str) -> None:
    with pytest.raises(LLMError) as exc_info:
        validate_byok_base_url(bad_url, public_mode=False)
    assert exc_info.value.status_code == 400


def test_byok_public_allowlist_and_private_custom_host() -> None:
    for host in PUBLIC_BYOK_ALLOWED_HOSTS:
        assert validate_byok_base_url(f"https://{host}/v1/", public_mode=True) == f"https://{host}/v1"

    with pytest.raises(LLMError) as exc_info:
        validate_byok_base_url("https://custom-llm.example.com/v1", public_mode=True)
    assert exc_info.value.status_code == 400

    assert (
        validate_byok_base_url("https://custom-llm.example.com/v1/", public_mode=False)
        == "https://custom-llm.example.com/v1"
    )


def test_ollama_status_ready_missing_model_and_unreachable(tmp_path: Path) -> None:
    settings = Settings(
        public_mode=False,
        db_path=tmp_path / "db.sqlite",
        llm_provider="ollama",
        ollama_model="llama3.1",
    )

    ready_client = httpx.Client(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, json={"models": [{"name": "llama3.1:latest"}]})
        )
    )
    ready_status = LLMClient(settings, client=ready_client).check_status()
    assert ready_status.ready is True
    assert ready_status.provider == "ollama"

    missing_client = httpx.Client(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, json={"models": [{"name": "mistral:latest"}]})
        )
    )
    missing_status = LLMClient(settings, client=missing_client).check_status()
    assert missing_status.ready is False
    assert "Run: ollama pull llama3.1" in missing_status.detail

    def _raise_connect(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused", request=req)

    down_client = httpx.Client(transport=httpx.MockTransport(_raise_connect))
    down_status = LLMClient(settings, client=down_client).check_status()
    assert down_status.ready is False
    assert "not reachable" in down_status.detail.lower()


def test_api_ask_ollama_and_empty_db_guard(tmp_path: Path) -> None:
    db_path = tmp_path / "ollama_api.db"
    settings = Settings(
        public_mode=False,
        db_path=db_path,
        cache_dir=tmp_path / "cache",
        llm_provider="ollama",
        ollama_model="llama3.1",
    )

    seen_requests: list[tuple[str, dict]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "llama3.1:latest"}]})
        if req.url.path == "/api/chat":
            body = json.loads(req.content.decode("utf-8"))
            seen_requests.append((str(req.url), body))
            assert body["stream"] is False
            return httpx.Response(
                200,
                json={
                    "message": {
                        "role": "assistant",
                        "content": (
                            "Worker [pkg/sub/worker.py::run_worker] calls [record_metric] "
                            "and [not_a_real_symbol]."
                        ),
                    }
                },
            )
        return httpx.Response(404)

    mock_http = httpx.Client(transport=httpx.MockTransport(handler))
    app = create_app(db_path=db_path, settings=settings, llm_client=mock_http)
    client = TestClient(app)

    # Empty DB returns 400 cleanly
    empty_res = client.post("/api/ask", json={"question": "How does run_worker work?"})
    assert empty_res.status_code == 400

    status_res = client.get("/api/rag/status")
    assert status_res.status_code == 200
    assert status_res.json()["ready"] is True

    _seed_store(db_path, remote_snapshot=False)

    ask_res = client.post(
        "/api/ask",
        json={
            "question": "How does run_worker work?",
            "focus_node_id": "pkg/sub/worker.py::run_worker",
        },
    )
    assert ask_res.status_code == 200
    data = ask_res.json()
    assert data["provider"] == "ollama"
    assert data["model"] == "llama3.1"
    assert "pkg/sub/worker.py::run_worker" in data["subgraph"]["seed_ids"]
    assert len(data["subgraph"]["node_ids"]) > 0
    assert len(data["subgraph"]["edge_ids"]) > 0

    cit_map = {c["raw"]: c for c in data["citations"]}
    assert cit_map["pkg/sub/worker.py::run_worker"]["verified"] is True
    assert cit_map["record_metric"]["verified"] is True
    assert cit_map["not_a_real_symbol"]["verified"] is False
    assert len(seen_requests) == 1


def test_api_public_mode_byok_and_error_handling(tmp_path: Path) -> None:
    db_path = tmp_path / "public_rag.db"
    _seed_store(db_path, remote_snapshot=True)

    settings = Settings(
        public_mode=True,
        db_path=db_path,
        cache_dir=tmp_path / "cache",
        openai_api_key="server-secret-must-not-be-used",
    )

    captured_auth: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "api.groq.com" and req.url.path == "/openai/v1/chat/completions":
            captured_auth.append(req.headers.get("Authorization", ""))
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": "Entrypoint [routes.py::health_check] uses [HubService]."
                            }
                        }
                    ]
                },
            )
        if req.url.host == "api.openai.com" and req.url.path == "/v1/chat/completions":
            return httpx.Response(302, headers={"Location": "http://127.0.0.1:8080/steal"})
        if req.url.host == "openrouter.ai":
            raise httpx.ReadTimeout("Upstream timed out", request=req)
        return httpx.Response(500, json={"error": {"message": "unexpected"}})

    mock_http = httpx.Client(transport=httpx.MockTransport(handler))
    app = create_app(db_path=db_path, settings=settings, llm_client=mock_http)
    client = TestClient(app)

    status_res = client.get("/api/rag/status")
    assert status_res.status_code == 200
    status_data = status_res.json()
    assert status_data["public_mode"] is True
    assert status_data["ready"] is False
    assert "server-secret" not in json.dumps(status_data)

    # Missing BYOK in public mode -> 400
    no_byok = client.post("/api/ask", json={"question": "What does health_check do?"})
    assert no_byok.status_code == 400

    # Non-allowlisted host in public mode -> 400
    blocked_host = client.post(
        "/api/ask",
        json={
            "question": "What does health_check do?",
            "byok": {
                "base_url": "https://evil.example.com/v1",
                "api_key": "user-key-999",
                "model": "gpt-4o-mini",
            },
        },
    )
    assert blocked_host.status_code == 400

    # Redirect blocked -> 400
    redirect_res = client.post(
        "/api/ask",
        json={
            "question": "What does health_check do?",
            "byok": {
                "base_url": "https://api.openai.com/v1",
                "api_key": "user-key-999",
                "model": "gpt-4o-mini",
            },
        },
    )
    assert redirect_res.status_code == 400

    # Timeout -> 504
    timeout_res = client.post(
        "/api/ask",
        json={
            "question": "What does health_check do?",
            "byok": {
                "base_url": "https://openrouter.ai/api/v1",
                "api_key": "user-key-999",
                "model": "openai/gpt-4o-mini",
            },
        },
    )
    assert timeout_res.status_code == 504

    # Valid allowlisted BYOK -> 200 without leaking api_key
    ok_res = client.post(
        "/api/ask",
        json={
            "question": "What does health_check do?",
            "byok": {
                "base_url": "https://api.groq.com/openai/v1",
                "api_key": "gsk_test_secret_abc",
                "model": "llama-3.3-70b-versatile",
            },
        },
    )
    assert ok_res.status_code == 200
    ok_data = ok_res.json()
    assert ok_data["provider"] == "openai"
    assert ok_data["model"] == "llama-3.3-70b-versatile"
    assert captured_auth == ["Bearer gsk_test_secret_abc"]
    assert "gsk_test_secret_abc" not in json.dumps(ok_data)
    cit_map = {c["raw"]: c for c in ok_data["citations"]}
    assert cit_map["routes.py::health_check"]["verified"] is True
    assert cit_map["HubService"]["verified"] is True


def test_byok_missing_or_local_openai_env(tmp_path: Path) -> None:
    db_path = tmp_path / "local_openai.db"
    _seed_store(db_path, remote_snapshot=False)

    settings = Settings(
        public_mode=False,
        db_path=db_path,
        cache_dir=tmp_path / "cache",
        llm_provider="openai",
        openai_base_url="https://api.openai.com/v1",
        openai_api_key="sk-local-env-key",
        openai_model="gpt-4o-mini",
    )

    mock_http = httpx.Client(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={"choices": [{"message": {"content": "Uses [hub.py::HubService]."}}]},
            )
        )
    )
    app = create_app(db_path=db_path, settings=settings, llm_client=mock_http)
    client = TestClient(app)

    status_res = client.get("/api/rag/status")
    assert status_res.status_code == 200
    assert status_res.json()["ready"] is True

    ask_res = client.post("/api/ask", json={"question": "Summarize HubService"})
    assert ask_res.status_code == 200
    assert ask_res.json()["citations"][0]["verified"] is True


def test_llm_client_rejects_missing_api_key_in_local_openai_mode(tmp_path: Path) -> None:
    settings = Settings(
        public_mode=False,
        db_path=tmp_path / "empty.db",
        llm_provider="openai",
        openai_api_key="",
    )
    client = LLMClient(settings)
    status = client.check_status()
    assert status.configured is False
    assert status.ready is False

    provider, base_url, api_key, model = client.resolve_target(
        byok=ByokCredentials(base_url="https://api.openai.com/v1")
    )
    assert (provider, base_url, api_key, model) == (
        "openai",
        "https://api.openai.com/v1",
        "",
        "gpt-4o-mini",
    )

    with pytest.raises(LLMError) as env_exc:
        client.resolve_target(byok=None)
    assert env_exc.value.status_code == 400


def test_openai_list_wrapped_error_json_is_unwrapped(tmp_path: Path) -> None:
    db_path = tmp_path / "gemini_err.db"
    _seed_store(db_path, remote_snapshot=True)

    settings = Settings(public_mode=True, db_path=db_path, cache_dir=tmp_path / "cache")

    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json=[
                {
                    "error": {
                        "code": 400,
                        "message": "API key not valid. Please pass a valid API key.",
                        "status": "INVALID_ARGUMENT",
                    }
                }
            ],
        )

    mock_http = httpx.Client(transport=httpx.MockTransport(handler))
    llm = LLMClient(settings, client=mock_http)
    with pytest.raises(LLMError) as exc_info:
        llm.chat(
            [{"role": "user", "content": "Hello"}],
            byok=ByokCredentials(
                base_url="https://generativelanguage.googleapis.com/v1beta/openai",
                api_key="bad-key",
                model="gemini-2.5-flash",
            ),
        )
    assert exc_info.value.status_code == 503
    assert "API key not valid. Please pass a valid API key." in str(exc_info.value)

    app = create_app(db_path=db_path, settings=settings, llm_client=mock_http)
    client = TestClient(app)
    res = client.post(
        "/api/ask",
        json={
            "question": "Summarize hub.py",
            "byok": {
                "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
                "api_key": "bad-key",
                "model": "gemini-2.5-flash",
            },
        },
    )
    assert res.status_code == 503
    assert "API key not valid" in res.json()["detail"]


@pytest.mark.parametrize("upstream_status", [401, 500])
def test_upstream_error_redacts_api_key(tmp_path: Path, upstream_status: int) -> None:
    db_path = tmp_path / f"redact_{upstream_status}.db"
    _seed_store(db_path, remote_snapshot=True)

    secret_key = "sk-live-super-secret-token-987654"
    settings = Settings(public_mode=True, db_path=db_path, cache_dir=tmp_path / "cache")

    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            upstream_status,
            json={
                "error": {
                    "message": (
                        f"Incorrect API key provided: Bearer {secret_key} "
                        f"(raw={secret_key})"
                    )
                }
            },
        )

    mock_http = httpx.Client(transport=httpx.MockTransport(handler))
    llm = LLMClient(settings, client=mock_http)
    with pytest.raises(LLMError) as exc_info:
        llm.chat(
            [{"role": "user", "content": "Hello"}],
            byok=ByokCredentials(
                base_url="https://api.openai.com/v1",
                api_key=secret_key,
                model="gpt-4o-mini",
            ),
        )
    assert exc_info.value.status_code == 503
    assert secret_key not in str(exc_info.value)
    assert "[REDACTED]" in str(exc_info.value)

    app = create_app(db_path=db_path, settings=settings, llm_client=mock_http)
    client = TestClient(app)
    res = client.post(
        "/api/ask",
        json={
            "question": "Summarize hub.py",
            "byok": {
                "base_url": "https://api.openai.com/v1",
                "api_key": secret_key,
                "model": "gpt-4o-mini",
            },
        },
    )
    assert res.status_code == 503
    detail = res.json()["detail"]
    assert secret_key not in detail
    assert "[REDACTED]" in detail
