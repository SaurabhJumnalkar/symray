"""Tree-sitter parser for JavaScript and TypeScript (.js, .jsx, .mjs, .cjs, .ts, .tsx)."""

from __future__ import annotations

import json
import os
import posixpath
from dataclasses import dataclass, field
from pathlib import Path

import tree_sitter_javascript as ts_js
import tree_sitter_typescript as ts_ts
from tree_sitter import Language, Node, Parser

from repograph.core.models import (
    DependencyEdge,
    EdgeKind,
    NodeKind,
    ParseError,
    ParseResult,
    SymbolNode,
)
from repograph.core.parser_base import IGNORED_DIRS, BaseParser, trim_snippet

JS_EXTENSIONS: tuple[str, ...] = (".js", ".jsx", ".mjs", ".cjs")
TS_EXTENSIONS: tuple[str, ...] = (".ts", ".tsx")
ALL_JSTS_EXTENSIONS: tuple[str, ...] = JS_EXTENSIONS + TS_EXTENSIONS

_PROBE_EXTENSIONS: tuple[str, ...] = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")
_ENTRYPOINT_STEMS = frozenset({"index", "main", "server", "app", "cli"})
_ROUTE_METHODS = frozenset(
    {"get", "post", "put", "delete", "patch", "options", "head", "all", "use", "route"}
)
_TEST_RUNNER_CALLS = frozenset(
    {"describe", "it", "test", "beforeEach", "afterEach", "beforeAll", "afterAll"}
)

_COMPLEXITY_NODES = frozenset(
    {
        "if_statement",
        "for_statement",
        "for_in_statement",
        "while_statement",
        "do_statement",
        "switch_case",
        "catch_clause",
        "ternary_expression",
    }
)
_NESTED_SCOPE_NODES = frozenset(
    {
        "function_declaration",
        "generator_function_declaration",
        "function_expression",
        "generator_function",
        "arrow_function",
        "class_declaration",
        "abstract_class_declaration",
        "method_definition",
    }
)

_LANGUAGES: dict[str, Language] | None = None


def _get_language(ext: str) -> tuple[Language, str]:
    """Return `(tree_sitter.Language, language_name)` for a JS/TS file extension."""
    global _LANGUAGES
    if _LANGUAGES is None:
        _LANGUAGES = {
            "js": Language(ts_js.language()),
            "ts": Language(ts_ts.language_typescript()),
            "tsx": Language(ts_ts.language_tsx()),
        }
    lowered = ext.lower()
    if lowered == ".tsx":
        return _LANGUAGES["tsx"], "typescript"
    if lowered == ".ts":
        return _LANGUAGES["ts"], "typescript"
    return _LANGUAGES["js"], "javascript"


def _strip_jsonc(raw: str) -> str:
    """Strip `//` and `/* ... */` comments and trailing commas outside JSON strings."""
    out: list[str] = []
    i = 0
    n = len(raw)
    in_string = False
    escape = False

    while i < n:
        ch = raw[i]
        if in_string:
            out.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            i += 1
            continue

        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue

        if ch == "/" and i + 1 < n:
            nxt = raw[i + 1]
            if nxt == "/":
                i += 2
                while i < n and raw[i] not in ("\n", "\r"):
                    i += 1
                continue
            if nxt == "*":
                i += 2
                while i + 1 < n and not (raw[i] == "*" and raw[i + 1] == "/"):
                    i += 1
                i = min(n, i + 2)
                continue

        out.append(ch)
        i += 1

    cleaned = "".join(out)
    # Remove trailing commas before `}` or `]` outside strings
    final_chars: list[str] = []
    in_string = False
    escape = False
    m = len(cleaned)
    j = 0
    while j < m:
        ch = cleaned[j]
        if in_string:
            final_chars.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            j += 1
            continue
        if ch == '"':
            in_string = True
            final_chars.append(ch)
            j += 1
            continue
        if ch == ",":
            k = j + 1
            while k < m and cleaned[k] in " \t\r\n":
                k += 1
            if k < m and cleaned[k] in "}]":
                j += 1
                continue
        final_chars.append(ch)
        j += 1

    return "".join(final_chars)


def _load_path_aliases(root: Path) -> tuple[str, dict[str, list[str]]]:
    """Best-effort reader for `tsconfig.json` / `jsconfig.json` path mappings."""
    for name in ("tsconfig.json", "jsconfig.json"):
        cfg_path = root / name
        if not cfg_path.is_file():
            continue
        try:
            raw = cfg_path.read_text(encoding="utf-8-sig", errors="replace")
            data = json.loads(_strip_jsonc(raw))
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(data, dict):
            continue
        compiler_opts = data.get("compilerOptions")
        if not isinstance(compiler_opts, dict):
            continue
        base_url = str(compiler_opts.get("baseUrl") or ".").replace("\\", "/").strip("/")
        if base_url == ".":
            base_url = ""
        raw_paths = compiler_opts.get("paths")
        aliases: dict[str, list[str]] = {}
        if isinstance(raw_paths, dict):
            for pat, targets in raw_paths.items():
                if isinstance(pat, str) and isinstance(targets, list):
                    clean_targets = [
                        str(t).replace("\\", "/").lstrip("./")
                        for t in targets
                        if isinstance(t, str) and t.strip()
                    ]
                    if clean_targets:
                        aliases[pat] = clean_targets
        return base_url, aliases
    return "", {}


