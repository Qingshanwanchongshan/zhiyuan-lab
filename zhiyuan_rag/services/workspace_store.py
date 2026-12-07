"""SQLite 工作区。快照引用不可变的文档修订，恢复仅切换活动清单。"""

from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

import numpy as np

from ..core.interfaces import Block, Chunk, DocumentRecord
from .ingest_service import PreparedDocument

SCHEMA = """
CREATE TABLE IF NOT EXISTS revisions (
    id INTEGER PRIMARY KEY, doc_id TEXT NOT NULL, document TEXT NOT NULL,
    blocks TEXT NOT NULL, chunks TEXT NOT NULL, embedding TEXT NOT NULL,
    dimension INTEGER NOT NULL, vectors BLOB NOT NULL, origin TEXT
);
CREATE TABLE IF NOT EXISTS library (
    doc_id TEXT PRIMARY KEY, revision INTEGER NOT NULL REFERENCES revisions(id)
);
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY, created TEXT NOT NULL, name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS snapshot_documents (
    snapshot_id INTEGER NOT NULL REFERENCES snapshots(id), doc_id TEXT NOT NULL,
    revision INTEGER NOT NULL REFERENCES revisions(id),
    PRIMARY KEY (snapshot_id, doc_id)
);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS turns (
    id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id),
    created TEXT NOT NULL, question TEXT NOT NULL, status TEXT NOT NULL,
    answer TEXT NOT NULL, citations TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS turns_session ON turns(session_id, created);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY, created TEXT NOT NULL, action TEXT NOT NULL,
    status TEXT NOT NULL, detail TEXT NOT NULL
);
"""


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _items(payload, item_class):
    return [
        item_class(**{**entry, "heading_path": tuple(entry["heading_path"])})
        for entry in json.loads(payload)
    ]


class WorkspaceStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            columns = {column["name"] for column in db.execute("PRAGMA table_info(turns)")}
            if "provided_sources" not in columns:
                db.execute("ALTER TABLE turns ADD COLUMN provided_sources TEXT NOT NULL DEFAULT '{}'")
            if "blocked_claims" not in columns:
                db.execute("ALTER TABLE turns ADD COLUMN blocked_claims TEXT NOT NULL DEFAULT '[]'")
            if "tool_trace" not in columns:
                db.execute("ALTER TABLE turns ADD COLUMN tool_trace TEXT NOT NULL DEFAULT '[]'")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def log(db, action, status, detail):
        db.execute("INSERT INTO audit(created, action, status, detail) VALUES (?, ?, ?, ?)",
                   (_now(), action, status, detail))

    def record_action(self, action, status, detail):
        with self.connect() as db:
            self.log(db, action, status, detail)

    def add_document(self, db, prepared, embedding, *, action="导入"):
        record = prepared.record
        vectors = np.asarray(prepared.vectors, dtype="<f4")
        revision = db.execute(
            """INSERT INTO revisions(doc_id, document, blocks, chunks, embedding, dimension, vectors, origin)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (record.doc_id, _json(asdict(record)), _json([asdict(x) for x in prepared.blocks]),
             _json([asdict(x) for x in prepared.chunks]), embedding, vectors.shape[1],
             vectors.tobytes(), prepared.origin),
        ).lastrowid
        db.execute(
            """INSERT INTO library(doc_id, revision) VALUES (?, ?)
               ON CONFLICT(doc_id) DO UPDATE SET revision=excluded.revision""", (record.doc_id, revision),
        )
        self.log(db, action, "完成", record.title)

    def remove_document(self, db, doc_id, title):
        db.execute("DELETE FROM library WHERE doc_id=?", (doc_id,))
        self.log(db, "移除文档", "完成", title)

    def load_documents(self, db):
        rows = db.execute("SELECT r.* FROM library l JOIN revisions r ON r.id=l.revision ORDER BY l.doc_id")
        for row in rows:
            document = PreparedDocument(
                DocumentRecord(**json.loads(row["document"])),
                _items(row["blocks"], Block), _items(row["chunks"], Chunk),
                np.frombuffer(row["vectors"], dtype="<f4").reshape(-1, row["dimension"]),
                row["origin"],
            )
            yield document, row["embedding"]

    @staticmethod
    def version(db):
        return tuple(row["revision"] for row in db.execute("SELECT revision FROM library ORDER BY doc_id"))

    @staticmethod
    def document_revision(db, doc_id):
        row = db.execute("SELECT revision FROM library WHERE doc_id=?", (doc_id,)).fetchone()
        return row["revision"] if row else None

    def create_snapshot(self, name):
        with self.connect() as db:
            return self.capture_snapshot(db, name)

    def capture_snapshot(self, db, name):
        snapshot_id = db.execute("INSERT INTO snapshots(created, name) VALUES (?, ?)",
                                 (_now(), name)).lastrowid
        db.execute("INSERT INTO snapshot_documents SELECT ?, doc_id, revision FROM library", (snapshot_id,))
        self.log(db, "创建快照", "完成", name)
        return snapshot_id

    def snapshots(self):
        with self.connect() as db:
            return db.execute(
                """SELECT s.*, COUNT(sd.doc_id) AS documents FROM snapshots s
                   LEFT JOIN snapshot_documents sd ON sd.snapshot_id=s.id
                   GROUP BY s.id ORDER BY s.id DESC""",
            ).fetchall()

    def restore_snapshot(self, db, snapshot_id):
        row = db.execute("SELECT name FROM snapshots WHERE id=?", (snapshot_id,)).fetchone()
        if row is None:
            raise ValueError("快照不存在")
        db.execute("DELETE FROM library")
        db.execute(
            """INSERT INTO library SELECT doc_id, revision FROM snapshot_documents
               WHERE snapshot_id=?""", (snapshot_id,),
        )
        self.log(db, "回滚快照", "完成", row["name"])

    def audit(self, action="", status="", since=""):
        with self.connect() as db:
            return db.execute(
                """SELECT created, action, status, detail FROM audit
                   WHERE (?='' OR action=?) AND (?='' OR status=?) AND created>=?
                   ORDER BY id DESC LIMIT 300""",
                (action, action, status, status, since),
            ).fetchall()

    def create_session(self):
        session = uuid4().hex
        with self.connect() as db:
            db.execute("INSERT INTO sessions(id, title, created) VALUES (?, ?, ?)", (session, "新会话", _now()))
        return session

    def sessions(self):
        with self.connect() as db:
            return db.execute("SELECT id, title FROM sessions ORDER BY created DESC").fetchall()

    def rename_session(self, session_id: str, title: str):
        clean = " ".join(title.split())[:60]
        if not clean:
            raise ValueError("会话名称不能为空")
        with self.connect() as db:
            db.execute("UPDATE sessions SET title=? WHERE id=?", (clean, session_id))
            self.log(db, "重命名会话", "完成", clean)

    def delete_session(self, session_id: str):
        with self.connect() as db:
            db.execute("DELETE FROM turns WHERE session_id=?", (session_id,))
            db.execute("DELETE FROM sessions WHERE id=?", (session_id,))
            self.log(db, "删除会话", "完成", session_id[:12])

    def turns(self, session):
        with self.connect() as db:
            rows = db.execute("SELECT * FROM turns WHERE session_id=? ORDER BY created, id", (session,))
            return [{**dict(row), "citations": json.loads(row["citations"]),
                     "provided_sources": json.loads(row["provided_sources"]),
                     "blocked_claims": json.loads(row["blocked_claims"]),
                     "tool_trace": json.loads(row["tool_trace"])} for row in rows]

    def save_turn(self, session, request, question, status, answer, citations, provided_sources=None,
                  blocked_claims=(), *, tool_trace=()):
        with self.connect() as db:
            db.execute(
                """INSERT INTO turns(id, session_id, created, question, status, answer, citations, provided_sources,
                                     blocked_claims, tool_trace)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING""",
                (request, session, _now(), question, status, answer,
                 _json({key: asdict(value) for key, value in citations.items()}),
                 _json({key: asdict(value) for key, value in (provided_sources or {}).items()}),
                 _json(blocked_claims), _json(tool_trace)),
            )
            db.execute("UPDATE sessions SET title=? WHERE id=? AND title='新会话'",
                       (" ".join(question.split())[:36], session))
            self.log(db, "问答", status, f"请求 {request[:12]}")
