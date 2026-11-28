from threading import Event
import unittest
from unittest.mock import patch

from zhiyuan_rag.services.qa_service import QuestionService
from zhiyuan_rag.core.fts_index import FTS5Index

from ._util import temp_dir


class WorkspaceTests(unittest.TestCase):
    def test_duplicate_replace_remove_and_historical_evidence(self):
        with temp_dir("document_lifecycle") as folder:
            database = folder / "knowledge.sqlite3"
            first = folder / "first.txt"
            copy = folder / "copy.txt"
            new = folder / "new.txt"
            empty = folder / "empty.txt"
            first.write_text("报名截止日期为12月6日。", encoding="utf-8")
            copy.write_bytes(first.read_bytes())
            new.write_text("面试地点为教学楼。", encoding="utf-8")
            empty.write_text("", encoding="utf-8")
            service = QuestionService(workspace_path=database, keyword_index=FTS5Index())
            doc = service.add_document(first)
            self.assertEqual(service.add_document(first).status, "duplicate")
            duplicate = service.add_document(copy)
            self.assertEqual((duplicate.status, duplicate.doc_id), ("duplicate", doc.doc_id))
            self.assertIn("first", duplicate.message)
            self.assertEqual(service.ingest.vector_index.size, 1)
            session = service.workspace.create_session()
            initial = list(service.session_events(session, "original", "报名截止日期是哪天？", Event()))[-1]
            self.assertEqual(initial["status"], "ok")
            with patch.object(service, "events", wraps=service.events) as events:
                list(service.session_events(session, "followup", "报名时间是多少？", Event()))
                self.assertIn("12月6日", events.call_args.kwargs["history"][0][1])

            with self.assertRaisesRegex(ValueError, "没有可索引"):
                service.replace_document(doc.doc_id, empty)
            self.assertIn("12月6日", service.document_preview(doc.doc_id).text)
            replaced = service.replace_document(doc.doc_id, new)
            self.assertEqual((replaced.status, replaced.doc_id), ("replaced", doc.doc_id))
            self.assertEqual(service.store.documents[doc.doc_id].path, str(new))
            self.assertFalse(service.ingest.keyword_index.search("12月6日"))
            with patch.object(service, "events", wraps=service.events) as events:
                old_question = list(service.session_events(session, "old", "报名截止日期是哪天？", Event()))[-1]
                self.assertEqual(events.call_args.kwargs["history"], [])
            self.assertEqual(old_question["status"], "no_evidence")
            self.assertTrue(service.remove_document(doc.doc_id))
            self.assertFalse(service.remove_document(doc.doc_id))
            self.assertTrue(first.exists() and new.exists())
            reopened = QuestionService(workspace_path=database, keyword_index=FTS5Index())
            self.assertEqual(reopened.ingest.vector_index.size, 0)
            self.assertEqual(reopened.ingest.keyword_index.search("面试地点"), [])
            source = reopened.workspace.turns(session)[0]["citations"]["1"]
            self.assertIn("12月6日", source["text"][source["start"]:source["end"]])

    def test_reimport_of_previous_path_after_replacement_gets_own_identity(self):
        with temp_dir("document_identity") as folder:
            first = folder / "first.txt"
            second = folder / "second.txt"
            first.write_text("原始版本。", encoding="utf-8")
            second.write_text("新版本。", encoding="utf-8")
            service = QuestionService(workspace_path=folder / "workspace.sqlite3")
            key = service.add_document(first).doc_id
            service.replace_document(key, second)
            restored = service.add_document(first)
            self.assertNotEqual(restored.doc_id, key)
            self.assertEqual(service.add_document(second).doc_id, key)
            self.assertEqual(service.ingest.vector_index.size, 2)

    def test_reopen_and_restore_document_without_source_file(self):
        with temp_dir("workspace") as folder:
            database = folder / "knowledge.sqlite3"
            source = folder / "demo.txt"
            source.write_text("报名截止日期为12月6日。", encoding="utf-8")
            service = QuestionService(workspace_path=database, keyword_index=FTS5Index())
            service.add_document(source)
            session = service.workspace.create_session()
            version = service.workspace.create_snapshot("初稿")
            events = list(service.session_events(session, "q1", "报名截止日期是哪天？", Event()))
            self.assertEqual(events[-1]["status"], "ok")
            self.assertIn("12月6日", events[-1]["text"])
            source.write_text("报名截止日期改为12月8日。", encoding="utf-8")
            service.add_document(source)
            source.unlink()
            reopened = QuestionService(workspace_path=database, keyword_index=FTS5Index())
            self.assertIn("12月8日", list(reopened.events("q2", "报名截止日期是哪天？"))[-1]["text"])
            turns = reopened.workspace.turns(session)
            self.assertIn("12月6日", turns[0]["citations"]["1"]["text"])
            reopened.restore_snapshot(version)
            self.assertIn("12月6日", list(reopened.events("q3", "报名截止日期是哪天？"))[-1]["text"])
            self.assertEqual(len(reopened.workspace.snapshots()), 2)
            self.assertEqual(len(reopened.workspace.audit(action="回滚快照")), 1)
            self.assertIn("12月6日", list(service.events("q4", "报名截止日期是哪天？"))[-1]["text"])

    def test_failed_import_rolls_back_database_and_both_indexes(self):
        with temp_dir("rollback") as folder:
            database = folder / "knowledge.sqlite3"
            source = folder / "demo.txt"
            source.write_text("报名截止日期为12月6日。", encoding="utf-8")
            service = QuestionService(workspace_path=database)
            service.add_document(source)
            commit = service.ingest.commit
            source.write_text("报名截止日期改为12月8日。", encoding="utf-8")

            def fail_after_memory_write(prepared):
                commit(prepared)
                raise RuntimeError("simulate persistent transaction failure")

            with patch.object(service.ingest, "commit", side_effect=fail_after_memory_write):
                with self.assertRaises(RuntimeError):
                    service.add_document(source)
            response = list(service.events("q1", "报名截止日期是哪天？"))[-1]
            self.assertIn("12月6日", response["text"])
            self.assertEqual(service.ingest.keyword_index.size, 1)
            self.assertEqual(service.ingest.vector_index.size, 1)
