"""Tree-sitter parser for Java (.java) repositories with package & overload resolution."""

from __future__ import annotations

import os
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import tree_sitter_java as ts_java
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

JAVA_EXTENSIONS: tuple[str, ...] = (".java",)

_ENTRYPOINT_ANNOTATIONS = frozenset(
    {
        "SpringBootApplication",
        "RestController",
        "Controller",
        "WebServlet",
        "RequestMapping",
        "GetMapping",
        "PostMapping",
        "PutMapping",
        "DeleteMapping",
        "PatchMapping",
        "Path",
        "Scheduled",
        "Command",
    }
)
_TEST_ANNOTATIONS = frozenset(
    {
        "Test",
        "ParameterizedTest",
        "RepeatedTest",
        "BeforeEach",
        "AfterEach",
        "BeforeAll",
        "AfterAll",
    }
)

_COMPLEXITY_NODES = frozenset(
    {
        "if_statement",
        "for_statement",
        "enhanced_for_statement",
        "while_statement",
        "do_statement",
        "catch_clause",
        "ternary_expression",
    }
)
_NESTED_TYPE_NODES = frozenset(
    {
        "class_declaration",
        "interface_declaration",
        "enum_declaration",
        "record_declaration",
        "annotation_type_declaration",
    }
)
_NESTED_SCOPE_NODES = _NESTED_TYPE_NODES | frozenset(
    {
        "lambda_expression",
        "method_declaration",
        "constructor_declaration",
        "compact_constructor_declaration",
    }
)

_ANNOTATION_RE = re.compile(r"@[A-Za-z_][A-Za-z0-9_.]*(?:\([^)]*\))?")
_JAVA_LANGUAGE: Language | None = None


def _get_java_language() -> Language:
    global _JAVA_LANGUAGE
    if _JAVA_LANGUAGE is None:
        _JAVA_LANGUAGE = Language(ts_java.language())
    return _JAVA_LANGUAGE


def _node_text(node: Node | None, src_bytes: bytes) -> str:
    if node is None:
        return ""
    return src_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _clean_javadoc(raw: str) -> str:
    text = raw.strip()
    if text.startswith("/**") and text.endswith("*/"):
        text = text[3:-2]
    elif text.startswith("/*") and text.endswith("*/"):
        text = text[2:-2]
    elif text.startswith("//"):
        return text.lstrip("/").strip()

    lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("*"):
            stripped = stripped[1:].strip()
        if stripped:
            lines.append(stripped)
    return "\n".join(lines)


def _leading_javadoc(node: Node, src_bytes: bytes) -> str:
    prev = node.prev_sibling
    if (
        prev is not None
        and prev.type in {"block_comment", "comment"}
        and node.start_point[0] - prev.end_point[0] <= 2
    ):
        return _clean_javadoc(_node_text(prev, src_bytes))
    return ""


def _is_test_path(rel_posix: str) -> bool:
    parts = rel_posix.split("/")
    filename = parts[-1]
    lower_parts = [p.lower() for p in parts[:-1]]
    if any(p in {"test", "tests"} for p in lower_parts):
        return True
    return (
        filename.endswith("Test.java")
        or filename.endswith("Tests.java")
        or (filename.startswith("Test") and filename.endswith(".java"))
    )


def _erase_type_text(raw: str) -> str:
    """Erase generic arguments, annotations, package prefixes, and whitespace from a Java type."""
    cleaned = _ANNOTATION_RE.sub("", raw)
    # Strip balanced `<...>` generic arguments
    out: list[str] = []
    depth = 0
    for ch in cleaned:
        if ch == "<":
            depth += 1
        elif ch == ">":
            if depth > 0:
                depth -= 1
        elif depth == 0:
            out.append(ch)
    no_generics = "".join(out)
    no_ws = "".join(no_generics.split())
    if no_ws.endswith("..."):
        no_ws = no_ws[:-3] + "[]"
    # Shorten qualified types like java.util.Map -> Map (preserving array brackets)
    brackets = ""
    while no_ws.endswith("[]"):
        brackets += "[]"
        no_ws = no_ws[:-2]
    if "." in no_ws:
        no_ws = no_ws.rsplit(".", 1)[-1]
    return f"{no_ws}{brackets}"


