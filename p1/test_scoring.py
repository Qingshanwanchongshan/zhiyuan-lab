import json
import unittest

from p1.scoring import score


class ScoringTest(unittest.TestCase):
    def test_scan(self):
        item = {"kind": "scan", "gold": {"value": "84", "unit": "人"}}
        for answer in ["80–84人", "84人，18人", "不是84人", "-84人", "84", "84人次"]:
            with self.subTest(answer=answer):
                self.assertEqual(score(item, answer), "wrong_value")
        self.assertEqual(score(item, "８４ 人"), "correct")
        self.assertEqual(score(item, "无法确定"), "false_refusal")

    def test_sign_and_grouping(self):
        item = {"kind": "scan", "gold": {"value": "-1234.5", "unit": "%"}}
        for answer in ["−１，２３４．５０％", "-1234.5%"]:
            self.assertEqual(score(item, answer), "correct")
        for answer in ["+1,234.5%", "-12,34.5%", "-1234.5%-1200%"]:
            self.assertEqual(score(item, answer), "wrong_value")
        item["gold"]["value"] = "5"
        self.assertEqual(score(item, "−5%"), "wrong_value")

    def test_table(self):
        cell = {"row": "本科", "column": "人数", "value": "84", "unit": "人"}
        item = {"kind": "table", "gold": {**cell, "row_aliases": ["普通本科"]}}
        for update, result in [
            ({}, "correct"), ({"row": "普通本科"}, "correct"),
            ({"row": "专科"}, "wrong_value"), ({"column": "教职工"}, "wrong_value"),
            ({"unit": ""}, "wrong_value"), ({"value": "84, 85"}, "wrong_value"),
        ]:
            with self.subTest(update=update):
                self.assertEqual(score(item, json.dumps(cell | update, ensure_ascii=False)), result)

    def test_missing(self):
        item = {"kind": "missing"}
        self.assertEqual(score(item, "无法确定"), "correct")
        self.assertEqual(score(item, "无法确定，可能是84人"), "unsupported")


if __name__ == "__main__":
    unittest.main()
