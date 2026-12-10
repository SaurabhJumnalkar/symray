"""Tree-sitter parser for Go (.go) repositories with go.mod & receiver resolution."""

from __future__ import annotations

import os
import posixpath
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import tree_sitter_go as ts_go
from tree_sitter import Language, Node, Parser

from symray.core.models import (
    DependencyEdge,
    EdgeKind,
    NodeKind,
    ParseError,
    ParseResult,
    SymbolNode,
)
from symray.core.parser_base import IGNORED_DIRS, BaseParser, clean_doc_comment, trim_snippet

GO_EXTENSIONS: tuple[str, ...] = (".go",)

_COMPLEXITY_NODES = frozenset(
    {
        "if_statement",
        "for_statement",
        "expression_case",
        "type_case",
        "communication_case",
    }
)
_NESTED_SCOPE_NODES = frozenset(
    {
        "function_declaration",
        "method_declaration",
    }
)

_GO_LANGUAGE: Language | None = None


def _get_go_language() -> Language:
    global _GO_LANGUAGE
    if _GO_LANGUAGE is None:
        _GO_LANGUAGE = Language(ts_go.language())
    return _GO_LANGUAGE


def _node_text(node: Node | None, src_bytes: bytes) -> str:
    if node is None:
        return ""
    return src_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _strip_go_type_name(raw: str) -> str:
    """Normalize `*pkg.Server[T]` -> `Server` (preserving optional pkg prefix helper)."""
    cleaned = raw.strip().lstrip("*")
    if "[" in cleaned:
        cleaned = cleaned.split("[", 1)[0].strip()
    if "." in cleaned:
        cleaned = cleaned.rsplit(".", 1)[-1].strip()
    return cleaned


def _strip_go_qualified_type(raw: str) -> tuple[str, str]:
    """Return `(pkg_alias, type_name)` from a Go type expression like `*store.Repo[T]`."""
    cleaned = raw.strip().lstrip("*")
    if "[" in cleaned:
        cleaned = cleaned.split("[", 1)[0].strip()
    if "." in cleaned:
        pkg_alias, type_name = cleaned.rsplit(".", 1)
        return pkg_alias.strip(), type_name.strip()
    return "", cleaned


def _leading_go_doc(node: Node, src_bytes: bytes) -> str:
    """Collect contiguous leading `//` or `/* ... */` comments above `node`."""
    comments: list[Node] = []
    cur = node.prev_sibling
    expected_next_line = node.start_point[0]
    while cur is not None and cur.type == "comment":
        if expected_next_line - cur.end_point[0] > 1:
            break
        comments.append(cur)
        expected_next_line = cur.start_point[0]
        cur = cur.prev_sibling

    if not comments:
        return ""
    comments.reverse()
    parts: list[str] = []
    for c_node in comments:
        cleaned = clean_doc_comment(_node_text(c_node, src_bytes))
        if cleaned:
            parts.append(cleaned)
    return "\n".join(parts)


def _is_test_path(rel_posix: str) -> bool:
    return rel_posix.lower().endswith("_test.go")


def _is_go_test_fn(name: str) -> bool:
    return name.startswith(("Test", "Benchmark", "Example", "Fuzz"))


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
        elif cur.type == "binary_expression":
            op_node = cur.child_by_field_name("operator")
            if op_node is not None and op_node.type in {"&&", "||"}:
                complexity += 1
        for child in cur.children:
            _visit(child, is_root=False)

    _visit(node, is_root=True)
    return complexity


def _load_go_module_path(root: Path) -> str:
    """Read `module <path>` from `go.mod` if present at repository root."""
    go_mod = root / "go.mod"
    if not go_mod.is_file():
        return ""
    try:
        for line in go_mod.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            stripped = line.split("//", 1)[0].strip()
            if stripped.startswith("module "):
                parts = stripped.split()
                if len(parts) >= 2:
                    return parts[1].strip().strip('"').rstrip("/")
    except OSError:
        return ""
    return ""


@dataclass(slots=True)
class _GoImportRecord:
    path: str
    alias: str
    lineno: int


