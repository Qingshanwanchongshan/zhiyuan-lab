"""Workspace-scoped long-term memories and Pin-to-KB knowledge flywheel."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

MEMORY_KINDS = {
    "note": "项目笔记",
    "decision": "团队约定",
    "glossary": "术语定义",
    "qa_pin": "问答沉淀",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class WorkspaceMemoryStore:
    """Stores curated human-verified memories inside the active WorkspaceStore SQLite DB."""

    def __init__(self, workspace):
        self.workspace = workspace
        with self.workspace.connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS workspace_memories (
                    id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL DEFAULT 'note',
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    tags TEXT NOT NULL DEFAULT '',
                    source_turn_id TEXT NOT NULL DEFAULT '',
                    pinned INTEGER NOT NULL DEFAULT 0,
                    kb_doc_id TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            db.execute(
                "CREATE INDEX IF NOT EXISTS workspace_memories_pinned ON workspace_memories(pinned DESC, updated_at DESC)"
            )

    def add(
        self,
        title: str,
        content: str,
        *,
        kind: str = "note",
        tags: str = "",
        source_turn_id: str = "",
        pinned: bool = False,
    ) -> dict:
        clean_title = title.strip()
        clean_content = content.strip()
        if not clean_title or not clean_content:
            raise ValueError("记忆标题和内容不能为空")
        if kind not in MEMORY_KINDS:
            kind = "note"
        now = _now()
        mem_id = uuid4().hex[:12]
        with self.workspace.connect() as db:
            db.execute(
                """INSERT INTO workspace_memories
                   (id, kind, title, content, tags, source_turn_id, pinned, kb_doc_id, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, '', ?, ?)""",
                (mem_id, kind, clean_title[:120], clean_content, tags.strip(), source_turn_id, int(bool(pinned)), now, now),
            )
            self.workspace.log(db, "工作区记忆", "新增", clean_title[:80])
        return self.get(mem_id)

    def get(self, mem_id: str) -> dict:
        with self.workspace.connect() as db:
            row = db.execute("SELECT * FROM workspace_memories WHERE id=?", (mem_id,)).fetchone()
        if row is None:
            raise ValueError("工作区记忆不存在")
        data = dict(row)
        data["pinned"] = bool(data["pinned"])
        return data

    def list(self, query: str = "", kind: str = "", *, pinned_only: bool = False) -> list[dict]:
        with self.workspace.connect() as db:
            rows = [dict(row) for row in db.execute(
                "SELECT * FROM workspace_memories ORDER BY pinned DESC, updated_at DESC"
            )]
        q = query.strip().casefold()
        result = []
        for row in rows:
            row["pinned"] = bool(row["pinned"])
            if pinned_only and not row["pinned"]:
                continue
            if kind and row["kind"] != kind:
                continue
            if q and q not in f"{row['title']} {row['content']} {row['tags']}".casefold():
                continue
            result.append(row)
        return result

    def update(self, mem_id: str, **fields) -> dict:
        current = self.get(mem_id)
        title = str(fields.get("title", current["title"])).strip()
        content = str(fields.get("content", current["content"])).strip()
        if not title or not content:
            raise ValueError("记忆标题和内容不能为空")
        kind = fields.get("kind", current["kind"])
        if kind not in MEMORY_KINDS:
            kind = current["kind"]
        tags = str(fields.get("tags", current["tags"])).strip()
        pinned = int(bool(fields.get("pinned", current["pinned"])))
        kb_doc_id = str(fields.get("kb_doc_id", current["kb_doc_id"]))
        now = _now()
        with self.workspace.connect() as db:
            db.execute(
                """UPDATE workspace_memories
                   SET kind=?, title=?, content=?, tags=?, pinned=?, kb_doc_id=?, updated_at=?
                   WHERE id=?""",
                (kind, title[:120], content, tags, pinned, kb_doc_id, now, mem_id),
            )
            self.workspace.log(db, "工作区记忆", "更新", title[:80])
        return self.get(mem_id)

    def delete(self, mem_id: str) -> None:
        current = self.get(mem_id)
        with self.workspace.connect() as db:
            db.execute("DELETE FROM workspace_memories WHERE id=?", (mem_id,))
            self.workspace.log(db, "工作区记忆", "删除", current["title"][:80])

    def promote_to_kb(self, service, mem_id: str) -> str:
        """Materialize a curated workspace memory as a Markdown note and ingest it into the KB."""
        item = self.get(mem_id)
        notes_dir = Path(self.workspace.path).parent / "memory-notes"
        notes_dir.mkdir(parents=True, exist_ok=True)
        note_path = notes_dir / f"memory-{item['id']}.md"
        kind_label = MEMORY_KINDS.get(item["kind"], "笔记")
        tags_line = f"\n标签：{item['tags']}\n" if item["tags"] else ""
        markdown = (
            f"# {item['title']}\n\n"
            f"> 类型：{kind_label}（工作区人工确认记忆）{tags_line}\n"
            f"{item['content']}\n"
        )
        note_path.write_text(markdown, encoding="utf-8")
        result = service.add_document(note_path, title=f"[记忆] {item['title']}")
        self.update(mem_id, kb_doc_id=result.doc_id)
        return result.doc_id
