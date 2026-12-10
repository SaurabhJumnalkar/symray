"""Tree-sitter parser for Rust (.rs) repositories with mod/use, trait impl & call resolution."""

from __future__ import annotations

import os
import posixpath
from dataclasses import dataclass, field
from pathlib import Path

import tree_sitter_rust as ts_rust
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

RUST_EXTENSIONS: tuple[str, ...] = (".rs",)

_COMPLEXITY_NODES = frozenset(
    {
        "if_expression",
        "for_expression",
        "while_expression",
        "loop_expression",
        "try_expression",
    }
)
_NESTED_SCOPE_NODES = frozenset(
    {
        "function_item",
        "function_signature_item",
        "struct_item",
        "enum_item",
        "trait_item",
        "impl_item",
    }
)

_RUST_LANGUAGE: Language | None = None


def _get_rust_language() -> Language:
    global _RUST_LANGUAGE
    if _RUST_LANGUAGE is None:
        _RUST_LANGUAGE = Language(ts_rust.language())
    return _RUST_LANGUAGE


def _node_text(node: Node | None, src_bytes: bytes) -> str:
    if node is None:
        return ""
    return src_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _strip_rust_type_name(raw: str) -> str:
    """Normalize `&mut foo::Bar<T>` -> `Bar`."""
    cleaned = raw.strip()
    if "<" in cleaned:
        cleaned = cleaned.split("<", 1)[0].strip()
    cleaned = cleaned.lstrip("&").strip()
    if cleaned.startswith("mut "):
        cleaned = cleaned[4:].strip()
    if "::" in cleaned:
        cleaned = cleaned.rsplit("::", 1)[-1].strip()
    return cleaned


def _leading_rust_doc(node: Node, src_bytes: bytes) -> str:
    """Collect contiguous doc comments above `node` (skipping intervening attributes)."""
    comments: list[Node] = []
    cur = node.prev_sibling
    while cur is not None:
        if cur.type == "attribute_item":
            cur = cur.prev_sibling
            continue
        if cur.type in {"line_comment", "block_comment"}:
            txt = _node_text(cur, src_bytes).lstrip()
            if txt.startswith("///") or txt.startswith("/**") or txt.startswith("/*"):
                comments.append(cur)
                cur = cur.prev_sibling
                continue
        break

    if not comments:
        return ""
    comments.reverse()
    parts: list[str] = []
    for c_node in comments:
        raw = _node_text(c_node, src_bytes).strip()
        if raw.startswith("///"):
            parts.append(raw[3:].strip())
        else:
            cleaned = clean_doc_comment(raw)
            if cleaned:
                parts.append(cleaned)
    return "\n".join(p for p in parts if p)


def _leading_attributes(node: Node, src_bytes: bytes) -> list[str]:
    attrs: list[str] = []
    cur = node.prev_sibling
    while cur is not None and cur.type == "attribute_item":
        attrs.append(_node_text(cur, src_bytes).strip())
        cur = cur.prev_sibling
    return attrs


def _has_test_attr(attrs: list[str]) -> bool:
    for attr in attrs:
        inner = attr.strip().lstrip("#").strip("[] \t")
        if inner == "test" or inner.endswith("::test") or inner.startswith("rstest"):
            return True
    return False


def _has_cfg_test_attr(attrs: list[str]) -> bool:
    for attr in attrs:
        compact = "".join(attr.split())
        if "#[cfg(test)]" in compact:
            return True
    return False


def _has_main_attr(attrs: list[str]) -> bool:
    for attr in attrs:
        inner = attr.strip().lstrip("#").strip("[] \t")
        if inner == "main" or inner.endswith("::main"):
            return True
    return False


def _is_test_path(rel_posix: str) -> bool:
    parts = rel_posix.split("/")
    filename = parts[-1].lower()
    if any(part.lower() == "tests" for part in parts[:-1]):
        return True
    return filename.endswith("_test.rs")


