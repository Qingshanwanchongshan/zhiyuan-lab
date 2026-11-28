import unittest

from zhiyuan_rag.pipeline.data_cleaner import (
    clean_records,
    clean_text,
    content_hash,
    from_jsonl,
    normalize_whitespace,
    to_jsonl,
)

from ._util import temp_dir


class CleanerTest(unittest.TestCase):
    def test_normalize_whitespace(self):
        raw = "第一行\u3000\u3000第二行\r\n\r\n\r\n第三行"
        out = normalize_whitespace(raw)
        self.assertNotIn("\r", out)
        self.assertNotIn("\u3000", out)
        self.assertNotIn("\n\n\n", out)

    def test_boilerplate_and_page_numbers(self):
        raw = "正文第一段。\n版权所有 2026\n- 12 -\n正文第二段。"
        out = clean_text(raw)
        self.assertEqual(out, "正文第一段。\n正文第二段。")

    def test_dedupe_by_content(self):
        records = [
            {"id": 1, "text": "同样的内容，稍微  有点空格。"},
            {"id": 2, "text": "同样的内容，稍微 有点空格。"},
            {"id": 3, "text": "另外一段完全不同的内容，用来做对比。"},
        ]
        kept = clean_records(records, min_chars=5)
        self.assertEqual(len(kept), 2)
        self.assertEqual(len({r["content_hash"] for r in kept}), 2)

    def test_jsonl_roundtrip(self):
        with temp_dir("cleaner") as tmp:
            path = tmp / "corpus.jsonl"
            n = to_jsonl([{"id": 1, "text": "中文"}, {"id": 2, "text": "English"}], path)
            self.assertEqual(n, 2)
            back = from_jsonl(path)
            self.assertEqual(back[0]["text"], "中文")

    def test_content_hash_stable(self):
        self.assertEqual(content_hash("甲 乙"), content_hash("甲乙"))


if __name__ == "__main__":
    unittest.main()
