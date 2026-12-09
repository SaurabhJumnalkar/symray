"""Abstract parser interface and shared helpers for multi-language extensibility."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Protocol, runtime_checkable

from repograph.core.models import ParseResult

MAX_SNIPPET_LEN = 200

_HTML_BLOCK_TAGS = (
    r"p|br|h[1-6]|pre|li|div|blockquote|table|thead|tbody|tr|dt|dd|hr|ul|ol|dl"
)
_HTML_INLINE_TAGS = r"code|i|b|em|strong|a|span|tt|td|th"
_HTML_BLOCK_RE = re.compile(
    rf"</?(?:{_HTML_BLOCK_TAGS})(?:\s+[^>]*)?\s*/?>",
    re.IGNORECASE,
)
_HTML_INLINE_RE = re.compile(
    rf"</?(?:{_HTML_INLINE_TAGS})(?:\s+[^>]*)?\s*/?>",
    re.IGNORECASE,
)
# Avoid stripping single-letter Java/TS generics like Foo<A>, Pair<B, P>, List<I>
_GENERIC_SINGLE_LETTER_TAG_RE = re.compile(r"(?<=[A-Za-z0-9_$])<[ABIPabip]>")
_ENTITY_MAP = {
    "&lt;": "<",
    "&gt;": ">",
    "&amp;": "&",
    "&quot;": '"',
    "&#39;": "'",
    "&nbsp;": " ",
}
_ENTITY_RE = re.compile(r"&(?:lt|gt|amp|quot|#39|nbsp);")
_INLINE_TAG_PREFIX_RE = re.compile(r"\{@(code|literal|linkplain|link)(?=[\s}])")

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


def _clean_link_body(body: str) -> str:
    text = " ".join(body.strip().split())
    if not text:
        return ""
    idx = 0
    paren_depth = 0
    n = len(text)
    while idx < n:
        ch = text[idx]
        if ch == "(":
            paren_depth += 1
        elif ch == ")" and paren_depth > 0:
            paren_depth -= 1
        elif ch.isspace() and paren_depth == 0:
            break
        idx += 1
    target = text[:idx].strip()
    label = text[idx:].strip()
    if label:
        return label
    return target.lstrip("#")


def _unwrap_inline_doc_tags(text: str) -> str:
    """Unwrap `{@code}`, `{@literal}`, `{@link}`, `{@linkplain}` using balanced braces."""
    out: list[str] = []
    pos = 0
    n = len(text)
    while pos < n:
        match = _INLINE_TAG_PREFIX_RE.search(text, pos)
        if match is None:
            out.append(text[pos:])
            break
        out.append(text[pos : match.start()])
        tag = match.group(1)
        scan = match.end()
        depth = 1
        while scan < n and depth > 0:
            ch = text[scan]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            scan += 1
        if depth != 0:
            out.append(text[match.start() :])
            break
        body = text[match.end() : scan - 1]
        if tag in {"code", "literal"}:
            out.append(body.strip() if "\n" not in body else body.strip("\n"))
        else:
            out.append(_clean_link_body(body))
        pos = scan
    return "".join(out)


def clean_doc_comment(raw: str) -> str:
    """Strip comment markers, Javadoc/JSDoc inline tags, and allowlisted HTML tags.

    Preserves Java/TS generic syntax (e.g. `TypeAdapter<T>`, `Map<String, T>`).
    """
    text = raw.strip()
    if text.startswith("/**") and text.endswith("*/"):
        text = text[3:-2]
    elif text.startswith("/*") and text.endswith("*/"):
        text = text[2:-2]
    elif text.startswith("//"):
        text = text.lstrip("/").strip()

    raw_lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("*"):
            stripped = stripped[1:].lstrip()
        raw_lines.append(stripped)
    joined = "\n".join(raw_lines)

    unwrapped = _unwrap_inline_doc_tags(joined)

    # Protect single-letter generics directly attached to an identifier (e.g. Foo<A>, Bar<I>)
    protected_tokens: list[str] = []

    def _protect(m: re.Match[str]) -> str:
        token = f"\x00GEN{len(protected_tokens)}\x00"
        protected_tokens.append(m.group(0))
        return token

    step = _GENERIC_SINGLE_LETTER_TAG_RE.sub(_protect, unwrapped)
    step = _HTML_BLOCK_RE.sub("\n", step)
    step = _HTML_INLINE_RE.sub("", step)
    for idx, original in enumerate(protected_tokens):
        step = step.replace(f"\x00GEN{idx}\x00", original)

    step = _ENTITY_RE.sub(lambda m: _ENTITY_MAP[m.group(0)], step)
    normalized_lines = [line.strip() for line in step.splitlines()]
    collapsed = re.sub(r"\n{3,}", "\n\n", "\n".join(normalized_lines))
    return collapsed.strip()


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
