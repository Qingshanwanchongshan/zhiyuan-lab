import unittest

from zhiyuan_rag.core.parser import DocumentParser

from ._util import temp_dir


class MarkdownParserTest(unittest.TestCase):
    def setUp(self):
        self._ctx = temp_dir("md")
        self.dir = self._ctx.__enter__()
        self.path = self.dir / "note.md"
        self.path.write_text(
            "# 第一章\n\n第一段内容，讲解析和切分。这里补一点长度，让段落看起来正常。\n\n"
            "| 模型 | 参数 |\n| --- | --- |\n| Q4 | 4bit |\n\n"
            "## 1.1 小节\n\n第二段内容，接着往下写。\n",
            encoding="utf-8",
        )
        self.blocks = DocumentParser(doc_id="note").parse(self.path)

    def tearDown(self):
        self._ctx.__exit__(None, None, None)

    def test_kinds_and_headings(self):
        kinds = [b.kind for b in self.blocks]
        self.assertEqual(kinds, ["text", "text", "table", "text", "text"])
        self.assertEqual(self.blocks[0].heading_path, ("第一章",))
        self.assertEqual(self.blocks[2].heading_path, ("第一章",))
        self.assertEqual(self.blocks[4].heading_path, ("第一章", "1.1 小节"))

    def test_table_markdown(self):
        table = next(b for b in self.blocks if b.kind == "table")
        self.assertIn("| 模型 | 参数 |", table.text)
        self.assertIn("---", table.text)

    def test_offsets_are_contiguous(self):
        prev_end = None
        for block in self.blocks:
            self.assertLess(block.char_start, block.char_end)
            if prev_end is not None:
                self.assertEqual(block.char_start, prev_end + 1)
            prev_end = block.char_end


class DocxParserTest(unittest.TestCase):
    def test_heading_and_table(self):
        import docx

        with temp_dir("docx") as tmp:
            path = tmp / "report.docx"
            document = docx.Document()
            document.add_heading("项目背景", level=1)
            document.add_paragraph("这是正文段落。")
            table = document.add_table(rows=2, cols=2)
            table.cell(0, 0).text = "指标"
            table.cell(0, 1).text = "目标"
            table.cell(1, 0).text = "Recall@5"
            table.cell(1, 1).text = "0.85"
            document.save(str(path))

            blocks = DocumentParser().parse(path)
            self.assertTrue(any(b.kind == "table" for b in blocks))
            self.assertEqual(blocks[0].heading_path, ("项目背景",))
            table_block = next(b for b in blocks if b.kind == "table")
            self.assertIn("Recall@5", table_block.text)
            self.assertIn("table_summary", table_block.meta)

    def test_txt_paragraphs(self):
        with temp_dir("txt") as tmp:
            path = tmp / "a.txt"
            path.write_text("第一段。\n\n第二段。\n", encoding="utf-8")
            blocks = DocumentParser().parse(path)
            self.assertEqual(len(blocks), 2)
            self.assertEqual(blocks[0].page_no, 0)


if __name__ == "__main__":
    unittest.main()
