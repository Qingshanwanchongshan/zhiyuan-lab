"""入库编排（services/ingest_service.py）。

把 B 负责的几步串起来：
解析 -> 去页眉页脚/表格单独成块 -> 父子切分 -> 向量化 -> 写向量索引与关键词索引 -> 落库。
各步骤都通过接口注入，A 的检索、D 的 db 实现好之后直接替换，不用改这里。
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Sequence

import numpy as np

from ..core.bm25 import BM25Index
from ..core.embedder import HashingEmbedder
from ..core.interfaces import Block, Chunk, ChunkStore, DocumentRecord
from ..core.ivf_index import IVFIndex
from ..core.parser import DocumentParser
from ..core.splitter import TextSplitter


@dataclass
class IngestResult:
    doc_id: str
    blocks: int
    chunks: int
    children: int
    vectors: int
    elapsed: float
    stored: bool = False
    status: str = "imported"
    message: str = ""


@dataclass
class PreparedDocument:
    record: DocumentRecord
    blocks: list[Block]
    chunks: list[Chunk]
    vectors: np.ndarray
    origin: str | None = None


class MemoryChunkStore:
    """ChunkStore 的内存实现，用于单测和演示；D 的 db 层照同样的方法实现即可。"""

    def __init__(self) -> None:
        self.documents: dict[str, DocumentRecord] = {}
        self.chunks: dict[str, list[Chunk]] = {}
        self.vectors: dict[str, np.ndarray] = {}
        self.blocks: dict[str, list[Block]] = {}

    def upsert_document(self, record: DocumentRecord) -> None:
        self.documents[record.doc_id] = record

    def replace_chunks(self, doc_id: str, chunks: Sequence[Chunk]) -> None:
        self.chunks[doc_id] = list(chunks)

    def replace_vectors(self, doc_id: str, chunk_ids: Sequence[str], vectors: np.ndarray) -> None:
        self.vectors[doc_id] = np.asarray(vectors, dtype=np.float32)

    def count(self) -> tuple[int, int]:
        return len(self.documents), sum(len(v) for v in self.chunks.values())


class IngestService:
    def __init__(
        self,
        parser: DocumentParser | None = None,
        splitter: TextSplitter | None = None,
        embedder=None,
        vector_index: IVFIndex | None = None,
        keyword_index: BM25Index | None = None,
        store: ChunkStore | None = None,
        child: int = 200,
        parent: int = 800,
        batch_size: int = 32,
        dim: int = 512,
    ) -> None:
        self.parser = parser or DocumentParser()
        self.splitter = splitter or TextSplitter()
        self.embedder = embedder or HashingEmbedder(dim=dim)
        self.vector_index = vector_index or IVFIndex(dim=self.embedder.dim, brute_threshold=5000)
        self.keyword_index = keyword_index or BM25Index()
        self.store = store
        self.child = child
        self.parent = parent
        self.batch_size = batch_size
        self._indexed: dict[str, tuple[list[str], list[str], np.ndarray]] = {}

    # ------------------------------------------------------------------
    def ingest(self, path: str | Path, doc_id: str | None = None) -> IngestResult:
        start = time.perf_counter()
        prepared = self.prepare(path, doc_id)
        return self.commit(prepared, start=start)

    def prepare(self, path: str | Path, doc_id: str | None = None, *, content_hash=None) -> PreparedDocument:
        path = Path(path)
        doc_id = doc_id or path.stem
        if content_hash is None:
            content_hash = self._file_hash(path) if self.store is not None else ""

        blocks = [replace(block, doc_id=doc_id) for block in self.parser.parse(path)]
        chunks = self.splitter.split(blocks, child=self.child, parent=self.parent)
        vectors = self.encode_chunks(chunks)
        record = DocumentRecord(
            doc_id=doc_id, path=str(path), title=path.stem,
            fmt=path.suffix.lower().lstrip(".") or "txt", content_hash=content_hash,
            page_count=max((b.page_no for b in blocks), default=0),
        )
        return PreparedDocument(record, blocks, chunks, vectors)

    def encode_chunks(self, chunks: Sequence[Chunk]) -> np.ndarray:
        texts = [self.index_text(chunk) for chunk in chunks if chunk.parent_id]
        vectors = np.zeros((0, self.embedder.dim), dtype=np.float32)
        if texts:
            vectors = self.embedder.encode(texts, batch_size=self.batch_size)
            vectors = np.asarray(vectors, dtype=np.float32)
        if vectors.shape != (len(texts), self.embedder.dim) or not np.isfinite(vectors).all():
            raise ValueError("向量编码结果的形状或数值无效")
        return vectors

    def commit(self, prepared: PreparedDocument, *, start=None) -> IngestResult:
        start = time.perf_counter() if start is None else start
        record, blocks, chunks, vectors = (
            prepared.record, prepared.blocks, prepared.chunks, prepared.vectors,
        )
        doc_id = record.doc_id
        children = [chunk for chunk in chunks if chunk.parent_id]
        ids = [chunk.chunk_id for chunk in children]
        texts = [self.index_text(chunk) for chunk in children]

        if doc_id in self._indexed:
            batches = {**self._indexed, doc_id: (ids, texts, vectors)}
            self._build_indexes(batches)
        elif children:
            if getattr(self.vector_index, "size", 0) == 0:
                self.vector_index.build(vectors, ids)
            else:
                self.vector_index.add(vectors, ids)
            self.keyword_index.add_many(zip(ids, texts))
            self.keyword_index.build()
        self._indexed[doc_id] = (ids, texts, vectors)

        stored = False
        if self.store is not None:
            self.store.upsert_document(record)
            self.store.replace_chunks(doc_id, chunks)
            self.store.replace_vectors(doc_id, ids, vectors)
            if isinstance(self.store, MemoryChunkStore):
                self.store.blocks[doc_id] = blocks
            stored = True

        return IngestResult(
            doc_id=doc_id,
            blocks=len(blocks),
            chunks=len(chunks),
            children=len(children),
            vectors=len(vectors),
            elapsed=round(time.perf_counter() - start, 3),
            stored=stored,
        )

    def rebuild(self, documents: Sequence[PreparedDocument]) -> None:
        batches = {}
        for document in documents:
            children = [chunk for chunk in document.chunks if chunk.parent_id]
            batches[document.record.doc_id] = (
                [chunk.chunk_id for chunk in children],
                [self.index_text(chunk) for chunk in children],
                document.vectors,
            )
        self._build_indexes(batches)
        self._indexed = batches

    def _build_indexes(self, batches) -> None:
        matrices = [batch[2] for batch in batches.values()]
        vectors = np.concatenate(matrices) if matrices else np.empty((0, self.embedder.dim), dtype=np.float32)
        self.vector_index.build(vectors, [key for batch in batches.values() for key in batch[0]])
        self.keyword_index.replace_all(
            pair for batch in batches.values() for pair in zip(batch[0], batch[1])
        )

    @staticmethod
    def index_text(chunk: Chunk) -> str:
        if chunk.kind == "table_row" and chunk.heading_path:
            return f"{chunk.heading_path[-1]}\n{chunk.text}"
        summary = chunk.meta.get("table_summary")
        return f"{chunk.text}\n{summary}" if summary else chunk.text

    def ingest_many(self, paths: Sequence[str | Path]) -> list[IngestResult]:
        return [self.ingest(p) for p in paths]

    @staticmethod
    def _file_hash(path: Path) -> str:
        h = hashlib.sha1()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
