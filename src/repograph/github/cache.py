"""Commit-SHA SQLite snapshot cache with snapshot IDs, lease safety, TTL, and LRU eviction."""

from __future__ import annotations

import contextlib
import hashlib
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from repograph.core.models import RepoMeta
from repograph.core.store import GraphStore

LOCAL_SNAPSHOT_ID = "local"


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
    snapshot_id: str = ""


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
    """Persistent commit-SHA SQLite snapshot cache with 24h TTL, 500 MB cap, and reader leases."""

    def __init__(
        self,
        cache_dir: Path | str,
        *,
        ttl_seconds: int = 24 * 60 * 60,
        max_bytes: int = 500 * 1024 * 1024,
        seed_cache_dir: Path | str | None = None,
    ) -> None:
        self.cache_dir = Path(cache_dir)
        self.snapshots_dir = self.cache_dir / "snapshots"
        self.index_db_path = self.cache_dir / "cache_index.db"
        self.ttl_seconds = ttl_seconds
        self.max_bytes = max_bytes
        self.seed_cache_dir = Path(seed_cache_dir) if seed_cache_dir else None
        self._lock = threading.Lock()
        self._active_leases: dict[str, int] = {}
        self._deferred_unlinks: dict[str, Path] = {}
        self.snapshots_dir.mkdir(parents=True, exist_ok=True)
        self._hydrate_from_seed_dir()
        self._init_index()

    def _hydrate_from_seed_dir(self) -> None:
        """Copy prewarmed seed snapshots into an uninitialized `cache_dir`."""
        if self.seed_cache_dir is None:
            return
        seed_index = self.seed_cache_dir / "cache_index.db"
        if not seed_index.is_file() or self.index_db_path.exists():
            return
        with contextlib.suppress(OSError):
            if self.seed_cache_dir.resolve() == self.cache_dir.resolve():
                return

        with self._lock:
            if self.index_db_path.exists():
                return
            seed_snapshots_dir = self.seed_cache_dir / "snapshots"
            if seed_snapshots_dir.is_dir():
                for snap_file in seed_snapshots_dir.glob("*.db"):
                    if snap_file.is_file():
                        dest_file = self.snapshots_dir / snap_file.name
                        _backup_sqlite(snap_file, dest_file)

            _backup_sqlite(seed_index, self.index_db_path)
            conn = self._connect_index()
            try:
                now = time.time()
                rows = conn.execute(
                    "SELECT cache_key, db_file, created_at FROM snapshots;"
                ).fetchall()
                with conn:
                    for row in rows:
                        c_key = str(row["cache_key"])
                        new_db_file = self.snapshots_dir / Path(str(row["db_file"])).name
                        fresh_ts = max(float(row["created_at"]), now)
                        conn.execute(
                            """
                            UPDATE snapshots
                            SET db_file = ?, created_at = ?, last_accessed_at = ?
                            WHERE cache_key = ?;
                            """,
                            (str(new_db_file), fresh_ts, fresh_ts, c_key),
                        )
            finally:
                conn.close()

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
                            snapshot_id TEXT NOT NULL DEFAULT '',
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
                    cols = {
                        str(r["name"])
                        for r in conn.execute("PRAGMA table_info(snapshots);").fetchall()
                    }
                    if "snapshot_id" not in cols:
                        conn.execute(
                            "ALTER TABLE snapshots ADD COLUMN snapshot_id TEXT NOT NULL DEFAULT '';"
                        )
                    missing = conn.execute(
                        "SELECT cache_key FROM snapshots "
                        "WHERE snapshot_id = '' OR snapshot_id IS NULL;"
                    ).fetchall()
                    for row in missing:
                        c_key = str(row["cache_key"])
                        conn.execute(
                            "UPDATE snapshots SET snapshot_id = ? WHERE cache_key = ?;",
                            (self.make_snapshot_id(c_key), c_key),
                        )
                    conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_snapshots_owner_repo "
                        "ON snapshots(owner, repo);"
                    )
                    conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_snapshots_lru "
                        "ON snapshots(last_accessed_at);"
                    )
                    conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_snapshots_snapshot_id "
                        "ON snapshots(snapshot_id);"
                    )
            finally:
                conn.close()

    @staticmethod
    def make_key(owner: str, repo: str, commit_sha: str, subdir: str = "") -> str:
        norm_sub = _normalize_subdir(subdir)
        return f"{owner.lower()}/{repo.lower()}@{commit_sha}:{norm_sub}"

    @staticmethod
    def make_snapshot_id(cache_key: str) -> str:
        digest = hashlib.sha256(cache_key.encode("utf-8")).hexdigest()[:16]
        return f"gh_{digest}"

    @classmethod
    def make_snapshot_id_for(
        cls,
        owner: str,
        repo: str,
        commit_sha: str,
        subdir: str = "",
    ) -> str:
        return cls.make_snapshot_id(cls.make_key(owner, repo, commit_sha, subdir))

    def _snapshot_filename(self, owner: str, repo: str, commit_sha: str, subdir: str) -> Path:
        norm_sub = _normalize_subdir(subdir)
        sub_hash = hashlib.sha256(norm_sub.encode("utf-8")).hexdigest()[:10]
        safe_owner = owner.lower().replace("/", "_")
        safe_repo = repo.lower().replace("/", "_")
        safe_sha = commit_sha[:16]
        return self.snapshots_dir / f"{safe_owner}__{safe_repo}__{safe_sha}__{sub_hash}.db"

    def _is_expired(self, created_at: float, ts: float) -> bool:
        return self.ttl_seconds <= 0 or (ts - created_at) > self.ttl_seconds

    @staticmethod
    def _row_to_snapshot(row: sqlite3.Row) -> CachedSnapshot:
        c_key = str(row["cache_key"])
        snap_id = str(row["snapshot_id"] or "") or SnapshotCache.make_snapshot_id(c_key)
        return CachedSnapshot(
            cache_key=c_key,
            snapshot_id=snap_id,
            owner=str(row["owner"]),
            repo=str(row["repo"]),
            commit_sha=str(row["commit_sha"]),
            subdir=str(row["subdir"]),
            db_file=Path(row["db_file"]),
            size_bytes=int(row["size_bytes"]),
            created_at=float(row["created_at"]),
            last_accessed_at=float(row["last_accessed_at"]),
        )

    def _release_lease(self, cache_key: str) -> None:
        with self._lock:
            remaining = self._active_leases.get(cache_key, 0) - 1
            if remaining > 0:
                self._active_leases[cache_key] = remaining
                return
            self._active_leases.pop(cache_key, None)
            deferred_path = self._deferred_unlinks.pop(cache_key, None)
            if deferred_path is None:
                return
            conn = self._connect_index()
            try:
                still_present = conn.execute(
                    "SELECT 1 FROM snapshots WHERE cache_key = ?;",
                    (cache_key,),
                ).fetchone()
            finally:
                conn.close()
            if not still_present:
                _unlink_sqlite_files(deferred_path)

    def active_lease_count(self, snapshot_id: str) -> int:
        """Return the current number of active reader leases for `snapshot_id`."""
        with self._lock:
            conn = self._connect_index()
            try:
                row = conn.execute(
                    "SELECT cache_key FROM snapshots WHERE snapshot_id = ?;",
                    (snapshot_id,),
                ).fetchone()
            finally:
                conn.close()
            if row is None:
                return 0
            return self._active_leases.get(str(row["cache_key"]), 0)

    def get_cached_snapshot(
        self,
        *,
        owner: str,
        repo: str,
        commit_sha: str,
        subdir: str,
        now: float | None = None,
    ) -> tuple[CachedSnapshot, RepoMeta, int, int] | None:
        """Look up a fresh cached snapshot directly by `(owner, repo, commit_sha, subdir)`."""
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
                snap = self._row_to_snapshot(row)
                if self._is_expired(snap.created_at, ts) or not snap.db_file.is_file():
                    if self._active_leases.get(key, 0) == 0:
                        with conn:
                            conn.execute("DELETE FROM snapshots WHERE cache_key = ?;", (key,))
                        _unlink_sqlite_files(snap.db_file)
                    return None
                self._active_leases[key] = self._active_leases.get(key, 0) + 1
                with conn:
                    conn.execute(
                        "UPDATE snapshots SET last_accessed_at = ? WHERE cache_key = ?;",
                        (ts, key),
                    )
            finally:
                conn.close()

        try:
            with GraphStore(snap.db_file) as store:
                meta = store.get_meta()
                node_count, edge_count = store.counts()
            return snap, meta, node_count, edge_count
        finally:
            self._release_lease(key)

    @contextmanager
    def acquire_snapshot(
        self,
        snapshot_id: str,
        *,
        now: float | None = None,
    ) -> Iterator[CachedSnapshot | None]:
        """Pin a cached snapshot by `snapshot_id` for the duration of a read operation."""
        if not snapshot_id or snapshot_id == LOCAL_SNAPSHOT_ID:
            yield None
            return

        ts = time.time() if now is None else now
        leased_key: str | None = None
        snap: CachedSnapshot | None = None

        with self._lock:
            conn = self._connect_index()
            try:
                row = conn.execute(
                    "SELECT * FROM snapshots WHERE snapshot_id = ?;",
                    (snapshot_id,),
                ).fetchone()
                if row is not None:
                    candidate = self._row_to_snapshot(row)
                    expired = self._is_expired(candidate.created_at, ts)
                    if expired or not candidate.db_file.is_file():
                        if self._active_leases.get(candidate.cache_key, 0) == 0:
                            with conn:
                                conn.execute(
                                    "DELETE FROM snapshots WHERE cache_key = ?;",
                                    (candidate.cache_key,),
                                )
                            _unlink_sqlite_files(candidate.db_file)
                    else:
                        leased_key = candidate.cache_key
                        self._active_leases[leased_key] = (
                            self._active_leases.get(leased_key, 0) + 1
                        )
                        with conn:
                            conn.execute(
                                "UPDATE snapshots SET last_accessed_at = ? WHERE cache_key = ?;",
                                (ts, leased_key),
                            )
                        snap = candidate
            finally:
                conn.close()

        try:
            yield snap
        finally:
            if leased_key is not None:
                self._release_lease(leased_key)

    def find_latest_for_repo(
        self,
        owner: str,
        repo: str,
        *,
        subdir: str = "",
        now: float | None = None,
    ) -> CachedSnapshot | None:
        """Return the newest fresh snapshot for `(owner, repo, subdir)` without network I/O."""
        owner_l = owner.lower()
        repo_l = repo.lower()
        norm_sub = _normalize_subdir(subdir)
        ts = time.time() if now is None else now

        with self._lock:
            conn = self._connect_index()
            try:
                rows = conn.execute(
                    """
                    SELECT * FROM snapshots
                    WHERE owner = ? AND repo = ? AND subdir = ?
                    ORDER BY created_at DESC, last_accessed_at DESC;
                    """,
                    (owner_l, repo_l, norm_sub),
                ).fetchall()
                for row in rows:
                    snap = self._row_to_snapshot(row)
                    if self._is_expired(snap.created_at, ts) or not snap.db_file.is_file():
                        if self._active_leases.get(snap.cache_key, 0) == 0:
                            with conn:
                                conn.execute(
                                    "DELETE FROM snapshots WHERE cache_key = ?;",
                                    (snap.cache_key,),
                                )
                            _unlink_sqlite_files(snap.db_file)
                        continue
                    return snap
                return None
            finally:
                conn.close()

    def count_fresh(self, *, now: float | None = None) -> int:
        """Count non-expired snapshots currently available on disk."""
        ts = time.time() if now is None else now
        with self._lock:
            conn = self._connect_index()
            try:
                rows = conn.execute(
                    "SELECT cache_key, db_file, created_at FROM snapshots;"
                ).fetchall()
                count = 0
                for row in rows:
                    c_key = str(row["cache_key"])
                    db_file = Path(row["db_file"])
                    created_at = float(row["created_at"])
                    if self._is_expired(created_at, ts) or not db_file.is_file():
                        if self._active_leases.get(c_key, 0) == 0:
                            with conn:
                                conn.execute("DELETE FROM snapshots WHERE cache_key = ?;", (c_key,))
                            _unlink_sqlite_files(db_file)
                        continue
                    count += 1
                return count
            finally:
                conn.close()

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
                if self._is_expired(created_at, ts) or not snap_path.is_file():
                    if self._active_leases.get(key, 0) == 0:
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
        snapshot_id = self.make_snapshot_id(key)
        snap_path = self._snapshot_filename(owner, repo, commit_sha, norm_sub)
        ts = time.time() if now is None else now

        with self._lock:
            self._deferred_unlinks.pop(key, None)
            _backup_sqlite(source_db_path, snap_path)
            size_bytes = snap_path.stat().st_size if snap_path.is_file() else 0

            conn = self._connect_index()
            try:
                with conn:
                    conn.execute(
                        """
                        INSERT INTO snapshots(
                            cache_key, snapshot_id, owner, repo, commit_sha, subdir,
                            db_file, size_bytes, created_at, last_accessed_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(cache_key) DO UPDATE SET
                            snapshot_id = excluded.snapshot_id,
                            db_file = excluded.db_file,
                            size_bytes = excluded.size_bytes,
                            created_at = excluded.created_at,
                            last_accessed_at = excluded.last_accessed_at;
                        """,
                        (
                            key,
                            snapshot_id,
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
            snapshot_id=snapshot_id,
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
            if self._active_leases.get(c_key, 0) > 0:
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
                    c_key = str(row["cache_key"])
                    snap_file = Path(row["db_file"])
                    if self._active_leases.get(c_key, 0) > 0:
                        self._deferred_unlinks[c_key] = snap_file
                    else:
                        _unlink_sqlite_files(snap_file)
                return len(rows)
            finally:
                conn.close()
