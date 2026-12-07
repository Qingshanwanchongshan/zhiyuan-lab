"""SQLite WAL persistence, migrations, external-content FTS5, and snapshots.

The schema has 14 ordinary domain tables plus the ``chunks_fts`` virtual table.
Document rows are immutable revisions. A knowledge-base state is the set of rows
whose ``active`` flag is true, so snapshots only need a revision manifest.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
from typing import Callable, Iterator, Sequence

SCHEMA_VERSION = 2

MIGRATION_1 = """
CREATE TABLE users (
    id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('user','admin')),
    disabled INTEGER NOT NULL DEFAULT 0 CHECK(disabled IN (0,1)),
    created_at TEXT NOT NULL
);
CREATE TABLE knowledge_bases (
    id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
    UNIQUE(owner_id, name)
);
CREATE TABLE documents (
    id INTEGER PRIMARY KEY, logical_id TEXT NOT NULL, revision INTEGER NOT NULL,
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title TEXT NOT NULL, path TEXT NOT NULL DEFAULT '', format TEXT NOT NULL,
    content_hash TEXT NOT NULL, page_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'parsed', active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL, UNIQUE(kb_id, logical_id, revision)
);
CREATE UNIQUE INDEX one_active_document ON documents(kb_id, logical_id) WHERE active=1;
CREATE INDEX documents_owner ON documents(owner_id, kb_id, active);
CREATE TABLE tables (
    id INTEGER PRIMARY KEY, document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page_no INTEGER NOT NULL DEFAULT 0, markdown TEXT NOT NULL, summary TEXT NOT NULL DEFAULT ''
);
CREATE TABLE chunks (
    id INTEGER PRIMARY KEY, chunk_key TEXT NOT NULL UNIQUE,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    parent_key TEXT, page_no INTEGER NOT NULL DEFAULT 0, heading_path TEXT NOT NULL DEFAULT '[]',
    char_start INTEGER NOT NULL DEFAULT 0, char_end INTEGER NOT NULL DEFAULT 0,
    text TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'text', token_count INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX chunks_document ON chunks(document_id);
CREATE TABLE vectors (
    chunk_id INTEGER PRIMARY KEY REFERENCES chunks(id) ON DELETE CASCADE,
    model TEXT NOT NULL, dimension INTEGER NOT NULL, bucket_id INTEGER, vector BLOB NOT NULL
);
CREATE TABLE ivf_buckets (
    id INTEGER PRIMARY KEY, kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    version INTEGER NOT NULL, bucket_no INTEGER NOT NULL, dimension INTEGER NOT NULL,
    centroid BLOB NOT NULL, UNIQUE(kb_id, version, bucket_no)
);
CREATE TABLE sessions (
    id TEXT PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kb_id INTEGER REFERENCES knowledge_bases(id) ON DELETE SET NULL,
    title TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE messages (
    id INTEGER PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK(role IN ('user','assistant','system')),
    content TEXT NOT NULL, token_count INTEGER NOT NULL DEFAULT 0,
    elapsed_ms INTEGER NOT NULL DEFAULT 0, refused INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE citations (
    id INTEGER PRIMARY KEY, message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL, chunk_id INTEGER REFERENCES chunks(id) ON DELETE SET NULL,
    confidence REAL NOT NULL DEFAULT 0, UNIQUE(message_id, ordinal)
);
CREATE TABLE memories (
    id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind TEXT NOT NULL, content TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE snapshots (
    id INTEGER PRIMARY KEY, kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL, manifest TEXT NOT NULL, index_version INTEGER NOT NULL DEFAULT 0,
    parent_id INTEGER REFERENCES snapshots(id) ON DELETE SET NULL, created_at TEXT NOT NULL
);
CREATE TABLE audit_logs (
    id INTEGER PRIMARY KEY, actor_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    action TEXT NOT NULL, resource_type TEXT NOT NULL DEFAULT '', resource_id TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
);
CREATE INDEX audit_actor_time ON audit_logs(actor_id, created_at DESC);
CREATE TABLE settings (
    key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE VIRTUAL TABLE chunks_fts USING fts5(
    text, heading_path, content='chunks', content_rowid='id', tokenize='unicode61'
);
CREATE TRIGGER chunks_fts_ai AFTER INSERT ON chunks BEGIN
    INSERT INTO chunks_fts(rowid, text, heading_path) VALUES (new.id, new.text, new.heading_path);
END;
CREATE TRIGGER chunks_fts_ad AFTER DELETE ON chunks BEGIN
    INSERT INTO chunks_fts(chunks_fts, rowid, text, heading_path)
    VALUES ('delete', old.id, old.text, old.heading_path);
END;
CREATE TRIGGER chunks_fts_au AFTER UPDATE OF text, heading_path ON chunks BEGIN
    INSERT INTO chunks_fts(chunks_fts, rowid, text, heading_path)
    VALUES ('delete', old.id, old.text, old.heading_path);
    INSERT INTO chunks_fts(rowid, text, heading_path) VALUES (new.id, new.text, new.heading_path);
END;
"""

MIGRATION_2 = """
CREATE INDEX IF NOT EXISTS snapshots_kb_time ON snapshots(kb_id, created_at DESC);
CREATE INDEX IF NOT EXISTS messages_session_time ON messages(session_id, created_at);
"""

MIGRATIONS = {1: MIGRATION_1, 2: MIGRATION_2}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


class Database:
    """Owns connection policy and all transaction boundaries for the core DB."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.migrate()

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=15000")
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=NORMAL")
        return connection

    @contextmanager
    def transaction(self, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        connection = self.connect()
        try:
            connection.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def migrate(self) -> None:
        connection = self.connect()
        try:
            current = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if current > SCHEMA_VERSION:
                raise RuntimeError(f"数据库版本 {current} 高于程序支持的 {SCHEMA_VERSION}")
            for version in range(current + 1, SCHEMA_VERSION + 1):
                script = (
                    "BEGIN IMMEDIATE;\n" + MIGRATIONS[version]
                    + f"\nPRAGMA user_version={version};\nCOMMIT;"
                )
                try:
                    connection.executescript(script)
                except BaseException:
                    if connection.in_transaction:
                        connection.rollback()
                    raise
            if current < SCHEMA_VERSION:
                connection.execute("BEGIN IMMEDIATE")
                try:
                    self._set_setting(connection, "schema_version", str(SCHEMA_VERSION))
                    connection.commit()
                except BaseException:
                    connection.rollback()
                    raise
        finally:
            connection.close()

    @staticmethod
    def _set_setting(connection: sqlite3.Connection, key: str, value: str) -> None:
        connection.execute(
            "INSERT INTO settings(key,value,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
            (key, value, utc_now()),
        )

    def create_knowledge_base(self, owner_id: int, name: str, description: str = "") -> int:
        with self.transaction(immediate=True) as connection:
            cursor = connection.execute(
                "INSERT INTO knowledge_bases(owner_id,name,description,created_at) VALUES(?,?,?,?)",
                (owner_id, name.strip(), description, utc_now()),
            )
            return int(cursor.lastrowid)

    def add_document_revision(
        self, connection: sqlite3.Connection, *, kb_id: int, owner_id: int,
        logical_id: str, title: str, format: str, content_hash: str,
        path: str = "", page_count: int = 0,
    ) -> int:
        previous = connection.execute(
            "SELECT COALESCE(MAX(revision),0) FROM documents WHERE kb_id=? AND logical_id=?",
            (kb_id, logical_id),
        ).fetchone()[0]
        connection.execute(
            "UPDATE documents SET active=0 WHERE kb_id=? AND logical_id=? AND active=1",
            (kb_id, logical_id),
        )
        cursor = connection.execute(
            """INSERT INTO documents(logical_id,revision,kb_id,owner_id,title,path,format,
               content_hash,page_count,active,created_at) VALUES(?,?,?,?,?,?,?,?,?,1,?)""",
            (logical_id, int(previous) + 1, kb_id, owner_id, title, path, format,
             content_hash, page_count, utc_now()),
        )
        return int(cursor.lastrowid)

    @staticmethod
    def add_chunk(connection: sqlite3.Connection, document_id: int, chunk_key: str, text: str,
                  *, parent_key: str | None = None, page_no: int = 0,
                  heading_path: Sequence[str] = (), char_start: int = 0,
                  char_end: int | None = None, kind: str = "text", token_count: int = 0) -> int:
        cursor = connection.execute(
            """INSERT INTO chunks(chunk_key,document_id,parent_key,page_no,heading_path,
               char_start,char_end,text,kind,token_count) VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (chunk_key, document_id, parent_key, page_no,
             json.dumps(list(heading_path), ensure_ascii=False), char_start,
             len(text) if char_end is None else char_end, text, kind, token_count),
        )
        return int(cursor.lastrowid)

    def search_fts(self, kb_id: int, query: str, limit: int = 20) -> list[sqlite3.Row]:
        terms = re.findall(r"[\w\u4e00-\u9fff]+", query, re.UNICODE)
        if not terms or limit <= 0:
            return []
        expression = " OR ".join('"' + term.replace('"', '""') + '"' for term in dict.fromkeys(terms))
        with closing(self.connect()) as connection:
            return connection.execute(
                """SELECT c.id,c.chunk_key,c.text,bm25(chunks_fts) AS score
                   FROM chunks_fts JOIN chunks c ON c.id=chunks_fts.rowid
                   JOIN documents d ON d.id=c.document_id
                   WHERE chunks_fts MATCH ? AND d.kb_id=? AND d.active=1
                   ORDER BY score,c.id LIMIT ?""",
                (expression, kb_id, limit),
            ).fetchall()

    def rebuild_fts(self, connection: sqlite3.Connection | None = None) -> None:
        if connection is not None:
            connection.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild')")
            return
        with self.transaction(immediate=True) as own:
            own.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild')")

    def fts_integrity_check(self, connection: sqlite3.Connection | None = None) -> None:
        def check(db: sqlite3.Connection) -> None:
            try:
                db.execute("INSERT INTO chunks_fts(chunks_fts, rank) VALUES('integrity-check', 1)")
            except sqlite3.DatabaseError:
                db.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild')")
                db.execute("INSERT INTO chunks_fts(chunks_fts, rank) VALUES('integrity-check', 1)")
        if connection is not None:
            check(connection)
        else:
            with self.transaction(immediate=True) as own:
                check(own)

    def create_snapshot(self, kb_id: int, owner_id: int, name: str, index_version: int = 0) -> int:
        with self.transaction(immediate=True) as connection:
            manifest = [dict(row) for row in connection.execute(
                "SELECT logical_id,revision,content_hash FROM documents "
                "WHERE kb_id=? AND active=1 ORDER BY logical_id", (kb_id,),
            )]
            parent = connection.execute(
                "SELECT id FROM snapshots WHERE kb_id=? ORDER BY id DESC LIMIT 1", (kb_id,),
            ).fetchone()
            cursor = connection.execute(
                """INSERT INTO snapshots(kb_id,owner_id,name,manifest,index_version,parent_id,created_at)
                   VALUES(?,?,?,?,?,?,?)""",
                (kb_id, owner_id, name, json.dumps(manifest, ensure_ascii=False, separators=(",", ":")),
                 index_version, parent[0] if parent else None, utc_now()),
            )
            self.audit(connection, owner_id, "snapshot.create", "knowledge_base", kb_id, "ok", name)
            return int(cursor.lastrowid)

    def restore_snapshot(self, snapshot_id: int, actor_id: int,
                         before_commit: Callable[[sqlite3.Connection], None] | None = None) -> None:
        """Switch active revisions atomically; ``before_commit`` is an error-injection hook for tests."""
        with self.transaction(immediate=True) as connection:
            snapshot = connection.execute("SELECT * FROM snapshots WHERE id=?", (snapshot_id,)).fetchone()
            if snapshot is None:
                raise ValueError("快照不存在")
            manifest = json.loads(snapshot["manifest"])
            expected = {(entry["logical_id"], int(entry["revision"]), entry["content_hash"]) for entry in manifest}
            available = {
                (row["logical_id"], int(row["revision"]), row["content_hash"])
                for row in connection.execute(
                    "SELECT logical_id,revision,content_hash FROM documents WHERE kb_id=?",
                    (snapshot["kb_id"],),
                )
            }
            if not expected.issubset(available):
                raise RuntimeError("快照引用的文档修订已损坏或缺失")
            connection.execute("UPDATE documents SET active=0 WHERE kb_id=?", (snapshot["kb_id"],))
            for logical_id, revision, _ in expected:
                connection.execute(
                    "UPDATE documents SET active=1 WHERE kb_id=? AND logical_id=? AND revision=?",
                    (snapshot["kb_id"], logical_id, revision),
                )
            self._set_setting(connection, f"kb.{snapshot['kb_id']}.index_version", str(snapshot["index_version"]))
            self.fts_integrity_check(connection)
            self.audit(connection, actor_id, "snapshot.restore", "snapshot", snapshot_id, "ok", snapshot["name"])
            if before_commit is not None:
                before_commit(connection)

    @staticmethod
    def audit(connection: sqlite3.Connection, actor_id: int | None, action: str,
              resource_type: str, resource_id: object, outcome: str, detail: str = "") -> None:
        connection.execute(
            """INSERT INTO audit_logs(actor_id,action,resource_type,resource_id,outcome,detail,created_at)
               VALUES(?,?,?,?,?,?,?)""",
            (actor_id, action, resource_type, str(resource_id), outcome, detail, utc_now()),
        )

    def schema_objects(self) -> list[str]:
        with closing(self.connect()) as connection:
            return [row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','view') "
                "AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'chunks_fts_%' ORDER BY name"
            )]
