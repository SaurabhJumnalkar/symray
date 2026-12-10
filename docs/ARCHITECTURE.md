# SymRay Architecture & Concurrency

This document details SymRay's static-analysis pipeline, SQLite storage layout, multi-user snapshot isolation, and security/performance safeguards.

---

## 1. 5-Language Parsing Pipeline

All language parsers implement the `LanguageParser` protocol and `BaseParser` ABC in [`src/symray/core/parser_base.py`](../src/symray/core/parser_base.py), keeping parsing isolated from SQLite, NetworkX, FastAPI, MCP, and the UI.

[`ParserRegistry`](../src/symray/core/registry.py) walks a repository once (skipping `IGNORED_DIRS`, hidden directories, and symlinks, and enforcing `SYMRAY_MAX_FILES`), groups files by extension, and merges their normalized `SymbolNode` and `DependencyEdge` outputs into a single `ParseResult`:

| Language | Extensions | Engine & Module | Key Capabilities |
| --- | --- | --- | --- |
| **Python** | `.py` | Stdlib `ast` ([`python_parser.py`](../src/symray/core/python_parser.py)) | Classes, functions, methods, decorator entrypoints, relative/package imports, call proofs, cyclomatic complexity |
| **JavaScript / TypeScript** | `.js`, `.jsx`, `.mjs`, `.cjs`, `.ts`, `.tsx` | `tree-sitter-javascript` + `tree-sitter-typescript` ([`js_ts_parser.py`](../src/symray/core/js_ts_parser.py)) | `tsconfig.json`/`jsconfig.json` path aliases, `package.json` entrypoints, JSDoc tag normalization, `.test.`/`.spec.`/`__tests__` detection |
| **Java** | `.java` | `tree-sitter-java` ([`java_parser.py`](../src/symray/core/java_parser.py)) | Package resolution, classes/interfaces/enums/records, erased overload IDs, `extends`/`implements` heritage, JUnit annotations |
| **Go** | `.go` | `tree-sitter-go` ([`go_parser.py`](../src/symray/core/go_parser.py)) | `go.mod` module resolution, structs/interfaces, pointer (`*T`) & value (`T`) receivers, grouped imports, `*_test.go` & `Test*`/`Benchmark*`/`Example*` |
| **Rust** | `.rs` | `tree-sitter-rust` ([`rust_parser.py`](../src/symray/core/rust_parser.py)) | `Cargo.toml` crate resolution, structs/enums/traits, `impl Trait for Struct`, `mod`/`use crate::`/`super::`/`self::`, `?` complexity, `#[test]`/`#[cfg(test)]`/`tests/*.rs` |

All node IDs and `file_path` values are normalized POSIX-relative paths (for example, `pkg/sub/worker.py::run_worker` or `src/store/engine.rs::Engine.run`), never host-specific absolute paths.

---

## 2. SQLite WAL Storage Schema (`GraphStore`)

[`GraphStore`](../src/symray/core/store.py) opens short-lived SQLite connections in `WAL` mode (`PRAGMA synchronous=NORMAL`, `PRAGMA foreign_keys=ON`) and checkpoints WAL logs on close after writes:

- `repo_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)` — `repo_name`, `source_url`, `ref`, `commit_sha`, `subdir`, `indexed_at`.
- `nodes(id TEXT PRIMARY KEY, kind TEXT, name TEXT, file_path TEXT, start_line INT, end_line INT, complexity INT DEFAULT 1, is_test INT DEFAULT 0, is_entrypoint INT DEFAULT 0, docstring TEXT DEFAULT '', language TEXT NOT NULL DEFAULT 'python')`
- `edges(id INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT, target_id TEXT, kind TEXT, source_line INT, snippet TEXT DEFAULT '', UNIQUE(source_id, target_id, kind, source_line))`
- Indexes: `idx_nodes_file_path`, `idx_nodes_kind`, `idx_nodes_language`, `idx_edges_source`, `idx_edges_target`.

Legacy databases without the `language` column are upgraded automatically via `_migrate_schema()`.

---

## 3. Graph Intelligence & Subgraph Extraction

- [`GraphAnalyzer`](../src/symray/core/analyzer.py) loads nodes and edges into NetworkX to compute:
  - `get_impact(symbol_id, max_depth)` — transitive upstream blast radius (`IMPORTS` + `CALLS`, seeding contained symbols for files/classes) and mapped `affected_tests`.
  - `trace_path(source_id, target_id)` — shortest directed dependency path (`nx.shortest_path`), preferring `CALLS`/`IMPORTS` before falling back to `CONTAINS`.
  - `analyze_health(complexity_threshold, hub_min_fan_in)` — canonicalized file-level circular imports (`nx.simple_cycles` up to length 8), hub files ranked by external non-test fan-in, high-complexity functions, and framework-aware dead-code candidates (excluding tests, entrypoints, dunders, `__init__.py`, and live class methods).
- [`SubgraphExtractor`](../src/symray/core/subgraph.py) extracts bounded *k*-hop neighborhoods (`max_nodes` cap) prioritizing `CALLS`/`IMPORTS` neighbors before `CONTAINS` siblings.

