"""Abstract parser interface for multi-language extensibility."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from repograph.core.models import ParseResult


def normalize_posix_path(path: Path | str, root: Path | None = None) -> str:
    """Convert a filesystem path into a normalized POSIX-relative path string."""
    path_obj = Path(path) if isinstance(path, str) else path
    if root is not None:
        rel = path_obj.resolve().relative_to(root.resolve())
        return rel.as_posix()
    return path_obj.as_posix().lstrip("./")


class BaseParser(ABC):
    """Abstract base class isolating language-specific parsing behind a stable boundary."""

    extensions: tuple[str, ...] = ()

    @abstractmethod
    def parse_directory(self, root_path: Path, max_files: int = 1500) -> ParseResult:
        """Parse all supported source files under `root_path`."""

    @abstractmethod
    def parse_file(
        self,
        file_path: str,
        source: str,
        module_index: dict[str, str] | None = None,
    ) -> ParseResult:
        """Parse a single source file given its normalized POSIX relative path."""
