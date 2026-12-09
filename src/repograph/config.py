"""Environment-backed configuration for RepoGraph."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _env_first(*names: str, default: str = "") -> str:
    for name in names:
        raw = os.getenv(name)
        if raw is not None and raw.strip():
            return raw.strip()
    return default


@dataclass(frozen=True, slots=True)
class Settings:
    """Runtime settings loaded from environment variables."""

    public_mode: bool = False
    db_path: Path = Path(".repograph.db")
    cache_dir: Path = Path(".repograph_cache")
    cache_ttl_seconds: int = 24 * 60 * 60
    cache_max_bytes: int = 500 * 1024 * 1024
    max_download_bytes: int = 25 * 1024 * 1024
    max_decompressed_bytes: int = 100 * 1024 * 1024
    max_py_files: int = 1500
    parse_timeout_seconds: int = 20
    github_token: str = field(default="", repr=False)
    llm_provider: str = "ollama"
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "llama3.1"
    openai_base_url: str = "https://api.openai.com/v1"
    openai_api_key: str = field(default="", repr=False)
    openai_model: str = "gpt-4o-mini"
    llm_timeout_seconds: int = 60

    @property
    def llm_base_url(self) -> str:
        """Backward-compatible alias for the configured LLM base URL."""
        if self.llm_provider == "ollama":
            return self.ollama_base_url
        return self.openai_base_url

    @property
    def llm_model(self) -> str:
        """Backward-compatible alias for the active provider model."""
        if self.llm_provider == "ollama":
            return self.ollama_model
        return self.openai_model

    @classmethod
    def from_env(cls) -> Settings:
        """Load settings from `REPOGRAPH_*` and LLM environment variables."""
        provider = (
            os.getenv("REPOGRAPH_LLM_PROVIDER", "ollama").strip().lower() or "ollama"
        )
        return cls(
            public_mode=_env_bool("REPOGRAPH_PUBLIC_MODE", False),
            db_path=Path(os.getenv("REPOGRAPH_DB_PATH", ".repograph.db")),
            cache_dir=Path(os.getenv("REPOGRAPH_CACHE_DIR", ".repograph_cache")),
            cache_ttl_seconds=_env_int("REPOGRAPH_CACHE_TTL_SECONDS", 24 * 60 * 60),
            cache_max_bytes=_env_int("REPOGRAPH_CACHE_MAX_BYTES", 500 * 1024 * 1024),
            max_download_bytes=_env_int("REPOGRAPH_MAX_DOWNLOAD_BYTES", 25 * 1024 * 1024),
            max_decompressed_bytes=_env_int(
                "REPOGRAPH_MAX_DECOMPRESSED_BYTES", 100 * 1024 * 1024
            ),
            max_py_files=_env_int("REPOGRAPH_MAX_PY_FILES", 1500),
            parse_timeout_seconds=_env_int("REPOGRAPH_PARSE_TIMEOUT_SECONDS", 20),
            github_token=os.getenv("GITHUB_TOKEN", "").strip(),
            llm_provider=provider,
            ollama_base_url=_env_first("OLLAMA_BASE_URL", default="http://127.0.0.1:11434"),
            ollama_model=_env_first("OLLAMA_MODEL", default="llama3.1"),
            openai_base_url=_env_first(
                "OPENAI_BASE_URL",
                "REPOGRAPH_LLM_BASE_URL",
                default="https://api.openai.com/v1",
            ),
            openai_api_key=_env_first(
                "OPENAI_API_KEY",
                "REPOGRAPH_LLM_API_KEY",
                default="",
            ),
            openai_model=_env_first(
                "OPENAI_MODEL",
                "REPOGRAPH_LLM_MODEL",
                default="gpt-4o-mini",
            ),
            llm_timeout_seconds=_env_int("REPOGRAPH_LLM_TIMEOUT_SECONDS", 60),
        )


def get_settings() -> Settings:
    """Return current runtime settings."""
    return Settings.from_env()
