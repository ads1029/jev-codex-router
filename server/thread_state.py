"""Durable task routing state backed by SQLite."""
import os
import sqlite3
import threading
import time
from contextlib import closing


class ThreadState:
    def __init__(self, path):
        self.path = path
        self._repair_lock = threading.Lock()

    def _connect(self):
        directory = os.path.dirname(self.path)
        if directory:
            os.makedirs(directory, mode=0o700, exist_ok=True)
        try:
            return self._open()
        except sqlite3.DatabaseError:
            with self._repair_lock:
                conn = None
                try:
                    conn = sqlite3.connect(self.path, timeout=1)
                    check = conn.execute("PRAGMA quick_check").fetchone()
                    if not check or check[0] != "ok":
                        raise sqlite3.DatabaseError("SQLite quick_check failed")
                except sqlite3.DatabaseError:
                    for suffix in ("", "-wal", "-shm"):
                        damaged = self.path + suffix
                        if os.path.exists(damaged):
                            os.replace(damaged, f"{self.path}.corrupt-{int(time.time())}{suffix}")
                finally:
                    if conn is not None:
                        conn.close()
            return self._open()

    def _open(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout=10000")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS thread_routes (
                    thread_id TEXT PRIMARY KEY,
                    parent_thread_id TEXT,
                    kind TEXT NOT NULL CHECK(kind IN ('main', 'subagent')),
                    model TEXT NOT NULL,
                    effort TEXT NOT NULL,
                    root_turn_id TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
            """)
        except Exception:
            conn.close()
            raise
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass
        return conn

    def get(self, thread_id):
        if not thread_id:
            return None
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM thread_routes WHERE thread_id = ?", (thread_id,)
            ).fetchone()
            return dict(row) if row else None

    def save(self, thread_id, kind, model, effort, root_turn_id=None,
             parent_thread_id=None):
        now = time.time()
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("""
                INSERT INTO thread_routes (
                    thread_id, parent_thread_id, kind, model, effort,
                    root_turn_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(thread_id) DO UPDATE SET
                    parent_thread_id = COALESCE(excluded.parent_thread_id, parent_thread_id),
                    kind = excluded.kind,
                    model = excluded.model,
                    effort = excluded.effort,
                    root_turn_id = excluded.root_turn_id,
                    updated_at = excluded.updated_at
            """, (thread_id, parent_thread_id, kind, model, effort,
                    root_turn_id, now, now))
            conn.commit()
        return self.get(thread_id)
