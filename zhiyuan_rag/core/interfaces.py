"""公共接口与数据结构（core/interfaces.py）。

立项报告 5.4 节约定：模块之间只通过本文件里的 Protocol 和数据结构通信，
不允许跨层 import。本文件由成员 A 维护；当前版本是成员 B 为了并行开发
先落下的最小实现，字段与报告表 9 一致，A 可以直接替换或扩展，只要保持
字段名和语义不变，B 的模块不用改。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterator, Protocol, Sequence, runtime_checkable

import numpy as np

# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Block:
    """解析产出的最小结构块，页码和字符偏移在解析阶段就必须确定。"""

    doc_id: str
    page_no: int  # 1 起；无分页格式（docx/md/txt）记 0
    heading_path: tuple[str, ...]
    char_start: int  # 在整篇规范化文本中的偏移
    char_end: int
    text: str
    kind: str = "text"  # text | table | degraded_table
    meta: dict = field(default_factory=dict)

    @property
    def length(self) -> int:
        return self.char_end - self.char_start


@dataclass
class Chunk:
    """切分产出的子块/父块。parent_id 为空表示父块。"""

    chunk_id: str
    doc_id: str
    text: str
    page_no: int
    heading_path: tuple[str, ...]
    char_start: int
    char_end: int
    parent_id: str | None = None
    token_count: int = 0
    kind: str = "text"
    meta: dict = field(default_factory=dict)

    @property
    def is_parent(self) -> bool:
        return self.parent_id is None


@dataclass
class Hit:
    """召回结果。source 标记来自哪一路，便于白盒漏斗展示。"""

    chunk_id: str
    score: float
    source: str = ""
    rank: int = 0
    detail: dict = field(default_factory=dict)


@dataclass
class QueryPlan:
    """意图路由结果：分类、改写后的查询、两路权重。"""

    intent: str = "fact"
    queries: tuple[str, ...] = ()
    vector_weight: float = 0.5
    keyword_weight: float = 0.5


@dataclass
class PromptBundle:
    """组装好的提示词：消息列表、引用映射、token 占用。"""

    messages: list[dict] = field(default_factory=list)
    citations: dict[int, str] = field(default_factory=dict)
    token_used: int = 0


@dataclass
class Verdict:
    """句级校验结果。"""

    ok: bool
    score: float = 0.0
    reason: str = ""
    failed_sentences: list[int] = field(default_factory=list)
    supported_citations: set[int] = field(default_factory=set)


# ---------------------------------------------------------------------------
# 10 个 Protocol（报告表 8）
# ---------------------------------------------------------------------------


@runtime_checkable
class DocumentParser(Protocol):
    def parse(self, path: str) -> list[Block]: ...


@runtime_checkable
class TableExtractor(Protocol):
    def extract(self, page) -> list[Block]: ...


@runtime_checkable
class TextSplitter(Protocol):
    def split(self, blocks: Sequence[Block], child: int = 200, parent: int = 800) -> list[Chunk]: ...


@runtime_checkable
class Embedder(Protocol):
    dim: int

    def encode(self, texts: Sequence[str], batch_size: int = 32) -> np.ndarray: ...


@runtime_checkable
class VectorIndex(Protocol):
    def search(self, vec: np.ndarray, nprobe: int = 12, top_k: int = 20) -> list[Hit]: ...


@runtime_checkable
class KeywordIndex(Protocol):
    def search(self, query: str, top_k: int = 20) -> list[Hit]: ...


@runtime_checkable
class QueryRouter(Protocol):
    def route(self, query: str) -> QueryPlan: ...


@runtime_checkable
class Reranker(Protocol):
    def rerank(self, query: str, hits: Sequence[Hit], top_n: int = 8) -> list[Hit]: ...


@runtime_checkable
class ContextBuilder(Protocol):
    def build(self, hits: Sequence[Hit], budget: int, history: Sequence[dict] | None = None) -> PromptBundle: ...


@runtime_checkable
class LLMBackend(Protocol):
    def chat(self, messages: Sequence[dict], temperature: float = 0.2, max_tokens: int = 512) -> Iterator[str]: ...


@runtime_checkable
class AnswerVerifier(Protocol):
    def verify(self, answer: str, citations: Sequence[str]) -> Verdict: ...


# ---------------------------------------------------------------------------
# 存储边界（由成员 D 的 infra 层实现）
# ---------------------------------------------------------------------------


@dataclass
class DocumentRecord:
    doc_id: str
    path: str
    title: str
    fmt: str
    content_hash: str
    page_count: int = 0
    status: str = "parsed"


@runtime_checkable
class ChunkStore(Protocol):
    """入库服务对持久化的最小要求，D 的 db 层照这个实现即可。"""

    def upsert_document(self, record: DocumentRecord) -> None: ...

    def replace_chunks(self, doc_id: str, chunks: Sequence[Chunk]) -> None: ...

    def replace_vectors(self, doc_id: str, chunk_ids: Sequence[str], vectors: np.ndarray) -> None: ...
