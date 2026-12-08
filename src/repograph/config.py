"""Environment-backed configuration for RepoGraph."""

from __future__ import annotations

import os
from dataclasses import dataclass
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
    github_token: str = ""
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o-mini"

    @classmethod
    def from_env(cls) -> Settings:
        """Load settings from `REPOGRAPH_*` environment variables."""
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
            llm_base_url=os.getenv("REPOGRAPH_LLM_BASE_URL", "https://api.openai.com/v1"),
            llm_model=os.getenv("REPOGRAPH_LLM_MODEL", "gpt-4o-mini"),
        )


def get_settings() -> Settings:
    """Return current runtime settings."""
    return Settings.from_env()
