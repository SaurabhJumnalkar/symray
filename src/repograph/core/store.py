"""SQLite GraphStore with WAL mode, context-manager lifecycle, and indexed POSIX IDs."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from repograph.core.models import (
    DependencyEdge,
    EdgeKind,
    NodeKind,
    ParseResult,
    RepoMeta,
    SymbolNode,
)


class GraphStore:
    """Persistent SQLite storage for RepoGraph symbols, edges, and metadata."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        self.conn.row_factory = sqlite3.Row
        self._closed = False
        self._dirty = False
        self._configure_pragmas()
        self._init_schema()

    def __enter__(self) -> GraphStore:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def close(self) -> None:
        """Checkpoint WAL after writes and close the SQLite connection cleanly."""
        if self._closed:
            return
        try:
            if self._dirty and str(self.db_path) != ":memory:":
                self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        except sqlite3.Error:
            pass
        finally:
            self.conn.close()
            self._closed = True

    def _configure_pragmas(self) -> None:
        row = self.conn.execute("PRAGMA journal_mode;").fetchone()
        current_mode = str(row[0]).lower() if row else ""
        if current_mode != "wal":
            self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.execute("PRAGMA synchronous=NORMAL;")
        self.conn.execute("PRAGMA foreign_keys=ON;")

    def _init_schema(self) -> None:
        existing = {
            str(row[0])
            for row in self.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table';"
            ).fetchall()
        }
        if {"repo_meta", "nodes", "edges"}.issubset(existing):
            self._migrate_schema()
            return
        with self.conn:
            self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS repo_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS nodes (
                    id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    name TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    start_line INT NOT NULL,
                    end_line INT NOT NULL,
                    complexity INT DEFAULT 1,
                    is_test INT DEFAULT 0,
                    is_entrypoint INT DEFAULT 0,
                    docstring TEXT DEFAULT '',
                    language TEXT NOT NULL DEFAULT 'python'
                );

                CREATE TABLE IF NOT EXISTS edges (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_id TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    source_line INT NOT NULL,
                    snippet TEXT DEFAULT '',
                    UNIQUE(source_id, target_id, kind, source_line)
                );

                CREATE INDEX IF NOT EXISTS idx_nodes_file_path ON nodes(file_path);
                CREATE INDEX IF NOT EXISTS idx_nodes_kind ON nodes(kind);
                CREATE INDEX IF NOT EXISTS idx_nodes_language ON nodes(language);
                CREATE INDEX IF NOT EXISTS idx_edges_source ON edges(source_id);
                CREATE INDEX IF NOT EXISTS idx_edges_target ON edges(target_id);
                """
            )

    def _migrate_schema(self) -> None:
        """Apply safe additive migrations for legacy SQLite databases."""
        columns = {
            str(row["name"])
            for row in self.conn.execute("PRAGMA table_info(nodes);").fetchall()
        }
        if "language" not in columns:
            with self.conn:
                self.conn.execute(
                    "ALTER TABLE nodes ADD COLUMN language TEXT NOT NULL DEFAULT 'python';"
                )
                self.conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_nodes_language ON nodes(language);"
                )

    def save_graph(self, meta: RepoMeta, result: ParseResult) -> None:
        """Atomically replace stored repository metadata, nodes, and edges."""
        meta_rows = [
            ("repo_name", meta.repo_name),
            ("source_url", meta.source_url),
            ("ref", meta.ref),
            ("commit_sha", meta.commit_sha),
            ("subdir", meta.subdir),
            ("indexed_at", meta.indexed_at),
        ]

        deduped_nodes: dict[str, SymbolNode] = {}
        for node in result.nodes:
            deduped_nodes[node.id] = node

        node_rows = [
            (
                node.id,
                node.kind.value,
                node.name,
                node.file_path,
                node.start_line,
                node.end_line,
                node.complexity,
                int(node.is_test),
                int(node.is_entrypoint),
                node.docstring,
                node.language or "python",
            )
            for node in deduped_nodes.values()
        ]

        edge_rows = [
            (
                edge.source_id,
                edge.target_id,
                edge.kind.value,
                edge.source_line,
                edge.snippet[:200],
            )
            for edge in result.edges
        ]

        with self.conn:
            self.conn.execute("DELETE FROM repo_meta;")
            self.conn.execute("DELETE FROM edges;")
            self.conn.execute("DELETE FROM nodes;")
            self.conn.executemany(
                "INSERT INTO repo_meta(key, value) VALUES (?, ?);",
                meta_rows,
            )
            self.conn.executemany(
                """
                INSERT OR REPLACE INTO nodes(
                    id, kind, name, file_path, start_line, end_line,
                    complexity, is_test, is_entrypoint, docstring, language
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                node_rows,
            )
            self.conn.executemany(
                """
                INSERT OR IGNORE INTO edges(
                    source_id, target_id, kind, source_line, snippet
                ) VALUES (?, ?, ?, ?, ?);
                """,
                edge_rows,
            )
        self._dirty = True

    def get_meta(self) -> RepoMeta:
        """Load repository metadata from SQLite."""
        rows = self.conn.execute("SELECT key, value FROM repo_meta;").fetchall()
        data = {row["key"]: row["value"] for row in rows}
        return RepoMeta(
            repo_name=data.get("repo_name", ""),
            source_url=data.get("source_url", ""),
            ref=data.get("ref", ""),
            commit_sha=data.get("commit_sha", ""),
            subdir=data.get("subdir", ""),
            indexed_at=data.get("indexed_at", ""),
        )

    def get_node(self, node_id: str) -> SymbolNode | None:
        """Fetch a single symbol node by ID."""
        row = self.conn.execute("SELECT * FROM nodes WHERE id = ?;", (node_id,)).fetchone()
        return self._row_to_node(row) if row else None

    def get_nodes(
        self,
        kind: NodeKind | str | None = None,
        file_path: str | None = None,
        hide_tests: bool = False,
    ) -> list[SymbolNode]:
        """Query symbol nodes with optional kind, file, and test filters."""
        clauses: list[str] = []
        params: list[object] = []

        if kind is not None:
            clauses.append("kind = ?")
            params.append(kind.value if isinstance(kind, NodeKind) else kind)
        if file_path is not None:
            clauses.append("file_path = ?")
            params.append(file_path)
        if hide_tests:
            clauses.append("is_test = 0")

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM nodes {where} ORDER BY file_path, start_line, id;"
        rows = self.conn.execute(sql, params).fetchall()
        return [self._row_to_node(r) for r in rows]

    def get_edge(self, edge_id: int) -> DependencyEdge | None:
        """Fetch a single dependency edge by its integer primary key."""
        row = self.conn.execute("SELECT * FROM edges WHERE id = ?;", (edge_id,)).fetchone()
        return self._row_to_edge(row) if row else None

    def get_edges(
        self,
        kind: EdgeKind | str | None = None,
        hide_tests: bool = False,
    ) -> list[DependencyEdge]:
        """Query dependency edges with optional kind and test-node filters."""
        clauses: list[str] = []
        params: list[object] = []

        if kind is not None:
            clauses.append("e.kind = ?")
            params.append(kind.value if isinstance(kind, EdgeKind) else kind)
        if hide_tests:
            clauses.append("src.is_test = 0 AND tgt.is_test = 0")

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT e.*
            FROM edges e
            JOIN nodes src ON src.id = e.source_id
            JOIN nodes tgt ON tgt.id = e.target_id
            {where}
            ORDER BY e.id;
        """
        rows = self.conn.execute(sql, params).fetchall()
        return [self._row_to_edge(r) for r in rows]

    def counts(self) -> tuple[int, int]:
        """Return `(node_count, edge_count)`."""
        n_row = self.conn.execute("SELECT COUNT(*) AS cnt FROM nodes;").fetchone()
        e_row = self.conn.execute("SELECT COUNT(*) AS cnt FROM edges;").fetchone()
        return int(n_row["cnt"]), int(e_row["cnt"])

    @staticmethod
    def _row_to_node(row: sqlite3.Row) -> SymbolNode:
        return SymbolNode(
            id=row["id"],
            kind=NodeKind(row["kind"]),
            name=row["name"],
            file_path=row["file_path"],
            start_line=int(row["start_line"]),
            end_line=int(row["end_line"]),
            complexity=int(row["complexity"]),
            is_test=bool(row["is_test"]),
            is_entrypoint=bool(row["is_entrypoint"]),
            docstring=row["docstring"] or "",
            language=row["language"] or "python",
        )

    @staticmethod
    def _row_to_edge(row: sqlite3.Row) -> DependencyEdge:
        return DependencyEdge(
            id=int(row["id"]),
            source_id=row["source_id"],
            target_id=row["target_id"],
            kind=EdgeKind(row["kind"]),
            source_line=int(row["source_line"]),
            snippet=row["snippet"] or "",
        )
