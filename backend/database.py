import sqlite3
import os
import threading
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS roots(
 id TEXT PRIMARY KEY, path TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
 volume_id TEXT, mount_point TEXT, relative_path TEXT, device INTEGER,
 status TEXT NOT NULL DEFAULT 'online', last_scan REAL, error TEXT);
CREATE TABLE IF NOT EXISTS contents(
 hash TEXT PRIMARY KEY, kind TEXT NOT NULL, size INTEGER NOT NULL,
 thumbnail TEXT, duration REAL);
CREATE TABLE IF NOT EXISTS files(
 id TEXT PRIMARY KEY, root_id TEXT NOT NULL REFERENCES roots(id) ON DELETE CASCADE,
 path TEXT NOT NULL UNIQUE, name TEXT NOT NULL, extension TEXT NOT NULL,
 resource_key TEXT NOT NULL, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL,
 ctime_ns INTEGER NOT NULL, content_hash TEXT REFERENCES contents(hash),
 kind TEXT NOT NULL, status TEXT NOT NULL, error TEXT, seen TEXT, modified REAL);
CREATE INDEX IF NOT EXISTS files_resource ON files(root_id,resource_key);
CREATE INDEX IF NOT EXISTS files_content ON files(content_hash);
CREATE TABLE IF NOT EXISTS segments(
 id INTEGER PRIMARY KEY, content_hash TEXT NOT NULL REFERENCES contents(hash),
 model TEXT NOT NULL, ordinal INTEGER NOT NULL, modality TEXT NOT NULL,
 text TEXT, page INTEGER, start_seconds REAL, end_seconds REAL,
 vector BLOB NOT NULL, dimension INTEGER NOT NULL,
 UNIQUE(content_hash,model,ordinal));
CREATE INDEX IF NOT EXISTS segments_model ON segments(model,content_hash);
CREATE TABLE IF NOT EXISTS vector_cache(
 key TEXT NOT NULL, model TEXT NOT NULL, vector BLOB NOT NULL,
 PRIMARY KEY(key,model));
CREATE TABLE IF NOT EXISTS thumbnails(key TEXT PRIMARY KEY,data BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS jobs(
 id TEXT PRIMARY KEY, root_id TEXT REFERENCES roots(id) ON DELETE CASCADE,
 state TEXT NOT NULL, phase TEXT NOT NULL DEFAULT '待機', discovered INTEGER DEFAULT 0,
 completed INTEGER DEFAULT 0, reused INTEGER DEFAULT 0, errors INTEGER DEFAULT 0,
 current TEXT, started REAL, finished REAL, error TEXT);
CREATE TABLE IF NOT EXISTS collections(id TEXT PRIMARY KEY,name TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS collection_items(
 collection_id TEXT REFERENCES collections(id) ON DELETE CASCADE,
 file_id TEXT REFERENCES files(id) ON DELETE CASCADE,
 PRIMARY KEY(collection_id,file_id));
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS operations(
 id TEXT PRIMARY KEY, kind TEXT NOT NULL, state TEXT NOT NULL,
 plan TEXT NOT NULL, created REAL NOT NULL, error TEXT);
PRAGMA user_version=1;
"""


class Database:
    def __init__(self, directory, secret_key=None):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        driver = sqlite3
        if secret_key is not None:
            if len(secret_key) != 32:
                raise ValueError('無効な暗号化鍵です')
            from sqlcipher3 import dbapi2 as driver
        self.db = driver.connect(self.directory / "index.sqlite3", check_same_thread=False)
        self.db.row_factory = driver.Row
        if secret_key is not None:
            try:
                os.chmod(self.directory / 'index.sqlite3', 0o600)
                self.db.execute(f'''PRAGMA key = "x'{secret_key.hex()}'"''')
                if not self.db.execute('PRAGMA cipher_version').fetchone():
                    raise RuntimeError('SQLCipherが有効ではありません')
                self.db.execute('PRAGMA cipher_memory_security=ON')
                self.db.execute('SELECT count(*) FROM sqlite_master').fetchone()
            except BaseException:
                self.db.close()
                raise
        self.db.execute('PRAGMA temp_store=MEMORY')
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.executescript(SCHEMA)
        self.db.commit()

    @contextmanager
    def transaction(self):
        with self.lock:
            try:
                yield self.db
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise

    def execute(self, sql, args=()):
        with self.transaction() as db:
            return db.execute(sql, args).rowcount

    def rows(self, sql, args=()):
        with self.lock:
            return [dict(x) for x in self.db.execute(sql, args).fetchall()]

    def one(self, sql, args=()):
        rows = self.rows(sql, args)
        return rows[0] if rows else None

    def close(self):
        with self.lock:
            self.db.close()
