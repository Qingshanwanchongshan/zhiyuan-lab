"""Regression checks for visual evidence persistence and document analysis."""

import json
from pathlib import Path
from threading import Event
import unittest
from unittest.mock import patch

from PIL import Image

from ._util import temp_dir
from ..services.qa_service import QuestionService, Source
from ..services.document_tools import DocumentTools, calculate, compare_table_rows, csv_text, table_rows
from ..services.workspace_backup import export_workspace, restore_workspace
from ..services.import_queue import ImportQueue


class LayoutBackend:
    supports_images = True

    def chat(self, messages, **options):
        content = messages[-1]["content"]
        text = content
        if isinstance(content, list):
            assert content[0]["type"] == "image_url", "Qwen3-VL images must precede the question"
            text = "\n".join(part.get("text", "") for part in content)
        if isinstance(content, list) and "regions" in text:
            yield json.dumps({"regions": [{"text": "报名截止日期为12月6日。", "bbox": [10, 20, 900, 120],
                                           "rows": []}]}, ensure_ascii=False)
        elif isinstance(content, str) and '"items"' in content:
            yield json.dumps({"items": [{"task": "12月6日前报名", "category": "截止时间",
                                         "evidence": "报名截止日期为12月6日。", "block": 0}]}, ensure_ascii=False)
        else:
            yield "图片显示报名截止日期为12月6日。[1]"


