"""Saved state: downloads, their chunks, unfinished jobs and history.

One SQLite connection serves the whole process. Every download runs its own event
loop in its own thread, so a connection per loop would serve only a few writes. The
methods stay "async def" for their callers, but nothing in them waits.
"""

import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager

from .utils import strip_login

DB_PATH = os.path.join(os.path.expanduser("~"), ".frostflow", "frostflow_state.db")

_BUSY_SECONDS = 30  # wait this long for another process to finish writing

_lock = threading.RLock()
_conn = None
_conn_path = None


def _connect():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=_BUSY_SECONDS, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    give_up = time.monotonic() + _BUSY_SECONDS
    while True:
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            break
        except sqlite3.OperationalError:
            # Two processes opening a brand new file: SQLite does not wait here by itself
            if time.monotonic() > give_up:
                conn.close()
                raise
            time.sleep(0.05)
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def close_db():
    """Close the shared connection. It opens again on the next use."""
    global _conn, _conn_path
    with _lock:
        if _conn is not None:
            _conn.close()
        _conn = _conn_path = None


@contextmanager
def _open_db():
    """The shared connection as one short transaction. Never await inside it."""
    global _conn, _conn_path
    with _lock:
        if _conn is None or _conn_path != DB_PATH:
            close_db()
            _conn, _conn_path = _connect(), DB_PATH
        try:
            yield _conn
            _conn.commit()
        except BaseException:
            _conn.rollback()
            raise


