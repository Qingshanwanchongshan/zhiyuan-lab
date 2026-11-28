"""评测层单测：固定小语料的 Recall@k 与输出文件格式。"""

import json
import unittest

from zhiyuan_rag.services.qa_service import QuestionService
from zhiyuan_rag.tests.eval.eval_runner import evaluate, load_questions, write_outputs

from .._util import temp_dir

CORPUS = {
    "notice.md": "# 报名通知\n\n报名截止日期为12月6日。报名费为80元。\n\n## 活动地点\n\n活动在教三楼101举行。",
    "guide.txt": "系统支持PDF、DOCX、TXT和Markdown四种格式。导入文档后即可提问。",
    "faq.md": "# 常见问题\n\n如何重置密码？在设置页点击重置，密码将恢复为默认值。",
}

QUESTIONS = [
    {"id": "deadline", "question": "报名截止日期是哪天？", "answers": ["12月6日"]},
    {"id": "fee", "question": "报名费是多少？", "answers": ["80元"]},
    {"id": "place", "question": "活动在哪里举行？", "answers": ["教三楼101"]},
    {"id": "formats", "question": "支持哪些文档格式？", "answers": ["PDF"]},
    {"id": "reset", "question": "如何重置密码？", "answers": ["设置页"]},
    {"id": "weather", "question": "今天天气怎么样？", "answerable": False},
]


class EvalRunnerTest(unittest.TestCase):
    def test_recall_on_fixed_corpus(self):
        with temp_dir("eval") as directory:
            service = QuestionService()
            for name, text in CORPUS.items():
                path = directory / name
                path.write_text(text, encoding="utf-8")
                service.add_document(path)
            questions_path = directory / "questions.jsonl"
            with questions_path.open("w", encoding="utf-8") as handle:
                for entry in QUESTIONS:
                    handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
            questions = load_questions(questions_path)
            rows, summary = evaluate(service, questions, k=5)
            self.assertEqual(summary["questions"], 6)
            self.assertEqual(summary["answerable"], 5)
            self.assertGreaterEqual(summary["recall_at_k"], 0.8)
            self.assertGreaterEqual(summary["mrr"], 0.6)
            self.assertEqual(len(rows), 6)
            self.assertTrue(rows[0]["hit"])
            self.assertIn("latency_ms", rows[0])

            target = directory / "eval.json"
            summary_file, detail_file = write_outputs(rows, summary, target)
            self.assertTrue(summary_file.is_file())
            self.assertTrue(detail_file.is_file())
            self.assertEqual(
                len(detail_file.read_text(encoding="utf-8").strip().splitlines()), 6,
            )
            self.assertEqual(json.loads(summary_file.read_text(encoding="utf-8"))["k"], 5)

    def test_bad_question_file_raises(self):
        with temp_dir("eval_bad") as directory:
            path = directory / "bad.jsonl"
            path.write_text("{oops\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "不是合法 JSON"):
                load_questions(path)


if __name__ == "__main__":
    unittest.main()