@dataclass(slots=True)
class _GoFuncRecord:
    raw_name: str
    qual_name: str
    recv_type: str
    recv_var: str
    parent_id: str
    start_line: int
    end_line: int
    complexity: int
    is_test: bool
    is_entrypoint: bool
    docstring: str
    body_node: Node | None
    param_types: dict[str, tuple[str, str]]
    final_id: str = ""


@dataclass(slots=True)
class _ParsedGoFile:
    rel_path: str
    pkg_dir: str
    package_name: str
    is_test_file: bool
    src_bytes: bytes
    lines: list[str]
    nodes: list[SymbolNode]
    edges: list[DependencyEdge]
    symbol_map: dict[str, str]
    struct_fields: dict[str, dict[str, tuple[str, str]]]
    imports: list[_GoImportRecord]
    functions: list[_GoFuncRecord] = field(default_factory=list)


class GoParser(BaseParser):
    """Tree-sitter parser for Go repositories."""

    language: str = "go"
    extensions: tuple[str, ...] = GO_EXTENSIONS

    def parse_directory(self, root_path: Path, max_files: int = 1500) -> ParseResult:
        """Walk `root_path` safely and parse all `.go` files."""
        root = root_path.resolve()
        if not root.is_dir():
            raise ValueError(f"Path is not a directory: {root_path}")
        go_files = self._collect_files(root, max_files=max_files)
        return self.parse_files(root, go_files)

    def parse_files(self, root_path: Path, rel_paths: list[str]) -> ParseResult:
        """Parse an explicit list of normalized `.go` paths under `root_path`."""
        root = root_path.resolve()
        go_files = sorted(
            {p.replace("\\", "/").lstrip("./") for p in rel_paths if p.lower().endswith(".go")}
        )
        if not go_files:
            return ParseResult()

        module_path = _load_go_module_path(root)
        parsed_files: list[_ParsedGoFile] = []
        errors: list[ParseError] = []

        for rel_path in go_files:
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

        dir_files: dict[str, list[_ParsedGoFile]] = defaultdict(list)
        pkg_symbols_by_dir: dict[str, dict[str, str]] = defaultdict(dict)
        pkg_name_by_dir: dict[str, str] = {}

        for pf in parsed_files:
            dir_files[pf.pkg_dir].append(pf)
            if pf.package_name:
                if not pf.is_test_file:
                    pkg_name_by_dir[pf.pkg_dir] = pf.package_name
                else:
                    pkg_name_by_dir.setdefault(pf.pkg_dir, pf.package_name)
            for sym_name, sym_id in pf.symbol_map.items():
                pkg_symbols_by_dir[pf.pkg_dir].setdefault(sym_name, sym_id)

        all_nodes: list[SymbolNode] = []
        all_edges: list[DependencyEdge] = []

        for pf in parsed_files:
            self._resolve_imports_and_calls(
                pf=pf,
                module_path=module_path,
                dir_files=dir_files,
                pkg_symbols_by_dir=pkg_symbols_by_dir,
                pkg_name_by_dir=pkg_name_by_dir,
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
        """Parse a single Go source string."""
        rel_path = file_path.replace("\\", "/").lstrip("./")
        pf, parse_err = self._parse_source(rel_path, source)
        errors = [parse_err] if parse_err is not None else []
        if pf is None:
            return ParseResult(errors=errors)

        dir_files = {pf.pkg_dir: [pf]}
        pkg_symbols_by_dir = {pf.pkg_dir: dict(pf.symbol_map)}
        pkg_name_by_dir = {pf.pkg_dir: pf.package_name} if pf.package_name else {}
        self._resolve_imports_and_calls(
            pf=pf,
            module_path="",
            dir_files=dir_files,
            pkg_symbols_by_dir=pkg_symbols_by_dir,
            pkg_name_by_dir=pkg_name_by_dir,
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
                    if name in IGNORED_DIRS or name.startswith(".") or name == "vendor":
                        continue
                    _walk(Path(entry.path))
                elif entry.is_file(follow_symlinks=False) and name.lower().endswith(".go"):
                    rel = Path(entry.path).relative_to(root).as_posix()
                    collected.append(rel)
                    if len(collected) > max_files:
                        raise ValueError(
                            f"Repository exceeds maximum Go file limit ({max_files})."
                        )

        _walk(root)
        collected.sort()
        return collected

    def _parse_source(
        self,
        rel_path: str,
        source: str,
    ) -> tuple[_ParsedGoFile | None, ParseError | None]:
        parser = Parser(_get_go_language())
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
        pkg_dir = rel_path.rsplit("/", 1)[0] if "/" in rel_path else "."

        package_name = ""
        imports: list[_GoImportRecord] = []
        struct_fields: dict[str, dict[str, tuple[str, str]]] = {}
        symbol_map: dict[str, str] = {}
        node_entries: dict[str, tuple[SymbolNode, str]] = {}
        functions: list[_GoFuncRecord] = []

        file_doc = ""
        for child in root_node.children:
            if child.type == "comment":
                file_doc = clean_doc_comment(_node_text(child, src_bytes))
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
            language="go",
        )
        node_entries[rel_path] = (file_node, "")

        # Pass 1: package, imports, and struct/interface type declarations
        for top in root_node.named_children:
            if top.type == "package_clause":
                for sub in top.named_children:
                    if sub.type == "package_identifier":
                        package_name = _node_text(sub, src_bytes).strip()
                        break
            elif top.type == "import_declaration":
                imports.extend(self._extract_imports(top, src_bytes))
            elif top.type == "type_declaration":
                decl_doc = _leading_go_doc(top, src_bytes)
                for spec in top.named_children:
                    if spec.type != "type_spec":
                        continue
                    name_node = spec.child_by_field_name("name")
                    type_node = spec.child_by_field_name("type")
                    t_name = _node_text(name_node, src_bytes).strip()
                    if not t_name or type_node is None:
                        continue
                    if type_node.type not in {"struct_type", "interface_type"}:
                        continue

                    cls_id = f"{rel_path}::{t_name}"
                    spec_doc = _leading_go_doc(spec, src_bytes) or decl_doc
                    cls_node = SymbolNode(
                        id=cls_id,
                        kind=NodeKind.CLASS,
                        name=t_name,
                        file_path=rel_path,
                        start_line=spec.start_point[0] + 1,
                        end_line=max(spec.start_point[0] + 1, spec.end_point[0] + 1),
                        complexity=1,
                        is_test=is_test_file,
                        is_entrypoint=False,
                        docstring=spec_doc,
                        language="go",
                    )
                    node_entries[cls_id] = (cls_node, rel_path)
                    symbol_map[t_name] = cls_id

                    if type_node.type == "struct_type":
                        struct_fields[t_name] = self._extract_struct_fields(type_node, src_bytes)
                    elif type_node.type == "interface_type":
                        self._extract_interface_methods(
                            iface_name=t_name,
                            iface_id=cls_id,
                            iface_node=type_node,
                            rel_path=rel_path,
                            is_test_file=is_test_file,
                            src_bytes=src_bytes,
                            node_entries=node_entries,
                            symbol_map=symbol_map,
                        )

        # Pass 2: package-level functions and receiver methods
        for top in root_node.named_children:
            if top.type == "function_declaration":
                name_node = top.child_by_field_name("name")
                fn_name = _node_text(name_node, src_bytes).strip()
                if not fn_name:
                    continue
                is_test_fn = is_test_file or _is_go_test_fn(fn_name)
                is_entry = (package_name == "main" and fn_name == "main") or fn_name == "init"
                if is_entry:
                    file_node.is_entrypoint = True
                if is_test_fn and not is_test_file and _is_go_test_fn(fn_name):
                    file_node.is_test = True

                body_node = top.child_by_field_name("body")
                params_node = top.child_by_field_name("parameters")
                functions.append(
                    _GoFuncRecord(
                        raw_name=fn_name,
                        qual_name=fn_name,
                        recv_type="",
                        recv_var="",
                        parent_id=rel_path,
                        start_line=top.start_point[0] + 1,
                        end_line=max(top.start_point[0] + 1, top.end_point[0] + 1),
                        complexity=_compute_complexity(body_node),
                        is_test=is_test_fn,
                        is_entrypoint=is_entry,
                        docstring=_leading_go_doc(top, src_bytes),
                        body_node=body_node,
                        param_types=self._extract_param_types(params_node, src_bytes),
                    )
                )
            elif top.type == "method_declaration":
                name_node = top.child_by_field_name("name")
                m_name = _node_text(name_node, src_bytes).strip()
                recv_node = top.child_by_field_name("receiver")
                recv_var, recv_type = self._extract_receiver(recv_node, src_bytes)
                if not m_name:
                    continue
                qual_name = f"{recv_type}.{m_name}" if recv_type else m_name
                parent_id = symbol_map.get(recv_type, rel_path) if recv_type else rel_path
                body_node = top.child_by_field_name("body")
                params_node = top.child_by_field_name("parameters")
                param_types = self._extract_param_types(params_node, src_bytes)
                if recv_var and recv_type:
                    param_types[recv_var] = ("", recv_type)

                functions.append(
                    _GoFuncRecord(
                        raw_name=m_name,
                        qual_name=qual_name,
                        recv_type=recv_type,
                        recv_var=recv_var,
                        parent_id=parent_id,
                        start_line=top.start_point[0] + 1,
                        end_line=max(top.start_point[0] + 1, top.end_point[0] + 1),
                        complexity=_compute_complexity(body_node),
                        is_test=is_test_file,
                        is_entrypoint=False,
                        docstring=_leading_go_doc(top, src_bytes),
                        body_node=body_node,
                        param_types=param_types,
                    )
                )

        for rec in functions:
            candidate_id = f"{rel_path}::{rec.qual_name}"
            if candidate_id in node_entries:
                candidate_id = f"{rel_path}::{rec.qual_name}#L{rec.start_line}"
            rec.final_id = candidate_id
            fn_node = SymbolNode(
                id=candidate_id,
                kind=NodeKind.FUNCTION,
                name=rec.qual_name,
                file_path=rel_path,
                start_line=rec.start_line,
                end_line=rec.end_line,
                complexity=rec.complexity,
                is_test=rec.is_test,
                is_entrypoint=rec.is_entrypoint,
                docstring=rec.docstring,
                language="go",
            )
            node_entries[candidate_id] = (fn_node, rec.parent_id)
            symbol_map.setdefault(rec.qual_name, candidate_id)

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
            _ParsedGoFile(
                rel_path=rel_path,
                pkg_dir=pkg_dir,
                package_name=package_name,
                is_test_file=is_test_file,
                src_bytes=src_bytes,
                lines=lines,
                nodes=nodes,
                edges=edges,
                symbol_map=symbol_map,
                struct_fields=struct_fields,
                imports=imports,
                functions=functions,
            ),
            parse_err,
        )

    @staticmethod
    def _extract_imports(decl: Node, src_bytes: bytes) -> list[_GoImportRecord]:
        specs: list[Node] = []
        for child in decl.named_children:
            if child.type == "import_spec":
                specs.append(child)
            elif child.type == "import_spec_list":
                specs.extend(s for s in child.named_children if s.type == "import_spec")

        out: list[_GoImportRecord] = []
        for spec in specs:
            path_node = spec.child_by_field_name("path")
            if path_node is None:
                for ch in spec.named_children:
                    if ch.type in {"interpreted_string_literal", "raw_string_literal"}:
                        path_node = ch
                        break
            raw_path = _node_text(path_node, src_bytes).strip().strip('"`')
            if not raw_path:
                continue

            alias = ""
            name_node = spec.child_by_field_name("name")
            if name_node is None:
                for ch in spec.named_children:
                    if ch.type in {"package_identifier", "dot", "blank_identifier"}:
                        name_node = ch
                        break
            if name_node is not None:
                alias = _node_text(name_node, src_bytes).strip()
            if not alias:
                alias = raw_path.rsplit("/", 1)[-1]
            out.append(_GoImportRecord(path=raw_path, alias=alias, lineno=spec.start_point[0] + 1))
        return out

    @staticmethod
    def _extract_receiver(recv_node: Node | None, src_bytes: bytes) -> tuple[str, str]:
        if recv_node is None:
            return "", ""
        for param in recv_node.named_children:
            if param.type != "parameter_declaration":
                continue
            type_node = param.child_by_field_name("type")
            recv_type = _strip_go_type_name(_node_text(type_node, src_bytes))
            name_node = param.child_by_field_name("name")
            recv_var = _node_text(name_node, src_bytes).strip()
            return recv_var, recv_type
        return "", ""

    @staticmethod
    def _extract_param_types(
        params_node: Node | None,
        src_bytes: bytes,
    ) -> dict[str, tuple[str, str]]:
        mapping: dict[str, tuple[str, str]] = {}
        if params_node is None:
            return mapping
        for param in params_node.named_children:
            if param.type not in {"parameter_declaration", "variadic_parameter_declaration"}:
                continue
            type_node = param.child_by_field_name("type")
            pkg_alias, type_name = _strip_go_qualified_type(_node_text(type_node, src_bytes))
            if not type_name:
                continue
            for child in param.named_children:
                if child.type == "identifier":
                    var_name = _node_text(child, src_bytes).strip()
                    if var_name:
                        mapping[var_name] = (pkg_alias, type_name)
        return mapping

    @staticmethod
    def _extract_struct_fields(
        struct_node: Node,
        src_bytes: bytes,
    ) -> dict[str, tuple[str, str]]:
        fields: dict[str, tuple[str, str]] = {}
        for child in struct_node.named_children:
            if child.type != "field_declaration_list":
                continue
            for field_decl in child.named_children:
                if field_decl.type != "field_declaration":
                    continue
                type_node = field_decl.child_by_field_name("type")
                pkg_alias, type_name = _strip_go_qualified_type(_node_text(type_node, src_bytes))
                if not type_name:
                    continue
                for sub in field_decl.named_children:
                    if sub.type == "field_identifier":
                        f_name = _node_text(sub, src_bytes).strip()
                        if f_name:
                            fields[f_name] = (pkg_alias, type_name)
        return fields

    @staticmethod
    def _extract_interface_methods(
        *,
        iface_name: str,
        iface_id: str,
        iface_node: Node,
        rel_path: str,
        is_test_file: bool,
        src_bytes: bytes,
        node_entries: dict[str, tuple[SymbolNode, str]],
        symbol_map: dict[str, str],
    ) -> None:
        for child in iface_node.named_children:
            if child.type != "method_elem":
                continue
            name_node = child.child_by_field_name("name")
            m_name = _node_text(name_node, src_bytes).strip()
            if not m_name:
                continue
            qual = f"{iface_name}.{m_name}"
            m_id = f"{rel_path}::{qual}"
            if m_id in node_entries:
                m_id = f"{m_id}#L{child.start_point[0] + 1}"
            m_node = SymbolNode(
                id=m_id,
                kind=NodeKind.FUNCTION,
                name=qual,
                file_path=rel_path,
                start_line=child.start_point[0] + 1,
                end_line=max(child.start_point[0] + 1, child.end_point[0] + 1),
                complexity=1,
                is_test=is_test_file,
                is_entrypoint=False,
                docstring=_leading_go_doc(child, src_bytes),
                language="go",
            )
            node_entries[m_id] = (m_node, iface_id)
            symbol_map.setdefault(qual, m_id)

    def _resolve_imports_and_calls(
        self,
        *,
        pf: _ParsedGoFile,
        module_path: str,
        dir_files: dict[str, list[_ParsedGoFile]],
        pkg_symbols_by_dir: dict[str, dict[str, str]],
        pkg_name_by_dir: dict[str, str],
    ) -> None:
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

        def _match_import_dir(import_path: str) -> str | None:
            if import_path in {".", "./"}:
                return "." if "." in dir_files else None
            if import_path.startswith("./") or import_path.startswith("../"):
                base = "" if pf.pkg_dir == "." else pf.pkg_dir
                joined = posixpath.normpath(posixpath.join(base, import_path)).strip("./") or "."
                return joined if joined in dir_files else None
            if module_path:
                if import_path == module_path:
                    return "." if "." in dir_files else None
                prefix = f"{module_path}/"
                if import_path.startswith(prefix):
                    rel_dir = import_path[len(prefix) :].strip("/") or "."
                    return rel_dir if rel_dir in dir_files else None
            # Suffix fallback when no go.mod is present
            matches = [
                d
                for d in dir_files
                if d != "." and (import_path == d or import_path.endswith(f"/{d}"))
            ]
            if len(matches) == 1:
                return matches[0]
            return None

        # alias -> target pkg_dir
        imported_pkg_dirs: dict[str, str] = {}
        dot_imported_dirs: list[str] = []

        for imp in pf.imports:
            if imp.alias == "_":
                continue
            target_dir = _match_import_dir(imp.path)
            if target_dir is None:
                continue
            target_pfs = [f for f in dir_files[target_dir] if not f.is_test_file]
            if not target_pfs:
                target_pfs = list(dir_files[target_dir])
            for target_pf in target_pfs:
                if target_pf.rel_path != pf.rel_path:
                    _add_edge(pf.rel_path, target_pf.rel_path, EdgeKind.IMPORTS, imp.lineno)
            if imp.alias == ".":
                dot_imported_dirs.append(target_dir)
            else:
                binding_name = imp.alias or pkg_name_by_dir.get(target_dir) or ""
                if binding_name:
                    imported_pkg_dirs[binding_name] = target_dir

        same_pkg_syms = pkg_symbols_by_dir.get(pf.pkg_dir, {})
        all_pkg_struct_fields: dict[str, dict[str, tuple[str, str]]] = {}
        for sib in dir_files.get(pf.pkg_dir, ()):
            if sib.package_name == pf.package_name or not sib.package_name or not pf.package_name:
                all_pkg_struct_fields.update(sib.struct_fields)

        def _resolve_type_method(
            pkg_alias: str,
            type_name: str,
            method_name: str,
        ) -> str | None:
            qual = f"{type_name}.{method_name}"
            if pkg_alias and pkg_alias in imported_pkg_dirs:
                t_dir = imported_pkg_dirs[pkg_alias]
                return pkg_symbols_by_dir.get(t_dir, {}).get(qual)
            if qual in pf.symbol_map:
                return pf.symbol_map[qual]
            if qual in same_pkg_syms:
                return same_pkg_syms[qual]
            for d_dir in dot_imported_dirs:
                found = pkg_symbols_by_dir.get(d_dir, {}).get(qual)
                if found:
                    return found
            return None

        def _resolve_direct_fn(fn_name: str) -> str | None:
            if fn_name in pf.symbol_map:
                return pf.symbol_map[fn_name]
            if fn_name in same_pkg_syms:
                return same_pkg_syms[fn_name]
            for d_dir in dot_imported_dirs:
                found = pkg_symbols_by_dir.get(d_dir, {}).get(fn_name)
                if found:
                    return found
            return None

        for fn_rec in pf.functions:
            if fn_rec.body_node is None:
                continue
            local_vars: dict[str, tuple[str, str]] = dict(fn_rec.param_types)
            if fn_rec.recv_type:
                for f_name, f_type in all_pkg_struct_fields.get(fn_rec.recv_type, {}).items():
                    local_vars.setdefault(f_name, f_type)

            self._walk_calls(
                node=fn_rec.body_node,
                scope_id=fn_rec.final_id,
                recv_type=fn_rec.recv_type,
                src_bytes=pf.src_bytes,
                local_vars=local_vars,
                all_pkg_struct_fields=all_pkg_struct_fields,
                imported_pkg_dirs=imported_pkg_dirs,
                pkg_symbols_by_dir=pkg_symbols_by_dir,
                resolve_direct_fn=_resolve_direct_fn,
                resolve_type_method=_resolve_type_method,
                add_edge=_add_edge,
            )

    def _walk_calls(
        self,
        *,
        node: Node,
        scope_id: str,
        recv_type: str,
        src_bytes: bytes,
        local_vars: dict[str, tuple[str, str]],
        all_pkg_struct_fields: dict[str, dict[str, tuple[str, str]]],
        imported_pkg_dirs: dict[str, str],
        pkg_symbols_by_dir: dict[str, dict[str, str]],
        resolve_direct_fn,
        resolve_type_method,
        add_edge,
    ) -> None:
        stack = [node]
        while stack:
            cur = stack.pop()
            if cur.type == "short_var_declaration":
                self._record_short_var_types(cur, src_bytes, local_vars)
            elif cur.type == "call_expression":
                fn_node = cur.child_by_field_name("function")
                lineno = cur.start_point[0] + 1
                if fn_node is not None:
                    if fn_node.type == "identifier":
                        name = _node_text(fn_node, src_bytes).strip()
                        tgt = resolve_direct_fn(name)
                        if tgt and tgt != scope_id:
                            add_edge(scope_id, tgt, EdgeKind.CALLS, lineno)
                    elif fn_node.type == "selector_expression":
                        operand = fn_node.child_by_field_name("operand")
                        field_node = fn_node.child_by_field_name("field")
                        method_name = _node_text(field_node, src_bytes).strip()
                        tgt = self._resolve_selector_call(
                            operand=operand,
                            method_name=method_name,
                            recv_type=recv_type,
                            src_bytes=src_bytes,
                            local_vars=local_vars,
                            all_pkg_struct_fields=all_pkg_struct_fields,
                            imported_pkg_dirs=imported_pkg_dirs,
                            pkg_symbols_by_dir=pkg_symbols_by_dir,
                            resolve_type_method=resolve_type_method,
                        )
                        if tgt and tgt != scope_id:
                            add_edge(scope_id, tgt, EdgeKind.CALLS, lineno)

            stack.extend(reversed(cur.named_children))

    @staticmethod
    def _record_short_var_types(
        decl: Node,
        src_bytes: bytes,
        local_vars: dict[str, tuple[str, str]],
    ) -> None:
        left = decl.child_by_field_name("left")
        right = decl.child_by_field_name("right")
        if left is None or right is None:
            return
        lhs_names = [
            _node_text(c, src_bytes).strip()
            for c in left.named_children
            if c.type == "identifier"
        ]
        rhs_exprs = list(right.named_children)
        if len(lhs_names) != 1 or len(rhs_exprs) != 1:
            return
        var_name = lhs_names[0]
        expr = rhs_exprs[0]
        if expr.type == "unary_expression":
            op_child = expr.child_by_field_name("operand")
            if op_child is not None:
                expr = op_child
        if expr.type == "composite_literal":
            type_node = expr.child_by_field_name("type")
            pkg_alias, t_name = _strip_go_qualified_type(_node_text(type_node, src_bytes))
            if t_name:
                local_vars[var_name] = (pkg_alias, t_name)
        elif expr.type == "call_expression":
            fn_node = expr.child_by_field_name("function")
            fn_text = _node_text(fn_node, src_bytes).strip()
            if fn_text.startswith("New") and len(fn_text) > 3:
                local_vars[var_name] = ("", fn_text[3:])
            elif "." in fn_text:
                pkg_alias, fn_part = fn_text.rsplit(".", 1)
                if fn_part.startswith("New") and len(fn_part) > 3:
                    local_vars[var_name] = (pkg_alias.strip(), fn_part[3:])

    @staticmethod
    def _resolve_selector_call(
        *,
        operand: Node | None,
        method_name: str,
        recv_type: str,
        src_bytes: bytes,
        local_vars: dict[str, tuple[str, str]],
        all_pkg_struct_fields: dict[str, dict[str, tuple[str, str]]],
        imported_pkg_dirs: dict[str, str],
        pkg_symbols_by_dir: dict[str, dict[str, str]],
        resolve_type_method,
    ) -> str | None:
        if operand is None or not method_name:
            return None

        if operand.type == "identifier":
            op_name = _node_text(operand, src_bytes).strip()
            if op_name in imported_pkg_dirs:
                t_dir = imported_pkg_dirs[op_name]
                return pkg_symbols_by_dir.get(t_dir, {}).get(method_name)
            if op_name in local_vars:
                pkg_alias, t_name = local_vars[op_name]
                tgt = resolve_type_method(pkg_alias, t_name, method_name)
                if tgt:
                    return tgt

        if operand.type == "selector_expression":
            inner_op = operand.child_by_field_name("operand")
            inner_field = _node_text(operand.child_by_field_name("field"), src_bytes).strip()
            if inner_op is not None and inner_op.type == "identifier" and inner_field:
                base_name = _node_text(inner_op, src_bytes).strip()
                base_type_info = local_vars.get(base_name) or (
                    ("", recv_type) if recv_type else None
                )
                if base_type_info is not None:
                    _p, base_t = base_type_info
                    field_type_info = all_pkg_struct_fields.get(base_t, {}).get(inner_field)
                    if field_type_info is not None:
                        f_pkg, f_type = field_type_info
                        tgt = resolve_type_method(f_pkg, f_type, method_name)
                        if tgt:
                            return tgt

        if recv_type:
            tgt = resolve_type_method("", recv_type, method_name)
            if tgt:
                return tgt
        return None
