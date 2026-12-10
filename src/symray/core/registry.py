"""Multi-language parser registry routing repository files by extension."""

from __future__ import annotations

import os
from collections import defaultdict
from pathlib import Path

from symray.core.go_parser import GoParser
from symray.core.java_parser import JavaParser
from symray.core.js_ts_parser import JavaScriptTypeScriptParser
from symray.core.models import DependencyEdge, ParseError, ParseResult, SymbolNode
from symray.core.parser_base import IGNORED_DIRS, LanguageParser
from symray.core.python_parser import PythonAstParser
from symray.core.rust_parser import RustParser

SUPPORTED_EXTENSIONS: tuple[str, ...] = (
    ".py",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".java",
    ".go",
    ".rs",
)


class ParserRegistry:
    """Routes source files across registered language parsers in a single repo pass."""

    def __init__(self, parsers: list[LanguageParser] | None = None) -> None:
        self._parsers: list[LanguageParser] = parsers or [
            PythonAstParser(),
            JavaScriptTypeScriptParser(),
            JavaParser(),
            GoParser(),
            RustParser(),
        ]
        self._by_ext: dict[str, LanguageParser] = {}
        for parser in self._parsers:
            for ext in parser.extensions:
                self._by_ext[ext.lower()] = parser

    @property
    def extensions(self) -> tuple[str, ...]:
        """All registered lowercase file extensions."""
        return tuple(sorted(self._by_ext))

    def get_parser(self, file_path: str | Path) -> LanguageParser | None:
        """Return the parser registered for `file_path`'s extension, or None."""
        suffix = Path(file_path).suffix.lower()
        return self._by_ext.get(suffix)

    def parse_directory(self, root_path: Path, max_files: int = 1500) -> ParseResult:
        """Walk `root_path` once and parse all supported files into a unified graph."""
        root = root_path.resolve()
        if not root.is_dir():
            raise ValueError(f"Path is not a directory: {root_path}")

        files = self._collect_supported_files(root, max_files=max_files)
        grouped: dict[int, list[str]] = defaultdict(list)
        parser_by_id: dict[int, LanguageParser] = {}

        for rel_path in files:
            parser = self.get_parser(rel_path)
            if parser is None:
                continue
            pid = id(parser)
            parser_by_id[pid] = parser
            grouped[pid].append(rel_path)

        merged_nodes: dict[str, SymbolNode] = {}
        merged_edges: list[DependencyEdge] = []
        merged_errors: list[ParseError] = []

        for pid, rel_paths in grouped.items():
            res = parser_by_id[pid].parse_files(root, rel_paths)
            for node in res.nodes:
                merged_nodes[node.id] = node
            merged_edges.extend(res.edges)
            merged_errors.extend(res.errors)

        return ParseResult(
            nodes=list(merged_nodes.values()),
            edges=merged_edges,
            errors=merged_errors,
        )

    def parse_file(
        self,
        file_path: str,
        source: str,
        module_index: dict[str, str] | None = None,
    ) -> ParseResult:
        """Parse a single source file using the parser matching its extension."""
        parser = self.get_parser(file_path)
        if parser is None:
            return ParseResult(
                errors=[
                    ParseError(
                        file_path=file_path,
                        error=f"Unsupported file extension for {file_path!r}.",
                    )
                ]
            )
        return parser.parse_file(file_path, source, module_index=module_index)

    def _collect_supported_files(self, root: Path, max_files: int) -> list[str]:
        collected: list[str] = []
        ext_set = set(self._by_ext)

        def _walk(current: Path) -> None:
            try:
                entries = sorted(os.scandir(current), key=lambda e: e.name)
            except OSError:
                return

            for entry in entries:
                if entry.is_symlink():
                    continue
                name = entry.name
                if entry.is_dir(follow_symlinks=False):
                    if name in IGNORED_DIRS or name.startswith(".") or name.endswith(".egg-info"):
                        continue
                    _walk(Path(entry.path))
                elif (
                    entry.is_file(follow_symlinks=False)
                    and Path(name).suffix.lower() in ext_set
                ):
                    rel = Path(entry.path).relative_to(root).as_posix()
                    collected.append(rel)
                    if len(collected) > max_files:
                        raise ValueError(
                            f"Repository exceeds maximum supported file limit ({max_files})."
                        )

        _walk(root)
        collected.sort()
        return collected
