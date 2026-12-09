"""Graph-grounded context retriever for RepoGraph GraphRAG."""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

from pydantic import BaseModel, Field

from repograph.core.analyzer import GraphAnalyzer
from repograph.core.models import DependencyEdge, EdgeKind, NodeKind, RepoMeta, SymbolNode
from repograph.core.store import GraphStore
from repograph.core.subgraph import SubgraphExtractor

DEFAULT_MAX_HOPS = 2
DEFAULT_MAX_NODES = 30
DEFAULT_MAX_CONTEXT_CHARS = 12000
MAX_SEEDS = 4

_STOP_WORDS = frozenset(
    {
        "a",
        "about",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "class",
        "classes",
        "code",
        "codebase",
        "could",
        "describe",
        "did",
        "do",
        "does",
        "explain",
        "file",
        "files",
        "find",
        "for",
        "from",
        "function",
        "functions",
        "how",
        "in",
        "into",
        "is",
        "it",
        "its",
        "list",
        "me",
        "method",
        "methods",
        "my",
        "of",
        "on",
        "or",
        "our",
        "repo",
        "repository",
        "should",
        "show",
        "tell",
        "that",
        "the",
        "these",
        "this",
        "those",
        "to",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
    }
)

_HEALTH_KEYWORDS = (
    "hub",
    "hubs",
    "cycle",
    "cycles",
    "circular",
    "complexity",
    "complex",
    "dead code",
    "dead_code",
    "unused",
    "health",
    "xray",
    "x-ray",
)

_CAMEL_BOUNDARY_1 = re.compile(r"([a-z0-9])([A-Z])")
_CAMEL_BOUNDARY_2 = re.compile(r"([A-Z]+)([A-Z][a-z])")
_NON_ALNUM_RE = re.compile(r"[^A-Za-z0-9]+")
_RAW_IDENT_RE = re.compile(r"[A-Za-z0-9_.\-/]+(?:::[A-Za-z0-9_.,()\[\]#]+)?")


class GraphContextPack(BaseModel):
    """Bounded deterministic graph context pack built for GraphRAG."""

    repo_meta: RepoMeta
    seed_ids: list[str] = Field(default_factory=list)
    nodes: list[SymbolNode] = Field(default_factory=list)
    edges: list[DependencyEdge] = Field(default_factory=list)
    health_summary: str = ""
    context_text: str = ""
    used_local_files: bool = False


def tokenize_text(text: str, *, strip_stop_words: bool = True) -> list[str]:
    """Split snake_case, camelCase, and path separators into lowercase tokens."""
    expanded = _CAMEL_BOUNDARY_2.sub(r"\1 \2", _CAMEL_BOUNDARY_1.sub(r"\1 \2", text))
    raw_parts = _NON_ALNUM_RE.split(expanded)
    tokens: list[str] = []
    seen: set[str] = set()
    for part in raw_parts:
        tok = part.strip().lower()
        if len(tok) < 2:
            continue
        if strip_stop_words and tok in _STOP_WORDS:
            continue
        if tok not in seen:
            seen.add(tok)
            tokens.append(tok)
    return tokens


def wants_health_context(question: str) -> bool:
    """Return True when the question asks about architectural health metrics."""
    lowered = question.lower()
    if any(kw in lowered for kw in ("dead code", "dead_code", "x-ray", "circular")):
        return True
    q_tokens = set(tokenize_text(question, strip_stop_words=False))
    return bool(q_tokens & set(_HEALTH_KEYWORDS))


def _extract_raw_identifiers(question: str) -> set[str]:
    return {
        m.group(0).strip(".,:;!?()[]{}\"'`").lower()
        for m in _RAW_IDENT_RE.finditer(question)
        if len(m.group(0)) >= 2
    }


def _safe_local_root(meta: RepoMeta, public_mode: bool) -> Path | None:
    if public_mode:
        return None
    source_url = meta.source_url.strip()
    if not source_url or source_url.lower().startswith(("http://", "https://")):
        return None
    try:
        root = Path(source_url).resolve()
        return root if root.is_dir() else None
    except OSError:
        return None


