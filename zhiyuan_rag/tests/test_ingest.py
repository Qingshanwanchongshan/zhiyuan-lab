import unittest

from zhiyuan_rag.core.embedder import HashingEmbedder
from zhiyuan_rag.core.ivf_index import IVFIndex
from zhiyuan_rag.services.ingest_service import IngestService, MemoryChunkStore

from ._util import temp_dir

TEXT = (
    "# 论文笔记\n\n"
    "第一段：学习率衰减常用余弦退火，训练后期步长变小。"
    + "这里补充一些内容让段落变长。" * 8
    + "\n\n## 实验结果\n\n"
    "第二段：Q4_K_M 在 CPU 上大约 8 token/s，内存占用约 2.5GB。"
    + "表格见下。" * 6
)


class IngestServiceTest(unittest.TestCase):
    def test_end_to_end(self):
        with temp_dir("ingest") as tmp:
            path = tmp / "note.md"
            path.write_text(TEXT, encoding="utf-8")
            store = MemoryChunkStore()
            service = IngestService(
                embedder=HashingEmbedder(dim=64),
                vector_index=IVFIndex(dim=64),
                store=store,
                child=80,
                parent=240,
            )
            result = service.ingest(path)

            self.assertGreater(result.children, 1)
            self.assertTrue(result.stored)
            docs, chunks = store.count()
            self.assertEqual(docs, 1)
            self.assertEqual(chunks, result.chunks)
            self.assertIn("note", store.documents)
            self.assertEqual(store.vectors["note"].shape[0], result.children)

            keyword_hits = service.keyword_index.search("余弦退火", top_k=3)
            self.assertTrue(keyword_hits)

            query = HashingEmbedder(dim=64).encode(["余弦退火 学习率"])[0]
            vector_hits = service.vector_index.search(query, nprobe=4, top_k=3)
            self.assertTrue(vector_hits)


if __name__ == "__main__":
    unittest.main()