def _extract_param_types(params_node: Node | None, src_bytes: bytes) -> list[str]:
    if params_node is None:
        return []
    result: list[str] = []
    for child in params_node.named_children:
        if child.type == "formal_parameter":
            type_node = child.child_by_field_name("type")
            dims_node = child.child_by_field_name("dimensions")
            raw_type = _node_text(type_node, src_bytes)
            if dims_node is not None:
                raw_type += _node_text(dims_node, src_bytes)
            erased = _erase_type_text(raw_type)
            result.append(erased or "Object")
        elif child.type == "spread_parameter":
            type_parts = [
                _node_text(sub, src_bytes)
                for sub in child.named_children
                if sub.type
                not in {"modifiers", "variable_declarator", "annotation", "marker_annotation"}
            ]
            raw_type = " ".join(type_parts).strip()
            erased = _erase_type_text(raw_type)
            if not erased.endswith("[]"):
                erased += "[]"
            result.append(erased or "Object[]")
    return result


def _extract_modifiers_and_annotations(decl: Node, src_bytes: bytes) -> tuple[set[str], set[str]]:
    keywords: set[str] = set()
    annotations: set[str] = set()
    for child in decl.children:
        if child.type == "modifiers":
            for mod in child.children:
                if mod.type in {"marker_annotation", "annotation"}:
                    name_node = mod.child_by_field_name("name")
                    ann_name = _node_text(name_node, src_bytes).strip().rsplit(".", 1)[-1]
                    if ann_name:
                        annotations.add(ann_name)
                elif (mod.is_named is False and mod.type.isalpha()) or mod.type in {
                    "public",
                    "private",
                    "protected",
                    "static",
                    "final",
                    "abstract",
                }:
                    keywords.add(mod.type)
    return keywords, annotations


def _compute_complexity(node: Node | None) -> int:
    if node is None:
        return 1
    complexity = 1

    def _visit(cur: Node, is_root: bool = False) -> None:
        nonlocal complexity
        if not is_root and cur.type in _NESTED_SCOPE_NODES:
            return

        if cur.type in _COMPLEXITY_NODES:
            complexity += 1
        elif cur.type == "switch_label":
            txt = cur.children[0].type if cur.children else ""
            if txt != "default":
                complexity += 1
        elif cur.type == "binary_expression":
            op_node = cur.child_by_field_name("operator")
            if op_node is not None and op_node.type in {"&&", "||"}:
                complexity += 1

        for child in cur.children:
            _visit(child, is_root=False)

    _visit(node, is_root=True)
    return complexity


@dataclass(slots=True)
class _JavaImportRecord:
    path: str
    lineno: int
    is_wildcard: bool = False
    is_static: bool = False


@dataclass(slots=True)
class _JavaMethodRecord:
    class_qual: str
    class_id: str
    raw_name: str
    param_types: list[str]
    start_line: int
    end_line: int
    complexity: int
    is_test: bool
    is_entrypoint: bool
    is_constructor: bool
    docstring: str
    body_node: Node | None
    param_var_types: dict[str, str]
    final_id: str = ""
    final_qual: str = ""


@dataclass(slots=True)
class _JavaHeritageRef:
    class_id: str
    target_name: str
    lineno: int


@dataclass(slots=True)
class _ParsedJavaFile:
    rel_path: str
    package_name: str
    src_bytes: bytes
    lines: list[str]
    nodes: list[SymbolNode]
    edges: list[DependencyEdge]
    symbol_map: dict[str, str]
    top_types: list[tuple[str, str]]
    imports: list[_JavaImportRecord]
    heritage: list[_JavaHeritageRef]
    methods: list[_JavaMethodRecord]
    class_fields: dict[str, dict[str, str]]
    overload_groups: dict[tuple[str, str], list[_JavaMethodRecord]] = field(default_factory=dict)


