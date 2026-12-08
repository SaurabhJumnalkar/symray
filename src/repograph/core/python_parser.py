"""Python AST parser extracting symbols, complexity, entrypoints, and proof-backed edges."""

from __future__ import annotations

import ast
import os
from dataclasses import dataclass
from pathlib import Path

from repograph.core.models import (
    DependencyEdge,
    EdgeKind,
    NodeKind,
    ParseError,
    ParseResult,
    SymbolNode,
)
from repograph.core.parser_base import BaseParser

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
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        ".agents",
    }
)

ROUTE_DECORATOR_ATTRS = frozenset(
    {
        "get",
        "post",
        "put",
        "delete",
        "patch",
        "options",
        "head",
        "route",
        "websocket",
        "api_route",
        "on_event",
        "middleware",
    }
)

CLI_DECORATOR_ATTRS = frozenset({"command", "callback", "group"})


def _trim_snippet(lines: list[str], lineno: int) -> str:
    """Return a single-line source snippet at `lineno` capped at 200 characters."""
    if lineno < 1 or lineno > len(lines):
        return ""
    raw = lines[lineno - 1].strip()
    if len(raw) > MAX_SNIPPET_LEN:
        return raw[: MAX_SNIPPET_LEN - 3] + "..."
    return raw


def _is_test_path(rel_posix: str) -> bool:
    parts = rel_posix.split("/")
    filename = parts[-1]
    if any(part in {"tests", "test"} for part in parts[:-1]):
        return True
    return filename.startswith("test_") or filename.endswith("_test.py")


def _compute_cyclomatic_complexity(node: ast.AST) -> int:
    """Compute McCabe cyclomatic complexity for a function or module body."""
    complexity = 1

    def _visit(current: ast.AST, is_root: bool = False) -> None:
        nonlocal complexity
        if not is_root and isinstance(
            current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ):
            return

        if isinstance(
            current,
            (ast.If, ast.IfExp, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler),
        ):
            complexity += 1
        elif isinstance(current, ast.BoolOp):
            complexity += max(0, len(current.values) - 1)
        elif isinstance(current, ast.comprehension):
            complexity += len(current.ifs)
        elif hasattr(ast, "match_case") and isinstance(current, ast.match_case):
            complexity += 1

        for child in ast.iter_child_nodes(current):
            _visit(child, is_root=False)

    _visit(node, is_root=True)
    return complexity


def _is_overload_decorator(dec: ast.expr) -> bool:
    """Return True if `dec` is `@overload` or `@typing.overload` / `@t.overload`."""
    target = dec.func if isinstance(dec, ast.Call) else dec
    if isinstance(target, ast.Name):
        return target.id == "overload"
    if isinstance(target, ast.Attribute):
        return target.attr == "overload"
    return False


def _decorator_matches_entrypoint(dec: ast.expr) -> bool:
    """Detect FastAPI/Flask/Typer/Click route or CLI decorators."""
    target = dec.func if isinstance(dec, ast.Call) else dec
    if isinstance(target, ast.Attribute):
        return target.attr in ROUTE_DECORATOR_ATTRS or target.attr in CLI_DECORATOR_ATTRS
    if isinstance(target, ast.Name):
        return target.id in CLI_DECORATOR_ATTRS or target.id in ROUTE_DECORATOR_ATTRS
    return False


def _is_main_guard(stmt: ast.If) -> bool:
    """Check whether an `if` statement is `if __name__ == '__main__':`."""
    test = stmt.test
    if not isinstance(test, ast.Compare) or len(test.ops) != 1 or len(test.comparators) != 1:
        return False
    if not isinstance(test.ops[0], ast.Eq):
        return False
    left, right = test.left, test.comparators[0]
    if isinstance(left, ast.Name) and left.id == "__name__":
        return isinstance(right, ast.Constant) and right.value == "__main__"
    if isinstance(right, ast.Name) and right.id == "__name__":
        return isinstance(left, ast.Constant) and left.value == "__main__"
    return False


def _dotted_name(expr: ast.expr) -> str | None:
    """Extract dotted identifier path from nested Attribute/Name AST nodes."""
    parts: list[str] = []
    cur: ast.expr = expr
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        return ".".join(reversed(parts))
    return None