class MultimodalTests(unittest.TestCase):
    def test_scanned_pdf_keeps_page_numbers_and_visual_sources(self):
        with temp_dir("scanned_pdf") as root, patch.dict("os.environ", {"ZHIYUAN_DATA_DIR": str(root)}):
            path = root / "scanned.pdf"
            first = Image.new("RGB", (300, 200), "white")
            second = Image.new("RGB", (300, 200), "blue")
            first.save(path, save_all=True, append_images=[second])
            service = QuestionService(backend=LayoutBackend(), workspace_path=root / "workspace.sqlite3")
            result = service.add_document(path)
            blocks = service.store.blocks[result.doc_id]
            self.assertEqual([block.page_no for block in blocks], [1, 2])
            self.assertTrue(all(Path(block.meta["image_path"]).is_file() for block in blocks))
            sources = [service.source(chunk) for chunk in service.store.chunks[result.doc_id] if chunk.parent_id]
            self.assertEqual({source.page for source in sources}, {1, 2})
            self.assertTrue(all(source.bbox for source in sources))

    def test_table_comparison_matches_keys_and_rejects_ambiguous_rows(self):
        before = [["姓名", "分数"], ["甲", "10"], ["乙", "20"]]
        after = [["姓名", "分数"], ["乙", "25"], ["甲", "10"], ["丙", "15"]]
        changes = compare_table_rows(before, after, "姓名")
        self.assertEqual(changes[0], ["数值或文字变化", "乙", "分数", "20", "25"])
        self.assertEqual(changes[1][0:2], ["新增行", "丙"])
        with self.assertRaises(ValueError):
            compare_table_rows(before, [*before, ["甲", "99"]], "姓名")

    def test_backup_restores_document_versions_and_metadata(self):
        with temp_dir("visual_backup") as root:
            path = root / "notice.txt"
            path.write_text("报名截止日期为12月6日。", encoding="utf-8")
            service = QuestionService(workspace_path=root / "source.sqlite3")
            result = service.add_document(path)
            tools = DocumentTools(service)
            tools.save_metadata(result.doc_id, folder="校园", tags="报名")
            archive = root / "backup.zip"
            export_workspace(service.workspace, archive)
            database = restore_workspace(archive, root / "restored")
            restored = QuestionService(workspace_path=database)
            self.assertEqual(DocumentTools(restored).metadata(result.doc_id)["tags"], "报名")
            record = restored.store.documents[result.doc_id]
            self.assertTrue(Path(record.path).is_relative_to(root / "restored"))
            self.assertEqual(Path(record.path).read_text(encoding="utf-8"), "报名截止日期为12月6日。")

    def test_import_queue_retries_failures_without_repeating_complete_jobs(self):
        with temp_dir("queue") as root:
            valid = root / "notice.txt"
            valid.write_text("报名截止日期为12月6日。", encoding="utf-8")
            invalid = root / "invalid.txt"
            invalid.write_bytes(b"")
            service = QuestionService(workspace_path=root / "workspace.sqlite3")
            queue = ImportQueue(service)
            queue.add([valid, valid, invalid])
            list(queue.run("queue", Event()))
            self.assertEqual([job["state"] for job in queue.jobs()], ["complete", "failed"])
            invalid.write_text("材料为获奖证明。", encoding="utf-8")
            queue.retry()
            list(queue.run("queue-retry", Event()))
            self.assertEqual([job["state"] for job in queue.jobs()], ["complete", "complete"])
            self.assertEqual([job["attempts"] for job in queue.jobs()], [1, 2])

    def test_image_import_preserves_regions_after_reload_and_correction(self):
        with temp_dir("visual_import") as root:
            image = root / "notice.png"
            Image.new("RGB", (200, 100), "white").save(image)
            service = QuestionService(backend=LayoutBackend(), workspace_path=root / "workspace.sqlite3")
            imported = service.add_document(image)
            source = next(service.source(chunk) for chunk in service.store.chunks[imported.doc_id] if chunk.parent_id)
            self.assertEqual(source.bbox, (10, 20, 900, 120))
            self.assertTrue(Path(source.image_path).is_file())
            tools = DocumentTools(service)
            old_revision = tools.revisions(imported.doc_id)[0]["id"]
            tools.correct_block(imported.doc_id, 0, "报名截止日期为12月8日。", old_revision)
            new_revision = tools.revisions(imported.doc_id)[0]["id"]
            self.assertNotEqual(old_revision, new_revision)
            self.assertTrue(tools.compare(old_revision, new_revision))
            with self.assertRaises(ValueError):
                tools.correct_block(imported.doc_id, 0, "过期修改", old_revision)
            reloaded = QuestionService(workspace_path=root / "workspace.sqlite3")
            self.assertIn("12月8日", reloaded.store.blocks[imported.doc_id][0].text)

    def test_visual_question_without_documents_is_saved_with_image_source(self):
        with temp_dir("visual_session") as root:
            image = root / "picture.png"
            Image.new("RGB", (200, 100), "white").save(image)
            service = QuestionService(backend=LayoutBackend(), workspace_path=root / "workspace.sqlite3")
            session = service.workspace.create_session()
            events = list(service.session_events(session, "visual-question", "图中写了什么", Event(), images=[image]))
            self.assertEqual(events[-1]["status"], "unverified")
            turn = service.workspace.turns(session)[0]
            source = Source(**turn["provided_sources"]["1"])
            self.assertEqual(source.image_path, str(image))
            self.assertIn("12月6日", turn["answer"])

    def test_checklist_evidence_and_completion_survive_reload(self):
        with temp_dir("checklists") as root:
            document = root / "notice.txt"
            document.write_text("报名截止日期为12月6日。", encoding="utf-8")
            service = QuestionService(backend=LayoutBackend(), workspace_path=root / "workspace.sqlite3")
            result = service.add_document(document)
            tools = DocumentTools(service)
            key = tools.generate_checklist(result.doc_id, Event())
            tools.toggle_item(key, 0, True)
            reloaded = DocumentTools(service).checklists()[0]
            self.assertTrue(json.loads(reloaded["items"])[0]["done"])

    def test_tables_preserve_empty_cells_and_reject_executable_calculation(self):
        rows = table_rows("| 姓名 | 分数 |\n| --- | --- |\n| | 10 |\n| 乙 | 20 |")
        self.assertEqual(rows[1], ["", "10"])
        self.assertEqual(calculate("(10 + 20) * 0.8"), "24.0")
        with self.assertRaises(ValueError):
            calculate("__import__('os').getcwd()")
        self.assertIn("'=SUM", csv_text([["=SUM(1,2)"]]))


if __name__ == "__main__":
    unittest.main()
