"""自研 BM25 关键词索引（core/bm25.py）。

和 FTS5 的分工（报告 5.3 第 3 条）：
- FTS5 负责快、省事的基线召回；
- 本文件负责可解释的 BM25：k1/b 可调，能输出每个词项的贡献，
  也能和 IVF 做同题对照，用于白盒漏斗与消融。
"""
from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from typing import Callable, Iterable, Sequence

from .interfaces import Hit

_ASCII = re.compile(r"[a-z0-9_]+", re.IGNORECASE)
_CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")


def fallback_tokenize(text: str) -> list[str]:
    """不依赖 jieba 的兜底分词：英文按词，中文按字 + 相邻双字。"""
    text = text.lower()
    tokens: list[str] = _ASCII.findall(text)
    for run in _CJK_RUN.findall(text):
        tokens.extend(run)
        tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
    return tokens


def jieba_tokenize(text: str) -> list[str]:
    import jieba  # 延迟导入，没装时走兜底

    return [t.strip().lower() for t in jieba.cut_for_search(text) if t.strip()]


def default_tokenizer() -> Callable[[str], list[str]]:
    try:
        import jieba  # noqa: F401

        return jieba_tokenize
    except ImportError:
        return fallback_tokenize


class BM25Index:
    """倒排 + BM25 打分，支持增量追加后重建统计量。"""

    def __init__(
        self,
        k1: float = 1.5,
        b: float = 0.75,
        tokenizer: Callable[[str], list[str]] | None = None,
        name: str = "bm25",
    ) -> None:
        self.k1 = k1
        self.b = b
        self.name = name
        self._tokenize = tokenizer or default_tokenizer()
        self._ids: list[str] = []
        self._texts: list[str] = []
        self._term_freq: list[Counter] = []
        self._doc_len: list[int] = []
        self._postings: dict[str, dict[int, int]] = defaultdict(dict)
        self._built = False

    # ------------------------------------------------------------------
    def add(self, chunk_id: str, text: str) -> None:
        tokens = self._tokenize(text or "")
        idx = len(self._ids)
        self._ids.append(chunk_id)
        self._texts.append(text or "")
        tf = Counter(tokens)
        self._term_freq.append(tf)
        self._doc_len.append(len(tokens))
        for term, count in tf.items():
            self._postings[term][idx] = count
        self._built = False

    def add_many(self, items: Iterable[tuple[str, str]]) -> None:
        for chunk_id, text in items:
            self.add(chunk_id, text)

    def replace_all(self, items: Iterable[tuple[str, str]]) -> None:
        replacement = BM25Index(self.k1, self.b, self._tokenize, self.name)
        replacement.add_many(items)
        replacement.build()
        self.__dict__.update(replacement.__dict__)

    def build(self) -> None:
        self._n = len(self._ids)
        self._avgdl = (sum(self._doc_len) / self._n) if self._n else 0.0
        self._idf: dict[str, float] = {}
        for term, posting in self._postings.items():
            df = len(posting)
            self._idf[term] = math.log(1 + (self._n - df + 0.5) / (df + 0.5))
        self._built = True

    # ------------------------------------------------------------------
    def search(self, query: str, top_k: int = 20) -> list[Hit]:
        if not self._built:
            self.build()
        if top_k <= 0 or not self._ids or not query.strip():
            return []

        q_tokens = self._tokenize(query)
        if not q_tokens:
            return []

        scores: dict[int, float] = defaultdict(float)
        details: dict[int, dict[str, float]] = defaultdict(dict)
        for term in dict.fromkeys(q_tokens):
            posting = self._postings.get(term)
            if not posting:
                continue
            idf = self._idf[term]
            for doc_idx, tf in posting.items():
                dl = self._doc_len[doc_idx]
                denom = tf + self.k1 * (1 - self.b + self.b * dl / (self._avgdl or 1.0))
                gain = idf * tf * (self.k1 + 1) / denom
                scores[doc_idx] += gain
                details[doc_idx][term] = round(gain, 4)

        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)[:top_k]
        return [
            Hit(
                chunk_id=self._ids[doc_idx],
                score=round(score, 4),
                source=self.name,
                rank=i + 1,
                detail={"terms": details[doc_idx]},
            )
            for i, (doc_idx, score) in enumerate(ranked)
        ]

    # ------------------------------------------------------------------
    @property
    def size(self) -> int:
        return len(self._ids)

    def term_scores(self, query: str, chunk_id: str) -> dict[str, float]:
        """白盒漏斗用：查某个块在本次查询下各词项的贡献。"""
        if not self._built:
            self.build()
        try:
            doc_idx = self._ids.index(chunk_id)
        except ValueError:
            return {}
        out: dict[str, float] = {}
        for term in set(self._tokenize(query)):
            posting = self._postings.get(term)
            if not posting or doc_idx not in posting:
                continue
            tf = posting[doc_idx]
            dl = self._doc_len[doc_idx]
            denom = tf + self.k1 * (1 - self.b + self.b * dl / (self._avgdl or 1.0))
            out[term] = round(self._idf[term] * tf * (self.k1 + 1) / denom, 4)
        return out
