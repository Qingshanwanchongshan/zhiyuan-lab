"""Git-like snapshot facade over immutable document revisions."""
from __future__ import annotations

from contextlib import closing

from .db import Database


class SnapshotStore:
    def __init__(self, database: Database):
        self.database = database

    def create(self, kb_id: int, owner_id: int, name: str, index_version: int = 0) -> int:
        return self.database.create_snapshot(kb_id, owner_id, name, index_version)

    def restore(self, snapshot_id: int, actor_id: int) -> None:
        self.database.restore_snapshot(snapshot_id, actor_id)

    def list(self, kb_id: int):
        with closing(self.database.connect()) as connection:
            return connection.execute(
                "SELECT id,name,index_version,parent_id,created_at FROM snapshots "
                "WHERE kb_id=? ORDER BY id DESC", (kb_id,),
            ).fetchall()