class StateManager:
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    async def init_db(self):
        self.init_db_sync()

    def init_db_sync(self):
        if self._initialized:
            return
        with _open_db() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS downloads (
                    id TEXT PRIMARY KEY,
                    url TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    filepath TEXT NOT NULL,
                    file_size INTEGER DEFAULT 0,
                    downloaded_bytes INTEGER DEFAULT 0,
                    status TEXT DEFAULT 'pending',
                    priority INTEGER DEFAULT 0,
                    connections INTEGER DEFAULT 16,
                    supports_range INTEGER DEFAULT 1,
                    etag TEXT,
                    last_modified TEXT,
                    checksum TEXT,
                    checksum_algo TEXT,
                    error_message TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    completed_at REAL,
                    metadata TEXT DEFAULT '{}'
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    download_id TEXT NOT NULL,
                    chunk_index INTEGER NOT NULL,
                    start_byte INTEGER NOT NULL,
                    end_byte INTEGER NOT NULL,
                    downloaded_bytes INTEGER DEFAULT 0,
                    status TEXT DEFAULT 'pending',
                    retries INTEGER DEFAULT 0,
                    avg_speed REAL DEFAULT 0,
                    last_error TEXT,
                    updated_at REAL NOT NULL,
                    FOREIGN KEY (download_id) REFERENCES downloads(id) ON DELETE CASCADE,
                    UNIQUE(download_id, chunk_index)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    url TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    file_size INTEGER,
                    duration REAL,
                    avg_speed REAL,
                    completed_at REAL NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    url TEXT NOT NULL,
                    args TEXT NOT NULL DEFAULT '{}',
                    title TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    error TEXT,
                    owner TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS idx_downloads_status ON downloads(status)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_chunks_download ON chunks(download_id)")
            # Older versions saved links with their login. Remove it, from the free pages too.
            db.execute("PRAGMA secure_delete=ON")
            cleaned = 0
            for table in ("downloads", "history"):
                rows = db.execute(f"SELECT id, url FROM {table} WHERE url LIKE '%://%@%'").fetchall()
                changes = [(strip_login(url), row_id) for row_id, url in rows if strip_login(url) != url]
                db.executemany(f"UPDATE {table} SET url = ? WHERE id = ?", changes)
                cleaned += len(changes)
        if cleaned:
            with _open_db() as db:
                db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self._initialized = True

    # ── Download CRUD ──

    async def create_download(self, download_id, url, filename, filepath, file_size=0,
                              connections=16, supports_range=True, etag=None,
                              last_modified=None):
        now = time.time()
        with _open_db() as db:
            db.execute("DELETE FROM chunks WHERE download_id = ?", (download_id,))
            db.execute("""
                INSERT OR REPLACE INTO downloads
                (id, url, filename, filepath, file_size, status, connections,
                 supports_range, etag, last_modified, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 'downloading', ?, ?, ?, ?, ?, ?)
            """, (download_id, url, filename, filepath, file_size, connections,
                  1 if supports_range else 0, etag, last_modified, now, now))

    async def update_download_progress(self, download_id, downloaded_bytes):
        with _open_db() as db:
            db.execute("""
                UPDATE downloads SET downloaded_bytes = ?, updated_at = ?
                WHERE id = ?
            """, (downloaded_bytes, time.time(), download_id))

    async def update_download_status(self, download_id, status, error_message=None):
        now = time.time()
        with _open_db() as db:
            if status == "completed":
                db.execute("""
                    UPDATE downloads SET status = ?, completed_at = ?, updated_at = ?,
                    error_message = NULL WHERE id = ?
                """, (status, now, now, download_id))
            else:
                db.execute("""
                    UPDATE downloads SET status = ?, error_message = ?, updated_at = ?
                    WHERE id = ?
                """, (status, error_message, now, download_id))

    async def finish_download(self, download_id, filename, filepath, file_size, checksum=None):
        """Mark a download completed and point it at the finished file."""
        now = time.time()
        with _open_db() as db:
            db.execute("""
                UPDATE downloads SET status = 'completed', filename = ?, filepath = ?,
                file_size = ?, downloaded_bytes = ?, checksum = ?, checksum_algo = ?,
                completed_at = ?, updated_at = ?, error_message = NULL WHERE id = ?
            """, (filename, filepath, file_size, file_size, checksum,
                  "sha256" if checksum else None, now, now, download_id))
            db.execute("DELETE FROM chunks WHERE download_id = ?", (download_id,))

    async def update_filepath(self, download_id, filename, filepath):
        """Record where a finished file was moved to."""
        with _open_db() as db:
            db.execute(
                "UPDATE downloads SET filename = ?, filepath = ?, updated_at = ? WHERE id = ?",
                (filename, filepath, time.time(), download_id))

    def record_completed(self, download_id, url, filepath, file_size, duration=0, avg_speed=0,
                         history=True):
        """Record a finished file that did not go through the download engine."""
        now = time.time()
        url = strip_login(url)
        name = os.path.basename(filepath)
        with _open_db() as db:
            db.execute("""
                INSERT OR REPLACE INTO downloads
                (id, url, filename, filepath, file_size, downloaded_bytes, status, supports_range,
                 created_at, updated_at, completed_at)
                VALUES (?, ?, ?, ?, ?, ?, 'completed', 0, ?, ?, ?)
            """, (download_id, url, name, filepath, file_size, file_size, now - duration, now, now))
            if history:
                db.execute("""
                    INSERT INTO history (url, filename, file_size, duration, avg_speed, completed_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                """, (url, name, file_size, duration, avg_speed, now))

    async def get_download(self, download_id):
        return self.get_download_sync(download_id)

    def get_download_sync(self, download_id):
        with _open_db() as db:
            row = db.execute("SELECT * FROM downloads WHERE id = ?", (download_id,)).fetchone()
            return dict(row) if row else None

    async def get_all_downloads(self, status=None):
        with _open_db() as db:
            if status:
                query = "SELECT * FROM downloads WHERE status = ? ORDER BY created_at DESC"
                params = (status,)
            else:
                query = "SELECT * FROM downloads ORDER BY created_at DESC"
                params = ()
            rows = db.execute(query, params).fetchall()
            return [dict(r) for r in rows]

    async def delete_download(self, download_id):
        self.delete_download_sync(download_id)

    def delete_download_sync(self, download_id):
        with _open_db() as db:
            db.execute("DELETE FROM chunks WHERE download_id = ?", (download_id,))
            db.execute("DELETE FROM downloads WHERE id = ?", (download_id,))

    # ── Chunk CRUD ──

    async def save_progress(self, download_id, chunks):
        """Save the whole chunk layout and how much of each chunk is on disk, in one transaction.

        chunks: list of (chunk_index, start_byte, end_byte, bytes_on_disk, status, retries, error)
        """
        now = time.time()
        with _open_db() as db:
            cur = db.execute(
                "UPDATE downloads SET downloaded_bytes = ?, updated_at = ? WHERE id = ?",
                (sum(c[3] for c in chunks), now, download_id))
            if cur.rowcount == 0:
                return  # the row was deleted (cancelled); do not leave orphan chunks
            db.executemany("""
                INSERT INTO chunks
                (download_id, chunk_index, start_byte, end_byte, downloaded_bytes,
                 status, retries, last_error, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(download_id, chunk_index) DO UPDATE SET
                    start_byte = excluded.start_byte, end_byte = excluded.end_byte,
                    downloaded_bytes = excluded.downloaded_bytes, status = excluded.status,
                    retries = excluded.retries, last_error = excluded.last_error,
                    updated_at = excluded.updated_at
            """, [(download_id, *c, now) for c in chunks])

    async def get_chunks(self, download_id):
        with _open_db() as db:
            rows = db.execute("""
                SELECT * FROM chunks WHERE download_id = ?
                ORDER BY chunk_index
            """, (download_id,)).fetchall()
            return [dict(r) for r in rows]

    # ── Jobs: everything the user asked for that has not finished ──

    def save_job(self, job_id, kind, url, args, title, status, error, owner):
        """args must hold no secrets: see jobs._storable."""
        now = time.time()
        with _open_db() as db:
            db.execute("""
                INSERT INTO jobs (id, kind, url, args, title, status, error, owner, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    args = excluded.args, title = excluded.title, status = excluded.status,
                    error = excluded.error, owner = excluded.owner, updated_at = excluded.updated_at
            """, (job_id, kind, url, json.dumps(args), title, status, error, owner, now, now))

    def load_jobs(self):
        with _open_db() as db:
            return [dict(r) for r in db.execute("SELECT * FROM jobs ORDER BY created_at")]

    def claim_job(self, job_id, new_owner, old_owner):
        """Take a job over from a process that ended. Only one claimant can win."""
        with _open_db() as db:
            cur = db.execute("UPDATE jobs SET owner = ? WHERE id = ? AND owner IS ?",
                             (new_owner, job_id, old_owner))
            return cur.rowcount == 1

    def delete_job(self, job_id):
        with _open_db() as db:
            db.execute("DELETE FROM jobs WHERE id = ?", (job_id,))

    def unfinished_downloads_without_job(self):
        """Rows written by versions that had no jobs table."""
        with _open_db() as db:
            return [dict(r) for r in db.execute("""
                SELECT * FROM downloads WHERE status IN ('downloading', 'paused')
                AND id NOT IN (SELECT id FROM jobs) ORDER BY created_at
            """)]

    # ── History ──

    async def add_to_history(self, url, filename, file_size, duration, avg_speed):
        with _open_db() as db:
            db.execute("""
                INSERT INTO history (url, filename, file_size, duration, avg_speed, completed_at)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (url, filename, file_size, duration, avg_speed, time.time()))

    async def get_history(self, limit=50):
        with _open_db() as db:
            rows = db.execute("""
                SELECT * FROM history ORDER BY completed_at DESC LIMIT ?
            """, (limit,)).fetchall()
            return [dict(r) for r in rows]

    async def clear_history(self):
        with _open_db() as db:
            db.execute("DELETE FROM history")