@dataclass(slots=True)
class _ParsedFile:
    rel_path: str
    source: str
    lines: list[str]
    tree: ast.Module
    nodes: list[SymbolNode]
    edges: list[DependencyEdge]
    symbol_map: dict[str, str]
    main_called_names: set[str]


class PythonAstParser(BaseParser):
    """Deterministic Python AST parser extracting nodes, complexity, and proof-backed edges."""

    extensions: tuple[str, ...] = (".py",)

    def parse_directory(self, root_path: Path, max_files: int = 1500) -> ParseResult:
        """Walk `root_path` safely (skipping symlinks) and parse all Python files."""
        root = root_path.resolve()
        if not root.is_dir():
            raise ValueError(f"Path is not a directory: {root_path}")

        py_files = self._collect_python_files(root, max_files=max_files)
        module_index = self._build_module_index(py_files)

        parsed_files: list[_ParsedFile] = []
        errors: list[ParseError] = []

        for rel_path in py_files:
            full_path = root / rel_path
            try:
                source = full_path.read_text(encoding="utf-8-sig", errors="replace")
                parsed = self._parse_ast(rel_path, source)
                parsed_files.append(parsed)
            except SyntaxError as exc:
                errors.append(
                    ParseError(
                        file_path=rel_path,
                        error=f"SyntaxError at line {exc.lineno}: {exc.msg}",
                    )
                )
            except OSError as exc:
                errors.append(ParseError(file_path=rel_path, error=str(exc)))

        global_symbols: dict[str, dict[str, str]] = {
            pf.rel_path: pf.symbol_map for pf in parsed_files
        }

        all_nodes: list[SymbolNode] = []
        all_edges: list[DependencyEdge] = []

        for pf in parsed_files:
            self._resolve_imports_and_calls(pf, module_index, global_symbols)
            all_nodes.extend(pf.nodes)
            all_edges.extend(pf.edges)

        return ParseResult(nodes=all_nodes, edges=all_edges, errors=errors)

    def parse_file(
        self,
        file_path: str,
        source: str,
        module_index: dict[str, str] | None = None,
    ) -> ParseResult:
        """Parse a single Python source string."""
        rel_path = file_path.replace("\\", "/").lstrip("./")
        idx = dict(module_index) if module_index else {}
        mod_name = self._path_to_module(rel_path)
        if mod_name:
            idx.setdefault(mod_name, rel_path)

        try:
            pf = self._parse_ast(rel_path, source)
        except SyntaxError as exc:
            return ParseResult(
                errors=[
                    ParseError(
                        file_path=rel_path,
                        error=f"SyntaxError at line {exc.lineno}: {exc.msg}",
                    )
                ]
            )

        self._resolve_imports_and_calls(pf, idx, {rel_path: pf.symbol_map})
        return ParseResult(nodes=pf.nodes, edges=pf.edges, errors=[])

    def _collect_python_files(self, root: Path, max_files: int) -> list[str]:
        """Collect relative POSIX `.py` paths under `root`, skipping symlinks and build dirs."""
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
                    if name in IGNORED_DIRS or name.startswith(".") or name.endswith(".egg-info"):
                        continue
                    _walk(Path(entry.path))
                elif entry.is_file(follow_symlinks=False) and name.endswith(".py"):
                    rel = Path(entry.path).relative_to(root).as_posix()
                    collected.append(rel)
                    if len(collected) > max_files:
                        raise ValueError(
                            f"Repository exceeds maximum Python file limit ({max_files})."
                        )

        _walk(root)
        collected.sort()
        return collected

    @staticmethod
    def _path_to_module(rel_path: str) -> str:
        if rel_path.endswith("/__init__.py"):
            return rel_path[: -len("/__init__.py")].replace("/", ".")
        if rel_path == "__init__.py":
            return ""
        if rel_path.endswith(".py"):
            return rel_path[:-3].replace("/", ".")
        return ""

    def _build_module_index(self, py_files: list[str]) -> dict[str, str]:
        """Map dotted Python module names to POSIX relative file paths."""
        index: dict[str, str] = {}
        for rel_path in py_files:
            mod = self._path_to_module(rel_path)
            if mod:
                index[mod] = rel_path
                if mod.startswith("src."):
                    stripped = mod[4:]
                    index.setdefault(stripped, rel_path)
        return index

    def _parse_ast(self, rel_path: str, source: str) -> _ParsedFile:
        """Extract deduplicated file, class, and function nodes plus containment edges."""
        tree = ast.parse(source, filename=rel_path)
        lines = source.splitlines()
        total_lines = max(1, len(lines))
        is_test_file = _is_test_path(rel_path)

        node_entries: dict[str, tuple[SymbolNode, bool, str]] = {}
        symbol_map: dict[str, str] = {}
        main_called_names: set[str] = set()
        has_main_guard = False

        for stmt in tree.body:
            if isinstance(stmt, ast.If) and _is_main_guard(stmt):
                has_main_guard = True
                for sub in ast.walk(stmt):
                    if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name):
                        main_called_names.add(sub.func.id)

        file_doc = ast.get_docstring(tree) or ""
        file_node = SymbolNode(
            id=rel_path,
            kind=NodeKind.FILE,
            name=rel_path.rsplit("/", 1)[-1],
            file_path=rel_path,
            start_line=1,
            end_line=total_lines,
            complexity=1,
            is_test=is_test_file,
            is_entrypoint=has_main_guard,
            docstring=file_doc,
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
                # Concrete definition always supersedes @overload stub
                node_entries[node.id] = (node, False, parent_id)
                return
            if not prev_overload and is_overload:
                return

            # Merge non-overload duplicates (e.g. @property + @x.setter or if/else branches)
            merged = prev_node.model_copy(
                update={
                    "complexity": max(prev_node.complexity, node.complexity),
                    "is_test": prev_node.is_test or node.is_test,
                    "is_entrypoint": prev_node.is_entrypoint or node.is_entrypoint,
                    "docstring": prev_node.docstring or node.docstring,
                }
            )
            node_entries[node.id] = (merged, prev_overload and is_overload, prev_parent)

        def _iter_block_defs(
            stmts: list[ast.stmt],
        ) -> list[ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef]:
            found: list[ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef] = []
            for stmt in stmts:
                if isinstance(stmt, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    found.append(stmt)
                elif isinstance(stmt, ast.If):
                    found.extend(_iter_block_defs(stmt.body))
                    found.extend(_iter_block_defs(stmt.orelse))
                elif isinstance(stmt, ast.Try) or (
                    hasattr(ast, "TryStar") and isinstance(stmt, ast.TryStar)
                ):
                    found.extend(_iter_block_defs(stmt.body))
                    for handler in stmt.handlers:
                        found.extend(_iter_block_defs(handler.body))
                    found.extend(_iter_block_defs(stmt.orelse))
                    found.extend(_iter_block_defs(stmt.finalbody))
                elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                    found.extend(_iter_block_defs(stmt.body))
                elif hasattr(ast, "Match") and isinstance(stmt, ast.Match):
                    for case in stmt.cases:
                        found.extend(_iter_block_defs(case.body))
            return found

        def _collect_from_class(cls_stmt: ast.ClassDef) -> None:
            cls_id = f"{rel_path}::{cls_stmt.name}"
            cls_is_test = is_test_file or cls_stmt.name.startswith("Test")
            cls_node = SymbolNode(
                id=cls_id,
                kind=NodeKind.CLASS,
                name=cls_stmt.name,
                file_path=rel_path,
                start_line=cls_stmt.lineno,
                end_line=cls_stmt.end_lineno or cls_stmt.lineno,
                complexity=1,
                is_test=cls_is_test,
                is_entrypoint=False,
                docstring=ast.get_docstring(cls_stmt) or "",
            )
            _register_symbol(cls_node, parent_id=rel_path, is_overload=False)
            symbol_map[cls_stmt.name] = cls_id

            for member in _iter_block_defs(cls_stmt.body):
                if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    qual_name = f"{cls_stmt.name}.{member.name}"
                    fn_id = f"{rel_path}::{qual_name}"
                    fn_is_overload = any(
                        _is_overload_decorator(d) for d in member.decorator_list
                    )
                    fn_is_test = cls_is_test or member.name.startswith("test_")
                    fn_is_entry = any(
                        _decorator_matches_entrypoint(d) for d in member.decorator_list
                    )
                    if fn_is_entry:
                        file_node.is_entrypoint = True
                    fn_node = SymbolNode(
                        id=fn_id,
                        kind=NodeKind.FUNCTION,
                        name=qual_name,
                        file_path=rel_path,
                        start_line=member.lineno,
                        end_line=member.end_lineno or member.lineno,
                        complexity=_compute_cyclomatic_complexity(member),
                        is_test=fn_is_test,
                        is_entrypoint=fn_is_entry,
                        docstring=ast.get_docstring(member) or "",
                    )
                    _register_symbol(fn_node, parent_id=cls_id, is_overload=fn_is_overload)
                    symbol_map[qual_name] = fn_id

        for stmt in _iter_block_defs(tree.body):
            if isinstance(stmt, ast.ClassDef):
                _collect_from_class(stmt)
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fn_id = f"{rel_path}::{stmt.name}"
                fn_is_overload = any(_is_overload_decorator(d) for d in stmt.decorator_list)
                fn_is_test = is_test_file or stmt.name.startswith("test_")
                fn_is_entry = any(
                    _decorator_matches_entrypoint(d) for d in stmt.decorator_list
                ) or (stmt.name in main_called_names)
                if fn_is_entry:
                    file_node.is_entrypoint = True
                fn_node = SymbolNode(
                    id=fn_id,
                    kind=NodeKind.FUNCTION,
                    name=stmt.name,
                    file_path=rel_path,
                    start_line=stmt.lineno,
                    end_line=stmt.end_lineno or stmt.lineno,
                    complexity=_compute_cyclomatic_complexity(stmt),
                    is_test=fn_is_test,
                    is_entrypoint=fn_is_entry,
                    docstring=ast.get_docstring(stmt) or "",
                )
                _register_symbol(fn_node, parent_id=rel_path, is_overload=fn_is_overload)
                symbol_map[stmt.name] = fn_id

        nodes = [entry[0] for entry in node_entries.values()]
        edges = [
            DependencyEdge(
                source_id=parent_id,
                target_id=node.id,
                kind=EdgeKind.CONTAINS,
                source_line=node.start_line,
                snippet=_trim_snippet(lines, node.start_line),
            )
            for node, _is_ov, parent_id in node_entries.values()
            if parent_id
        ]

        return _ParsedFile(
            rel_path=rel_path,
            source=source,
            lines=lines,
            tree=tree,
            nodes=nodes,
            edges=edges,
            symbol_map=symbol_map,
            main_called_names=main_called_names,
        )

    def _resolve_imports_and_calls(
        self,
        pf: _ParsedFile,
        module_index: dict[str, str],
        global_symbols: dict[str, dict[str, str]],
    ) -> None:
        """Resolve import and call edges against repo modules and symbols."""
        # local alias -> (target_file_path, optional_symbol_name_in_target_file)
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
                    snippet=_trim_snippet(pf.lines, lineno),
                )
            )

        current_pkg_parts = self._package_parts(pf.rel_path)

        # 1. Resolve all import statements in the module
        for node in ast.walk(pf.tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    target_file = self._lookup_module(alias.name, module_index)
                    if target_file:
                        _add_edge(pf.rel_path, target_file, EdgeKind.IMPORTS, node.lineno)
                        bound = alias.asname or alias.name.split(".")[0]
                        # Without `as`, bind top-level package if known, else full alias
                        if alias.asname:
                            imported_bindings[bound] = (target_file, None)
                        else:
                            top_file = self._lookup_module(bound, module_index) or target_file
                            imported_bindings[bound] = (top_file, None)
                            imported_bindings[alias.name] = (target_file, None)

            elif isinstance(node, ast.ImportFrom):
                base_mod = self._resolve_import_from_base(
                    current_pkg_parts, node.module, node.level
                )
                for alias in node.names:
                    if alias.name == "*":
                        if base_mod:
                            target_file = self._lookup_module(base_mod, module_index)
                            if target_file:
                                _add_edge(pf.rel_path, target_file, EdgeKind.IMPORTS, node.lineno)
                        continue

                    candidate_submod = (
                        f"{base_mod}.{alias.name}" if base_mod else alias.name
                    )
                    submod_file = self._lookup_module(candidate_submod, module_index)
                    base_file = self._lookup_module(base_mod, module_index) if base_mod else None
                    bound = alias.asname or alias.name

                    if submod_file:
                        _add_edge(pf.rel_path, submod_file, EdgeKind.IMPORTS, node.lineno)
                        imported_bindings[bound] = (submod_file, None)
                    elif base_file:
                        target_sym_id = global_symbols.get(base_file, {}).get(alias.name)
                        target_id = target_sym_id or base_file
                        _add_edge(pf.rel_path, target_id, EdgeKind.IMPORTS, node.lineno)
                        imported_bindings[bound] = (
                            base_file,
                            alias.name if target_sym_id else None,
                        )

        # 2. Walk scopes to resolve calls with accurate enclosing source_id
        self._walk_calls_in_block(
            pf=pf,
            stmts=pf.tree.body,
            scope_id=pf.rel_path,
            current_class=None,
            imported_bindings=imported_bindings,
            global_symbols=global_symbols,
            local_var_types={},
            add_edge=_add_edge,
        )

    def _walk_calls_in_block(
        self,
        pf: _ParsedFile,
        stmts: list[ast.stmt],
        scope_id: str,
        current_class: str | None,
        imported_bindings: dict[str, tuple[str, str | None]],
        global_symbols: dict[str, dict[str, str]],
        local_var_types: dict[str, tuple[str, str]],
        add_edge,
        *,
        in_function: bool = False,
    ) -> None:
        for stmt in stmts:
            if not in_function and isinstance(stmt, ast.ClassDef):
                cls_id = f"{pf.rel_path}::{stmt.name}"
                self._walk_calls_in_block(
                    pf=pf,
                    stmts=stmt.body,
                    scope_id=cls_id,
                    current_class=stmt.name,
                    imported_bindings=imported_bindings,
                    global_symbols=global_symbols,
                    local_var_types={},
                    add_edge=add_edge,
                    in_function=False,
                )
            elif not in_function and isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if any(_is_overload_decorator(d) for d in stmt.decorator_list):
                    continue
                qual = f"{current_class}.{stmt.name}" if current_class else stmt.name
                fn_id = f"{pf.rel_path}::{qual}"
                self._walk_calls_in_block(
                    pf=pf,
                    stmts=stmt.body,
                    scope_id=fn_id,
                    current_class=current_class,
                    imported_bindings=imported_bindings,
                    global_symbols=global_symbols,
                    local_var_types={},
                    add_edge=add_edge,
                    in_function=True,
                )
            elif not in_function and isinstance(stmt, ast.If):
                self._extract_calls_from_expr_tree(
                    pf=pf,
                    node=stmt.test,
                    scope_id=scope_id,
                    current_class=current_class,
                    imported_bindings=imported_bindings,
                    global_symbols=global_symbols,
                    local_var_types=local_var_types,
                    add_edge=add_edge,
                )
                self._walk_calls_in_block(
                    pf=pf,
                    stmts=stmt.body,
                    scope_id=scope_id,
                    current_class=current_class,
                    imported_bindings=imported_bindings,
                    global_symbols=global_symbols,
                    local_var_types=local_var_types,
                    add_edge=add_edge,
                    in_function=False,
                )
                self._walk_calls_in_block(
                    pf=pf,
                    stmts=stmt.orelse,
                    scope_id=scope_id,
                    current_class=current_class,
                    imported_bindings=imported_bindings,
                    global_symbols=global_symbols,
                    local_var_types=local_var_types,
                    add_edge=add_edge,
                    in_function=False,
                )
            elif not in_function and (
                isinstance(stmt, ast.Try)
                or (hasattr(ast, "TryStar") and isinstance(stmt, ast.TryStar))
            ):
                self._walk_calls_in_block(
                    pf=pf,
                    stmts=stmt.body,
                    scope_id=scope_id,
                    current_class=current_class,
                    imported_bindings=imported_bindings,
                    global_symbols=global_symbols,
                    local_var_types=local_var_types,
                    add_edge=add_edge,
                    in_function=False,
                )
                for handler in stmt.handlers:
                    self._walk_calls_in_block(
                        pf=pf,
                        stmts=handler.body,
                        scope_id=scope_id,
                        current_class=current_class,
                        imported_bindings=imported_bindings,
                        global_symbols=global_symbols,
                        local_var_types=local_var_types,
                        add_edge=add_edge,
                        in_function=False,
                    )
                self._walk_calls_in_block(
                    pf=pf,
                    stmts=stmt.orelse,
                    scope_id=scope_id,
                    current_class=current_class,
                    imported_bindings=imported_bindings,
                    global_symbols=global_symbols,
                    local_var_types=local_var_types,
                    add_edge=add_edge,
                    in_function=False,
                )
                self._walk_calls_in_block(
                    pf=pf,
                    stmts=stmt.finalbody,
                    scope_id=scope_id,
                    current_class=current_class,
                    imported_bindings=imported_bindings,
                    global_symbols=global_symbols,
                    local_var_types=local_var_types,
                    add_edge=add_edge,
                    in_function=False,
                )
            elif not in_function and isinstance(stmt, (ast.With, ast.AsyncWith)):
                for item in stmt.items:
                    self._extract_calls_from_expr_tree(
                        pf=pf,
                        node=item,
                        scope_id=scope_id,
                        current_class=current_class,
                        imported_bindings=imported_bindings,
                        global_symbols=global_symbols,
                        local_var_types=local_var_types,
                        add_edge=add_edge,
                    )
                self._walk_calls_in_block(
                    pf=pf,
                    stmts=stmt.body,
                    scope_id=scope_id,
                    current_class=current_class,
                    imported_bindings=imported_bindings,
                    global_symbols=global_symbols,
                    local_var_types=local_var_types,
                    add_edge=add_edge,
                    in_function=False,
                )
            elif not in_function and hasattr(ast, "Match") and isinstance(stmt, ast.Match):
                self._extract_calls_from_expr_tree(
                    pf=pf,
                    node=stmt.subject,
                    scope_id=scope_id,
                    current_class=current_class,
                    imported_bindings=imported_bindings,
                    global_symbols=global_symbols,
                    local_var_types=local_var_types,
                    add_edge=add_edge,
                )
                for case in stmt.cases:
                    self._walk_calls_in_block(
                        pf=pf,
                        stmts=case.body,
                        scope_id=scope_id,
                        current_class=current_class,
                        imported_bindings=imported_bindings,
                        global_symbols=global_symbols,
                        local_var_types=local_var_types,
                        add_edge=add_edge,
                        in_function=False,
                    )
            else:
                self._extract_calls_from_expr_tree(
                    pf=pf,
                    node=stmt,
                    scope_id=scope_id,
                    current_class=current_class,
                    imported_bindings=imported_bindings,
                    global_symbols=global_symbols,
                    local_var_types=local_var_types,
                    add_edge=add_edge,
                )

    def _extract_calls_from_expr_tree(
        self,
        pf: _ParsedFile,
        node: ast.AST,
        scope_id: str,
        current_class: str | None,
        imported_bindings: dict[str, tuple[str, str | None]],
        global_symbols: dict[str, dict[str, str]],
        local_var_types: dict[str, tuple[str, str]],
        add_edge,
    ) -> None:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            inferred = self._resolve_instantiated_class(
                pf, node.value.func, imported_bindings, global_symbols
            )
            if inferred:
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name):
                        local_var_types[tgt.id] = inferred
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and isinstance(node.value, ast.Call)
        ):
            inferred = self._resolve_instantiated_class(
                pf, node.value.func, imported_bindings, global_symbols
            )
            if inferred:
                local_var_types[node.target.id] = inferred

        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if isinstance(child, ast.Call):
                target_id = self._resolve_call_target(
                    pf=pf,
                    func_expr=child.func,
                    current_class=current_class,
                    imported_bindings=imported_bindings,
                    global_symbols=global_symbols,
                    local_var_types=local_var_types,
                )
                if target_id and target_id != scope_id:
                    add_edge(scope_id, target_id, EdgeKind.CALLS, child.lineno)
            self._extract_calls_from_expr_tree(
                pf=pf,
                node=child,
                scope_id=scope_id,
                current_class=current_class,
                imported_bindings=imported_bindings,
                global_symbols=global_symbols,
                local_var_types=local_var_types,
                add_edge=add_edge,
            )

    @staticmethod
    def _resolve_instantiated_class(
        pf: _ParsedFile,
        func_expr: ast.expr,
        imported_bindings: dict[str, tuple[str, str | None]],
        global_symbols: dict[str, dict[str, str]],
    ) -> tuple[str, str] | None:
        """If `func_expr` refers to a known class, return `(file_path, class_name)`."""
        if isinstance(func_expr, ast.Name):
            name = func_expr.id
            if name in pf.symbol_map:
                sym_id = pf.symbol_map[name]
                if f"{pf.rel_path}::{name}" == sym_id and "." not in name:
                    return (pf.rel_path, name)
            binding = imported_bindings.get(name)
            if binding and binding[1]:
                return (binding[0], binding[1])
        elif isinstance(func_expr, ast.Attribute) and isinstance(func_expr.value, ast.Name):
            binding = imported_bindings.get(func_expr.value.id)
            if binding and binding[1] is None:
                target_file = binding[0]
                if func_expr.attr in global_symbols.get(target_file, {}):
                    return (target_file, func_expr.attr)
        return None

    @staticmethod
    def _resolve_call_target(
        pf: _ParsedFile,
        func_expr: ast.expr,
        current_class: str | None,
        imported_bindings: dict[str, tuple[str, str | None]],
        global_symbols: dict[str, dict[str, str]],
        local_var_types: dict[str, tuple[str, str]],
    ) -> str | None:
        if isinstance(func_expr, ast.Name):
            name = func_expr.id
            if name in pf.symbol_map:
                return pf.symbol_map[name]
            binding = imported_bindings.get(name)
            if binding:
                target_file, target_sym = binding
                if target_sym:
                    return global_symbols.get(target_file, {}).get(target_sym)
                return target_file
            return None

        if isinstance(func_expr, ast.Attribute):
            dotted = _dotted_name(func_expr)
            if isinstance(func_expr.value, ast.Name):
                obj = func_expr.value.id
                attr = func_expr.attr

                if obj in {"self", "cls"} and current_class:
                    return pf.symbol_map.get(f"{current_class}.{attr}")

                if obj in pf.symbol_map:
                    return pf.symbol_map.get(f"{obj}.{attr}")

                if obj in local_var_types:
                    var_file, var_cls = local_var_types[obj]
                    method_id = global_symbols.get(var_file, {}).get(f"{var_cls}.{attr}")
                    if method_id:
                        return method_id

                binding = imported_bindings.get(obj)
                if binding:
                    target_file, target_sym = binding
                    target_syms = global_symbols.get(target_file, {})
                    if target_sym:
                        return target_syms.get(f"{target_sym}.{attr}") or target_syms.get(
                            target_sym
                        )
                    return target_syms.get(attr) or target_file

            if dotted:
                parts = dotted.split(".")
                for split_idx in range(len(parts) - 1, 0, -1):
                    mod_prefix = ".".join(parts[:split_idx])
                    rest = ".".join(parts[split_idx:])
                    binding = imported_bindings.get(mod_prefix)
                    if binding:
                        target_file, _ = binding
                        target_syms = global_symbols.get(target_file, {})
                        return target_syms.get(rest) or target_file

        return None

    @staticmethod
    def _package_parts(rel_path: str) -> list[str]:
        parts = rel_path.split("/")
        return parts[:-1]

    @staticmethod
    def _resolve_import_from_base(
        pkg_parts: list[str],
        module: str | None,
        level: int,
    ) -> str:
        if level == 0:
            return module or ""
        up = level - 1
        if up > len(pkg_parts):
            return ""
        base_parts = pkg_parts[: len(pkg_parts) - up]
        if module:
            return ".".join([*base_parts, module])
        return ".".join(base_parts)

    @staticmethod
    def _lookup_module(module_name: str, module_index: dict[str, str]) -> str | None:
        if not module_name:
            return None
        return module_index.get(module_name)
