import json
import re
from threading import Event
import unittest

from zhiyuan_rag.services.award_points import calculate_award, recognize_certificate
from zhiyuan_rag.services.campus_checklist import CampusChecklist
from zhiyuan_rag.services.qa_service import QuestionService

from ._util import temp_dir


class CampusWorkflowTest(unittest.TestCase):
    def test_award_uses_multimodal_backend_and_keeps_evidenced_fields(self):
        from pathlib import Path

        class Backend:
            supports_images = True

            def chat(self, messages, **options):
                image, prompt = messages[0]["content"]
                assert image["image_url"]["url"].startswith("data:image/jpeg;base64,")
                assert "赛事级别" in prompt["text"]
                yield json.dumps({"visible_text": "赛事名称：校园创新竞赛\n奖项：一等奖",
                                  "description": "赛事名称：校园创新竞赛\n赛事级别：校级",
                                  "uncertain": "级别未写"}, ensure_ascii=False)

        certificate = Path(__file__).resolve().parents[1] / "demos" / "campus" / "获奖证明.png"
        image, fields, _, _ = recognize_certificate(certificate, Event(), text_backend=Backend())
        self.assertTrue(image.startswith(b"\xff\xd8"))
        self.assertEqual(fields, {"赛事名称": "校园创新竞赛", "奖项": "一等奖"})

    def test_long_notice_batches_table_rows_and_preserves_quotes(self):
        material = "提交加盖学院公章的成绩单"
        deadline = "网上申请截止为12月19日17:00"

        class Backend:
            prompts = []

            def count_tokens(self, text):
                return len(text)

            def chat(self, messages, **options):
                prompt = messages[-1]["content"]
                self.prompts.append(prompt)
                items = []
                for number, text in re.findall(r"(?ms)^\[(\d+)\]\n(.*?)(?=^\[\d+\]\n|\Z)", prompt):
                    for category, quote in (("材料", material), ("截止日期", deadline)):
                        if quote in text:
                            self.assert_header(text)
                            items.append({"block": int(number), "task": quote, "category": category, "quote": quote})
                yield json.dumps({"items": items}, ensure_ascii=False)

            @staticmethod
            def assert_header(text):
                if "表头 | 类别 | 要求 |" not in text:
                    raise AssertionError("表格行缺少表头")

        with temp_dir("campus-long") as directory:
            path = directory / "notice.md"
            path.write_text(
                "# 通知\n\n" + "背景介绍与本次申请无关。" * 450 + "\n\n"
                "| 类别 | 要求 |\n| --- | --- |\n" + "".join(f"| 背景 | 说明 {n} |\n" for n in range(12))
                + f"| 材料 | {material} |\n| 截止日期 | {deadline} |\n", encoding="utf-8",
            )
            backend = Backend()
            service = QuestionService(backend=backend, budget=475, workspace_path=directory / "workspace.sqlite3")
            doc_id = service.add_document(path).doc_id
            todo = CampusChecklist(service)
            progress = []
            key = todo.generate(doc_id, Event(), progress.append)
            items = todo.load(key)["items"]
            self.assertGreater(len(progress), 2)
            self.assertTrue(all(len(prompt) <= 475 for prompt in backend.prompts))
            self.assertEqual([item["quote"] for item in items], [material, deadline])
            self.assertEqual([item["source"]["row_label"] for item in items], ["表格第 13 行", "表格第 14 行"])
            for item in items:
                source = item["source"]
                self.assertEqual(source["text"][source["start"]:source["end"]], item["quote"])
                self.assertLess(len(source["text"]), 3300)
            stop = Event()
            self.assertIsNone(todo.generate(doc_id, stop, lambda _message: stop.set()))
            self.assertEqual([row["id"] for row in todo.list_saved()], [key])

    def test_checklist_persists_progress_and_rejects_invented_user_evidence(self):
        class Backend:
            def chat(self, messages, **options):
                if "逐项比较" in messages[-1]["content"]:
                    items = [
                        {"id": 1, "status": "已满足", "reason": "二年级在读", "user_quote": "我是二年级"},
                        {"id": 2, "status": "已满足", "reason": "已盖章", "user_quote": "我的成绩单已盖章"},
                    ]
                else:
                    items = [
                        {"task": "二年级资格", "block": 1, "quote": "申报人须为二年级", "category": "条件"},
                        {"task": "盖章成绩单", "block": 2, "quote": "须提交盖章成绩单", "category": "材料"},
                    ]
                yield json.dumps({"items": items}, ensure_ascii=False)

        with temp_dir("campus-list") as directory:
            notice = directory / "notice.txt"
            notice.write_text("申报人须为二年级。\n\n须提交盖章成绩单。", encoding="utf-8")
            service = QuestionService(backend=Backend(), workspace_path=directory / "workspace.sqlite3")
            todo = CampusChecklist(service)
            key = todo.generate(service.add_document(notice).doc_id, Event())
            todo.set_done(key, 0, True)
            todo.match(key, "我是二年级", Event())
            items = CampusChecklist(service).load(key)["items"]
            self.assertTrue(items[0]["done"])
            self.assertEqual(items[0]["match"]["status"], "已满足")
            self.assertEqual(items[1]["match"]["status"], "需要补充信息")
            source = items[1]["source"]
            self.assertEqual(source["text"][source["start"]:source["end"]], "须提交盖章成绩单")

    def test_award_calculation_uses_the_matching_table_row(self):
        with temp_dir("campus-award") as directory:
            policy = directory / "policy.md"
            policy.write_text(
                "# 制度\n\n| 赛事级别 | 奖项 | 个人排名 | 基础分 | 系数（%） |\n"
                "| --- | --- | --- | --- | --- |\n"
                "| 校级 | 一等奖 | 2-3名 | 10 | 60 |\n"
                "| 校级 | 一等奖 | 1名 | 10 | 80 |\n",
                encoding="utf-8",
            )
            service = QuestionService()
            doc_id = service.add_document(policy).doc_id
            fields = {"赛事级别": "校级", "奖项": "一等奖", "个人排名": "第2名"}
            result, refs = calculate_award(service, doc_id, fields, "")
            self.assertTrue(result.startswith("加分 6 分"), result)
            self.assertEqual(len(refs), 1)
            self.assertIn("| 2-3名 | 10 | 60 |", refs[0].text[refs[0].start:refs[0].end])
            missing, _ = calculate_award(service, doc_id, {**fields, "个人排名": ""}, "")
            self.assertIn("请补充个人排名", missing)
            self.assertNotIn("加分 6 分", missing)
