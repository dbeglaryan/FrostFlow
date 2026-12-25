import aiosqlite
import os
import time
import json
from contextlib import asynccontextmanager


DB_PATH = os.path.join(os.path.expanduser("~"), ".frostflow", "frostflow_state.db")

# Shared busy timeout (ms) — wait up to 30s for write lock instead of failing
_BUSY_TIMEOUT = 30000


@asynccontextmanager
async def _open_db():
    """Open a DB connection with WAL mode and busy_timeout configured."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT};")
        await db.execute("PRAGMA journal_mode=WAL;")
        await db.execute("PRAGMA synchronous=NORMAL;")
        yield db


class StateManager:
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    async def init_db(self):
        if self._initialized:
            return
        os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
        async with _open_db() as db:
            await db.execute("""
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
            await db.execute("""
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
            await db.execute("""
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
            await db.execute("CREATE INDEX IF NOT EXISTS idx_downloads_status ON downloads(status)")
            await db.execute("CREATE INDEX IF NOT EXISTS idx_chunks_download ON chunks(download_id)")
            await db.commit()
        self._initialized = True

    async def _connect(self):
        return _open_db()

    # ── Download CRUD ──

    async def create_download(self, download_id, url, filename, filepath, file_size=0,
                              connections=16, supports_range=True, etag=None,
                              last_modified=None):
        now = time.time()
        async with _open_db() as db:
            await db.execute("DELETE FROM chunks WHERE download_id = ?", (download_id,))
            await db.execute("""
                INSERT OR REPLACE INTO downloads
                (id, url, filename, filepath, file_size, status, connections,
                 supports_range, etag, last_modified, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 'downloading', ?, ?, ?, ?, ?, ?)
            """, (download_id, url, filename, filepath, file_size, connections,
                  1 if supports_range else 0, etag, last_modified, now, now))
            await db.commit()

    async def update_download_progress(self, download_id, downloaded_bytes):
        async with _open_db() as db:
            await db.execute("""
                UPDATE downloads SET downloaded_bytes = ?, updated_at = ?
                WHERE id = ?
            """, (downloaded_bytes, time.time(), download_id))
            await db.commit()

    async def update_download_status(self, download_id, status, error_message=None):
        now = time.time()
        async with _open_db() as db:
            if status == "completed":
                await db.execute("""
                    UPDATE downloads SET status = ?, completed_at = ?, updated_at = ?,
                    error_message = NULL WHERE id = ?
                """, (status, now, now, download_id))
            else:
                await db.execute("""
                    UPDATE downloads SET status = ?, error_message = ?, updated_at = ?
                    WHERE id = ?
                """, (status, error_message, now, download_id))
            await db.commit()

    async def finish_download(self, download_id, filename, filepath, file_size, checksum=None):
        """Mark a download completed and point it at the finished file."""
        now = time.time()
        async with _open_db() as db:
            await db.execute("""
                UPDATE downloads SET status = 'completed', filename = ?, filepath = ?,
                file_size = ?, downloaded_bytes = ?, checksum = ?, checksum_algo = ?,
                completed_at = ?, updated_at = ?, error_message = NULL WHERE id = ?
            """, (filename, filepath, file_size, file_size, checksum,
                  "sha256" if checksum else None, now, now, download_id))
            await db.execute("DELETE FROM chunks WHERE download_id = ?", (download_id,))
            await db.commit()

    async def update_filepath(self, download_id, filename, filepath):
        """Record where a finished file was moved to."""
        async with _open_db() as db:
            await db.execute(
                "UPDATE downloads SET filename = ?, filepath = ?, updated_at = ? WHERE id = ?",
                (filename, filepath, time.time(), download_id))
            await db.commit()

    async def change_id(self, old_id, new_id):
        """Give an unfinished download the id its new caller knows. False if new_id is taken."""
        async with _open_db() as db:
            cur = await db.execute(
                "UPDATE OR IGNORE downloads SET id = ? WHERE id = ?", (new_id, old_id))
            if cur.rowcount == 0:
                return False
            await db.execute(
                "UPDATE chunks SET download_id = ? WHERE download_id = ?", (new_id, old_id))
            await db.commit()
            return True

    async def record_completed(self, download_id, url, filepath, file_size, duration=0, avg_speed=0,
                               history=True):
        """Record a finished file that did not go through the download engine."""
        now = time.time()
        name = os.path.basename(filepath)
        async with _open_db() as db:
            await db.execute("""
                INSERT OR REPLACE INTO downloads
                (id, url, filename, filepath, file_size, downloaded_bytes, status, supports_range,
                 created_at, updated_at, completed_at)
                VALUES (?, ?, ?, ?, ?, ?, 'completed', 0, ?, ?, ?)
            """, (download_id, url, name, filepath, file_size, file_size, now - duration, now, now))
            if history:
                await db.execute("""
                    INSERT INTO history (url, filename, file_size, duration, avg_speed, completed_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                """, (url, name, file_size, duration, avg_speed, now))
            await db.commit()

    async def get_download(self, download_id):
        async with _open_db() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute("SELECT * FROM downloads WHERE id = ?", (download_id,)) as cursor:
                row = await cursor.fetchone()
                return dict(row) if row else None

    async def get_resumable_download(self, url):
        async with _open_db() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute("""
                SELECT * FROM downloads
                WHERE url = ? AND status IN ('downloading', 'paused', 'error')
                ORDER BY updated_at DESC LIMIT 1
            """, (url,)) as cursor:
                row = await cursor.fetchone()
                return dict(row) if row else None

    async def get_all_downloads(self, status=None):
        async with _open_db() as db:
            db.row_factory = aiosqlite.Row
            if status:
                query = "SELECT * FROM downloads WHERE status = ? ORDER BY created_at DESC"
                params = (status,)
            else:
                query = "SELECT * FROM downloads ORDER BY created_at DESC"
                params = ()
            async with db.execute(query, params) as cursor:
                rows = await cursor.fetchall()
                return [dict(r) for r in rows]

    async def delete_download(self, download_id):
        async with _open_db() as db:
            await db.execute("DELETE FROM chunks WHERE download_id = ?", (download_id,))
            await db.execute("DELETE FROM downloads WHERE id = ?", (download_id,))
            await db.commit()

    # ── Chunk CRUD ──

    async def save_progress(self, download_id, chunks):
        """Save the whole chunk layout and how much of each chunk is on disk, in one transaction.

        chunks: list of (chunk_index, start_byte, end_byte, bytes_on_disk, status, retries, error)
        """
        now = time.time()
        async with _open_db() as db:
            cur = await db.execute(
                "UPDATE downloads SET downloaded_bytes = ?, updated_at = ? WHERE id = ?",
                (sum(c[3] for c in chunks), now, download_id))
            if cur.rowcount == 0:
                return  # the row was deleted (cancelled); do not leave orphan chunks
            await db.executemany("""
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
            await db.commit()

    async def get_chunks(self, download_id):
        async with _open_db() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute("""
                SELECT * FROM chunks WHERE download_id = ?
                ORDER BY chunk_index
            """, (download_id,)) as cursor:
                rows = await cursor.fetchall()
                return [dict(r) for r in rows]

    # ── History ──

    async def add_to_history(self, url, filename, file_size, duration, avg_speed):
        async with _open_db() as db:
            await db.execute("""
                INSERT INTO history (url, filename, file_size, duration, avg_speed, completed_at)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (url, filename, file_size, duration, avg_speed, time.time()))
            await db.commit()

    async def get_history(self, limit=50):
        async with _open_db() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute("""
                SELECT * FROM history ORDER BY completed_at DESC LIMIT ?
            """, (limit,)) as cursor:
                rows = await cursor.fetchall()
                return [dict(r) for r in rows]

    async def clear_history(self):
        async with _open_db() as db:
            await db.execute("DELETE FROM history")
            await db.commit()
