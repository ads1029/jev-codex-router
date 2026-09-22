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
            conn.execute("""
                CREATE TABLE IF NOT EXISTS display_claims (
                    thread_id TEXT NOT NULL,
                    root_turn_id TEXT NOT NULL,
                    owner TEXT NOT NULL,
                    emitted INTEGER NOT NULL DEFAULT 0 CHECK(emitted IN (0, 1)),
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY(thread_id, root_turn_id)
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS delegations (
                    child_thread_id TEXT PRIMARY KEY,
                    parent_thread_id TEXT NOT NULL,
                    parent_root_turn_id TEXT NOT NULL,
                    model TEXT NOT NULL,
                    effort TEXT NOT NULL,
                    subagent_type TEXT,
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

    def claim_display(self, thread_id, root_turn_id, owner, stale_after=1800):
        """Atomically reserve the one visible route header for a root turn.

        An uncommitted reservation is a lease rather than a permanent lock, so
        a process crash cannot suppress the route header forever after restart.
        A committed (emitted=1) claim is never reclaimed.
        """
        if not thread_id or not root_turn_id or root_turn_id == "unknown" or not owner:
            return False
        now = time.time()
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.execute("""
                INSERT OR IGNORE INTO display_claims (
                    thread_id, root_turn_id, owner, emitted, created_at, updated_at
                ) VALUES (?, ?, ?, 0, ?, ?)
            """, (thread_id, root_turn_id, owner, now, now))
            claimed = cursor.rowcount == 1
            if not claimed:
                cursor = conn.execute("""
                    UPDATE display_claims
                    SET owner = ?, updated_at = ?
                    WHERE thread_id = ? AND root_turn_id = ? AND emitted = 0
                      AND updated_at < ?
                """, (owner, now, thread_id, root_turn_id, now - stale_after))
                claimed = cursor.rowcount == 1
            conn.commit()
        return claimed

    def finish_display(self, thread_id, root_turn_id, owner, emitted):
        """Commit a visible header, or release a tool-only reservation."""
        if not thread_id or not root_turn_id or not owner:
            return False
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            if emitted:
                cursor = conn.execute("""
                    UPDATE display_claims
                    SET emitted = 1, updated_at = ?
                    WHERE thread_id = ? AND root_turn_id = ? AND owner = ?
                """, (time.time(), thread_id, root_turn_id, owner))
            else:
                cursor = conn.execute("""
                    DELETE FROM display_claims
                    WHERE thread_id = ? AND root_turn_id = ? AND owner = ? AND emitted = 0
                """, (thread_id, root_turn_id, owner))
            conn.commit()
        return cursor.rowcount == 1

    def record_delegation(self, child_thread_id, parent_thread_id,
                          parent_root_turn_id, model, effort, subagent_type=None):
        if (not child_thread_id or not parent_thread_id or not parent_root_turn_id
                or parent_root_turn_id == "unknown"):
            return None
        now = time.time()
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("""
                INSERT INTO delegations (
                    child_thread_id, parent_thread_id, parent_root_turn_id,
                    model, effort, subagent_type, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(child_thread_id) DO UPDATE SET
                    parent_thread_id = excluded.parent_thread_id,
                    parent_root_turn_id = excluded.parent_root_turn_id,
                    model = excluded.model,
                    effort = excluded.effort,
                    subagent_type = COALESCE(excluded.subagent_type, subagent_type),
                    updated_at = excluded.updated_at
            """, (child_thread_id, parent_thread_id, parent_root_turn_id,
                    model, effort, subagent_type, now, now))
            conn.commit()
        return child_thread_id

    def delegations_for(self, parent_thread_id, parent_root_turn_id):
        if not parent_thread_id or not parent_root_turn_id:
            return []
        with closing(self._connect()) as conn:
            rows = conn.execute("""
                SELECT * FROM delegations
                WHERE parent_thread_id = ? AND parent_root_turn_id = ?
                ORDER BY created_at, child_thread_id
            """, (parent_thread_id, parent_root_turn_id)).fetchall()
            return [dict(row) for row in rows]
