"""Zero-SDK httpx LLM client for Ollama and OpenAI-compatible endpoints with SSRF guards."""

from __future__ import annotations

import ipaddress
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel

from symray.config import Settings

SUPPORTED_PROVIDERS = frozenset({"ollama", "openai"})
PUBLIC_BYOK_ALLOWED_HOSTS = frozenset(
    {
        "api.openai.com",
        "api.groq.com",
        "openrouter.ai",
        "integrate.api.nvidia.com",
        "generativelanguage.googleapis.com",
    }
)
_BLOCKED_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "metadata",
        "metadata.google.internal",
        "metadata.goog",
        "169.254.169.254",
    }
)
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal")
_OLLAMA_STATUS_TIMEOUT_SECONDS = 1.5


class LLMError(RuntimeError):
    """Error raised during BYOK validation or LLM provider communication."""

    def __init__(self, message: str, status_code: int = 503) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class ByokCredentials:
    """Ephemeral per-request BYOK configuration (never persisted or logged)."""

    base_url: str
    api_key: str = field(default="", repr=False)
    model: str = ""


class RagStatus(BaseModel):
    """Status payload returned by `GET /api/rag/status`."""

    public_mode: bool
    provider: str
    model: str
    configured: bool
    ready: bool
    detail: str


@dataclass(frozen=True, slots=True)
class LLMChatResult:
    """Result of a single LLM chat completion request."""

    answer: str
    provider: str
    model: str
    latency_ms: int


def _is_forbidden_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if (
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    ):
        return True
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        return _is_forbidden_ip(mapped)
    return False


def validate_byok_base_url(base_url: str, *, public_mode: bool) -> str:
    """Validate and normalize a client-supplied BYOK `base_url` against SSRF risks."""
    raw = base_url.strip()
    if not raw:
        raise LLMError("BYOK base_url must not be empty.", status_code=400)

    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError as exc:
        raise LLMError(f"Invalid BYOK base_url: {raw!r}", status_code=400) from exc

    if parsed.scheme.lower() != "https":
        raise LLMError("BYOK base_url must use https://.", status_code=400)
    if parsed.username is not None or parsed.password is not None:
        raise LLMError("BYOK base_url must not contain embedded credentials.", status_code=400)
    if port is not None and port != 443:
        raise LLMError("BYOK base_url must use standard HTTPS port 443.", status_code=400)
    if parsed.query or parsed.fragment:
        raise LLMError("BYOK base_url must not include query or fragment strings.", status_code=400)

    host = (parsed.hostname or "").rstrip(".").lower()
    if not host:
        raise LLMError("BYOK base_url is missing a valid hostname.", status_code=400)

    if host in _BLOCKED_HOSTNAMES or host.endswith(_BLOCKED_SUFFIXES):
        raise LLMError(f"Blocked BYOK host: {host}", status_code=400)

    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None

    if ip_obj is not None and _is_forbidden_ip(ip_obj):
        raise LLMError(f"Blocked private or non-global BYOK IP address: {host}", status_code=400)

    if public_mode and host not in PUBLIC_BYOK_ALLOWED_HOSTS:
        allowed = ", ".join(sorted(PUBLIC_BYOK_ALLOWED_HOSTS))
        raise LLMError(
            f"BYOK host '{host}' is not on the public allowlist ({allowed}).",
            status_code=400,
        )

    return raw.rstrip("/")


def _normalize_ollama_tag(name: str) -> str:
    cleaned = name.strip()
    if ":" not in cleaned:
        return f"{cleaned}:latest"
    return cleaned


def _ollama_model_present(target_model: str, tags_payload: dict[str, Any]) -> bool:
    target_norm = _normalize_ollama_tag(target_model)
    models = tags_payload.get("models")
    if not isinstance(models, list):
        return False
    for entry in models:
        if not isinstance(entry, dict):
            continue
        for key in ("name", "model"):
            candidate = entry.get(key)
            if isinstance(candidate, str) and candidate.strip():
                if candidate.strip() == target_model.strip():
                    return True
                if _normalize_ollama_tag(candidate) == target_norm:
                    return True
    return False


