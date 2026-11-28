"""可切换的 SQLite FTS5 关键词召回基线。"""

import sqlite3
import re
from threading import Lock

from .bm25 import default_tokenizer
from .interfaces import Hit


class FTS5Index:
    def __init__(self, tokenizer=None):
        self.tokenize = tokenizer or default_tokenizer()
        self._lock = Lock()
        self._db = sqlite3.connect(":memory:", check_same_thread=False)
        self._db.execute(
            "CREATE VIRTUAL TABLE terms USING fts5(chunk_id UNINDEXED, tokens, tokenize='unicode61')"
        )

    def add_many(self, items):
        with self._lock, self._db:
            self._insert(items)

    def _insert(self, items):
        self._db.executemany(
            "INSERT INTO terms VALUES (?, ?)",
            ((key, " ".join(self._terms(text))) for key, text in items),
        )

    def _terms(self, text):
        for token in self.tokenize(text):
            yield from re.findall(r"[^\W_]+", token)

    def replace_all(self, items):
        with self._lock, self._db:
            self._db.execute("DELETE FROM terms")
            self._insert(items)

    def build(self):
        """FTS5 在写入时更新倒排表。"""

    def search(self, query, top_k=20):
        tokens = dict.fromkeys(self._terms(query))
        if not tokens or top_k <= 0:
            return []
        expression = " OR ".join(f'"{token}"' for token in tokens)
        with self._lock:
            rows = self._db.execute(
                "SELECT chunk_id, bm25(terms) FROM terms WHERE terms MATCH ? "
                "ORDER BY 2, chunk_id LIMIT ?", (expression, top_k),
            ).fetchall()
        return [Hit(key, -score, "fts5", rank) for rank, (key, score) in enumerate(rows, 1)]
