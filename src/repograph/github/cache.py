"""Commit-SHA SQLite snapshot cache with TTL, LRU quota eviction, and purge."""

from __future__ import annotations

import contextlib
import hashlib
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from repograph.core.models import RepoMeta
from repograph.core.store import GraphStore


@dataclass(frozen=True, slots=True)
class CachedSnapshot:
    """Metadata for a cached repository snapshot in `.repograph_cache`."""

    cache_key: str
    owner: str
    repo: str
    commit_sha: str
    subdir: str
    db_file: Path
    size_bytes: int
    created_at: float
    last_accessed_at: float


def _normalize_subdir(subdir: str) -> str:
    return subdir.replace("\\", "/").strip("/")


def _backup_sqlite(source_path: Path, dest_path: Path) -> None:
    """Copy a SQLite database safely using `sqlite3.Connection.backup()`."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    src_conn = sqlite3.connect(str(source_path), timeout=30.0)
    dst_conn = sqlite3.connect(str(dest_path), timeout=30.0)
    try:
        src_conn.backup(dst_conn)
        dst_conn.commit()
        try:
            row = dst_conn.execute("PRAGMA journal_mode;").fetchone()
            if row and str(row[0]).lower() == "wal":
                dst_conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        except sqlite3.Error:
            pass
    finally:
        dst_conn.close()
        src_conn.close()


def _unlink_sqlite_files(db_file: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(f"{db_file}{suffix}")
        with contextlib.suppress(OSError):
            candidate.unlink(missing_ok=True)


class SnapshotCache:
    """Persistent commit-SHA SQLite snapshot cache with 24h TTL and 500 MB cap."""

    def __init__(
        self,
        cache_dir: Path | str,
        *,
        ttl_seconds: int = 24 * 60 * 60,
        max_bytes: int = 500 * 1024 * 1024,
    ) -> None:
        self.cache_dir = Path(cache_dir)
        self.snapshots_dir = self.cache_dir / "snapshots"
        self.index_db_path = self.cache_dir / "cache_index.db"
        self.ttl_seconds = ttl_seconds
        self.max_bytes = max_bytes
        self._lock = threading.Lock()
        self.snapshots_dir.mkdir(parents=True, exist_ok=True)
        self._init_index()

    def _connect_index(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.index_db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        row = conn.execute("PRAGMA journal_mode;").fetchone()
        if not row or str(row[0]).lower() != "wal":
            conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_index(self) -> None:
        with self._lock:
            conn = self._connect_index()
            try:
                with conn:
                    conn.execute(
                        """
                        CREATE TABLE IF NOT EXISTS snapshots (
                            cache_key TEXT PRIMARY KEY,
                            owner TEXT NOT NULL,
                            repo TEXT NOT NULL,
                            commit_sha TEXT NOT NULL,
                            subdir TEXT NOT NULL,
                            db_file TEXT NOT NULL,
                            size_bytes INT NOT NULL,
                            created_at REAL NOT NULL,
                            last_accessed_at REAL NOT NULL
                        );
                        """
                    )
                    conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_snapshots_owner_repo "
                        "ON snapshots(owner, repo);"
                    )
                    conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_snapshots_lru "
                        "ON snapshots(last_accessed_at);"
                    )
            finally:
                conn.close()

    @staticmethod
    def make_key(owner: str, repo: str, commit_sha: str, subdir: str = "") -> str:
        norm_sub = _normalize_subdir(subdir)
        return f"{owner.lower()}/{repo.lower()}@{commit_sha}:{norm_sub}"

    def _snapshot_filename(self, owner: str, repo: str, commit_sha: str, subdir: str) -> Path:
        norm_sub = _normalize_subdir(subdir)
        sub_hash = hashlib.sha256(norm_sub.encode("utf-8")).hexdigest()[:10]
        safe_owner = owner.lower().replace("/", "_")
        safe_repo = repo.lower().replace("/", "_")
        safe_sha = commit_sha[:16]
        return self.snapshots_dir / f"{safe_owner}__{safe_repo}__{safe_sha}__{sub_hash}.db"

    def hydrate_if_cached(
        self,
        *,
        owner: str,
        repo: str,
        commit_sha: str,
        subdir: str,
        dest_db_path: Path,
        now: float | None = None,
    ) -> tuple[RepoMeta, int, int] | None:
        """If a fresh cached snapshot exists, restore it into `dest_db_path` via backup()."""
        if not commit_sha:
            return None
        key = self.make_key(owner, repo, commit_sha, subdir)
        ts = time.time() if now is None else now

        with self._lock:
            conn = self._connect_index()
            try:
                row = conn.execute(
                    "SELECT * FROM snapshots WHERE cache_key = ?;",
                    (key,),
                ).fetchone()
                if row is None:
                    return None

                snap_path = Path(row["db_file"])
                created_at = float(row["created_at"])
                expired = self.ttl_seconds <= 0 or (ts - created_at) > self.ttl_seconds
                if expired or not snap_path.is_file():
                    with conn:
                        conn.execute("DELETE FROM snapshots WHERE cache_key = ?;", (key,))
                    _unlink_sqlite_files(snap_path)
                    return None

                _backup_sqlite(snap_path, dest_db_path)
                with conn:
                    conn.execute(
                        "UPDATE snapshots SET last_accessed_at = ? WHERE cache_key = ?;",
                        (ts, key),
                    )
            finally:
                conn.close()

        with GraphStore(dest_db_path) as store:
            meta = store.get_meta()
            node_count, edge_count = store.counts()
        return meta, node_count, edge_count

    def store_snapshot(
        self,
        *,
        owner: str,
        repo: str,
        commit_sha: str,
        subdir: str,
        source_db_path: Path,
        now: float | None = None,
    ) -> CachedSnapshot | None:
        """Persist `source_db_path` into the cache using SQLite backup() and enforce LRU cap."""
        if not commit_sha or not source_db_path.is_file():
            return None
        norm_sub = _normalize_subdir(subdir)
        key = self.make_key(owner, repo, commit_sha, norm_sub)
        snap_path = self._snapshot_filename(owner, repo, commit_sha, norm_sub)
        ts = time.time() if now is None else now

        with self._lock:
            _backup_sqlite(source_db_path, snap_path)
            size_bytes = snap_path.stat().st_size if snap_path.is_file() else 0

            conn = self._connect_index()
            try:
                with conn:
                    conn.execute(
                        """
                        INSERT INTO snapshots(
                            cache_key, owner, repo, commit_sha, subdir,
                            db_file, size_bytes, created_at, last_accessed_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(cache_key) DO UPDATE SET
                            db_file = excluded.db_file,
                            size_bytes = excluded.size_bytes,
                            created_at = excluded.created_at,
                            last_accessed_at = excluded.last_accessed_at;
                        """,
                        (
                            key,
                            owner.lower(),
                            repo.lower(),
                            commit_sha,
                            norm_sub,
                            str(snap_path),
                            size_bytes,
                            ts,
                            ts,
                        ),
                    )
                self._evict_over_quota(conn, keep_key=key)
            finally:
                conn.close()

        return CachedSnapshot(
            cache_key=key,
            owner=owner.lower(),
            repo=repo.lower(),
            commit_sha=commit_sha,
            subdir=norm_sub,
            db_file=snap_path,
            size_bytes=size_bytes,
            created_at=ts,
            last_accessed_at=ts,
        )

    def _evict_over_quota(self, conn: sqlite3.Connection, *, keep_key: str) -> None:
        if self.max_bytes <= 0:
            return
        rows = conn.execute(
            "SELECT cache_key, db_file, size_bytes FROM snapshots ORDER BY last_accessed_at ASC;"
        ).fetchall()
        total = sum(int(r["size_bytes"]) for r in rows)
        if total <= self.max_bytes:
            return

        to_delete: list[tuple[str, Path]] = []
        for row in rows:
            if total <= self.max_bytes:
                break
            c_key = str(row["cache_key"])
            if c_key == keep_key:
                continue
            total -= int(row["size_bytes"])
            to_delete.append((c_key, Path(row["db_file"])))

        if to_delete:
            with conn:
                for c_key, _ in to_delete:
                    conn.execute("DELETE FROM snapshots WHERE cache_key = ?;", (c_key,))
            for _, snap_file in to_delete:
                _unlink_sqlite_files(snap_file)

    def purge(self, owner: str, repo: str) -> int:
        """Delete all cached snapshots for `(owner, repo)` and return count removed."""
        owner_l = owner.lower()
        repo_l = repo.lower()
        with self._lock:
            conn = self._connect_index()
            try:
                rows = conn.execute(
                    "SELECT cache_key, db_file FROM snapshots WHERE owner = ? AND repo = ?;",
                    (owner_l, repo_l),
                ).fetchall()
                if not rows:
                    return 0
                with conn:
                    conn.execute(
                        "DELETE FROM snapshots WHERE owner = ? AND repo = ?;",
                        (owner_l, repo_l),
                    )
                for row in rows:
                    _unlink_sqlite_files(Path(row["db_file"]))
                return len(rows)
            finally:
                conn.close()