class LLMClient:
    """Thin zero-SDK httpx client supporting Ollama and OpenAI-compatible APIs."""

    def __init__(
        self,
        settings: Settings,
        *,
        client: httpx.Client | None = None,
    ) -> None:
        self.settings = settings
        self._client = client

    def check_status(self) -> RagStatus:
        """Inspect current RAG readiness without leaking secrets."""
        if self.settings.public_mode:
            return RagStatus(
                public_mode=True,
                provider="openai",
                model=self.settings.openai_model,
                configured=False,
                ready=False,
                detail=(
                    "Public mode: supply your own HTTPS API key (BYOK) or run "
                    "locally with `uvx symray serve`."
                ),
            )

        provider = self.settings.llm_provider.strip().lower()
        if provider == "ollama":
            return self._check_ollama_status()
        if provider == "openai":
            has_key = bool(self.settings.openai_api_key.strip())
            return RagStatus(
                public_mode=False,
                provider="openai",
                model=self.settings.openai_model,
                configured=has_key,
                ready=has_key,
                detail=(
                    f"OpenAI-compatible provider ready ({self.settings.openai_model})."
                    if has_key
                    else "OPENAI_API_KEY (or SYMRAY_LLM_API_KEY) is not configured."
                ),
            )

        return RagStatus(
            public_mode=False,
            provider=provider,
            model="",
            configured=False,
            ready=False,
            detail=f"Unsupported LLM provider: {provider!r}",
        )

    def _check_ollama_status(self) -> RagStatus:
        base_url = self.settings.ollama_base_url.rstrip("/")
        model = self.settings.ollama_model
        url = f"{base_url}/api/tags"
        try:
            response = self._request(
                "GET",
                url,
                timeout=_OLLAMA_STATUS_TIMEOUT_SECONDS,
            )
        except httpx.TimeoutException:
            return RagStatus(
                public_mode=False,
                provider="ollama",
                model=model,
                configured=True,
                ready=False,
                detail=f"Ollama timed out at {base_url}. Ensure Ollama is running.",
            )
        except httpx.RequestError:
            return RagStatus(
                public_mode=False,
                provider="ollama",
                model=model,
                configured=True,
                ready=False,
                detail=f"Ollama is not reachable at {base_url}. Start Ollama first.",
            )

        if response.status_code != 200:
            return RagStatus(
                public_mode=False,
                provider="ollama",
                model=model,
                configured=True,
                ready=False,
                detail=f"Ollama returned HTTP {response.status_code} from /api/tags.",
            )

        try:
            payload = response.json()
        except ValueError:
            return RagStatus(
                public_mode=False,
                provider="ollama",
                model=model,
                configured=True,
                ready=False,
                detail="Ollama returned invalid JSON from /api/tags.",
            )

        if _ollama_model_present(model, payload):
            return RagStatus(
                public_mode=False,
                provider="ollama",
                model=model,
                configured=True,
                ready=True,
                detail=f"Ollama ready ({model}).",
            )

        return RagStatus(
            public_mode=False,
            provider="ollama",
            model=model,
            configured=True,
            ready=False,
            detail=f"Model '{model}' is not pulled locally. Run: ollama pull {model}",
        )

    def resolve_target(
        self,
        byok: ByokCredentials | None = None,
    ) -> tuple[str, str, str, str]:
        """Resolve `(provider, base_url, api_key, model)` with strict public/SSRF rules."""
        if self.settings.public_mode:
            if byok is None:
                raise LLMError(
                    "BYOK credentials (base_url, api_key, model) are required in public mode.",
                    status_code=400,
                )
            clean_url = validate_byok_base_url(byok.base_url, public_mode=True)
            api_key = byok.api_key.strip()
            if not api_key:
                raise LLMError("BYOK api_key is required in public mode.", status_code=400)
            model = byok.model.strip() or self.settings.openai_model
            return ("openai", clean_url, api_key, model)

        if byok is not None:
            clean_url = validate_byok_base_url(byok.base_url, public_mode=False)
            api_key = byok.api_key.strip()
            model = byok.model.strip() or self.settings.openai_model
            return ("openai", clean_url, api_key, model)

        provider = self.settings.llm_provider.strip().lower()
        if provider == "ollama":
            return (
                "ollama",
                self.settings.ollama_base_url.rstrip("/"),
                "",
                self.settings.ollama_model,
            )
        if provider == "openai":
            api_key = self.settings.openai_api_key.strip()
            if not api_key:
                raise LLMError(
                    "OPENAI_API_KEY (or SYMRAY_LLM_API_KEY) is not set.",
                    status_code=400,
                )
            return (
                "openai",
                self.settings.openai_base_url.rstrip("/"),
                api_key,
                self.settings.openai_model,
            )

        raise LLMError(
            f"Unsupported LLM provider '{provider}'. Expected 'ollama' or 'openai'.",
            status_code=400,
        )

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        byok: ByokCredentials | None = None,
    ) -> LLMChatResult:
        """Send a chat completion request to the active provider or BYOK endpoint."""
        provider, base_url, api_key, model = self.resolve_target(byok=byok)
        timeout = max(1, int(self.settings.llm_timeout_seconds))
        start = time.perf_counter()

        if provider == "ollama":
            answer = self._chat_ollama(base_url, model, messages, timeout=timeout)
        else:
            answer = self._chat_openai(base_url, api_key, model, messages, timeout=timeout)

        latency_ms = max(0, int((time.perf_counter() - start) * 1000))
        return LLMChatResult(
            answer=answer,
            provider=provider,
            model=model,
            latency_ms=latency_ms,
        )

    def _chat_ollama(
        self,
        base_url: str,
        model: str,
        messages: list[dict[str, str]],
        *,
        timeout: int,
    ) -> str:
        url = f"{base_url}/api/chat"
        payload = {
            "model": model,
            "messages": messages,
            "stream": False,
        }
        response = self._post_json(url, payload=payload, headers={}, timeout=timeout)
        if response.status_code == 404:
            raise LLMError(
                f"Ollama model '{model}' not found. Run: ollama pull {model}",
                status_code=503,
            )
        if response.status_code >= 400:
            detail = _extract_error_detail(response)
            if "not found" in detail.lower():
                raise LLMError(
                    f"Ollama model '{model}' not found. Run: ollama pull {model}",
                    status_code=503,
                )
            raise LLMError(
                f"Ollama error ({response.status_code}): {detail}",
                status_code=503,
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise LLMError("Ollama returned invalid JSON.", status_code=503) from exc

        msg = data.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise LLMError("Ollama returned an empty response.", status_code=503)
        return content.strip()

    def _chat_openai(
        self,
        base_url: str,
        api_key: str,
        model: str,
        messages: list[dict[str, str]],
        *,
        timeout: int,
    ) -> str:
        url = f"{base_url}/chat/completions"
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        payload = {
            "model": model,
            "messages": messages,
            "temperature": 0.2,
        }
        response = self._post_json(url, payload=payload, headers=headers, timeout=timeout)
        if response.status_code >= 400:
            detail = _extract_error_detail(response, api_key=api_key)
            raise LLMError(
                f"LLM provider error ({response.status_code}): {detail}",
                status_code=503,
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise LLMError("LLM provider returned invalid JSON.", status_code=503) from exc

        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LLMError("LLM provider returned no completion choices.", status_code=503)

        first = choices[0]
        message = first.get("message") if isinstance(first, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list):
            parts = [
                part.get("text", "")
                for part in content
                if isinstance(part, dict) and isinstance(part.get("text"), str)
            ]
            content = "\n".join(p for p in parts if p)
        if not isinstance(content, str) or not content.strip():
            raise LLMError("LLM provider returned an empty response.", status_code=503)
        return content.strip()

    def _post_json(
        self,
        url: str,
        *,
        payload: dict[str, Any],
        headers: dict[str, str],
        timeout: int,
    ) -> httpx.Response:
        try:
            response = self._request(
                "POST",
                url,
                json=payload,
                headers=headers,
                timeout=float(timeout),
            )
        except httpx.TimeoutException as exc:
            raise LLMError(
                f"LLM request timed out after {timeout}s.",
                status_code=504,
            ) from exc
        except httpx.RequestError as exc:
            raise LLMError(
                f"Could not reach LLM provider: {type(exc).__name__}.",
                status_code=503,
            ) from exc

        if response.is_redirect or 300 <= response.status_code < 400:
            raise LLMError(
                "LLM endpoint attempted a redirect, which is blocked for security.",
                status_code=400,
            )
        return response

    def _request(
        self,
        method: str,
        url: str,
        *,
        timeout: float,
        json: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        if self._client is not None:
            return self._client.request(
                method,
                url,
                json=json,
                headers=headers,
                timeout=timeout,
                follow_redirects=False,
            )
        with httpx.Client(timeout=timeout, follow_redirects=False) as client:
            return client.request(
                method,
                url,
                json=json,
                headers=headers,
                timeout=timeout,
                follow_redirects=False,
            )


def _redact_secret(text: str, secret: str) -> str:
    cleaned = secret.strip()
    if not cleaned:
        return text
    redacted = text.replace(f"Bearer {cleaned}", "Bearer [REDACTED]")
    if len(cleaned) >= 4:
        redacted = redacted.replace(cleaned, "[REDACTED]")
    return redacted


def _extract_error_detail(response: httpx.Response, *, api_key: str = "") -> str:
    raw_detail = ""
    try:
        data = response.json()
    except ValueError:
        text = response.text.strip()
        raw_detail = text if text else "Request failed"
    else:
        if isinstance(data, list) and data and isinstance(data[0], dict):
            data = data[0]

        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict) and isinstance(err.get("message"), str):
                raw_detail = err["message"]
            elif isinstance(err, str):
                raw_detail = err
            elif isinstance(data.get("detail"), str):
                raw_detail = data["detail"]

    if not raw_detail:
        raw_detail = "Request failed"
    return _redact_secret(raw_detail, api_key)[:200]
