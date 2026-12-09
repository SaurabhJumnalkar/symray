"""Environment-backed configuration for RepoGraph."""

from __future__ import annotations

import hashlib
import os
import re
import sys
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


def _env_int_first(*names: str, default: int) -> int:
    for name in names:
        raw = os.getenv(name)
        if raw is not None and raw.strip():
            try:
                return int(raw.strip())
            except ValueError:
                continue
    return default


def _env_first(*names: str, default: str = "") -> str:
    for name in names:
        raw = os.getenv(name)
        if raw is not None and raw.strip():
            return raw.strip()
    return default


@dataclass(frozen=True, slots=True)
class ShowcaseRepo:
    """Configured showcase repository displayed in public mode."""

    owner: str
    repo: str
    label: str = ""
    language: str = ""

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.repo}"


DEFAULT_SHOWCASE_REPOS: tuple[ShowcaseRepo, ...] = (
    ShowcaseRepo(owner="karpathy", repo="nanoGPT", label="nanoGPT", language="Python"),
    ShowcaseRepo(owner="expressjs", repo="express", label="express", language="JavaScript"),
    ShowcaseRepo(owner="auth0", repo="java-jwt", label="java-jwt", language="Java"),
)

_REPO_SEG_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_DEFAULT_LANG_BY_FULLNAME: dict[str, tuple[str, str]] = {
    item.full_name.lower(): (item.label, item.language) for item in DEFAULT_SHOWCASE_REPOS
}


def parse_showcase_repos(raw: str | None) -> tuple[ShowcaseRepo, ...]:
    """Parse `REPOGRAPH_SHOWCASE_REPOS` entries (`owner/repo` or `owner/repo:Label:Lang`)."""
    if raw is None:
        return DEFAULT_SHOWCASE_REPOS
    cleaned = raw.strip()
    if not cleaned:
        return ()

    parsed: list[ShowcaseRepo] = []
    seen: set[str] = set()
    for entry in cleaned.split(","):
        item = entry.strip()
        if not item:
            continue
        parts = [p.strip() for p in item.split(":")]
        slug = parts[0]
        if "/" not in slug:
            continue
        owner_raw, repo_raw = slug.split("/", 1)
        owner = owner_raw.strip()
        repo = repo_raw.strip()
        if not _REPO_SEG_RE.match(owner) or not _REPO_SEG_RE.match(repo):
            continue
        key = f"{owner.lower()}/{repo.lower()}"
        if key in seen:
            continue
        seen.add(key)

        default_label, default_lang = _DEFAULT_LANG_BY_FULLNAME.get(key, (repo, ""))
        label = parts[1] if len(parts) >= 2 and parts[1] else default_label
        language = parts[2] if len(parts) >= 3 and parts[2] else default_lang
        parsed.append(ShowcaseRepo(owner=owner, repo=repo, label=label, language=language))
    return tuple(parsed)