def _read_bounded_node_snippet(
    repo_root: Path,
    node: SymbolNode,
    *,
    max_lines: int = 20,
) -> str | None:
    try:
        candidate = (repo_root / node.file_path).resolve()
        if not candidate.is_relative_to(repo_root) or not candidate.is_file():
            return None
        lines = candidate.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None

    if not lines:
        return None
    start = max(1, node.start_line)
    end = min(len(lines), node.end_line if node.end_line >= start else start + max_lines - 1)
    end = min(end, start + max_lines - 1)
    excerpt = [f"{ln}: {lines[ln - 1]}" for ln in range(start, end + 1)]
    if not excerpt:
        return None
    if node.end_line > end:
        excerpt.append(f"... ({node.end_line - end} more lines)")
    return "\n".join(excerpt)


class GraphRetriever:
    """Deterministic lexical + subgraph + health retriever over `GraphStore`."""

    def retrieve(
        self,
        store: GraphStore,
        question: str,
        *,
        focus_node_id: str | None = None,
        max_hops: int = DEFAULT_MAX_HOPS,
        max_nodes: int = DEFAULT_MAX_NODES,
        max_context_chars: int = DEFAULT_MAX_CONTEXT_CHARS,
        public_mode: bool = False,
    ) -> GraphContextPack:
        """Retrieve a bounded, deterministic `GraphContextPack` for `question`."""
        meta = store.get_meta()
        all_nodes = store.get_nodes()
        if not all_nodes:
            return GraphContextPack(repo_meta=meta)

        all_edges = store.get_edges()
        nodes_by_id = {n.id: n for n in all_nodes}

        lexical_seeds = self._rank_lexical_seeds(all_nodes, question)
        seed_ids: list[str] = []
        if focus_node_id and focus_node_id in nodes_by_id:
            seed_ids.append(focus_node_id)
        for sid in lexical_seeds:
            if sid not in seed_ids:
                seed_ids.append(sid)

        analyzer = GraphAnalyzer(store)
        if not seed_ids:
            seed_ids = self._fallback_seeds(all_nodes, all_edges, analyzer)

        top_seeds = seed_ids[:MAX_SEEDS]
        selected_nodes, induced_edges = self._expand_seeds(
            store=store,
            all_edges=all_edges,
            seeds=top_seeds,
            max_hops=max_hops,
            max_nodes=max_nodes,
        )

        health_summary = ""
        if wants_health_context(question):
            health_summary = self._format_health_summary(analyzer)

        local_root = _safe_local_root(meta, public_mode=public_mode)
        context_text, used_local = self._build_context_text(
            meta=meta,
            seed_ids=top_seeds,
            nodes=selected_nodes,
            edges=induced_edges,
            health_summary=health_summary,
            local_root=local_root,
            max_context_chars=max_context_chars,
        )

        return GraphContextPack(
            repo_meta=meta,
            seed_ids=top_seeds,
            nodes=selected_nodes,
            edges=induced_edges,
            health_summary=health_summary,
            context_text=context_text,
            used_local_files=used_local,
        )

    def _rank_lexical_seeds(self, nodes: list[SymbolNode], question: str) -> list[str]:
        q_tokens = set(tokenize_text(question, strip_stop_words=True))
        raw_idents = _extract_raw_identifiers(question)
        mentions_test = "test" in q_tokens or "tests" in q_tokens
        if not q_tokens and not raw_idents:
            return []

        scored: list[tuple[int, int, int, str, int, str]] = []
        for node in nodes:
            score = 0
            node_id_l = node.id.lower()
            name_l = node.name.lower()
            file_l = node.file_path.lower()

            if node_id_l in raw_idents or name_l in raw_idents or file_l in raw_idents:
                score += 15
            elif any(
                len(ident) >= 4 and (ident in node_id_l or ident in file_l)
                for ident in raw_idents
            ):
                score += 6

            if q_tokens:
                name_tokens = set(tokenize_text(node.name, strip_stop_words=False))
                file_tokens = set(tokenize_text(node.file_path, strip_stop_words=False))
                id_tokens = set(tokenize_text(node.id, strip_stop_words=False))
                doc_tokens = (
                    set(tokenize_text(node.docstring, strip_stop_words=True))
                    if node.docstring
                    else set()
                )
                score += 5 * len(q_tokens & name_tokens)
                score += 3 * len(q_tokens & file_tokens)
                score += 2 * len(q_tokens & id_tokens)
                score += 1 * len(q_tokens & doc_tokens)

            if score > 0:
                test_penalty = 0 if (mentions_test or not node.is_test) else 1
                kind_rank = 0 if node.kind != NodeKind.FILE else 1
                scored.append(
                    (-score, test_penalty, kind_rank, node.file_path, node.start_line, node.id)
                )

        scored.sort()
        return [item[5] for item in scored]

    def _fallback_seeds(
        self,
        nodes: list[SymbolNode],
        edges: list[DependencyEdge],
        analyzer: GraphAnalyzer,
    ) -> list[str]:
        degree: dict[str, int] = defaultdict(int)
        for edge in edges:
            weight = 2 if edge.kind in {EdgeKind.CALLS, EdgeKind.IMPORTS} else 1
            degree[edge.source_id] += weight
            degree[edge.target_id] += weight

        seeds: list[str] = []
        health = analyzer.analyze_health()
        nodes_by_id = {n.id: n for n in nodes}

        for hub in health.hub_files[:MAX_SEEDS]:
            if hub.file_path in nodes_by_id and hub.file_path not in seeds:
                seeds.append(hub.file_path)

        entrypoints = sorted(
            (n for n in nodes if n.is_entrypoint and not n.is_test),
            key=lambda n: (-degree.get(n.id, 0), n.file_path, n.start_line, n.id),
        )
        for node in entrypoints:
            if node.id not in seeds:
                seeds.append(node.id)
            if len(seeds) >= MAX_SEEDS:
                return seeds[:MAX_SEEDS]

        non_tests = [n for n in nodes if not n.is_test]
        pool = non_tests if non_tests else nodes
        ranked = sorted(
            pool,
            key=lambda n: (-degree.get(n.id, 0), n.file_path, n.start_line, n.id),
        )
        for node in ranked:
            if node.id not in seeds:
                seeds.append(node.id)
            if len(seeds) >= MAX_SEEDS:
                break
        return seeds[:MAX_SEEDS]

    def _expand_seeds(
        self,
        *,
        store: GraphStore,
        all_edges: list[DependencyEdge],
        seeds: list[str],
        max_hops: int,
        max_nodes: int,
    ) -> tuple[list[SymbolNode], list[DependencyEdge]]:
        if not seeds:
            return [], []

        extractor = SubgraphExtractor(store)
        per_seed_results = [
            extractor.extract(seed_id, hops=max_hops, max_nodes=max_nodes)
            for seed_id in seeds
            if seed_id in extractor.nodes_by_id
        ]
        if not per_seed_results:
            return [], []

        selected_map: dict[str, SymbolNode] = {}
        for seed_id in seeds:
            node = extractor.nodes_by_id.get(seed_id)
            if node is not None and len(selected_map) < max_nodes:
                selected_map[node.id] = node

        max_len = max(len(res.nodes) for res in per_seed_results)
        for idx in range(max_len):
            for res in per_seed_results:
                if idx >= len(res.nodes):
                    continue
                node = res.nodes[idx]
                if node.id not in selected_map:
                    if len(selected_map) >= max_nodes:
                        break
                    selected_map[node.id] = node
            if len(selected_map) >= max_nodes:
                break

        selected_ids = set(selected_map)
        seed_rank = {sid: idx for idx, sid in enumerate(seeds)}
        selected_nodes = sorted(
            selected_map.values(),
            key=lambda n: (
                0 if n.id in seed_rank else 1,
                seed_rank.get(n.id, 999),
                n.file_path,
                n.start_line,
                n.id,
            ),
        )
        induced_edges = [
            e for e in all_edges if e.source_id in selected_ids and e.target_id in selected_ids
        ]
        return selected_nodes, induced_edges

    def _format_health_summary(self, analyzer: GraphAnalyzer) -> str:
        report = analyzer.analyze_health()
        s = report.summary
        lines = [
            "HEALTH X-RAY SUMMARY:",
            (
                f"- Totals: nodes={s.total_nodes}, edges={s.total_edges}, "
                f"circular_imports={s.circular_imports}, hub_files={s.hub_files}, "
                f"high_complexity={s.high_complexity}, dead_code={s.dead_code}"
            ),
        ]
        if report.cycles:
            lines.append("- Circular imports:")
            for cycle in report.cycles[:5]:
                lines.append(f"  * {' -> '.join(cycle.files)}")
        if report.hub_files:
            lines.append("- Hub files:")
            for hub in report.hub_files[:5]:
                lines.append(
                    f"  * [{hub.file_path}] fan_in={hub.fan_in} "
                    f"(from {', '.join(hub.incoming_files[:4])})"
                )
        if report.high_complexity:
            lines.append("- High complexity functions:")
            for node in report.high_complexity[:5]:
                lines.append(
                    f"  * [{node.id}] complexity={node.complexity} "
                    f"({node.file_path}:{node.start_line}-{node.end_line})"
                )
        if report.dead_code:
            lines.append("- Potential dead code:")
            for node in report.dead_code[:5]:
                lines.append(f"  * [{node.id}] ({node.file_path}:{node.start_line})")
        return "\n".join(lines)

    def _build_context_text(
        self,
        *,
        meta: RepoMeta,
        seed_ids: list[str],
        nodes: list[SymbolNode],
        edges: list[DependencyEdge],
        health_summary: str,
        local_root: Path | None,
        max_context_chars: int,
    ) -> tuple[str, bool]:
        if max_context_chars <= 0:
            return "", False

        sections: list[str] = []
        used_chars = 0

        def _append_line(line: str) -> bool:
            nonlocal used_chars
            sep = 1 if sections else 0
            if used_chars + sep + len(line) > max_context_chars:
                return False
            sections.append(line)
            used_chars += sep + len(line)
            return True

        repo_label = meta.repo_name or "unknown"
        ref_label = f" ref={meta.ref}" if meta.ref else ""
        subdir_label = f" subdir={meta.subdir}" if meta.subdir else ""
        _append_line(f"REPOSITORY: {repo_label}{ref_label}{subdir_label}")
        _append_line(f"SEED SYMBOLS: {', '.join(f'[{s}]' for s in seed_ids)}")

        if health_summary:
            for line in health_summary.splitlines():
                if not _append_line(line):
                    break

        seed_set = set(seed_ids)
        _append_line("")
        _append_line("SYMBOLS:")
        for node in nodes:
            flags: list[str] = []
            if node.id in seed_set:
                flags.append("seed")
            if node.is_entrypoint:
                flags.append("entrypoint")
            if node.is_test:
                flags.append("test")
            flag_str = f" flags={','.join(flags)}" if flags else ""
            doc = f" | doc: {node.docstring.splitlines()[0][:120]}" if node.docstring else ""
            entry = (
                f"- [{node.id}] ({node.kind.value}, {node.language}) "
                f"{node.file_path}:{node.start_line}-{node.end_line} "
                f"complexity={node.complexity}{flag_str}{doc}"
            )
            if not _append_line(entry):
                break

        _append_line("")
        _append_line("DEPENDENCY EDGES (WITH LINE PROOFS):")
        nodes_by_id = {n.id: n for n in nodes}
        sorted_edges = sorted(
            edges,
            key=lambda e: (
                0 if e.kind != EdgeKind.CONTAINS else 1,
                e.source_id,
                e.source_line,
                e.target_id,
            ),
        )
        for edge in sorted_edges:
            src_node = nodes_by_id.get(edge.source_id)
            src_file = src_node.file_path if src_node else edge.source_id.split("::", 1)[0]
            snippet = f" | `{edge.snippet.strip()}`" if edge.snippet.strip() else ""
            entry = (
                f"- [{edge.source_id}] --{edge.kind.value}--> [{edge.target_id}] "
                f"@ {src_file}:{edge.source_line}{snippet}"
            )
            if not _append_line(entry):
                break

        used_local = False
        if local_root is not None and used_chars + 120 < max_context_chars:
            snippet_targets = [
                n for n in nodes if n.id in seed_set and n.kind != NodeKind.FILE
            ][:3]
            if not snippet_targets:
                snippet_targets = [n for n in nodes if n.id in seed_set][:2]
            if snippet_targets:
                header_added = False
                for node in snippet_targets:
                    excerpt = _read_bounded_node_snippet(local_root, node)
                    if not excerpt:
                        continue
                    block_lines = [f"--- [{node.id}] ({node.file_path}) ---", *excerpt.splitlines()]
                    header_overhead = 20 if not header_added else 0
                    needed = sum(len(line) + 1 for line in block_lines) + header_overhead
                    if used_chars + needed > max_context_chars:
                        continue
                    if not header_added:
                        _append_line("")
                        _append_line("LOCAL SOURCE EXCERPTS:")
                        header_added = True
                    for line in block_lines:
                        if not _append_line(line):
                            break
                    used_local = True

        result = "\n".join(sections)
        if len(result) > max_context_chars:
            return result[:max_context_chars], used_local
        return result, used_local