class JavaParser(BaseParser):
    """Tree-sitter parser for Java repositories."""

    language: str = "java"
    extensions: tuple[str, ...] = JAVA_EXTENSIONS

    def parse_directory(self, root_path: Path, max_files: int = 1500) -> ParseResult:
        """Walk `root_path` safely and parse all `.java` files."""
        root = root_path.resolve()
        if not root.is_dir():
            raise ValueError(f"Path is not a directory: {root_path}")

        java_files = self._collect_files(root, max_files=max_files)
        return self.parse_files(root, java_files)

    def parse_files(self, root_path: Path, rel_paths: list[str]) -> ParseResult:
        """Parse an explicit list of normalized `.java` paths under `root_path`."""
        root = root_path.resolve()
        java_files = sorted(
            {p.replace("\\", "/").lstrip("./") for p in rel_paths if p.lower().endswith(".java")}
        )
        if not java_files:
            return ParseResult()

        parsed_files: list[_ParsedJavaFile] = []
        errors: list[ParseError] = []

        for rel_path in java_files:
            full_path = root / rel_path
            try:
                source = full_path.read_text(encoding="utf-8-sig", errors="replace")
            except OSError as exc:
                errors.append(ParseError(file_path=rel_path, error=str(exc)))
                continue

            pf, parse_err = self._parse_source(rel_path, source)
            if parse_err is not None:
                errors.append(parse_err)
            if pf is not None:
                parsed_files.append(pf)

        fqn_index: dict[str, tuple[str, str]] = {}
        pkg_types: dict[str, dict[str, tuple[str, str]]] = defaultdict(dict)
        global_symbols: dict[str, dict[str, str]] = {}
        overload_index: dict[tuple[str, str, str], list[_JavaMethodRecord]] = {}

        for pf in parsed_files:
            global_symbols[pf.rel_path] = pf.symbol_map
            for type_name, type_id in pf.top_types:
                fqn = f"{pf.package_name}.{type_name}" if pf.package_name else type_name
                fqn_index[fqn] = (pf.rel_path, type_id)
                pkg_types[pf.package_name][type_name] = (pf.rel_path, type_id)
            for (cls_qual, raw_name), recs in pf.overload_groups.items():
                overload_index[(pf.rel_path, cls_qual, raw_name)] = recs

        all_nodes: list[SymbolNode] = []
        all_edges: list[DependencyEdge] = []

        for pf in parsed_files:
            self._resolve_imports_heritage_and_calls(
                pf=pf,
                fqn_index=fqn_index,
                pkg_types=pkg_types,
                global_symbols=global_symbols,
                overload_index=overload_index,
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
        """Parse a single Java source string."""
        rel_path = file_path.replace("\\", "/").lstrip("./")
        pf, parse_err = self._parse_source(rel_path, source)
        errors = [parse_err] if parse_err is not None else []
        if pf is None:
            return ParseResult(errors=errors)

        fqn_index: dict[str, tuple[str, str]] = {}
        pkg_types: dict[str, dict[str, tuple[str, str]]] = defaultdict(dict)
        for type_name, type_id in pf.top_types:
            fqn = f"{pf.package_name}.{type_name}" if pf.package_name else type_name
            fqn_index[fqn] = (pf.rel_path, type_id)
            pkg_types[pf.package_name][type_name] = (pf.rel_path, type_id)

        overload_index = {
            (pf.rel_path, cls_qual, raw_name): recs
            for (cls_qual, raw_name), recs in pf.overload_groups.items()
        }
        self._resolve_imports_heritage_and_calls(
            pf=pf,
            fqn_index=fqn_index,
            pkg_types=pkg_types,
            global_symbols={pf.rel_path: pf.symbol_map},
            overload_index=overload_index,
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
                elif entry.is_file(follow_symlinks=False) and name.lower().endswith(".java"):
                    rel = Path(entry.path).relative_to(root).as_posix()
                    collected.append(rel)
                    if len(collected) > max_files:
                        raise ValueError(
                            f"Repository exceeds maximum Java file limit ({max_files})."
                        )

        _walk(root)
        collected.sort()
        return collected

    def _parse_source(
        self,
        rel_path: str,
        source: str,
    ) -> tuple[_ParsedJavaFile | None, ParseError | None]:
        parser = Parser(_get_java_language())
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
        is_test_file = _is_test_path(rel_path)

        package_name = ""
        imports: list[_JavaImportRecord] = []
        heritage: list[_JavaHeritageRef] = []
        methods: list[_JavaMethodRecord] = []
        class_fields: dict[str, dict[str, str]] = {}
        symbol_map: dict[str, str] = {}
        top_types: list[tuple[str, str]] = []

        node_entries: dict[str, tuple[SymbolNode, str]] = {}

        file_doc = ""
        for child in root_node.children:
            if child.type in {"block_comment", "comment"}:
                file_doc = _clean_javadoc(_node_text(child, src_bytes))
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
            is_entrypoint=False,
            docstring=file_doc,
            language="java",
        )
        node_entries[rel_path] = (file_node, "")

        def _extract_type_decl(decl: Node, parent_id: str, prefix: str | None) -> None:
            name_node = decl.child_by_field_name("name")
            raw_name = _node_text(name_node, src_bytes).strip()
            if not raw_name:
                return
            cls_qual = f"{prefix}.{raw_name}" if prefix else raw_name
            cls_id = f"{rel_path}::{cls_qual}"

            _kw, annotations = _extract_modifiers_and_annotations(decl, src_bytes)
            cls_is_entry = bool(annotations & _ENTRYPOINT_ANNOTATIONS)
            cls_is_test = is_test_file or bool(annotations & _TEST_ANNOTATIONS)
            if cls_is_entry:
                file_node.is_entrypoint = True
            if cls_is_test:
                file_node.is_test = True

            cls_node = SymbolNode(
                id=cls_id,
                kind=NodeKind.CLASS,
                name=cls_qual,
                file_path=rel_path,
                start_line=decl.start_point[0] + 1,
                end_line=max(decl.start_point[0] + 1, decl.end_point[0] + 1),
                complexity=1,
                is_test=cls_is_test,
                is_entrypoint=cls_is_entry,
                docstring=_leading_javadoc(decl, src_bytes),
                language="java",
            )
            node_entries[cls_id] = (cls_node, parent_id)
            symbol_map[cls_qual] = cls_id
            if prefix is None:
                top_types.append((cls_qual, cls_id))

            # Heritage (`extends` / `implements` / `permits`)
            for child in decl.children:
                if child.type in {"superclass", "super_interfaces", "extends_interfaces"}:
                    for ref_name in self._extract_heritage_type_names(child, src_bytes):
                        heritage.append(
                            _JavaHeritageRef(
                                class_id=cls_id,
                                target_name=ref_name,
                                lineno=child.start_point[0] + 1,
                            )
                        )

            fields_map: dict[str, str] = {}
            class_fields[cls_qual] = fields_map

            # Record header parameters act as fields too
            if decl.type == "record_declaration":
                rec_params = decl.child_by_field_name("parameters")
                if rec_params is not None:
                    for fp in rec_params.named_children:
                        if fp.type == "formal_parameter":
                            t_txt = _erase_type_text(
                                _node_text(fp.child_by_field_name("type"), src_bytes)
                            )
                            n_txt = _node_text(fp.child_by_field_name("name"), src_bytes).strip()
                            if t_txt and n_txt:
                                fields_map[n_txt] = t_txt

            body = decl.child_by_field_name("body")
            if body is None:
                return

            for member in body.named_children:
                if member.type in _NESTED_TYPE_NODES:
                    _extract_type_decl(member, parent_id=cls_id, prefix=cls_qual)
                elif member.type == "field_declaration":
                    f_type = _erase_type_text(
                        _node_text(member.child_by_field_name("type"), src_bytes)
                    )
                    for sub in member.named_children:
                        if sub.type == "variable_declarator":
                            f_name = _node_text(sub.child_by_field_name("name"), src_bytes).strip()
                            if f_type and f_name:
                                fields_map[f_name] = f_type
                elif member.type in {
                    "method_declaration",
                    "constructor_declaration",
                    "compact_constructor_declaration",
                }:
                    m_name_node = member.child_by_field_name("name")
                    m_name = _node_text(m_name_node, src_bytes).strip() or raw_name
                    is_ctor = member.type in {
                        "constructor_declaration",
                        "compact_constructor_declaration",
                    }
                    params_node = member.child_by_field_name("parameters")
                    param_types = _extract_param_types(params_node, src_bytes)
                    param_var_types = self._extract_param_var_types(params_node, src_bytes)
                    m_kw, m_anns = _extract_modifiers_and_annotations(member, src_bytes)
                    m_is_test = cls_is_test or bool(m_anns & _TEST_ANNOTATIONS)
                    m_is_main = m_name == "main" and "static" in m_kw
                    m_is_entry = m_is_main or bool(m_anns & _ENTRYPOINT_ANNOTATIONS)
                    if m_is_entry:
                        cls_node.is_entrypoint = True
                        file_node.is_entrypoint = True
                    if m_is_test:
                        file_node.is_test = True

                    m_body = member.child_by_field_name("body")
                    methods.append(
                        _JavaMethodRecord(
                            class_qual=cls_qual,
                            class_id=cls_id,
                            raw_name=m_name,
                            param_types=param_types,
                            start_line=member.start_point[0] + 1,
                            end_line=max(member.start_point[0] + 1, member.end_point[0] + 1),
                            complexity=_compute_complexity(m_body),
                            is_test=m_is_test,
                            is_entrypoint=m_is_entry,
                            is_constructor=is_ctor,
                            docstring=_leading_javadoc(member, src_bytes),
                            body_node=m_body,
                            param_var_types=param_var_types,
                        )
                    )

        for top in root_node.named_children:
            if top.type == "package_declaration":
                for sub in top.named_children:
                    if sub.type in {"scoped_identifier", "identifier"}:
                        package_name = _node_text(sub, src_bytes).strip()
                        break
            elif top.type == "import_declaration":
                rec = self._parse_import_decl(top, src_bytes)
                if rec is not None:
                    imports.append(rec)
            elif top.type in _NESTED_TYPE_NODES:
                _extract_type_decl(top, parent_id=rel_path, prefix=None)

        # Assign deterministic unique node IDs (handling method & constructor overloads cleanly)
        overload_groups: dict[tuple[str, str], list[_JavaMethodRecord]] = defaultdict(list)
        for rec in methods:
            overload_groups[(rec.class_qual, rec.raw_name)].append(rec)

        for (cls_qual, raw_name), group in overload_groups.items():
            is_overloaded = len(group) > 1
            for rec in group:
                if is_overloaded:
                    sig = ",".join(rec.param_types)
                    qual = f"{cls_qual}.{raw_name}({sig})"
                else:
                    qual = f"{cls_qual}.{raw_name}"

                candidate_id = f"{rel_path}::{qual}"
                if candidate_id in node_entries:
                    qual = f"{qual}#L{rec.start_line}"
                    candidate_id = f"{rel_path}::{qual}"

                rec.final_qual = qual
                rec.final_id = candidate_id
                m_node = SymbolNode(
                    id=candidate_id,
                    kind=NodeKind.FUNCTION,
                    name=qual,
                    file_path=rel_path,
                    start_line=rec.start_line,
                    end_line=rec.end_line,
                    complexity=rec.complexity,
                    is_test=rec.is_test,
                    is_entrypoint=rec.is_entrypoint,
                    docstring=rec.docstring,
                    language="java",
                )
                node_entries[candidate_id] = (m_node, rec.class_id)
                symbol_map[qual] = candidate_id
                symbol_map.setdefault(f"{cls_qual}.{raw_name}", candidate_id)

        nodes = [entry[0] for entry in node_entries.values()]
        edges = [
            DependencyEdge(
                source_id=parent_id,
                target_id=node.id,
                kind=EdgeKind.CONTAINS,
                source_line=node.start_line,
                snippet=trim_snippet(lines, node.start_line),
            )
            for node, parent_id in node_entries.values()
            if parent_id
        ]

        return (
            _ParsedJavaFile(
                rel_path=rel_path,
                package_name=package_name,
                src_bytes=src_bytes,
                lines=lines,
                nodes=nodes,
                edges=edges,
                symbol_map=symbol_map,
                top_types=top_types,
                imports=imports,
                heritage=heritage,
                methods=methods,
                class_fields=class_fields,
                overload_groups=dict(overload_groups),
            ),
            parse_err,
        )

    @staticmethod
    def _parse_import_decl(node: Node, src_bytes: bytes) -> _JavaImportRecord | None:
        is_static = any(c.type == "static" for c in node.children)
        is_wildcard = any(c.type == "asterisk" for c in node.children)
        path_text = ""
        for child in node.named_children:
            if child.type in {"scoped_identifier", "identifier"}:
                path_text = _node_text(child, src_bytes).strip()
                break
        if not path_text:
            return None
        return _JavaImportRecord(
            path=path_text,
            lineno=node.start_point[0] + 1,
            is_wildcard=is_wildcard,
            is_static=is_static,
        )

    @staticmethod
    def _extract_heritage_type_names(node: Node, src_bytes: bytes) -> list[str]:
        names: list[str] = []
        stack = [node]
        while stack:
            cur = stack.pop()
            if cur.type in {"type_identifier", "scoped_type_identifier"}:
                names.append(_node_text(cur, src_bytes).strip())
            elif cur.type != "type_arguments":
                stack.extend(reversed(cur.children))
        return [n for n in names if n]

    @staticmethod
    def _extract_param_var_types(params_node: Node | None, src_bytes: bytes) -> dict[str, str]:
        mapping: dict[str, str] = {}
        if params_node is None:
            return mapping
        for child in params_node.named_children:
            if child.type == "formal_parameter":
                t_txt = _erase_type_text(
                    _node_text(child.child_by_field_name("type"), src_bytes)
                )
                n_txt = _node_text(child.child_by_field_name("name"), src_bytes).strip()
                if t_txt and n_txt:
                    mapping[n_txt] = t_txt.rstrip("[]")
        return mapping

    def _resolve_imports_heritage_and_calls(
        self,
        *,
        pf: _ParsedJavaFile,
        fqn_index: dict[str, tuple[str, str]],
        pkg_types: dict[str, dict[str, tuple[str, str]]],
        global_symbols: dict[str, dict[str, str]],
        overload_index: dict[tuple[str, str, str], list[_JavaMethodRecord]],
    ) -> None:
        # simple type name -> (target_file, class_qual, target_symbol_id, import_line_or_None)
        type_bindings: dict[str, tuple[str, str, str, int | None]] = {}
        static_bindings: dict[str, tuple[str, str]] = {}
        seen_edges: set[tuple[str, str, str, int]] = {
            (e.source_id, e.target_id, e.kind.value, e.source_line) for e in pf.edges
        }
        emitted_implicit_imports: set[str] = set()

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

        # 1. Same-package implicit types (lazy IMPORTS emitted when referenced)
        for cls_name, (t_file, t_sym_id) in pkg_types.get(pf.package_name, {}).items():
            if t_file != pf.rel_path:
                type_bindings.setdefault(cls_name, (t_file, cls_name, t_sym_id, None))

        # 2. Explicit, wildcard, and static imports
        for imp in pf.imports:
            if imp.is_wildcard:
                pkg_map = pkg_types.get(imp.path, {})
                for cls_name, (t_file, t_sym_id) in pkg_map.items():
                    if t_file != pf.rel_path:
                        type_bindings[cls_name] = (t_file, cls_name, t_sym_id, imp.lineno)
                continue

            if imp.is_static and "." in imp.path:
                cls_fqn, member = imp.path.rsplit(".", 1)
                resolved = fqn_index.get(cls_fqn)
                if resolved:
                    t_file, t_cls_id = resolved
                    cls_qual = t_cls_id.split("::", 1)[-1]
                    t_sym = global_symbols.get(t_file, {}).get(f"{cls_qual}.{member}") or t_cls_id
                    _add_edge(pf.rel_path, t_sym, EdgeKind.IMPORTS, imp.lineno)
                    static_bindings[member] = (t_file, t_sym)
                continue

            resolved = fqn_index.get(imp.path)
            if resolved:
                t_file, t_sym_id = resolved
                simple = imp.path.rsplit(".", 1)[-1]
                cls_qual = t_sym_id.split("::", 1)[-1]
                _add_edge(pf.rel_path, t_sym_id, EdgeKind.IMPORTS, imp.lineno)
                type_bindings[simple] = (t_file, cls_qual, t_sym_id, None)

        def _ensure_implicit_import(type_name: str, lineno: int) -> tuple[str, str, str] | None:
            binding = type_bindings.get(type_name)
            if binding is None:
                return None
            t_file, cls_qual, t_sym_id, imp_line = binding
            if imp_line is not None and t_sym_id not in emitted_implicit_imports:
                emitted_implicit_imports.add(t_sym_id)
                _add_edge(pf.rel_path, t_sym_id, EdgeKind.IMPORTS, imp_line)
            return (t_file, cls_qual, t_sym_id)

        def _resolve_type_ref(raw_type: str, lineno: int) -> tuple[str, str, str] | None:
            erased = _erase_type_text(raw_type).rstrip("[]")
            if not erased:
                return None
            if erased in pf.symbol_map:
                return (pf.rel_path, erased, pf.symbol_map[erased])
            if "." in raw_type:
                fqn_clean = _erase_type_text(raw_type.split("<", 1)[0])
                # Try direct FQN lookup on raw dotted path without stripping package
                raw_no_gen = "".join(raw_type.split("<", 1)[0].split())
                if raw_no_gen in fqn_index:
                    tf, tsid = fqn_index[raw_no_gen]
                    return (tf, tsid.split("::", 1)[-1], tsid)
                erased = fqn_clean
            return _ensure_implicit_import(erased, lineno)

        # 3. Heritage (`extends` / `implements`)
        parent_types_by_class: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
        for ref in pf.heritage:
            resolved_type = _resolve_type_ref(ref.target_name, ref.lineno)
            if resolved_type:
                p_file, p_qual, tgt_id = resolved_type
                if tgt_id != ref.class_id:
                    _add_edge(ref.class_id, tgt_id, EdgeKind.CALLS, ref.lineno)
                    parent_types_by_class[ref.class_id].append((p_file, p_qual, tgt_id))

        # 4. Walk method and constructor bodies for calls & object creation
        for m_rec in pf.methods:
            if m_rec.body_node is None:
                continue
            local_vars: dict[str, str] = {}
            field_types = pf.class_fields.get(m_rec.class_qual, {})
            for f_name, f_type in field_types.items():
                local_vars[f_name] = f_type.rstrip("[]")
                _resolve_type_ref(f_type, m_rec.start_line)
            for p_name, p_type in m_rec.param_var_types.items():
                local_vars[p_name] = p_type
                _resolve_type_ref(p_type, m_rec.start_line)

            self._walk_java_calls(
                pf=pf,
                node=m_rec.body_node,
                scope_id=m_rec.final_id,
                current_class_qual=m_rec.class_qual,
                current_class_id=m_rec.class_id,
                parent_types_by_class=parent_types_by_class,
                local_vars=local_vars,
                static_bindings=static_bindings,
                resolve_type_ref=_resolve_type_ref,
                global_symbols=global_symbols,
                overload_index=overload_index,
                add_edge=_add_edge,
            )

    @staticmethod
    def _pick_method_target(
        target_file: str,
        cls_qual: str,
        method_name: str,
        arg_count: int | None,
        global_symbols: dict[str, dict[str, str]],
        overload_index: dict[tuple[str, str, str], list[_JavaMethodRecord]],
    ) -> str | None:
        recs = overload_index.get((target_file, cls_qual, method_name))
        if recs:
            if arg_count is not None:
                for rec in recs:
                    if len(rec.param_types) == arg_count:
                        return rec.final_id
            return recs[0].final_id
        return global_symbols.get(target_file, {}).get(f"{cls_qual}.{method_name}")

    def _walk_java_calls(
        self,
        *,
        pf: _ParsedJavaFile,
        node: Node,
        scope_id: str,
        current_class_qual: str,
        current_class_id: str,
        parent_types_by_class: dict[str, list[tuple[str, str, str]]],
        local_vars: dict[str, str],
        static_bindings: dict[str, tuple[str, str]],
        resolve_type_ref,
        global_symbols: dict[str, dict[str, str]],
        overload_index: dict[tuple[str, str, str], list[_JavaMethodRecord]],
        add_edge,
    ) -> None:
        for child in node.children:
            if child.type in _NESTED_TYPE_NODES:
                continue

            if child.type == "local_variable_declaration":
                t_raw = _node_text(child.child_by_field_name("type"), pf.src_bytes)
                t_erased = _erase_type_text(t_raw).rstrip("[]")
                if t_erased and t_erased != "var":
                    resolve_type_ref(t_raw, child.start_point[0] + 1)
                for sub in child.named_children:
                    if sub.type == "variable_declarator":
                        v_name = _node_text(sub.child_by_field_name("name"), pf.src_bytes).strip()
                        val_node = sub.child_by_field_name("value")
                        inferred_type = t_erased
                        if (
                            (not inferred_type or inferred_type == "var")
                            and val_node is not None
                            and val_node.type == "object_creation_expression"
                        ):
                            inferred_type = _erase_type_text(
                                _node_text(val_node.child_by_field_name("type"), pf.src_bytes)
                            )
                        if v_name and inferred_type and inferred_type != "var":
                            local_vars[v_name] = inferred_type

            elif child.type == "object_creation_expression":
                type_node = child.child_by_field_name("type")
                raw_type = _node_text(type_node, pf.src_bytes)
                lineno = child.start_point[0] + 1
                resolved = resolve_type_ref(raw_type, lineno)
                if resolved:
                    t_file, cls_qual, cls_id = resolved
                    if cls_id != scope_id:
                        add_edge(scope_id, cls_id, EdgeKind.CALLS, lineno)
                    args_node = child.child_by_field_name("arguments")
                    arg_count = len(args_node.named_children) if args_node is not None else 0
                    simple_cls = cls_qual.rsplit(".", 1)[-1]
                    ctor_id = self._pick_method_target(
                        t_file, cls_qual, simple_cls, arg_count, global_symbols, overload_index
                    )
                    if ctor_id and ctor_id != scope_id:
                        add_edge(scope_id, ctor_id, EdgeKind.CALLS, lineno)

            elif child.type == "method_invocation":
                lineno = child.start_point[0] + 1
                m_name = _node_text(child.child_by_field_name("name"), pf.src_bytes).strip()
                obj_node = child.child_by_field_name("object")
                args_node = child.child_by_field_name("arguments")
                arg_count = len(args_node.named_children) if args_node is not None else 0

                target_id: str | None = None
                if obj_node is None:
                    target_id = self._pick_method_target(
                        pf.rel_path,
                        current_class_qual,
                        m_name,
                        arg_count,
                        global_symbols,
                        overload_index,
                    )
                    if not target_id:
                        for p_file, p_qual, _p_id in parent_types_by_class.get(
                            current_class_id, ()
                        ):
                            target_id = self._pick_method_target(
                                p_file,
                                p_qual,
                                m_name,
                                arg_count,
                                global_symbols,
                                overload_index,
                            )
                            if target_id:
                                break
                    if not target_id and m_name in static_bindings:
                        target_id = static_bindings[m_name][1]
                else:
                    obj_text = _node_text(obj_node, pf.src_bytes).strip()
                    if obj_text in {"this", "super"}:
                        if obj_text == "this":
                            target_id = self._pick_method_target(
                                pf.rel_path,
                                current_class_qual,
                                m_name,
                                arg_count,
                                global_symbols,
                                overload_index,
                            )
                        if not target_id:
                            for p_file, p_qual, _p_id in parent_types_by_class.get(
                                current_class_id, ()
                            ):
                                target_id = self._pick_method_target(
                                    p_file,
                                    p_qual,
                                    m_name,
                                    arg_count,
                                    global_symbols,
                                    overload_index,
                                )
                                if target_id:
                                    break
                    elif obj_text in local_vars:
                        var_type = local_vars[obj_text]
                        resolved = resolve_type_ref(var_type, lineno)
                        if resolved:
                            t_file, cls_qual, cls_id = resolved
                            target_id = (
                                self._pick_method_target(
                                    t_file,
                                    cls_qual,
                                    m_name,
                                    arg_count,
                                    global_symbols,
                                    overload_index,
                                )
                                or cls_id
                            )
                    else:
                        # Static call `ClassName.method(...)` or chained `a.b().method(...)`
                        resolved = resolve_type_ref(obj_text, lineno)
                        if resolved:
                            t_file, cls_qual, cls_id = resolved
                            target_id = (
                                self._pick_method_target(
                                    t_file,
                                    cls_qual,
                                    m_name,
                                    arg_count,
                                    global_symbols,
                                    overload_index,
                                )
                                or cls_id
                            )

                if target_id and target_id != scope_id:
                    add_edge(scope_id, target_id, EdgeKind.CALLS, lineno)

            self._walk_java_calls(
                pf=pf,
                node=child,
                scope_id=scope_id,
                current_class_qual=current_class_qual,
                current_class_id=current_class_id,
                parent_types_by_class=parent_types_by_class,
                local_vars=local_vars,
                static_bindings=static_bindings,
                resolve_type_ref=resolve_type_ref,
                global_symbols=global_symbols,
                overload_index=overload_index,
                add_edge=add_edge,
            )
