import unittest

from zhiyuan_rag.core.bm25 import BM25Index, fallback_tokenize


class BM25Test(unittest.TestCase):
    def setUp(self):
        self.index = BM25Index(k1=1.5, b=0.75, tokenizer=fallback_tokenize)
        self.index.add_many(
            [
                ("a", "贝叶斯公式用于概率推理和条件概率计算"),
                ("b", "向量检索和倒排索引的实现"),
                ("c", "贝叶斯网络与条件概率的关系"),
                ("d", "今天天气不错"),
            ]
        )
        self.index.build()

    def test_relevance(self):
        hits = self.index.search("贝叶斯 条件概率", top_k=3)
        self.assertTrue(hits)
        self.assertIn(hits[0].chunk_id, {"a", "c"})
        self.assertNotIn("d", [h.chunk_id for h in hits])

    def test_empty_query(self):
        self.assertEqual(self.index.search("", top_k=5), [])

    def test_term_scores_explain(self):
        scores = self.index.term_scores("贝叶斯", "a")
        self.assertTrue(scores)
        self.assertTrue(all(v > 0 for v in scores.values()))

    def test_incremental_add(self):
        self.index.add("e", "概率推理的新文档")
        self.index.build()
        hits = self.index.search("概率推理", top_k=5)
        self.assertTrue(any(h.chunk_id == "e" for h in hits))


if __name__ == "__main__":
    unittest.main()