def _load_cargo_crate_name(root: Path) -> str:
    """Read `[package] name = "..."` from `Cargo.toml` if present, normalized for `use`."""
    cargo_toml = root / "Cargo.toml"
    if not cargo_toml.is_file():
        return ""
    in_package = False
    try:
        for line in cargo_toml.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            stripped = line.split("#", 1)[0].strip()
            if not stripped:
                continue
            if stripped.startswith("["):
                in_package = stripped == "[package]"
                continue
            if in_package and stripped.startswith("name") and "=" in stripped:
                _, val = stripped.split("=", 1)
                name = val.strip().strip('"').strip("'")
                return name.replace("-", "_")
    except OSError:
        return ""
    return ""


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
        elif cur.type == "match_arm":
            pattern = cur.child_by_field_name("pattern")
            pat_txt = ""
            if pattern is not None:
                pat_txt = str(pattern.text, "utf-8", "replace").strip() if pattern.text else ""
            if pat_txt != "_":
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
class _RustModDecl:
    name: str
    lineno: int


@dataclass(slots=True)
class _RustUsePath:
    segments: list[str]
    alias: str | None
    lineno: int
    is_wildcard: bool = False


@dataclass(slots=True)
class _RustHeritageRef:
    struct_name: str
    trait_name: str
    lineno: int


@dataclass(slots=True)
class _RustFuncRecord:
    raw_name: str
    qual_name: str
    impl_type: str
    parent_id: str
    start_line: int
    end_line: int
    complexity: int
    is_test: bool
    is_entrypoint: bool
    docstring: str
    body_node: Node | None
    param_types: dict[str, str]
    final_id: str = ""


@dataclass(slots=True)
class _ParsedRustFile:
    rel_path: str
    is_test_file: bool
    src_bytes: bytes
    lines: list[str]
    nodes: list[SymbolNode]
    edges: list[DependencyEdge]
    symbol_map: dict[str, str]
    mod_decls: list[_RustModDecl]
    use_paths: list[_RustUsePath]
    heritage: list[_RustHeritageRef]
    struct_fields: dict[str, dict[str, str]]
    functions: list[_RustFuncRecord] = field(default_factory=list)