def get_user_cache_dir(app_name: str = "repograph") -> Path:
    """Return an OS-appropriate per-user cache directory for local RepoGraph data."""
    if os.name == "nt" or sys.platform == "win32":
        base = os.getenv("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / app_name
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / app_name
    xdg = os.getenv("XDG_CACHE_HOME")
    base_dir = Path(xdg) if xdg and xdg.strip() else Path.home() / ".cache"
    return base_dir / app_name


def resolve_local_db_path(
    *,
    db_override: Path | None = None,
    target_path: Path | None = None,
) -> Path:
    """Resolve SQLite DB path for CLI commands without cluttering target repositories."""
    if db_override is not None:
        return db_override
    env_db = os.getenv("REPOGRAPH_DB_PATH", "").strip()
    if env_db:
        return Path(env_db)

    local_dir = get_user_cache_dir() / "local"
    if target_path is not None:
        resolved = target_path.resolve()
        slug = re.sub(r"[^A-Za-z0-9._-]+", "-", resolved.name).strip("-") or "repo"
        digest = hashlib.sha256(resolved.as_posix().encode("utf-8")).hexdigest()[:12]
        return local_dir / f"{slug}-{digest}.db"
    return local_dir / "default.db"


def resolve_cache_dir(*, cache_override: Path | None = None) -> Path:
    """Resolve snapshot cache directory for CLI commands."""
    if cache_override is not None:
        return cache_override
    env_cache = os.getenv("REPOGRAPH_CACHE_DIR", "").strip()
    if env_cache:
        return Path(env_cache)
    return get_user_cache_dir() / "snapshots_cache"


@dataclass(frozen=True, slots=True)
class Settings:
    """Runtime settings loaded from environment variables."""

    public_mode: bool = False
    db_path: Path = Path(".repograph.db")
    cache_dir: Path = Path(".repograph_cache")
    seed_cache_dir: Path | None = None
    cache_ttl_seconds: int = 24 * 60 * 60
    cache_max_bytes: int = 500 * 1024 * 1024
    max_download_bytes: int = 25 * 1024 * 1024
    max_decompressed_bytes: int = 100 * 1024 * 1024
    max_py_files: int = 1500
    parse_timeout_seconds: int = 20
    github_token: str = field(default="", repr=False)
    rate_limit_enabled: bool | None = None
    rate_limit_window_seconds: int = 600
    rate_limit_index_per_10m: int = 6
    rate_limit_ask_per_10m: int = 30
    trust_proxy: bool = False
    showcase_repos: tuple[ShowcaseRepo, ...] = DEFAULT_SHOWCASE_REPOS
    llm_provider: str = "ollama"
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "llama3.1"
    openai_base_url: str = "https://api.openai.com/v1"
    openai_api_key: str = field(default="", repr=False)
    openai_model: str = "gpt-4o-mini"
    llm_timeout_seconds: int = 60

    @property
    def effective_rate_limit_enabled(self) -> bool:
        """Enable rate limiting automatically in public mode unless explicitly overridden."""
        if self.rate_limit_enabled is not None:
            return self.rate_limit_enabled
        return self.public_mode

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
        raw_rl_enabled = os.getenv("REPOGRAPH_RATE_LIMIT_ENABLED")
        rl_enabled: bool | None = (
            _env_bool("REPOGRAPH_RATE_LIMIT_ENABLED") if raw_rl_enabled is not None else None
        )
        raw_showcase = os.getenv("REPOGRAPH_SHOWCASE_REPOS")
        raw_seed = os.getenv("REPOGRAPH_SEED_CACHE_DIR", "").strip()
        return cls(
            public_mode=_env_bool("REPOGRAPH_PUBLIC_MODE", False),
            db_path=Path(os.getenv("REPOGRAPH_DB_PATH", ".repograph.db")),
            cache_dir=Path(os.getenv("REPOGRAPH_CACHE_DIR", ".repograph_cache")),
            seed_cache_dir=Path(raw_seed) if raw_seed else None,
            cache_ttl_seconds=_env_int("REPOGRAPH_CACHE_TTL_SECONDS", 24 * 60 * 60),
            cache_max_bytes=_env_int("REPOGRAPH_CACHE_MAX_BYTES", 500 * 1024 * 1024),
            max_download_bytes=_env_int("REPOGRAPH_MAX_DOWNLOAD_BYTES", 25 * 1024 * 1024),
            max_decompressed_bytes=_env_int(
                "REPOGRAPH_MAX_DECOMPRESSED_BYTES", 100 * 1024 * 1024
            ),
            max_py_files=_env_int_first(
                "REPOGRAPH_MAX_FILES", "REPOGRAPH_MAX_PY_FILES", default=1500
            ),
            parse_timeout_seconds=_env_int("REPOGRAPH_PARSE_TIMEOUT_SECONDS", 20),
            github_token=_env_first("REPOGRAPH_GITHUB_TOKEN", "GITHUB_TOKEN", default=""),
            rate_limit_enabled=rl_enabled,
            rate_limit_window_seconds=_env_int("REPOGRAPH_RATE_LIMIT_WINDOW_SECONDS", 600),
            rate_limit_index_per_10m=_env_int("REPOGRAPH_RATE_LIMIT_INDEX_PER_10M", 6),
            rate_limit_ask_per_10m=_env_int("REPOGRAPH_RATE_LIMIT_ASK_PER_10M", 30),
            trust_proxy=_env_bool("REPOGRAPH_TRUST_PROXY", False),
            showcase_repos=parse_showcase_repos(raw_showcase),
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