---

## 4. Multi-User Concurrency & Snapshot Isolation

In public/multi-user deployments (`--workers 1`), multiple visitors can inspect different GitHub repositories simultaneously without overwriting one another's state:

1. **Deterministic `snapshot_id`:** [`SnapshotCache`](../src/symray/github/cache.py) computes `cache_key = "{owner}/{repo}@{commit_sha}:{subdir}"` and `snapshot_id = "gh_" + sha256(cache_key)[:16]`.
2. **Atomic Temp-File Build & Promotion:** Indexing writes to a temporary SQLite database in a scratch directory, then promotes it into `snapshots/` via `sqlite3.Connection.backup()` (`_backup_sqlite`) and records metadata in `cache_index.db`.
3. **Reference-Counted Reader Leases (`_active_leases`):** Every REST, GraphRAG, and remote MCP read pins the snapshot via `SnapshotCache.acquire_snapshot(snapshot_id)`. While `_active_leases[cache_key] > 0`, LRU quota eviction skips that snapshot and `purge()` defers file deletion (`_deferred_unlinks`) until the final reader exits.
4. **Seed Cache Hydration (`SYMRAY_SEED_CACHE_DIR`):** On startup, if `SYMRAY_CACHE_DIR` has no `cache_index.db` yet, `SnapshotCache._hydrate_from_seed_dir()` copies prewarmed showcase snapshots from `/opt/symray/seed_cache` via `sqlite3.Connection.backup()` without overwriting an already-populated persistent volume.

```mermaid
sequenceDiagram
    participant UserA as User A (nanoGPT)
    participant UserB as User B (express)
    participant API as FastAPI (Single Worker)
    participant Cache as SnapshotCache (_active_leases)
    participant DB as SQLite Snapshot File

    UserA->>API: GET /api/impact/...?snapshot_id=gh_aaa
    API->>Cache: acquire_snapshot("gh_aaa")
    Cache-->>API: lease++ (_active_leases["gh_aaa"]=1)
    UserB->>API: POST /api/index (new repo triggers LRU check)
    API->>Cache: store_snapshot("gh_bbb") -> _evict_over_quota()
    Note over Cache: Skips gh_aaa because active_leases > 0
    API->>DB: Read nodes/edges via GraphStore
    DB-->>API: ImpactResult
    API->>Cache: release_lease("gh_aaa")
    Cache-->>API: lease-- (_active_leases["gh_aaa"]=0)
    API-->>UserA: 200 JSON (GZip)
```

---

## 5. Performance & Security Safeguards

- **Per-IP Sliding-Window Rate Limiter ([`rate_limit.py`](../src/symray/api/rate_limit.py)):**
  - Automatically enabled when `SYMRAY_PUBLIC_MODE=true`.
  - Cache hits on `POST /api/index` bypass the index rate limit; only uncached GitHub downloads count against `SYMRAY_RATE_LIMIT_INDEX_PER_10M` (default `6` / 10 min).
  - GraphRAG `/api/ask` is capped at `SYMRAY_RATE_LIMIT_ASK_PER_10M` (default `30` / 10 min).
  - Remote MCP `POST /mcp` uses a dedicated 60-second window limiter (`SYMRAY_MCP_RATE_LIMIT_PER_MIN`, default `20` / min).
  - When `SYMRAY_TRUST_PROXY=true`, resolves client IP from `X-Real-IP` or the rightmost entry in `X-Forwarded-For`.
- **Safe GitHub Ingestion ([`fetcher.py`](../src/symray/github/fetcher.py)):** Never shells out to `git clone`. Validates HTTPS and allows only `github.com`, `api.github.com`, and `codeload.github.com` (checking redirects hop-by-hop), rejects symlinks/path-traversal (`..`, drive letters, absolute paths), and enforces download (`25 MB`), decompressed (`100 MB`), file-count (`1500`), and parse-timeout (`20s`) limits.
- **Compression & Cache Headers ([`app.py`](../src/symray/api/app.py)):** `GZipMiddleware(minimum_size=500)` compresses graph JSON responses; HTML/static shell routes return `Cache-Control: no-store`.
- **Frontend Performance & XSS Safety ([`app.js`](../src/symray/api/static/app.js)):**
  - **Large-Graph Auto-Guard:** Graphs with `> 250` nodes automatically enable *Hide tests*; graphs with `> 350` nodes activate *Architecture View* (file nodes + `imports`/`contains` edges); graphs with `>= 180` nodes use a 35-tick warm-up; graphs with `>= 150` nodes hide resting labels until zoomed (`>= 1.15x`), hovered, or selected.
  - **Selective Focus Reveal:** Selecting a hidden symbol or GraphRAG subgraph temporarily pins only up to `25` direct neighbors (`30` for RAG subgraphs) without turning on global hairball rendering.
  - **XSS-Safe Rendering:** Dynamic strings in the PR card, Health X-Ray tables, and RAG citation views are escaped via `escapeHtml()` or assigned via `textContent`.