class RustParser(BaseParser):
    """Tree-sitter parser for Rust repositories."""

    language: str = "rust"
    extensions: tuple[str, ...] = RUST_EXTENSIONS

    def parse_directory(self, root_path: Path, max_files: int = 1500) -> ParseResult:
        """Walk `root_path` safely and parse all `.rs` files."""
        root = root_path.resolve()
        if not root.is_dir():
            raise ValueError(f"Path is not a directory: {root_path}")
        rs_files = self._collect_files(root, max_files=max_files)
        return self.parse_files(root, rs_files)

    def parse_files(self, root_path: Path, rel_paths: list[str]) -> ParseResult:
        """Parse an explicit list of normalized `.rs` paths under `root_path`."""
        root = root_path.resolve()
        rs_files = sorted(
            {p.replace("\\", "/").lstrip("./") for p in rel_paths if p.lower().endswith(".rs")}
        )
        if not rs_files:
            return ParseResult()

        parsed_files: list[_ParsedRustFile] = []
        errors: list[ParseError] = []

        for rel_path in rs_files:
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

        by_rel_path: dict[str, _ParsedRustFile] = {pf.rel_path: pf for pf in parsed_files}
        crate_roots = self._detect_crate_roots(set(by_rel_path))
        crate_name = _load_cargo_crate_name(root)

        global_symbols: dict[str, dict[str, str]] = {
            pf.rel_path: pf.symbol_map for pf in parsed_files
        }
        unique_type_index: dict[str, tuple[str, str]] = {}
        ambiguous_types: set[str] = set()
        for pf in parsed_files:
            for node in pf.nodes:
                if node.kind == NodeKind.CLASS:
                    t_name = node.name
                    if t_name in unique_type_index:
                        ambiguous_types.add(t_name)
                    else:
                        unique_type_index[t_name] = (pf.rel_path, node.id)
        for amb in ambiguous_types:
            unique_type_index.pop(amb, None)

        all_nodes: list[SymbolNode] = []
        all_edges: list[DependencyEdge] = []

        for pf in parsed_files:
            self._resolve_mods_uses_heritage_and_calls(
                pf=pf,
                by_rel_path=by_rel_path,
                crate_roots=crate_roots,
                crate_name=crate_name,
                global_symbols=global_symbols,
                unique_type_index=unique_type_index,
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
        """Parse a single Rust source string."""
        rel_path = file_path.replace("\\", "/").lstrip("./")
        pf, parse_err = self._parse_source(rel_path, source)
        errors = [parse_err] if parse_err is not None else []
        if pf is None:
            return ParseResult(errors=errors)

        unique_type_index = {
            node.name: (pf.rel_path, node.id)
            for node in pf.nodes
            if node.kind == NodeKind.CLASS
        }
        self._resolve_mods_uses_heritage_and_calls(
            pf=pf,
            by_rel_path={pf.rel_path: pf},
            crate_roots=self._detect_crate_roots({pf.rel_path}),
            crate_name="",
            global_symbols={pf.rel_path: pf.symbol_map},
            unique_type_index=unique_type_index,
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
                elif entry.is_file(follow_symlinks=False) and name.lower().endswith(".rs"):
                    rel = Path(entry.path).relative_to(root).as_posix()
                    collected.append(rel)
                    if len(collected) > max_files:
                        raise ValueError(
                            f"Repository exceeds maximum Rust file limit ({max_files})."
                        )

        _walk(root)
        collected.sort()
        return collected

    @staticmethod
    def _detect_crate_roots(all_files: set[str]) -> list[str]:
        roots: set[str] = set()
        for rel in all_files:
            filename = rel.rsplit("/", 1)[-1]
            if filename in {"lib.rs", "main.rs"}:
                parent = rel.rsplit("/", 1)[0] if "/" in rel else ""
                roots.add(parent)
        if not roots:
            roots.add("src" if any(p.startswith("src/") for p in all_files) else "")
        return sorted(roots, key=len, reverse=True)

    def _parse_source(
        self,
        rel_path: str,
        source: str,
    ) -> tuple[_ParsedRustFile | None, ParseError | None]:
        parser = Parser(_get_rust_language())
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

        mod_decls: list[_RustModDecl] = []
        use_paths: list[_RustUsePath] = []
        heritage: list[_RustHeritageRef] = []
        struct_fields: dict[str, dict[str, str]] = {}
        symbol_map: dict[str, str] = {}
        node_entries: dict[str, tuple[SymbolNode, str]] = {}
        functions: list[_RustFuncRecord] = []

        file_doc_lines: list[str] = []
        for child in root_node.children:
            if child.type == "line_comment":
                txt = _node_text(child, src_bytes).lstrip()
                if txt.startswith("//!"):
                    file_doc_lines.append(txt[3:].strip())
                    continue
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
            docstring="\n".join(p for p in file_doc_lines if p),
            language="rust",
        )
        node_entries[rel_path] = (file_node, "")

        def _visit_block(
            container: Node,
            *,
            mod_prefix: str,
            is_test_scope: bool,
        ) -> None:
            for item in container.named_children:
                attrs = _leading_attributes(item, src_bytes)
                item_is_test = is_test_scope or _has_test_attr(attrs) or _has_cfg_test_attr(attrs)

                if item.type == "mod_item":
                    mod_name = _node_text(item.child_by_field_name("name"), src_bytes).strip()
                    body = item.child_by_field_name("body")
                    if not mod_name:
                        continue
                    if body is None:
                        if not mod_prefix:
                            mod_decls.append(
                                _RustModDecl(name=mod_name, lineno=item.start_point[0] + 1)
                            )
                    else:
                        next_prefix = f"{mod_prefix}::{mod_name}" if mod_prefix else mod_name
                        _visit_block(body, mod_prefix=next_prefix, is_test_scope=item_is_test)

                elif item.type == "use_declaration":
                    use_paths.extend(self._extract_use_paths(item, src_bytes))

                elif item.type in {"struct_item", "enum_item", "trait_item"}:
                    t_name = _node_text(item.child_by_field_name("name"), src_bytes).strip()
                    if not t_name:
                        continue
                    qual = f"{mod_prefix}::{t_name}" if mod_prefix else t_name
                    cls_id = f"{rel_path}::{qual}"
                    cls_node = SymbolNode(
                        id=cls_id,
                        kind=NodeKind.CLASS,
                        name=qual,
                        file_path=rel_path,
                        start_line=item.start_point[0] + 1,
                        end_line=max(item.start_point[0] + 1, item.end_point[0] + 1),
                        complexity=1,
                        is_test=item_is_test,
                        is_entrypoint=False,
                        docstring=_leading_rust_doc(item, src_bytes),
                        language="rust",
                    )
                    node_entries[cls_id] = (cls_node, rel_path)
                    symbol_map[qual] = cls_id
                    symbol_map.setdefault(t_name, cls_id)

                    body = item.child_by_field_name("body")
                    if item.type == "struct_item" and body is not None:
                        struct_fields[t_name] = self._extract_struct_fields(body, src_bytes)
                    elif item.type == "trait_item" and body is not None:
                        for member in body.named_children:
                            if member.type not in {"function_signature_item", "function_item"}:
                                continue
                            m_name = _node_text(
                                member.child_by_field_name("name"), src_bytes
                            ).strip()
                            if not m_name:
                                continue
                            m_qual = f"{qual}.{m_name}"
                            m_body = member.child_by_field_name("body")
                            m_params = self._extract_param_types(
                                member.child_by_field_name("parameters"),
                                src_bytes,
                                self_type=t_name,
                            )
                            functions.append(
                                _RustFuncRecord(
                                    raw_name=m_name,
                                    qual_name=m_qual,
                                    impl_type=t_name,
                                    parent_id=cls_id,
                                    start_line=member.start_point[0] + 1,
                                    end_line=max(
                                        member.start_point[0] + 1, member.end_point[0] + 1
                                    ),
                                    complexity=_compute_complexity(m_body),
                                    is_test=item_is_test,
                                    is_entrypoint=False,
                                    docstring=_leading_rust_doc(member, src_bytes),
                                    body_node=m_body,
                                    param_types=m_params,
                                )
                            )

                elif item.type == "function_item":
                    fn_name = _node_text(item.child_by_field_name("name"), src_bytes).strip()
                    if not fn_name:
                        continue
                    qual = f"{mod_prefix}::{fn_name}" if mod_prefix else fn_name
                    is_entry = (fn_name == "main" and not item_is_test) or _has_main_attr(attrs)
                    if is_entry:
                        file_node.is_entrypoint = True
                    m_body = item.child_by_field_name("body")
                    m_params = self._extract_param_types(
                        item.child_by_field_name("parameters"), src_bytes
                    )
                    functions.append(
                        _RustFuncRecord(
                            raw_name=fn_name,
                            qual_name=qual,
                            impl_type="",
                            parent_id=rel_path,
                            start_line=item.start_point[0] + 1,
                            end_line=max(item.start_point[0] + 1, item.end_point[0] + 1),
                            complexity=_compute_complexity(m_body),
                            is_test=item_is_test,
                            is_entrypoint=is_entry,
                            docstring=_leading_rust_doc(item, src_bytes),
                            body_node=m_body,
                            param_types=m_params,
                        )
                    )

                elif item.type == "impl_item":
                    type_node = item.child_by_field_name("type")
                    trait_node = item.child_by_field_name("trait")
                    t_name = _strip_rust_type_name(_node_text(type_node, src_bytes))
                    trait_name = _strip_rust_type_name(_node_text(trait_node, src_bytes))
                    if not t_name:
                        continue
                    if trait_name:
                        heritage.append(
                            _RustHeritageRef(
                                struct_name=t_name,
                                trait_name=trait_name,
                                lineno=item.start_point[0] + 1,
                            )
                        )
                    parent_id = symbol_map.get(t_name, rel_path)
                    body = item.child_by_field_name("body")
                    if body is None:
                        continue
                    for member in body.named_children:
                        if member.type != "function_item":
                            continue
                        m_attrs = _leading_attributes(member, src_bytes)
                        m_name = _node_text(
                            member.child_by_field_name("name"), src_bytes
                        ).strip()
                        if not m_name:
                            continue
                        m_qual = f"{t_name}.{m_name}"
                        m_body = member.child_by_field_name("body")
                        m_params = self._extract_param_types(
                            member.child_by_field_name("parameters"),
                            src_bytes,
                            self_type=t_name,
                        )
                        functions.append(
                            _RustFuncRecord(
                                raw_name=m_name,
                                qual_name=m_qual,
                                impl_type=t_name,
                                parent_id=parent_id,
                                start_line=member.start_point[0] + 1,
                                end_line=max(
                                    member.start_point[0] + 1, member.end_point[0] + 1
                                ),
                                complexity=_compute_complexity(m_body),
                                is_test=item_is_test or _has_test_attr(m_attrs),
                                is_entrypoint=False,
                                docstring=_leading_rust_doc(member, src_bytes),
                                body_node=m_body,
                                param_types=m_params,
                            )
                        )

        # Two-pass inside file: first structs/enums/traits/mods/uses, wait - _visit_block handles
        # top-down; re-parent impl methods if struct appeared after impl in same file
        _visit_block(root_node, mod_prefix="", is_test_scope=is_test_file)

        for rec in functions:
            if rec.impl_type and rec.parent_id == rel_path and rec.impl_type in symbol_map:
                rec.parent_id = symbol_map[rec.impl_type]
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
                language="rust",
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
            _ParsedRustFile(
                rel_path=rel_path,
                is_test_file=is_test_file,
                src_bytes=src_bytes,
                lines=lines,
                nodes=nodes,
                edges=edges,
                symbol_map=symbol_map,
                mod_decls=mod_decls,
                use_paths=use_paths,
                heritage=heritage,
                struct_fields=struct_fields,
                functions=functions,
            ),
            parse_err,
        )

    @staticmethod
    def _extract_struct_fields(body: Node, src_bytes: bytes) -> dict[str, str]:
        fields: dict[str, str] = {}
        for child in body.named_children:
            if child.type != "field_declaration":
                continue
            f_name = _node_text(child.child_by_field_name("name"), src_bytes).strip()
            f_type = _strip_rust_type_name(
                _node_text(child.child_by_field_name("type"), src_bytes)
            )
            if f_name and f_type:
                fields[f_name] = f_type
        return fields

    @staticmethod
    def _extract_param_types(
        params_node: Node | None,
        src_bytes: bytes,
        *,
        self_type: str = "",
    ) -> dict[str, str]:
        mapping: dict[str, str] = {}
        if self_type:
            mapping["self"] = self_type
        if params_node is None:
            return mapping
        for child in params_node.named_children:
            if child.type == "parameter":
                pat = child.child_by_field_name("pattern")
                typ = child.child_by_field_name("type")
                if pat is not None and pat.type == "identifier":
                    p_name = _node_text(pat, src_bytes).strip()
                    p_type = _strip_rust_type_name(_node_text(typ, src_bytes))
                    if p_name and p_type:
                        mapping[p_name] = p_type
        return mapping

    @classmethod
    def _extract_use_paths(cls, use_decl: Node, src_bytes: bytes) -> list[_RustUsePath]:
        lineno = use_decl.start_point[0] + 1
        arg = use_decl.child_by_field_name("argument")
        if arg is None:
            return []
        expanded = cls._expand_use_tree(arg, src_bytes)
        return [
            _RustUsePath(segments=segs, alias=alias, lineno=lineno, is_wildcard=is_wild)
            for segs, alias, is_wild in expanded
            if segs
        ]

    @classmethod
    def _expand_use_tree(
        cls,
        node: Node,
        src_bytes: bytes,
    ) -> list[tuple[list[str], str | None, bool]]:
        ntype = node.type
        if ntype in {"identifier", "self", "super", "crate"}:
            seg = _node_text(node, src_bytes).strip()
            return [([seg], None, False)] if seg else []
        if ntype == "scoped_identifier":
            raw = _node_text(node, src_bytes).strip()
            segs = [s.strip() for s in raw.split("::") if s.strip()]
            return [(segs, None, False)] if segs else []
        if ntype == "use_as_clause":
            path_node = node.child_by_field_name("path")
            alias_node = node.child_by_field_name("alias")
            alias = _node_text(alias_node, src_bytes).strip() or None
            if path_node is not None:
                return [
                    (segs, alias, wild)
                    for segs, _a, wild in cls._expand_use_tree(path_node, src_bytes)
                ]
            return []
        if ntype == "use_wildcard":
            for child in node.named_children:
                items = cls._expand_use_tree(child, src_bytes)
                return [(segs, None, True) for segs, _a, _w in items]
            return [([], None, True)]
        if ntype == "use_list":
            results: list[tuple[list[str], str | None, bool]] = []
            for child in node.named_children:
                results.extend(cls._expand_use_tree(child, src_bytes))
            return results
        if ntype == "scoped_use_list":
            path_node = node.child_by_field_name("path")
            list_node = node.child_by_field_name("list")
            prefix: list[str] = []
            if path_node is not None:
                raw_prefix = _node_text(path_node, src_bytes).strip()
                prefix = [s.strip() for s in raw_prefix.split("::") if s.strip()]
            if list_node is None:
                return []
            results = []
            for segs, alias, is_wild in cls._expand_use_tree(list_node, src_bytes):
                if segs == ["self"]:
                    results.append((prefix, alias, is_wild))
                else:
                    results.append(([*prefix, *segs], alias, is_wild))
            return results
        return []

    def _resolve_mods_uses_heritage_and_calls(
        self,
        *,
        pf: _ParsedRustFile,
        by_rel_path: dict[str, _ParsedRustFile],
        crate_roots: list[str],
        crate_name: str,
        global_symbols: dict[str, dict[str, str]],
        unique_type_index: dict[str, tuple[str, str]],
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

        def _crate_root_for(rel_path: str) -> str:
            for root_dir in crate_roots:
                if not root_dir or rel_path == root_dir or rel_path.startswith(f"{root_dir}/"):
                    return root_dir
            return ""

        def _module_dir_for(rel_path: str) -> str:
            parent = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
            filename = rel_path.rsplit("/", 1)[-1]
            if filename in {"lib.rs", "main.rs", "mod.rs"}:
                return parent
            stem = filename[:-3] if filename.endswith(".rs") else filename
            return f"{parent}/{stem}".strip("/")

        def _resolve_child_module(base_dir: str, mod_name: str) -> str | None:
            candidates = [
                f"{base_dir}/{mod_name}.rs".strip("/"),
                f"{base_dir}/{mod_name}/mod.rs".strip("/"),
            ]
            for cand in candidates:
                if cand in by_rel_path:
                    return cand
            return None

        # 1. `mod foo;` declarations
        base_mod_dir = _module_dir_for(pf.rel_path)
        parent_dir = pf.rel_path.rsplit("/", 1)[0] if "/" in pf.rel_path else ""
        for mod_decl in pf.mod_decls:
            target_file = _resolve_child_module(base_mod_dir, mod_decl.name)
            if target_file is None and parent_dir != base_mod_dir:
                target_file = _resolve_child_module(parent_dir, mod_decl.name)
            if target_file and target_file != pf.rel_path:
                _add_edge(pf.rel_path, target_file, EdgeKind.IMPORTS, mod_decl.lineno)

        # 2. `use ...;` imports -> bind local names to (target_file, target_sym_id, sym_qual)
        imported_symbols: dict[str, tuple[str, str, str]] = {}
        imported_modules: dict[str, str] = {}

        crate_root = _crate_root_for(pf.rel_path)
        for use_path in pf.use_paths:
            segs = list(use_path.segments)
            if not segs:
                continue
            head = segs[0]
            if head == "crate" or (crate_name and head == crate_name):
                cur_dir = crate_root
                if not cur_dir and pf.is_test_file and crate_roots:
                    cur_dir = crate_roots[0]
                idx = 1
            elif head == "self":
                cur_dir = base_mod_dir
                idx = 1
            elif head == "super":
                cur_dir = posixpath.normpath(
                    posixpath.join(base_mod_dir or ".", "..")
                ).strip("./")
                if cur_dir == ".":
                    cur_dir = ""
                idx = 1
                while idx < len(segs) and segs[idx] == "super":
                    cur_dir = posixpath.normpath(posixpath.join(cur_dir or ".", "..")).strip("./")
                    if cur_dir == ".":
                        cur_dir = ""
                    idx += 1
            else:
                continue

            cur_file: str | None = None
            while idx < len(segs):
                seg = segs[idx]
                next_file = _resolve_child_module(cur_dir, seg)
                if next_file is not None:
                    cur_file = next_file
                    cur_dir = _module_dir_for(next_file)
                    idx += 1
                    continue
                break

            if cur_file is None:
                for root_entry in ("lib.rs", "main.rs"):
                    cand = f"{cur_dir}/{root_entry}".strip("/")
                    if cand in by_rel_path:
                        cur_file = cand
                        break
            if cur_file is None:
                continue

            if use_path.is_wildcard:
                if cur_file != pf.rel_path:
                    _add_edge(pf.rel_path, cur_file, EdgeKind.IMPORTS, use_path.lineno)
                for s_name, s_id in global_symbols.get(cur_file, {}).items():
                    if "." not in s_name and "::" not in s_name:
                        imported_symbols[s_name] = (cur_file, s_id, s_name)
                continue

            remaining = segs[idx:]
            if not remaining:
                alias = use_path.alias or segs[-1]
                if cur_file != pf.rel_path:
                    _add_edge(pf.rel_path, cur_file, EdgeKind.IMPORTS, use_path.lineno)
                imported_modules[alias] = cur_file
                continue

            sym_name = remaining[0]
            alias = use_path.alias or remaining[-1]
            cur_syms = global_symbols.get(cur_file, {})
            if len(remaining) >= 2:
                method_qual = f"{remaining[0]}.{remaining[1]}"
                if method_qual in cur_syms:
                    tgt_id = cur_syms[method_qual]
                    if cur_file != pf.rel_path:
                        _add_edge(pf.rel_path, tgt_id, EdgeKind.IMPORTS, use_path.lineno)
                    imported_symbols[alias] = (cur_file, tgt_id, method_qual)
                    continue
            if sym_name in cur_syms:
                tgt_id = cur_syms[sym_name]
                if cur_file != pf.rel_path:
                    _add_edge(pf.rel_path, tgt_id, EdgeKind.IMPORTS, use_path.lineno)
                imported_symbols[alias] = (cur_file, tgt_id, sym_name)
            elif cur_file != pf.rel_path:
                _add_edge(pf.rel_path, cur_file, EdgeKind.IMPORTS, use_path.lineno)

        def _resolve_type_target(type_name: str) -> tuple[str, str, str] | None:
            if type_name in pf.symbol_map:
                return (pf.rel_path, pf.symbol_map[type_name], type_name)
            if type_name in imported_symbols:
                return imported_symbols[type_name]
            if type_name in unique_type_index:
                tf, tid = unique_type_index[type_name]
                return (tf, tid, type_name)
            return None

        # 3. `impl Trait for Struct` heritage edges
        for href in pf.heritage:
            struct_res = _resolve_type_target(href.struct_name)
            trait_res = _resolve_type_target(href.trait_name)
            if struct_res and trait_res:
                _, struct_id, _ = struct_res
                _, trait_id, _ = trait_res
                if struct_id != trait_id:
                    _add_edge(struct_id, trait_id, EdgeKind.CALLS, href.lineno)

        def _resolve_method(type_name: str, method_name: str) -> str | None:
            qual = f"{type_name}.{method_name}"
            if qual in pf.symbol_map:
                return pf.symbol_map[qual]
            type_loc = _resolve_type_target(type_name)
            if type_loc is not None:
                t_file, _tid, t_qual = type_loc
                found = global_symbols.get(t_file, {}).get(f"{t_qual}.{method_name}")
                if found:
                    return found
            return None

        # 4. Walk function bodies for calls
        for fn_rec in pf.functions:
            if fn_rec.body_node is None:
                continue
            local_vars = dict(fn_rec.param_types)
            if fn_rec.impl_type:
                for f_name, f_type in pf.struct_fields.get(fn_rec.impl_type, {}).items():
                    local_vars.setdefault(f_name, f_type)

            self._walk_calls(
                node=fn_rec.body_node,
                scope_id=fn_rec.final_id,
                impl_type=fn_rec.impl_type,
                pf=pf,
                local_vars=local_vars,
                imported_symbols=imported_symbols,
                imported_modules=imported_modules,
                global_symbols=global_symbols,
                resolve_method=_resolve_method,
                add_edge=_add_edge,
            )

    def _walk_calls(
        self,
        *,
        node: Node,
        scope_id: str,
        impl_type: str,
        pf: _ParsedRustFile,
        local_vars: dict[str, str],
        imported_symbols: dict[str, tuple[str, str, str]],
        imported_modules: dict[str, str],
        global_symbols: dict[str, dict[str, str]],
        resolve_method,
        add_edge,
    ) -> None:
        src_bytes = pf.src_bytes
        stack = [node]
        while stack:
            cur = stack.pop()
            if cur.type == "let_declaration":
                self._record_let_type(cur, src_bytes, impl_type, local_vars)
            elif cur.type == "call_expression":
                fn_node = cur.child_by_field_name("function")
                lineno = cur.start_point[0] + 1
                tgt = self._resolve_call_expr(
                    fn_node=fn_node,
                    impl_type=impl_type,
                    pf=pf,
                    local_vars=local_vars,
                    imported_symbols=imported_symbols,
                    imported_modules=imported_modules,
                    global_symbols=global_symbols,
                    resolve_method=resolve_method,
                )
                if tgt and tgt != scope_id:
                    add_edge(scope_id, tgt, EdgeKind.CALLS, lineno)
            stack.extend(reversed(cur.named_children))

    @staticmethod
    def _record_let_type(
        decl: Node,
        src_bytes: bytes,
        impl_type: str,
        local_vars: dict[str, str],
    ) -> None:
        pat = decl.child_by_field_name("pattern")
        if pat is None or pat.type != "identifier":
            return
        var_name = _node_text(pat, src_bytes).strip()
        if not var_name:
            return
        typ_node = decl.child_by_field_name("type")
        if typ_node is not None:
            t_name = _strip_rust_type_name(_node_text(typ_node, src_bytes))
            if t_name:
                local_vars[var_name] = t_name
                return
        val_node = decl.child_by_field_name("value")
        if val_node is None:
            return
        if val_node.type == "struct_expression":
            t_name = _strip_rust_type_name(
                _node_text(val_node.child_by_field_name("name"), src_bytes)
            )
            if t_name == "Self" and impl_type:
                t_name = impl_type
            if t_name:
                local_vars[var_name] = t_name
        elif val_node.type == "call_expression":
            fn_node = val_node.child_by_field_name("function")
            if fn_node is not None and fn_node.type == "scoped_identifier":
                parts = [
                    p.strip()
                    for p in _node_text(fn_node, src_bytes).split("::")
                    if p.strip()
                ]
                if len(parts) >= 2:
                    head = parts[-2]
                    if head == "Self" and impl_type:
                        head = impl_type
                    if head and head[0].isupper():
                        local_vars[var_name] = _strip_rust_type_name(head)

    @staticmethod
    def _resolve_call_expr(
        *,
        fn_node: Node | None,
        impl_type: str,
        pf: _ParsedRustFile,
        local_vars: dict[str, str],
        imported_symbols: dict[str, tuple[str, str, str]],
        imported_modules: dict[str, str],
        global_symbols: dict[str, dict[str, str]],
        resolve_method,
    ) -> str | None:
        if fn_node is None:
            return None
        src_bytes = pf.src_bytes

        if fn_node.type == "identifier":
            name = _node_text(fn_node, src_bytes).strip()
            if name in pf.symbol_map:
                return pf.symbol_map[name]
            if name in imported_symbols:
                return imported_symbols[name][1]
            return None

        if fn_node.type == "scoped_identifier":
            raw = _node_text(fn_node, src_bytes).strip()
            parts = [p.strip() for p in raw.split("::") if p.strip()]
            if len(parts) < 2:
                return None
            head = parts[-2]
            member = parts[-1]
            if head == "Self" and impl_type:
                head = impl_type
            if head in imported_modules:
                mod_file = imported_modules[head]
                return global_symbols.get(mod_file, {}).get(member)
            tgt = resolve_method(_strip_rust_type_name(head), member)
            if tgt:
                return tgt
            return None

        if fn_node.type == "field_expression":
            val_node = fn_node.child_by_field_name("value")
            field_node = fn_node.child_by_field_name("field")
            method_name = _node_text(field_node, src_bytes).strip()
            if val_node is None or not method_name:
                return None
            if val_node.type == "self" and impl_type:
                return resolve_method(impl_type, method_name)
            if val_node.type == "identifier":
                var_name = _node_text(val_node, src_bytes).strip()
                t_name = local_vars.get(var_name)
                if t_name:
                    return resolve_method(t_name, method_name)
                return resolve_method(var_name, method_name)
            elif val_node.type == "call_expression":
                inner_fn = val_node.child_by_field_name("function")
                if inner_fn is not None and inner_fn.type == "scoped_identifier":
                    parts = [
                        p.strip()
                        for p in _node_text(inner_fn, src_bytes).split("::")
                        if p.strip()
                    ]
                    if len(parts) >= 2:
                        head = impl_type if parts[-2] == "Self" and impl_type else parts[-2]
                        if head and head[0].isupper():
                            return resolve_method(_strip_rust_type_name(head), method_name)
        return None
