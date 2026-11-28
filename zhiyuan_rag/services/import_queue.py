"""Persistent import jobs with transactional claims and explicit retry."""

import os
from pathlib import Path
from uuid import uuid4

import psutil

from .workspace_store import _now


class ImportQueue:
    def __init__(self, service):
        self.service = service
        self.workspace = service.workspace
        with self.workspace.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS import_jobs (
                id TEXT PRIMARY KEY, path TEXT NOT NULL, state TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0, detail TEXT NOT NULL DEFAULT '',
                owner_pid INTEGER, owner_started REAL, created TEXT NOT NULL, updated TEXT NOT NULL
            )""")
            running = list(db.execute("SELECT * FROM import_jobs WHERE state='running'"))
            for job in running:
                try:
                    active = abs(psutil.Process(job["owner_pid"]).create_time() - job["owner_started"]) < 1
                except (psutil.Error, TypeError):
                    active = False
                if not active:
                    db.execute("UPDATE import_jobs SET state='interrupted',detail=?,updated=? WHERE id=? AND state='running'",
                               ("上次运行中断，可以重试", _now(), job["id"]))

    def add(self, paths):
        with self.workspace.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for path in paths:
                resolved = str(Path(path).resolve(strict=True))
                if db.execute("SELECT id FROM import_jobs WHERE path=? AND state IN ('queued','running')", (resolved,)).fetchone():
                    continue
                db.execute("INSERT INTO import_jobs(id,path,state,created,updated) VALUES (?,?,?,?,?)",
                           (uuid4().hex, resolved, "queued", _now(), _now()))

    def jobs(self):
        with self.workspace.connect() as db:
            return [dict(row) for row in db.execute("SELECT * FROM import_jobs ORDER BY created")]

    def retry(self):
        with self.workspace.connect() as db:
            db.execute("UPDATE import_jobs SET state='queued',detail='',updated=? WHERE state IN ('failed','interrupted')", (_now(),))

    def run(self, request_id, cancelled):
        while not cancelled.is_set():
            with self.workspace.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT * FROM import_jobs WHERE state='queued' ORDER BY created LIMIT 1").fetchone()
                if row is None:
                    break
                job = dict(row)
                db.execute("UPDATE import_jobs SET state='running',attempts=attempts+1,owner_pid=?,owner_started=?,updated=? WHERE id=?",
                           (os.getpid(), psutil.Process().create_time(), _now(), job["id"]))
            yield {"request_id": request_id, "type": "queue_progress", "text": f'正在导入 {Path(job["path"]).name}'}
            try:
                result = self.service.add_document(job["path"])
                state, detail = "complete", f"{result.status} · {result.chunks} 个文本块"
            except Exception as exc:
                state, detail = "failed", str(exc)
            with self.workspace.connect() as db:
                db.execute("UPDATE import_jobs SET state=?,detail=?,updated=? WHERE id=?", (state, detail, _now(), job["id"]))
            yield {"request_id": request_id, "type": "queue_progress", "text": detail}
        yield {"request_id": request_id, "type": "queue_done", "text": "队列已暂停" if cancelled.is_set() else "队列处理完成"}
