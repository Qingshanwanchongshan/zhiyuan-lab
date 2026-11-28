"""FTS5 storage boundary used by ingestion and recovery code."""
from __future__ import annotations

from .db import Database


class FTSStore:
    def __init__(self, database: Database):
        self.database = database

    def search(self, kb_id: int, query: str, top_k: int = 20):
        return self.database.search_fts(kb_id, query, top_k)

    def rebuild(self) -> None:
        self.database.rebuild_fts()

    def verify_or_rebuild(self) -> None:
        self.database.fts_integrity_check()