def _load_package_entrypoints(root: Path) -> set[str]:
    """Extract normalized entrypoint file paths declared in `package.json` (`bin`/`main`)."""
    pkg_path = root / "package.json"
    if not pkg_path.is_file():
        return set()
    try:
        data = json.loads(pkg_path.read_text(encoding="utf-8-sig", errors="replace"))
    except (OSError, ValueError, TypeError):
        return set()
    if not isinstance(data, dict):
        return set()

    entries: set[str] = set()
    main_field = data.get("main")
    if isinstance(main_field, str) and main_field.strip():
        entries.add(posixpath.normpath(main_field.replace("\\", "/")).lstrip("./"))

    bin_field = data.get("bin")
    if isinstance(bin_field, str) and bin_field.strip():
        entries.add(posixpath.normpath(bin_field.replace("\\", "/")).lstrip("./"))
    elif isinstance(bin_field, dict):
        for val in bin_field.values():
            if isinstance(val, str) and val.strip():
                entries.add(posixpath.normpath(val.replace("\\", "/")).lstrip("./"))
    return entries


def _is_test_path(rel_posix: str) -> bool:
    parts = rel_posix.split("/")
    filename = parts[-1].lower()
    if any(part.lower() in {"__tests__", "tests", "test"} for part in parts[:-1]):
        return True
    return ".test." in filename or ".spec." in filename


def _is_entrypoint_path(rel_posix: str, pkg_entrypoints: set[str]) -> bool:
    if _is_test_path(rel_posix):
        return False
    if rel_posix in pkg_entrypoints:
        return True
    filename = rel_posix.rsplit("/", 1)[-1]
    stem = filename.rsplit(".", 1)[0].lower()
    return stem in _ENTRYPOINT_STEMS


def _node_text(node: Node | None, src_bytes: bytes) -> str:
    if node is None:
        return ""
    return src_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _clean_jsdoc(raw: str) -> str:
    text = raw.strip()
    if text.startswith("/**") and text.endswith("*/"):
        text = text[3:-2]
    elif text.startswith("/*") and text.endswith("*/"):
        text = text[2:-2]
    elif text.startswith("//"):
        return text.lstrip("/").strip()

    cleaned_lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("*"):
            stripped = stripped[1:].strip()
        if stripped:
            cleaned_lines.append(stripped)
    return "\n".join(cleaned_lines)


def _leading_comment_for(node: Node, src_bytes: bytes) -> str:
    prev = node.prev_sibling
    # Only attach comments immediately above (<= 2 lines gap)
    if prev is not None and prev.type == "comment" and node.start_point[0] - prev.end_point[0] <= 2:
        return _clean_jsdoc(_node_text(prev, src_bytes))
    return ""


def _unwrap_expression(expr: Node | None) -> Node | None:
    cur = expr
    while cur is not None and cur.type in {
        "parenthesized_expression",
        "as_expression",
        "satisfies_expression",
        "type_assertion",
        "non_null_expression",
    }:
        inner = cur.child_by_field_name("expression")
        if inner is None:
            named = [c for c in cur.named_children if c.type != "type_annotation"]
            inner = named[0] if named else None
        cur = inner
    return cur


def _strip_string_quotes(raw: str) -> str:
    text = raw.strip()
    if len(text) >= 2 and text[0] in {"'", '"', "`"} and text[-1] == text[0]:
        return text[1:-1]
    return text


def _compute_complexity(node: Node) -> int:
    complexity = 1

    def _visit(cur: Node, is_root: bool = False) -> None:
        nonlocal complexity
        if not is_root and cur.type in _NESTED_SCOPE_NODES:
            return

        if cur.type in _COMPLEXITY_NODES:
            complexity += 1
        elif cur.type == "binary_expression":
            op_node = cur.child_by_field_name("operator")
            if op_node is not None and op_node.type in {"&&", "||", "??"}:
                complexity += 1

        for child in cur.children:
            _visit(child, is_root=False)

    _visit(node, is_root=True)
    return complexity


@dataclass(slots=True)
class _JsImportRecord:
    specifier: str
    lineno: int
    default_alias: str | None = None
    namespace_alias: str | None = None
    named_aliases: list[tuple[str, str]] = field(default_factory=list)
    side_effect_only: bool = False


@dataclass(slots=True)
class _JsHeritageRef:
    class_id: str
    target_name: str
    lineno: int


@dataclass(slots=True)
class _ParsedJsFile:
    rel_path: str
    language: str
    src_bytes: bytes
    lines: list[str]
    root_node: Node
    nodes: list[SymbolNode]
    edges: list[DependencyEdge]
    symbol_map: dict[str, str]
    imports: list[_JsImportRecord]
    heritage: list[_JsHeritageRef]
    scope_ast_nodes: list[tuple[str, str | None, Node]]


