"""Zero-dependency MCP JSON-RPC 2.0 server for SymRay (stdio + streamable HTTP)."""

from __future__ import annotations

import json
import logging
import sys
from collections import defaultdict, deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TextIO

from symray import __version__
from symray.core.analyzer import GraphAnalyzer
from symray.core.models import DependencyEdge, EdgeKind, NodeKind, SymbolNode
from symray.core.store import GraphStore

SUPPORTED_PROTOCOL_VERSIONS: tuple[str, ...] = ("2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL_VERSION = "2025-03-26"

_BASE_TOOLS: tuple[dict[str, Any], ...] = (
    {
        "name": "repo_overview",
        "description": (
            "Return repository node/edge counts, language breakdown, top architectural hubs, "
            "and complexity hotspots for quick orientation."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "search_symbols",
        "description": (
            "Search indexed files, classes, and functions by name or path substring."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Symbol name, ID, or file path substring to search for.",
                },
                "kind": {
                    "type": "string",
                    "enum": ["file", "class", "function"],
                    "description": "Optional node kind filter.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50,
                    "default": 20,
                    "description": "Maximum results to return (default 20, max 50).",
                },
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "symbol_context",
        "description": (
            "Inspect a symbol's metadata, parent container, docstring, and 1-hop callers/callees."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Exact node ID (e.g. 'pkg/a.py::fn') or symbol name.",
                },
            },
            "required": ["symbol"],
            "additionalProperties": False,
        },
    },
    {
        "name": "blast_radius",
        "description": (
            "Compute deterministic upstream callers, downstream callees, and affected tests "
            "for a symbol."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Exact node ID or symbol name.",
                },
                "depth": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 4,
                    "default": 2,
                    "description": "Traversal depth in hops (default 2, max 4).",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "default": 50,
                    "description": "Maximum nodes per direction to return (default 50, max 100).",
                },
            },
            "required": ["symbol"],
            "additionalProperties": False,
        },
    },
    {
        "name": "trace_path",
        "description": (
            "Find the deterministic shortest call/import path between two symbols."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Starting symbol ID or name.",
                },
                "target": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Destination symbol ID or name.",
                },
                "max_depth": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 10,
                    "default": 6,
                    "description": "Maximum hop length allowed (default 6, max 10).",
                },
            },
            "required": ["source", "target"],
            "additionalProperties": False,
        },
    },
    {
        "name": "health_xray",
        "description": (
            "Return architectural health metrics: circular imports, hub files, complexity "
            "hotspots, and orphan/dead-code candidates."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 30,
                    "default": 15,
                    "description": "Maximum items per category (default 15, max 30).",
                },
            },
            "additionalProperties": False,
        },
    },
)

_REINDEX_TOOL: dict[str, Any] = {
    "name": "reindex_repo",
    "description": (
        "Re-index the active local repository into the SymRay graph store after file edits."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    },
}


class ToolExecutionError(Exception):
    """Raised when an MCP tool receives invalid input or references missing data."""


def get_tool_definitions(*, include_reindex: bool = False) -> list[dict[str, Any]]:
    """Return MCP tool definitions, optionally including local-only `reindex_repo`."""
    tools = [dict(t) for t in _BASE_TOOLS]
    if include_reindex:
        tools.append(dict(_REINDEX_TOOL))
    return tools


