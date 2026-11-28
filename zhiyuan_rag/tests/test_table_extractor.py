import unittest

from zhiyuan_rag.core.table_extractor import build_lines, extract_tables


def make_chars(rows, x0=50.0, y0=100.0, col_gap=30.0, char_w=6.0, line_h=14.0):
    chars = []
    for r, row in enumerate(rows):
        x = x0
        for cell in row:
            for ch in str(cell):
                chars.append(
                    {
                        "text": ch,
                        "x0": x,
                        "x1": x + char_w,
                        "top": y0 + r * line_h,
                        "bottom": y0 + r * line_h + 10,
                        "size": 10,
                    }
                )
                x += char_w
            x += col_gap
    return chars


class TableExtractorTest(unittest.TestCase):
    def test_three_columns_two_rows(self):
        chars = make_chars([["模型", "参数", "速度"], ["Q4", "4bit", "8t/s"]])
        tables = extract_tables(chars, page_no=2)
        self.assertEqual(len(tables), 1)
        table = tables[0]
        self.assertEqual(table.n_rows, 2)
        self.assertEqual(table.n_cols, 3)
        self.assertEqual(table.rows[0][0], "模型")
        md = table.to_markdown()
        self.assertIn("| 模型 | 参数 | 速度 |", md)
        self.assertIn("| --- | --- | --- |", md)
        self.assertIn("第 2 页", table.summary())

    def test_caption_is_attached(self):
        caption = make_chars([["表", "1", "实", "验", "结", "果"]], y0=80.0)
        body = make_chars([["模", "型", "速", "度"], ["Q4", "8t"]], y0=100.0)
        tables = extract_tables(caption + body, page_no=1)
        self.assertEqual(len(tables), 1)
        self.assertIn("表1", tables[0].caption.replace(" ", ""))

    def test_single_line_is_not_table(self):
        chars = make_chars([["只有一行"]])
        self.assertEqual(extract_tables(chars), [])

    def test_build_lines_merges_chars(self):
        lines = build_lines(make_chars([["甲乙", "丙丁"]]))
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["text"].replace(" ", ""), "甲乙丙丁")


if __name__ == "__main__":
    unittest.main()