class JavaScriptTypeScriptParser(BaseParser):
    """Tree-sitter parser for JavaScript and TypeScript repositories."""

    language: str = "javascript"
    extensions: tuple[str, ...] = ALL_JSTS_EXTENSIONS

    def parse_directory(self, root_path: Path, max_files: int = 1500) -> ParseResult:
        """Walk `root_path` safely and parse all JS/TS files."""
        root = root_path.resolve()
        if not root.is_dir():
            raise ValueError(f"Path is not a directory: {root_path}")

        files = self._collect_files(root, max_files=max_files)
        return self.parse_files(root, files)

    def parse_files(self, root_path: Path, rel_paths: list[str]) -> ParseResult:
        """Parse an explicit list of normalized JS/TS paths under `root_path`."""
        root = root_path.resolve()
        js_files = sorted(
            {
                p.replace("\\", "/").lstrip("./")
                for p in rel_paths
                if Path(p).suffix.lower() in ALL_JSTS_EXTENSIONS
            }
        )
        if not js_files:
            return ParseResult()

        known_files = set(js_files)
        base_url, path_aliases = _load_path_aliases(root)
        pkg_entrypoints = _load_package_entrypoints(root)

        parsed_files: list[_ParsedJsFile] = []
        errors: list[ParseError] = []

        for rel_path in js_files:
            full_path = root / rel_path
            try:
                source = full_path.read_text(encoding="utf-8-sig", errors="replace")
            except OSError as exc:
                errors.append(ParseError(file_path=rel_path, error=str(exc)))
                continue

            pf, parse_err = self._parse_source(rel_path, source, pkg_entrypoints)
            if parse_err is not None:
                errors.append(parse_err)
            if pf is not None:
                parsed_files.append(pf)

        global_symbols: dict[str, dict[str, str]] = {
            pf.rel_path: pf.symbol_map for pf in parsed_files
        }

        all_nodes: list[SymbolNode] = []
        all_edges: list[DependencyEdge] = []

        for pf in parsed_files:
            self._resolve_imports_heritage_and_calls(
                pf=pf,
                known_files=known_files,
                base_url=base_url,
                path_aliases=path_aliases,
                global_symbols=global_symbols,
            )
            all_nodes.extend(pf.nodes)
            all_edges.extend(pf.edges)

        deduped_nodes: dict[str, SymbolNode] = {n.id: n for n in all_nodes}
        return ParseResult(nodes=list(deduped_nodes.values()), edges=all_edges, errors=errors)

    def parse_file(
        self,
        file_path: str,
        source: str,
        module_index: dict[str, str] | None = None,
    ) -> ParseResult:
        """Parse a single JS/TS source string."""
        rel_path = file_path.replace("\\", "/").lstrip("./")
        pf, parse_err = self._parse_source(rel_path, source, set())
        errors = [parse_err] if parse_err is not None else []
        if pf is None:
            return ParseResult(errors=errors)

        known_files = {rel_path}
        if module_index:
            known_files.update(module_index.values())

        self._resolve_imports_heritage_and_calls(
            pf=pf,
            known_files=known_files,
            base_url="",
            path_aliases={},
            global_symbols={rel_path: pf.symbol_map},
        )
        deduped_nodes: dict[str, SymbolNode] = {n.id: n for n in pf.nodes}
        return ParseResult(nodes=list(deduped_nodes.values()), edges=pf.edges, errors=errors)

    def _collect_files(self, root: Path, max_files: int) -> list[str]:
        collected: list[str] = []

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
                    if name in IGNORED_DIRS or name.startswith("."):
                        continue
                    _walk(Path(entry.path))
                elif (
                    entry.is_file(follow_symlinks=False)
                    and Path(name).suffix.lower() in ALL_JSTS_EXTENSIONS
                ):
                    rel = Path(entry.path).relative_to(root).as_posix()
                    collected.append(rel)
                    if len(collected) > max_files:
                        raise ValueError(
                            f"Repository exceeds maximum JS/TS file limit ({max_files})."
                        )

        _walk(root)
        collected.sort()
        return collected

    def _parse_source(
        self,
        rel_path: str,
        source: str,
        pkg_entrypoints: set[str],
    ) -> tuple[_ParsedJsFile | None, ParseError | None]:
        ext = Path(rel_path).suffix.lower()
        ts_lang, language_name = _get_language(ext)
        parser = Parser(ts_lang)
        src_bytes = source.encode("utf-8", errors="replace")
        tree = parser.parse(src_bytes)
        root_node = tree.root_node

        parse_err: ParseError | None = None
        if root_node.has_error:
            parse_err = ParseError(
                file_path=rel_path,
                error=f"Tree-sitter reported syntax errors while parsing {rel_path}.",
            )

        lines = source.splitlines()
        total_lines = max(1, len(lines))
        is_test_file = _is_test_path(rel_path) or self._has_test_runner_calls(root_node, src_bytes)
        is_entry_file = _is_entrypoint_path(rel_path, pkg_entrypoints) or self._has_route_calls(
            root_node, src_bytes
        )

        node_entries: dict[str, tuple[SymbolNode, bool, str]] = {}
        symbol_map: dict[str, str] = {}
        imports: list[_JsImportRecord] = []
        heritage: list[_JsHeritageRef] = []
        scope_ast_nodes: list[tuple[str, str | None, Node]] = []

        file_doc = ""
        for child in root_node.children:
            if child.type == "comment":
                file_doc = _clean_jsdoc(_node_text(child, src_bytes))
                break
            if child.is_named:
                break

        file_node = SymbolNode(
            id=rel_path,
            kind=NodeKind.FILE,
            name=rel_path.rsplit("/", 1)[-1],
            file_path=rel_path,
            start_line=1,
            end_line=total_lines,
            complexity=1,
            is_test=is_test_file,
            is_entrypoint=is_entry_file,
            docstring=file_doc,
            language=language_name,
        )
        node_entries[rel_path] = (file_node, False, "")

        def _register_symbol(
            node: SymbolNode,
            *,
            parent_id: str,
            is_overload: bool,
        ) -> None:
            existing = node_entries.get(node.id)
            if existing is None:
                node_entries[node.id] = (node, is_overload, parent_id)
                return

            prev_node, prev_overload, prev_parent = existing
            if prev_overload and not is_overload:
                node_entries[node.id] = (node, False, parent_id)
                return
            if not prev_overload and is_overload:
                return

            merged = prev_node.model_copy(
                update={
                    "start_line": min(prev_node.start_line, node.start_line),
                    "end_line": max(prev_node.end_line, node.end_line),
                    "complexity": max(prev_node.complexity, node.complexity),
                    "is_test": prev_node.is_test or node.is_test,
                    "is_entrypoint": prev_node.is_entrypoint or node.is_entrypoint,
                    "docstring": prev_node.docstring or node.docstring,
                }
            )
            node_entries[node.id] = (merged, prev_overload and is_overload, prev_parent)

        def _extract_class_like(decl: Node, outer_doc: str = "") -> None:
            name_node = decl.child_by_field_name("name")
            cls_name = _node_text(name_node, src_bytes).strip() or "default"
            cls_id = f"{rel_path}::{cls_name}"
            doc = outer_doc or _leading_comment_for(decl, src_bytes)
            cls_node = SymbolNode(
                id=cls_id,
                kind=NodeKind.CLASS,
                name=cls_name,
                file_path=rel_path,
                start_line=decl.start_point[0] + 1,
                end_line=max(decl.start_point[0] + 1, decl.end_point[0] + 1),
                complexity=1,
                is_test=is_test_file,
                is_entrypoint=False,
                docstring=doc,
                language=language_name,
            )
            _register_symbol(cls_node, parent_id=rel_path, is_overload=False)
            symbol_map[cls_name] = cls_id

            # Extract heritage (`extends` / `implements`)
            for child in decl.children:
                if child.type in {
                    "class_heritage",
                    "extends_clause",
                    "implements_clause",
                    "extends_type_clause",
                }:
                    for ident in self._extract_heritage_names(child, src_bytes):
                        heritage.append(
                            _JsHeritageRef(
                                class_id=cls_id,
                                target_name=ident,
                                lineno=child.start_point[0] + 1,
                            )
                        )

            body = decl.child_by_field_name("body")
            if body is None:
                return
            for member in body.children:
                if member.type in {
                    "method_definition",
                    "method_signature",
                    "abstract_method_signature",
                }:
                    m_name_node = member.child_by_field_name("name")
                    m_name = _node_text(m_name_node, src_bytes).strip()
                    if not m_name:
                        continue
                    qual = f"{cls_name}.{m_name}"
                    fn_id = f"{rel_path}::{qual}"
                    is_sig = member.type in {"method_signature", "abstract_method_signature"}
                    m_body = member.child_by_field_name("body")
                    cc = _compute_complexity(m_body) if m_body is not None else 1
                    m_node = SymbolNode(
                        id=fn_id,
                        kind=NodeKind.FUNCTION,
                        name=qual,
                        file_path=rel_path,
                        start_line=member.start_point[0] + 1,
                        end_line=max(member.start_point[0] + 1, member.end_point[0] + 1),
                        complexity=cc,
                        is_test=is_test_file,
                        is_entrypoint=False,
                        docstring=_leading_comment_for(member, src_bytes),
                        language=language_name,
                    )
                    _register_symbol(m_node, parent_id=cls_id, is_overload=is_sig)
                    symbol_map[qual] = fn_id
                    if m_body is not None and not is_sig:
                        scope_ast_nodes.append((fn_id, cls_name, m_body))

                elif member.type in {"field_definition", "public_field_definition"}:
                    val = _unwrap_expression(member.child_by_field_name("value"))
                    if val is not None and val.type in {
                        "arrow_function",
                        "function_expression",
                        "generator_function",
                    }:
                        m_name_node = member.child_by_field_name("name")
                        m_name = _node_text(m_name_node, src_bytes).strip()
                        if not m_name:
                            continue
                        qual = f"{cls_name}.{m_name}"
                        fn_id = f"{rel_path}::{qual}"
                        m_body = val.child_by_field_name("body") or val
                        m_node = SymbolNode(
                            id=fn_id,
                            kind=NodeKind.FUNCTION,
                            name=qual,
                            file_path=rel_path,
                            start_line=member.start_point[0] + 1,
                            end_line=max(member.start_point[0] + 1, member.end_point[0] + 1),
                            complexity=_compute_complexity(m_body),
                            is_test=is_test_file,
                            is_entrypoint=False,
                            docstring=_leading_comment_for(member, src_bytes),
                            language=language_name,
                        )
                        _register_symbol(m_node, parent_id=cls_id, is_overload=False)
                        symbol_map[qual] = fn_id
                        scope_ast_nodes.append((fn_id, cls_name, m_body))

        def _extract_function_decl(decl: Node, outer_doc: str = "", exported: bool = False) -> None:
            name_node = decl.child_by_field_name("name")
            fn_name = _node_text(name_node, src_bytes).strip() or "default"
            fn_id = f"{rel_path}::{fn_name}"
            is_sig = decl.type == "function_signature"
            body = decl.child_by_field_name("body")
            cc = _compute_complexity(body) if body is not None else 1
            is_fn_entry = is_entry_file and (exported or fn_name in {"main", "default"})
            fn_node = SymbolNode(
                id=fn_id,
                kind=NodeKind.FUNCTION,
                name=fn_name,
                file_path=rel_path,
                start_line=decl.start_point[0] + 1,
                end_line=max(decl.start_point[0] + 1, decl.end_point[0] + 1),
                complexity=cc,
                is_test=is_test_file,
                is_entrypoint=is_fn_entry,
                docstring=outer_doc or _leading_comment_for(decl, src_bytes),
                language=language_name,
            )
            _register_symbol(fn_node, parent_id=rel_path, is_overload=is_sig)
            symbol_map[fn_name] = fn_id
            if body is not None and not is_sig:
                scope_ast_nodes.append((fn_id, None, body))

        def _extract_var_decl(var_decl: Node, outer_doc: str = "", exported: bool = False) -> None:
            doc = outer_doc or _leading_comment_for(var_decl, src_bytes)
            for child in var_decl.children:
                if child.type != "variable_declarator":
                    continue
                name_node = child.child_by_field_name("name")
                val_node = _unwrap_expression(child.child_by_field_name("value"))
                if val_node is None:
                    continue

                if val_node.type in {"arrow_function", "function_expression", "generator_function"}:
                    if name_node is None or name_node.type != "identifier":
                        continue
                    fn_name = _node_text(name_node, src_bytes).strip()
                    if not fn_name:
                        continue
                    fn_id = f"{rel_path}::{fn_name}"
                    body = val_node.child_by_field_name("body") or val_node
                    is_fn_entry = is_entry_file and (exported or fn_name == "main")
                    fn_node = SymbolNode(
                        id=fn_id,
                        kind=NodeKind.FUNCTION,
                        name=fn_name,
                        file_path=rel_path,
                        start_line=var_decl.start_point[0] + 1,
                        end_line=max(var_decl.start_point[0] + 1, child.end_point[0] + 1),
                        complexity=_compute_complexity(body),
                        is_test=is_test_file,
                        is_entrypoint=is_fn_entry,
                        docstring=doc,
                        language=language_name,
                    )
                    _register_symbol(fn_node, parent_id=rel_path, is_overload=False)
                    symbol_map[fn_name] = fn_id
                    scope_ast_nodes.append((fn_id, None, body))
                elif (
                    val_node.type == "call_expression"
                    and _node_text(val_node.child_by_field_name("function"), src_bytes)
                    == "require"
                ):
                    req_spec = self._extract_first_string_arg(val_node, src_bytes)
                    if req_spec:
                        rec = self._build_require_record(
                            name_node, req_spec, val_node.start_point[0] + 1, src_bytes
                        )
                        imports.append(rec)

        def _visit_top_stmt(stmt: Node, outer_doc: str = "", exported: bool = False) -> None:
            t = stmt.type
            if t == "import_statement":
                rec = self._parse_import_statement(stmt, src_bytes)
                if rec is not None:
                    imports.append(rec)
                return

            if t == "export_statement":
                doc = _leading_comment_for(stmt, src_bytes)
                source_node = stmt.child_by_field_name("source")
                if source_node is not None:
                    rec = self._parse_reexport_statement(stmt, src_bytes)
                    if rec is not None:
                        imports.append(rec)
                    return
                decl = stmt.child_by_field_name("declaration")
                if decl is not None:
                    _visit_top_stmt(decl, outer_doc=doc, exported=True)
                    return
                for child in stmt.named_children:
                    if child.type in {
                        "class_declaration",
                        "abstract_class_declaration",
                        "interface_declaration",
                        "enum_declaration",
                        "type_alias_declaration",
                        "function_declaration",
                        "generator_function_declaration",
                        "function_signature",
                        "lexical_declaration",
                        "variable_declaration",
                    }:
                        _visit_top_stmt(child, outer_doc=doc, exported=True)
                return

            if t in {
                "class_declaration",
                "abstract_class_declaration",
                "interface_declaration",
                "enum_declaration",
            }:
                _extract_class_like(stmt, outer_doc=outer_doc)
                return

            if t == "type_alias_declaration":
                val = stmt.child_by_field_name("value")
                if val is not None and val.type in {
                    "object_type",
                    "intersection_type",
                    "union_type",
                }:
                    _extract_class_like(stmt, outer_doc=outer_doc)
                return

            if t in {
                "function_declaration",
                "generator_function_declaration",
                "function_signature",
            }:
                _extract_function_decl(stmt, outer_doc=outer_doc, exported=exported)
                return

            if t in {"lexical_declaration", "variable_declaration"}:
                _extract_var_decl(stmt, outer_doc=outer_doc, exported=exported)
                return

            if t == "ambient_declaration":
                for child in stmt.named_children:
                    _visit_top_stmt(child, outer_doc=outer_doc, exported=exported)
                return

        for top_stmt in root_node.children:
            _visit_top_stmt(top_stmt)

        # Also collect dynamic import() / standalone require() calls anywhere in the file
        self._collect_inline_require_and_dynamic_imports(root_node, src_bytes, imports)

        # Module top-level scope for call extraction (skips nested defs visited separately)
        scope_ast_nodes.insert(0, (rel_path, None, root_node))

        nodes = [entry[0] for entry in node_entries.values()]
        edges = [
            DependencyEdge(
                source_id=parent_id,
                target_id=node.id,
                kind=EdgeKind.CONTAINS,
                source_line=node.start_line,
                snippet=trim_snippet(lines, node.start_line),
            )
            for node, _is_ov, parent_id in node_entries.values()
            if parent_id
        ]

        return (
            _ParsedJsFile(
                rel_path=rel_path,
                language=language_name,
                src_bytes=src_bytes,
                lines=lines,
                root_node=root_node,
                nodes=nodes,
                edges=edges,
                symbol_map=symbol_map,
                imports=imports,
                heritage=heritage,
                scope_ast_nodes=scope_ast_nodes,
            ),
            parse_err,
        )

    @staticmethod
    def _has_test_runner_calls(root_node: Node, src_bytes: bytes) -> bool:
        for child in root_node.children:
            if child.type == "expression_statement":
                expr = child.named_children[0] if child.named_children else None
                if expr is not None and expr.type == "call_expression":
                    fn_node = expr.child_by_field_name("function")
                    fn_name = _node_text(fn_node, src_bytes).split(".", 1)[0]
                    if fn_name in _TEST_RUNNER_CALLS:
                        return True
        return False

    @staticmethod
    def _has_route_calls(root_node: Node, src_bytes: bytes) -> bool:
        stack = [root_node]
        while stack:
            cur = stack.pop()
            if cur.type == "call_expression":
                fn = cur.child_by_field_name("function")
                if fn is not None and fn.type == "member_expression":
                    obj = _node_text(fn.child_by_field_name("object"), src_bytes).lower()
                    prop = _node_text(fn.child_by_field_name("property"), src_bytes).lower()
                    if obj in {"app", "router", "server", "fastify"} and prop in _ROUTE_METHODS:
                        return True
            stack.extend(cur.children)
        return False

    @staticmethod
    def _extract_heritage_names(heritage_node: Node, src_bytes: bytes) -> list[str]:
        names: list[str] = []
        stack = [heritage_node]
        while stack:
            cur = stack.pop()
            if cur.type in {"identifier", "type_identifier"}:
                names.append(_node_text(cur, src_bytes).strip())
            elif cur.type == "member_expression":
                prop = cur.child_by_field_name("property")
                if prop is not None:
                    names.append(_node_text(prop, src_bytes).strip())
            elif cur.type == "nested_type_identifier":
                parts = _node_text(cur, src_bytes).strip().split(".")
                if parts:
                    names.append(parts[-1])
            elif cur.type not in {"type_arguments"}:
                stack.extend(reversed(cur.children))
        return [n for n in names if n]

    @staticmethod
    def _extract_first_string_arg(call_node: Node, src_bytes: bytes) -> str | None:
        args = call_node.child_by_field_name("arguments")
        if args is None:
            return None
        for child in args.named_children:
            if child.type == "string":
                return _strip_string_quotes(_node_text(child, src_bytes))
            break
        return None

    @staticmethod
    def _build_require_record(
        target_node: Node | None,
        specifier: str,
        lineno: int,
        src_bytes: bytes,
    ) -> _JsImportRecord:
        if target_node is None:
            return _JsImportRecord(specifier=specifier, lineno=lineno, side_effect_only=True)
        if target_node.type == "identifier":
            return _JsImportRecord(
                specifier=specifier,
                lineno=lineno,
                default_alias=_node_text(target_node, src_bytes).strip(),
            )
        if target_node.type == "object_pattern":
            named: list[tuple[str, str]] = []
            for child in target_node.named_children:
                if child.type == "shorthand_property_identifier_pattern":
                    ident = _node_text(child, src_bytes).strip()
                    if ident:
                        named.append((ident, ident))
                elif child.type == "pair_pattern":
                    key = _node_text(child.child_by_field_name("key"), src_bytes).strip()
                    val = _node_text(child.child_by_field_name("value"), src_bytes).strip()
                    if key and val:
                        named.append((key, val))
            return _JsImportRecord(specifier=specifier, lineno=lineno, named_aliases=named)
        return _JsImportRecord(specifier=specifier, lineno=lineno, side_effect_only=True)

    @staticmethod
    def _parse_import_statement(stmt: Node, src_bytes: bytes) -> _JsImportRecord | None:
        source_node = stmt.child_by_field_name("source")
        if source_node is None:
            return None
        spec = _strip_string_quotes(_node_text(source_node, src_bytes))
        if not spec:
            return None
        lineno = stmt.start_point[0] + 1
        rec = _JsImportRecord(specifier=spec, lineno=lineno)

        clause = None
        for child in stmt.named_children:
            if child.type == "import_clause":
                clause = child
                break
        if clause is None:
            rec.side_effect_only = True
            return rec

        for child in clause.named_children:
            if child.type == "identifier":
                rec.default_alias = _node_text(child, src_bytes).strip()
            elif child.type == "namespace_import":
                for sub in child.named_children:
                    if sub.type == "identifier":
                        rec.namespace_alias = _node_text(sub, src_bytes).strip()
            elif child.type == "named_imports":
                for spec_node in child.named_children:
                    if spec_node.type != "import_specifier":
                        continue
                    orig = _node_text(spec_node.child_by_field_name("name"), src_bytes).strip()
                    alias_node = spec_node.child_by_field_name("alias")
                    alias = (
                        _node_text(alias_node, src_bytes).strip()
                        if alias_node is not None
                        else orig
                    )
                    if orig and alias:
                        rec.named_aliases.append((orig, alias))
        return rec

    @staticmethod
    def _parse_reexport_statement(stmt: Node, src_bytes: bytes) -> _JsImportRecord | None:
        source_node = stmt.child_by_field_name("source")
        if source_node is None:
            return None
        spec = _strip_string_quotes(_node_text(source_node, src_bytes))
        if not spec:
            return None
        lineno = stmt.start_point[0] + 1
        named: list[tuple[str, str]] = []
        for child in stmt.named_children:
            if child.type == "export_clause":
                for spec_node in child.named_children:
                    if spec_node.type == "export_specifier":
                        orig = _node_text(spec_node.child_by_field_name("name"), src_bytes).strip()
                        alias_node = spec_node.child_by_field_name("alias")
                        alias = (
                            _node_text(alias_node, src_bytes).strip()
                            if alias_node is not None
                            else orig
                        )
                        if orig:
                            named.append((orig, alias or orig))
        return _JsImportRecord(
            specifier=spec,
            lineno=lineno,
            named_aliases=named,
            side_effect_only=not bool(named),
        )

    def _collect_inline_require_and_dynamic_imports(
        self,
        root_node: Node,
        src_bytes: bytes,
        imports: list[_JsImportRecord],
    ) -> None:
        recorded: set[tuple[str, int]] = {(r.specifier, r.lineno) for r in imports}
        stack = [root_node]
        while stack:
            cur = stack.pop()
            if cur.type == "call_expression":
                fn = cur.child_by_field_name("function")
                fn_text = _node_text(fn, src_bytes).strip()
                if fn is not None and (fn.type == "import" or fn_text in {"require", "import"}):
                    spec = self._extract_first_string_arg(cur, src_bytes)
                    lineno = cur.start_point[0] + 1
                    if spec and (spec, lineno) not in recorded:
                        recorded.add((spec, lineno))
                        imports.append(
                            _JsImportRecord(
                                specifier=spec,
                                lineno=lineno,
                                side_effect_only=True,
                            )
                        )
            stack.extend(cur.children)

    @staticmethod
    def _resolve_module_specifier(
        from_file: str,
        specifier: str,
        known_files: set[str],
        base_url: str,
        path_aliases: dict[str, list[str]],
    ) -> str | None:
        if not specifier:
            return None

        candidates_raw: list[str] = []
        if specifier.startswith(("./", "../")):
            from_dir = posixpath.dirname(from_file)
            raw_joined = posixpath.join(from_dir, specifier) if from_dir else specifier
            joined = posixpath.normpath(raw_joined)
            candidates_raw.append(joined.lstrip("./"))
        else:
            # Check tsconfig/jsconfig aliases
            for pat, targets in path_aliases.items():
                if "*" in pat:
                    prefix, suffix = pat.split("*", 1)
                    if specifier.startswith(prefix) and specifier.endswith(suffix):
                        end_idx = len(specifier) - len(suffix) if suffix else None
                        mid = specifier[len(prefix) : end_idx]
                        for tgt in targets:
                            mapped = tgt.replace("*", mid)
                            if base_url:
                                mapped = posixpath.join(base_url, mapped)
                            candidates_raw.append(posixpath.normpath(mapped).lstrip("./"))
                elif specifier == pat:
                    for tgt in targets:
                        mapped = posixpath.join(base_url, tgt) if base_url else tgt
                        candidates_raw.append(posixpath.normpath(mapped).lstrip("./"))
            if base_url:
                base_joined = posixpath.join(base_url, specifier)
                candidates_raw.append(posixpath.normpath(base_joined).lstrip("./"))

        for cand in candidates_raw:
            if not cand or cand.startswith(".."):
                continue
            if cand in known_files:
                return cand
            # TS ESM convention: `import './foo.js'` -> `foo.ts` / `foo.tsx`
            for js_ext in (".js", ".jsx", ".mjs", ".cjs"):
                if cand.endswith(js_ext):
                    stem = cand[: -len(js_ext)]
                    for ts_ext in (".ts", ".tsx", ".js", ".jsx"):
                        if f"{stem}{ts_ext}" in known_files:
                            return f"{stem}{ts_ext}"
            for ext in _PROBE_EXTENSIONS:
                if f"{cand}{ext}" in known_files:
                    return f"{cand}{ext}"
            for ext in _PROBE_EXTENSIONS:
                if f"{cand}/index{ext}" in known_files:
                    return f"{cand}/index{ext}"
        return None

    def _resolve_imports_heritage_and_calls(
        self,
        *,
        pf: _ParsedJsFile,
        known_files: set[str],
        base_url: str,
        path_aliases: dict[str, list[str]],
        global_symbols: dict[str, dict[str, str]],
    ) -> None:
        # local identifier -> (target_file, optional_target_symbol_name)
        imported_bindings: dict[str, tuple[str, str | None]] = {}
        seen_edges: set[tuple[str, str, str, int]] = {
            (e.source_id, e.target_id, e.kind.value, e.source_line) for e in pf.edges
        }

        def _add_edge(source_id: str, target_id: str, kind: EdgeKind, lineno: int) -> None:
            key = (source_id, target_id, kind.value, lineno)
            if key in seen_edges:
                return
            seen_edges.add(key)
            pf.edges.append(
                DependencyEdge(
                    source_id=source_id,
                    target_id=target_id,
                    kind=kind,
                    source_line=lineno,
                    snippet=trim_snippet(pf.lines, lineno),
                )
            )

        for imp in pf.imports:
            target_file = self._resolve_module_specifier(
                pf.rel_path,
                imp.specifier,
                known_files,
                base_url,
                path_aliases,
            )
            if not target_file:
                continue

            target_syms = global_symbols.get(target_file, {})
            if imp.named_aliases:
                for orig_name, alias in imp.named_aliases:
                    sym_id = target_syms.get(orig_name)
                    _add_edge(pf.rel_path, sym_id or target_file, EdgeKind.IMPORTS, imp.lineno)
                    imported_bindings[alias] = (target_file, orig_name if sym_id else None)
            if imp.default_alias:
                sym_id = target_syms.get(imp.default_alias) or target_syms.get("default")
                _add_edge(pf.rel_path, sym_id or target_file, EdgeKind.IMPORTS, imp.lineno)
                bound_sym = (
                    imp.default_alias
                    if imp.default_alias in target_syms
                    else ("default" if "default" in target_syms else None)
                )
                imported_bindings[imp.default_alias] = (target_file, bound_sym)
            if imp.namespace_alias:
                _add_edge(pf.rel_path, target_file, EdgeKind.IMPORTS, imp.lineno)
                imported_bindings[imp.namespace_alias] = (target_file, None)
            if imp.side_effect_only or (
                not imp.named_aliases and not imp.default_alias and not imp.namespace_alias
            ):
                _add_edge(pf.rel_path, target_file, EdgeKind.IMPORTS, imp.lineno)

        for ref in pf.heritage:
            target_id = pf.symbol_map.get(ref.target_name)
            if not target_id:
                binding = imported_bindings.get(ref.target_name)
                if binding:
                    t_file, t_sym = binding
                    target_syms = global_symbols.get(t_file, {})
                    target_id = target_syms.get(t_sym or ref.target_name) or t_file
            if target_id and target_id != ref.class_id:
                _add_edge(ref.class_id, target_id, EdgeKind.CALLS, ref.lineno)

        for scope_id, current_class, ast_node in pf.scope_ast_nodes:
            is_file_root = scope_id == pf.rel_path
            self._walk_calls(
                pf=pf,
                node=ast_node,
                scope_id=scope_id,
                current_class=current_class,
                is_file_root=is_file_root,
                imported_bindings=imported_bindings,
                global_symbols=global_symbols,
                local_var_types={},
                add_edge=_add_edge,
            )

    def _walk_calls(
        self,
        *,
        pf: _ParsedJsFile,
        node: Node,
        scope_id: str,
        current_class: str | None,
        is_file_root: bool,
        imported_bindings: dict[str, tuple[str, str | None]],
        global_symbols: dict[str, dict[str, str]],
        local_var_types: dict[str, tuple[str, str]],
        add_edge,
    ) -> None:
        for child in node.children:
            if child.type in _NESTED_SCOPE_NODES:
                continue
            if is_file_root and child.type in {
                "interface_declaration",
                "enum_declaration",
                "type_alias_declaration",
            }:
                continue

            if child.type == "variable_declarator":
                name_node = child.child_by_field_name("name")
                val_node = _unwrap_expression(child.child_by_field_name("value"))
                if (
                    name_node is not None
                    and name_node.type == "identifier"
                    and val_node is not None
                    and val_node.type == "new_expression"
                ):
                    ctor = val_node.child_by_field_name("constructor")
                    inferred = self._resolve_class_ref(
                        pf, ctor, imported_bindings, global_symbols
                    )
                    if inferred:
                        local_var_types[_node_text(name_node, pf.src_bytes).strip()] = inferred

            elif child.type == "call_expression":
                fn_expr = child.child_by_field_name("function")
                target_id = self._resolve_call_target(
                    pf=pf,
                    expr=fn_expr,
                    current_class=current_class,
                    imported_bindings=imported_bindings,
                    global_symbols=global_symbols,
                    local_var_types=local_var_types,
                )
                if target_id and target_id != scope_id:
                    add_edge(scope_id, target_id, EdgeKind.CALLS, child.start_point[0] + 1)

            elif child.type == "new_expression":
                ctor = child.child_by_field_name("constructor")
                cls_ref = self._resolve_class_ref(pf, ctor, imported_bindings, global_symbols)
                if cls_ref:
                    cls_file, cls_name = cls_ref
                    cls_id = global_symbols.get(cls_file, {}).get(cls_name)
                    if cls_id and cls_id != scope_id:
                        add_edge(scope_id, cls_id, EdgeKind.CALLS, child.start_point[0] + 1)

            self._walk_calls(
                pf=pf,
                node=child,
                scope_id=scope_id,
                current_class=current_class,
                is_file_root=is_file_root,
                imported_bindings=imported_bindings,
                global_symbols=global_symbols,
                local_var_types=local_var_types,
                add_edge=add_edge,
            )

    @staticmethod
    def _resolve_class_ref(
        pf: _ParsedJsFile,
        expr: Node | None,
        imported_bindings: dict[str, tuple[str, str | None]],
        global_symbols: dict[str, dict[str, str]],
    ) -> tuple[str, str] | None:
        if expr is None:
            return None
        if expr.type == "identifier":
            name = _node_text(expr, pf.src_bytes).strip()
            if name in pf.symbol_map and "." not in name:
                return (pf.rel_path, name)
            binding = imported_bindings.get(name)
            if binding and binding[1]:
                return (binding[0], binding[1])
        elif expr.type == "member_expression":
            obj = expr.child_by_field_name("object")
            prop = expr.child_by_field_name("property")
            if obj is not None and obj.type == "identifier" and prop is not None:
                binding = imported_bindings.get(_node_text(obj, pf.src_bytes).strip())
                prop_name = _node_text(prop, pf.src_bytes).strip()
                if binding and prop_name in global_symbols.get(binding[0], {}):
                    return (binding[0], prop_name)
        return None

    @staticmethod
    def _resolve_call_target(
        *,
        pf: _ParsedJsFile,
        expr: Node | None,
        current_class: str | None,
        imported_bindings: dict[str, tuple[str, str | None]],
        global_symbols: dict[str, dict[str, str]],
        local_var_types: dict[str, tuple[str, str]],
    ) -> str | None:
        if expr is None:
            return None

        if expr.type == "identifier":
            name = _node_text(expr, pf.src_bytes).strip()
            if name in pf.symbol_map:
                return pf.symbol_map[name]
            binding = imported_bindings.get(name)
            if binding:
                t_file, t_sym = binding
                if t_sym:
                    return global_symbols.get(t_file, {}).get(t_sym) or t_file
                return t_file
            return None

        if expr.type == "member_expression":
            obj_node = expr.child_by_field_name("object")
            prop_node = expr.child_by_field_name("property")
            if obj_node is None or prop_node is None:
                return None
            prop = _node_text(prop_node, pf.src_bytes).strip()

            if obj_node.type in {"this", "super"} and current_class:
                return pf.symbol_map.get(f"{current_class}.{prop}")

            if obj_node.type == "identifier":
                obj = _node_text(obj_node, pf.src_bytes).strip()
                if obj in pf.symbol_map:
                    return pf.symbol_map.get(f"{obj}.{prop}")
                if obj in local_var_types:
                    v_file, v_cls = local_var_types[obj]
                    method_id = global_symbols.get(v_file, {}).get(f"{v_cls}.{prop}")
                    if method_id:
                        return method_id
                binding = imported_bindings.get(obj)
                if binding:
                    t_file, t_sym = binding
                    target_syms = global_symbols.get(t_file, {})
                    if t_sym:
                        return target_syms.get(f"{t_sym}.{prop}") or target_syms.get(t_sym)
                    return target_syms.get(prop) or t_file
        return None