def _clamp_int(value: Any, *, name: str, default: int, minimum: int, maximum: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolExecutionError(f"Parameter '{name}' must be an integer.")
    return max(minimum, min(maximum, value))


def _require_str(args: dict[str, Any], name: str) -> str:
    raw = args.get(name)
    if not isinstance(raw, str) or not raw.strip():
        raise ToolExecutionError(f"Parameter '{name}' must be a non-empty string.")
    return raw.strip()


def _node_summary(node: SymbolNode) -> dict[str, Any]:
    return {
        "id": node.id,
        "name": node.name,
        "kind": node.kind.value,
        "file_path": node.file_path,
        "start_line": node.start_line,
        "end_line": node.end_line,
    }


def _resolve_symbol(
    nodes: list[SymbolNode],
    query: str,
) -> tuple[SymbolNode | None, list[SymbolNode]]:
    """Resolve `query` to a unique `SymbolNode`, or return ambiguous candidates.

    Returns `(node, [])` on unique match, `(None, candidates)` on ambiguity,
    or raises `ToolExecutionError` when no symbols match.
    """
    cleaned = query.strip()
    if not cleaned:
        raise ToolExecutionError("Symbol query must not be empty.")

    by_id = {n.id: n for n in nodes}
    if cleaned in by_id:
        return by_id[cleaned], []

    exact_name = [n for n in nodes if n.name == cleaned]
    if len(exact_name) == 1:
        return exact_name[0], []
    if len(exact_name) > 1:
        exact_name.sort(key=lambda n: (n.file_path, n.start_line, n.id))
        return None, exact_name[:10]

    q_low = cleaned.lower()
    ci_exact = [
        n
        for n in nodes
        if n.id.lower() == q_low
        or n.name.lower() == q_low
        or n.name.rsplit(".", 1)[-1].lower() == q_low
        or n.file_path.lower() == q_low
        or n.id.lower().endswith(f"::{q_low}")
    ]
    if len(ci_exact) == 1:
        return ci_exact[0], []
    if len(ci_exact) > 1:
        ci_exact.sort(key=lambda n: (n.file_path, n.start_line, n.id))
        return None, ci_exact[:10]

    substr = [
        n
        for n in nodes
        if q_low in n.name.lower() or q_low in n.id.lower() or q_low in n.file_path.lower()
    ]
    if len(substr) == 1:
        return substr[0], []
    if len(substr) > 1:
        substr.sort(key=lambda n: (n.file_path, n.start_line, n.id))
        return None, substr[:10]

    raise ToolExecutionError(f"Symbol not found: {cleaned}")


def _tool_repo_overview(store: GraphStore) -> dict[str, Any]:
    meta = store.get_meta()
    nodes = store.get_nodes()
    edges = store.get_edges()
    report = GraphAnalyzer(store).analyze_health()

    file_count = sum(1 for n in nodes if n.kind == NodeKind.FILE)
    class_count = sum(1 for n in nodes if n.kind == NodeKind.CLASS)
    function_count = sum(1 for n in nodes if n.kind == NodeKind.FUNCTION)

    lang_counts: dict[str, int] = defaultdict(int)
    for node in nodes:
        if node.kind == NodeKind.FILE:
            lang_counts[node.language or "python"] += 1
    if not lang_counts and nodes:
        for node in nodes:
            lang_counts[node.language or "python"] += 1

    hotspots_src = report.high_complexity[:10]
    if not hotspots_src:
        hotspots_src = sorted(
            (
                n
                for n in nodes
                if n.kind == NodeKind.FUNCTION and not n.is_test and n.complexity > 1
            ),
            key=lambda n: (-n.complexity, n.file_path, n.start_line, n.id),
        )[:10]

    return {
        "repo_name": meta.repo_name,
        "ref": meta.ref,
        "commit_sha": meta.commit_sha,
        "counts": {
            "total_nodes": len(nodes),
            "files": file_count,
            "classes": class_count,
            "functions": function_count,
            "edges": len(edges),
        },
        "languages": dict(sorted(lang_counts.items())),
        "top_hubs": [
            {
                "file_path": h.file_path,
                "fan_in": h.fan_in,
                "symbol_count": h.symbol_count,
            }
            for h in report.hub_files[:10]
        ],
        "complexity_hotspots": [
            {
                "id": fn.id,
                "name": fn.name,
                "file_path": fn.file_path,
                "start_line": fn.start_line,
                "complexity": fn.complexity,
            }
            for fn in hotspots_src
        ],
    }


def _tool_search_symbols(store: GraphStore, args: dict[str, Any]) -> dict[str, Any]:
    query = _require_str(args, "query")
    kind_raw = args.get("kind")
    kind: NodeKind | None = None
    if kind_raw is not None:
        if not isinstance(kind_raw, str) or kind_raw not in {"file", "class", "function"}:
            raise ToolExecutionError("Parameter 'kind' must be one of: file, class, function.")
        kind = NodeKind(kind_raw)

    limit = _clamp_int(args.get("limit"), name="limit", default=20, minimum=1, maximum=50)
    nodes = store.get_nodes(kind=kind)
    q_low = query.lower()

    scored: list[tuple[int, str, int, SymbolNode]] = []
    for node in nodes:
        name_low = node.name.lower()
        leaf_low = name_low.rsplit(".", 1)[-1]
        id_low = node.id.lower()
        path_low = node.file_path.lower()

        if name_low == q_low or leaf_low == q_low or id_low == q_low:
            rank = 0
        elif name_low.startswith(q_low) or leaf_low.startswith(q_low):
            rank = 1
        elif q_low in name_low:
            rank = 2
        elif q_low in path_low or q_low in id_low:
            rank = 3
        else:
            continue
        scored.append((rank, node.file_path, node.start_line, node))

    scored.sort(key=lambda item: (item[0], item[1], item[2], item[3].id))
    matches = [item[3] for item in scored]
    return {
        "query": query,
        "total_matches": len(matches),
        "returned": min(len(matches), limit),
        "symbols": [_node_summary(n) for n in matches[:limit]],
    }


def _tool_symbol_context(store: GraphStore, args: dict[str, Any]) -> dict[str, Any]:
    query = _require_str(args, "symbol")
    nodes = store.get_nodes()
    target, candidates = _resolve_symbol(nodes, query)
    if target is None:
        return {
            "ambiguous": True,
            "query": query,
            "message": f"Multiple symbols match '{query}'. Pass an exact node ID.",
            "candidates": [_node_summary(c) for c in candidates],
        }

    nodes_by_id = {n.id: n for n in nodes}
    edges = store.get_edges()

    parent_node: SymbolNode | None = None
    callers: list[dict[str, Any]] = []
    callees: list[dict[str, Any]] = []

    for edge in edges:
        if edge.kind == EdgeKind.CONTAINS and edge.target_id == target.id:
            parent_node = nodes_by_id.get(edge.source_id)
        elif edge.kind in {EdgeKind.CALLS, EdgeKind.IMPORTS}:
            if edge.target_id == target.id and edge.source_id != target.id:
                src = nodes_by_id.get(edge.source_id)
                callers.append(
                    {
                        "id": edge.source_id,
                        "name": src.name if src else edge.source_id,
                        "kind": src.kind.value if src else "unknown",
                        "edge_kind": edge.kind.value,
                        "file_path": src.file_path if src else edge.source_id.split("::", 1)[0],
                        "source_line": edge.source_line,
                    }
                )
            elif edge.source_id == target.id and edge.target_id != target.id:
                tgt = nodes_by_id.get(edge.target_id)
                callees.append(
                    {
                        "id": edge.target_id,
                        "name": tgt.name if tgt else edge.target_id,
                        "kind": tgt.kind.value if tgt else "unknown",
                        "edge_kind": edge.kind.value,
                        "file_path": tgt.file_path if tgt else edge.target_id.split("::", 1)[0],
                        "source_line": edge.source_line,
                    }
                )

    callers.sort(key=lambda c: (c["file_path"], c["source_line"], c["id"]))
    callees.sort(key=lambda c: (c["file_path"], c["source_line"], c["id"]))

    result: dict[str, Any] = {
        "symbol": {
            **_node_summary(target),
            "complexity": target.complexity,
            "language": target.language,
            "is_test": target.is_test,
            "is_entrypoint": target.is_entrypoint,
        },
        "parent": _node_summary(parent_node) if parent_node is not None else None,
        "callers_total": len(callers),
        "callers": callers[:30],
        "callees_total": len(callees),
        "callees": callees[:30],
    }
    if target.docstring:
        result["docstring"] = target.docstring
    return result


def _compute_downstream_callees(
    analyzer: GraphAnalyzer,
    target: SymbolNode,
    *,
    max_depth: int,
) -> tuple[list[dict[str, Any]], int]:
    contains_children: dict[str, list[str]] = defaultdict(list)
    forward_deps: dict[str, list[str]] = defaultdict(list)

    for edge in analyzer.edges:
        if edge.kind == EdgeKind.CONTAINS:
            contains_children[edge.source_id].append(edge.target_id)
        elif edge.kind in {EdgeKind.IMPORTS, EdgeKind.CALLS} and (
            edge.source_id != edge.target_id
        ):
            forward_deps[edge.source_id].append(edge.target_id)

    seed_ids: set[str] = {target.id}
    if target.kind in {NodeKind.FILE, NodeKind.CLASS}:
        seed_queue = deque([target.id])
        while seed_queue:
            cur = seed_queue.popleft()
            for child_id in contains_children.get(cur, ()):
                if child_id not in seed_ids:
                    seed_ids.add(child_id)
                    seed_queue.append(child_id)

    depth_map: dict[str, int] = {}
    queue: deque[tuple[str, int]] = deque((sid, 0) for sid in sorted(seed_ids))
    while queue:
        current_id, depth = queue.popleft()
        if depth >= max_depth:
            continue
        for downstream_id in sorted(forward_deps.get(current_id, ())):
            if downstream_id in seed_ids or downstream_id in depth_map:
                continue
            next_depth = depth + 1
            depth_map[downstream_id] = next_depth
            queue.append((downstream_id, next_depth))

    downstream_nodes = sorted(
        (analyzer.nodes_by_id[nid] for nid in depth_map if nid in analyzer.nodes_by_id),
        key=lambda n: (depth_map[n.id], n.file_path, n.start_line, n.id),
    )
    items = [
        {**_node_summary(n), "hop": depth_map[n.id]}
        for n in downstream_nodes
    ]
    return items, len(downstream_nodes)


def _tool_blast_radius(store: GraphStore, args: dict[str, Any]) -> dict[str, Any]:
    query = _require_str(args, "symbol")
    depth = _clamp_int(args.get("depth"), name="depth", default=2, minimum=1, maximum=4)
    limit = _clamp_int(args.get("limit"), name="limit", default=50, minimum=1, maximum=100)

    analyzer = GraphAnalyzer(store)
    target, candidates = _resolve_symbol(analyzer.nodes, query)
    if target is None:
        return {
            "ambiguous": True,
            "query": query,
            "message": f"Multiple symbols match '{query}'. Pass an exact node ID.",
            "candidates": [_node_summary(c) for c in candidates],
        }

    impact = analyzer.get_impact(target.id, max_depth=depth)
    downstream_items, downstream_total = _compute_downstream_callees(
        analyzer, target, max_depth=depth
    )

    upstream_items = [
        {**_node_summary(n), "hop": impact.depth_map.get(n.id, 1)}
        for n in impact.affected_nodes[:limit]
    ]
    affected_tests = [_node_summary(t) for t in impact.affected_tests[:limit]]
    affected_test_files = sorted({t.file_path for t in impact.affected_tests})

    return {
        "target": _node_summary(target),
        "depth": depth,
        "upstream_total": len(impact.affected_nodes),
        "upstream": upstream_items,
        "downstream_total": downstream_total,
        "downstream": downstream_items[:limit],
        "affected_tests_total": len(impact.affected_tests),
        "affected_tests": affected_tests,
        "affected_test_files": affected_test_files,
    }


def _tool_trace_path(store: GraphStore, args: dict[str, Any]) -> dict[str, Any]:
    src_query = _require_str(args, "source")
    tgt_query = _require_str(args, "target")
    max_depth = _clamp_int(
        args.get("max_depth"), name="max_depth", default=6, minimum=1, maximum=10
    )

    analyzer = GraphAnalyzer(store)
    src_node, src_candidates = _resolve_symbol(analyzer.nodes, src_query)
    if src_node is None:
        return {
            "ambiguous": True,
            "field": "source",
            "query": src_query,
            "message": f"Multiple symbols match source '{src_query}'. Pass an exact node ID.",
            "candidates": [_node_summary(c) for c in src_candidates],
        }

    tgt_node, tgt_candidates = _resolve_symbol(analyzer.nodes, tgt_query)
    if tgt_node is None:
        return {
            "ambiguous": True,
            "field": "target",
            "query": tgt_query,
            "message": f"Multiple symbols match target '{tgt_query}'. Pass an exact node ID.",
            "candidates": [_node_summary(c) for c in tgt_candidates],
        }

    trace = analyzer.trace_path(src_node.id, tgt_node.id)
    if not trace.found or trace.hops > max_depth:
        return {
            "found": False,
            "source": src_node.id,
            "target": tgt_node.id,
            "max_depth": max_depth,
            "hops": None,
            "node_ids": [],
            "steps": [],
        }

    edges_by_id: dict[int, DependencyEdge] = {
        e.id: e for e in analyzer.edges if e.id is not None
    }
    steps: list[dict[str, Any]] = []
    for idx, edge_id in enumerate(trace.edge_ids):
        edge = edges_by_id.get(edge_id)
        steps.append(
            {
                "from": trace.node_ids[idx],
                "to": trace.node_ids[idx + 1],
                "edge_kind": edge.kind.value if edge else "unknown",
                "source_line": edge.source_line if edge else 0,
                "snippet": edge.snippet if edge else "",
            }
        )

    return {
        "found": True,
        "source": src_node.id,
        "target": tgt_node.id,
        "hops": trace.hops,
        "node_ids": trace.node_ids,
        "steps": steps,
    }


def _tool_health_xray(store: GraphStore, args: dict[str, Any]) -> dict[str, Any]:
    limit = _clamp_int(args.get("limit"), name="limit", default=15, minimum=1, maximum=30)
    report = GraphAnalyzer(store).analyze_health()

    return {
        "summary": report.summary.model_dump(),
        "circular_imports": [
            {"files": c.files, "length": c.length} for c in report.cycles[:limit]
        ],
        "hub_files": [
            {
                "file_path": h.file_path,
                "fan_in": h.fan_in,
                "symbol_count": h.symbol_count,
                "incoming_files": h.incoming_files[:10],
            }
            for h in report.hub_files[:limit]
        ],
        "complexity_hotspots": [
            {
                **_node_summary(fn),
                "complexity": fn.complexity,
            }
            for fn in report.high_complexity[:limit]
        ],
        "orphan_symbols": [_node_summary(n) for n in report.dead_code[:limit]],
    }


def _make_jsonrpc_result(msg_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _make_jsonrpc_error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _tool_text_response(
    payload: Any,
    *,
    is_error: bool = False,
    compact: bool = False,
) -> dict[str, Any]:
    if isinstance(payload, str):
        text = payload
    elif compact:
        text = json.dumps(payload, separators=(",", ":"))
    else:
        text = json.dumps(payload, indent=2)
    return {
        "content": [{"type": "text", "text": text}],
        "isError": is_error,
    }


def handle_jsonrpc_message(
    payload: Any,
    *,
    store_factory: Callable[[], Any],
    public_mode: bool = False,
    reindex_fn: Callable[[], dict[str, Any]] | None = None,
    instructions: str | None = None,
    compact_json: bool = False,
) -> tuple[dict[str, Any] | None, bool]:
    """Process one parsed JSON-RPC 2.0 request or notification.

    Returns `(response_dict_or_none, is_notification)`.
    """
    if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
        return (
            _make_jsonrpc_error(None, -32600, "Invalid Request: expected JSON-RPC 2.0 object."),
            False,
        )

    method = payload.get("method")
    if not isinstance(method, str) or not method.strip():
        return (
            _make_jsonrpc_error(payload.get("id"), -32600, "Invalid Request: missing method."),
            False,
        )

    has_id = "id" in payload and payload["id"] is not None
    msg_id = payload.get("id")

    if method.startswith("notifications/") or not has_id:
        return None, True

    params = payload.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return _make_jsonrpc_error(msg_id, -32602, "Invalid params: expected JSON object."), False

    if method == "initialize":
        requested_ver = params.get("protocolVersion")
        negotiated = (
            requested_ver
            if isinstance(requested_ver, str) and requested_ver in SUPPORTED_PROTOCOL_VERSIONS
            else DEFAULT_PROTOCOL_VERSION
        )
        result: dict[str, Any] = {
            "protocolVersion": negotiated,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "symray", "version": __version__},
        }
        if instructions:
            result["instructions"] = instructions
        return _make_jsonrpc_result(msg_id, result), False

    if method == "ping":
        return _make_jsonrpc_result(msg_id, {}), False

    include_reindex = (not public_mode) and (reindex_fn is not None)
    if method == "tools/list":
        tools_payload = {"tools": get_tool_definitions(include_reindex=include_reindex)}
        return _make_jsonrpc_result(msg_id, tools_payload), False

    if method == "tools/call":
        tool_name = params.get("name")
        if not isinstance(tool_name, str) or not tool_name.strip():
            return _make_jsonrpc_error(msg_id, -32602, "Invalid params: 'name' is required."), False
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return _make_jsonrpc_error(
                msg_id, -32602, "Invalid params: 'arguments' must be an object."
            ), False

        tool_name = tool_name.strip()
        allowed_tools = {t["name"]: t for t in get_tool_definitions(include_reindex=True)}
        tool_spec = allowed_tools.get(tool_name)
        if tool_spec is not None:
            allowed_props = set(tool_spec["inputSchema"].get("properties", {}))
            extra_keys = sorted(set(arguments) - allowed_props)
            if extra_keys and tool_name != "reindex_repo":
                return (
                    _make_jsonrpc_result(
                        msg_id,
                        _tool_text_response(
                            f"Unexpected argument(s) for {tool_name}: {', '.join(extra_keys)}",
                            is_error=True,
                            compact=compact_json,
                        ),
                    ),
                    False,
                )

        if tool_name == "reindex_repo":
            if not include_reindex or reindex_fn is None:
                return (
                    _make_jsonrpc_result(
                        msg_id,
                        _tool_text_response(
                            "reindex_repo is only available in local stdio mode.",
                            is_error=True,
                            compact=compact_json,
                        ),
                    ),
                    False,
                )
            try:
                out = reindex_fn()
                return (
                    _make_jsonrpc_result(
                        msg_id,
                        _tool_text_response(out, is_error=False, compact=compact_json),
                    ),
                    False,
                )
            except (OSError, ValueError, RuntimeError) as exc:
                return (
                    _make_jsonrpc_result(
                        msg_id,
                        _tool_text_response(str(exc), is_error=True, compact=compact_json),
                    ),
                    False,
                )

        try:
            with store_factory() as store:
                if tool_name == "repo_overview":
                    out = _tool_repo_overview(store)
                elif tool_name == "search_symbols":
                    out = _tool_search_symbols(store, arguments)
                elif tool_name == "symbol_context":
                    out = _tool_symbol_context(store, arguments)
                elif tool_name == "blast_radius":
                    out = _tool_blast_radius(store, arguments)
                elif tool_name == "trace_path":
                    out = _tool_trace_path(store, arguments)
                elif tool_name == "health_xray":
                    out = _tool_health_xray(store, arguments)
                else:
                    return (
                        _make_jsonrpc_result(
                            msg_id,
                            _tool_text_response(
                                f"Unknown tool: {tool_name}",
                                is_error=True,
                                compact=compact_json,
                            ),
                        ),
                        False,
                    )
            return (
                _make_jsonrpc_result(
                    msg_id,
                    _tool_text_response(out, is_error=False, compact=compact_json),
                ),
                False,
            )
        except ToolExecutionError as exc:
            return (
                _make_jsonrpc_result(
                    msg_id,
                    _tool_text_response(str(exc), is_error=True, compact=compact_json),
                ),
                False,
            )
        except (ValueError, KeyError, OSError) as exc:
            return (
                _make_jsonrpc_result(
                    msg_id,
                    _tool_text_response(
                        f"Tool execution failed: {exc}",
                        is_error=True,
                        compact=compact_json,
                    ),
                ),
                False,
            )

    return _make_jsonrpc_error(msg_id, -32601, f"Method not found: {method}"), False


def configure_stdio_logging() -> None:
    """Force all logging handlers onto stderr so stdout stays strictly JSON-RPC."""
    root = logging.getLogger()
    for handler in list(root.handlers):
        if isinstance(handler, logging.StreamHandler) and handler.stream is sys.stdout:
            handler.setStream(sys.stderr)
    if not root.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
        root.addHandler(handler)


@contextmanager
def _open_local_store(db_path: Path) -> Iterator[GraphStore]:
    with GraphStore(db_path) as store:
        yield store


def run_stdio_server(
    *,
    db_path: Path,
    reindex_fn: Callable[[], dict[str, Any]] | None = None,
    in_stream: TextIO | None = None,
    out_stream: TextIO | None = None,
) -> None:
    """Run the blocking newline-delimited JSON-RPC 2.0 MCP loop over stdio."""
    configure_stdio_logging()
    reader = in_stream or sys.stdin
    writer = out_stream or sys.stdout

    def _store_factory() -> Iterator[GraphStore]:
        return _open_local_store(db_path)

    try:
        while True:
            line = reader.readline()
            if not line:
                break
            stripped = line.strip()
            if not stripped:
                continue

            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError as exc:
                err_resp = _make_jsonrpc_error(None, -32700, f"Parse error: {exc.msg}")
                writer.write(json.dumps(err_resp, separators=(",", ":")) + "\n")
                writer.flush()
                continue

            resp, is_notification = handle_jsonrpc_message(
                parsed,
                store_factory=_store_factory,
                public_mode=False,
                reindex_fn=reindex_fn,
                compact_json=False,
            )
            if not is_notification and resp is not None:
                writer.write(json.dumps(resp, separators=(",", ":")) + "\n")
                writer.flush()
    except KeyboardInterrupt:
        pass
