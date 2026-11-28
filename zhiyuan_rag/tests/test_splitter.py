import unittest

from zhiyuan_rag.core.interfaces import Block
from zhiyuan_rag.core.splitter import TextSplitter, estimate_tokens


def block(doc_id, text, heading, page=1, start=0, kind="text"):
    return Block(
        doc_id=doc_id,
        page_no=page,
        heading_path=tuple(heading),
        char_start=start,
        char_end=start + len(text),
        text=text,
        kind=kind,
    )


class SplitterTest(unittest.TestCase):
    def test_child_size_and_parent_links(self):
        body1 = "第一段内容。" * 40
        body2 = "第二章开头。" + "后面还有内容。" * 60
        blocks = [
            block("d1", body1, ["第一章"], page=1, start=0),
            block("d1", body2, ["第二章"], page=2, start=len(body1) + 1),
        ]
        chunks = TextSplitter().split(blocks, child=200, parent=800)
        parents = [c for c in chunks if c.parent_id is None]
        children = [c for c in chunks if c.parent_id]

        self.assertGreaterEqual(len(children), 3)
        self.assertGreaterEqual(len(parents), 2)
        pids = {p.chunk_id for p in parents}
        for child in children:
            self.assertIn(child.parent_id, pids)

        for parent in parents:
            self.assertLessEqual(len(parent.text), 820)
            kids = [c for c in children if c.parent_id == parent.chunk_id]
            self.assertTrue(kids)
            # 父块不跨章节
            self.assertEqual(len({c.heading_path for c in kids}), 1)

        for child in children:
            self.assertGreater(child.char_end, child.char_start)
            self.assertGreater(child.token_count, 0)

    def test_offsets_stay_inside_block(self):
        text = "甲" * 500
        b = block("d2", text, ["章节"], start=100)
        children = [c for c in TextSplitter().split([b], 200, 800) if c.parent_id]
        for child in children:
            self.assertGreaterEqual(child.char_start, 100)
            self.assertLessEqual(child.char_end, 100 + len(text))

    def test_table_block_not_split(self):
        table = "| a | b |\n| --- | --- |\n" + "\n".join(f"| {i} | {i} |" for i in range(40))
        b = block("d3", table, ["表"], kind="table")
        chunks = TextSplitter().split([b], child=50, parent=800)
        children = [c for c in chunks if c.parent_id]
        self.assertEqual(len(children), 1)
        self.assertEqual(children[0].text, table)

    def test_estimate_tokens(self):
        self.assertGreater(estimate_tokens("中文四个字"), 0)
        self.assertEqual(estimate_tokens(""), 0)


if __name__ == "__main__":
    unittest.main()
