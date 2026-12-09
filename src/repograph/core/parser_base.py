"""Abstract parser interface and shared helpers for multi-language extensibility."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Protocol, runtime_checkable

from repograph.core.models import ParseResult

MAX_SNIPPET_LEN = 200

IGNORED_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "env",
        "__pycache__",
        "node_modules",
        "dist",
        "build",
        "target",
        "out",
        "coverage",
        ".gradle",
        ".next",
        ".turbo",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        ".agents",
    }
)


def trim_snippet(lines: list[str], lineno: int) -> str:
    """Return a single-line source snippet at `lineno` capped at `MAX_SNIPPET_LEN` chars."""
    if lineno < 1 or lineno > len(lines):
        return ""
    raw = lines[lineno - 1].strip()
    if len(raw) > MAX_SNIPPET_LEN:
        return raw[: MAX_SNIPPET_LEN - 3] + "..."
    return raw


def normalize_posix_path(path: Path | str, root: Path | None = None) -> str:
    """Convert a filesystem path into a normalized POSIX-relative path string."""
    path_obj = Path(path) if isinstance(path, str) else path
    if root is not None:
        rel = path_obj.resolve().relative_to(root.resolve())
        return rel.as_posix()
    return path_obj.as_posix().lstrip("./")


@runtime_checkable
class LanguageParser(Protocol):
    """Structural protocol implemented by every language parser in RepoGraph."""

    language: str
    extensions: tuple[str, ...]

    def parse_directory(self, root_path: Path, max_files: int = 1500) -> ParseResult:
        """Parse all supported source files under `root_path`."""
        ...

    def parse_files(self, root_path: Path, rel_paths: list[str]) -> ParseResult:
        """Parse an explicit list of normalized POSIX relative paths under `root_path`."""
        ...

    def parse_file(
        self,
        file_path: str,
        source: str,
        module_index: dict[str, str] | None = None,
    ) -> ParseResult:
        """Parse a single source file given its normalized POSIX relative path."""
        ...


class BaseParser(ABC):
    """Abstract base class isolating language-specific parsing behind a stable boundary."""

    language: str = "unknown"
    extensions: tuple[str, ...] = ()

    @abstractmethod
    def parse_directory(self, root_path: Path, max_files: int = 1500) -> ParseResult:
        """Parse all supported source files under `root_path`."""

    @abstractmethod
    def parse_files(self, root_path: Path, rel_paths: list[str]) -> ParseResult:
        """Parse an explicit list of normalized POSIX relative paths under `root_path`."""

    @abstractmethod
    def parse_file(
        self,
        file_path: str,
        source: str,
        module_index: dict[str, str] | None = None,
    ) -> ParseResult:
        """Parse a single source file given its normalized POSIX relative path."""
