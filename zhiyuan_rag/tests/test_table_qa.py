from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from zhiyuan_rag.core.parser import _Raw, _pdf_grid_rows, _table_markdown, _to_blocks
from zhiyuan_rag.services.qa_service import QuestionService


MEMBERS = [
    ["小组", "成员", "职责", "成果"],
    ["软件组", "赵家铭", "负责历史数据查询，接入 Arduino 串口和实测温湿度数据。", ""],
    [None, None, "参与 YOLO 数据采集，负责项目文档撰写。", ""],
    ["软件组", "李阳", "负责前期工程和 Web 部署。", ""],
]
MEETINGS = [
    ["会议日期", "参会人员", "会议议题", "分工与后续事项"],
    ["2026.11.10", "软件组：赵家铭、李阳", "接口对接", "赵家铭负责 Arduino 接口。"],
    ["2026.11.17", "软件组：赵家铭、董晨萱、李阳", "系统验收", "董晨萱拍摄素材，赵家铭整理报告。"],
]


def table_blocks():
    raws = []
    for page, section, grid in ((8, "六、阶段二会议纪要", MEETINGS), (9, "七、项目成员分工与成果", MEMBERS)):
        rows, structured, _ = _pdf_grid_rows(grid)
        assert structured
        raws.append(_Raw(_table_markdown(rows), kind="table", page_no=page, heading_path=(section,),
                         meta={"table_rows": rows}))
    return _to_blocks("fixture", raws)


class RecordingBackend:
    def __init__(self):
        self.prompts = []

    def chat(self, messages, **options):
        prompt = messages[-1]["content"]
        self.prompts.append(prompt)
        if prompt.startswith("问题：11 月 17 日"):
            yield "赵家铭负责整理报告。[1]"
        else:
            yield "<think>先读资料 1。\n可能还要检查其他人的工作。\n</think>\n"
            yield "赵家铭负责以下工作：\n1. 历史数据查询。[1]\n2. 负责项目文档撰写。[1]\n3. 参与 YOLO 数据采集。[1]"


class TableQATests(unittest.TestCase):
    def test_partial_verification_keeps_supported_sentences_and_explains_rejection(self):
        class ParagraphBackend:
            def chat(self, messages, **options):
                yield "报名截止日期为12月6日。报名费是999元。[1]\n其余陈述缺少足够的引用依据。"

        with TemporaryDirectory() as directory:
            path = Path(directory) / "notice.txt"
            path.write_text("报名截止日期为12月6日。" + "参赛人员应提前到场签到并参加赛前交流。" * 20,
                            encoding="utf-8")
            database = Path(directory) / "workspace.sqlite3"
            service = QuestionService(backend=ParagraphBackend(), workspace_path=database)
            service.add_document(path)
            session = service.workspace.create_session()
            events = list(service.session_events(session, "partial", "报名截止日期和费用是什么？", Event()))
            final = events[-1]
            self.assertEqual(final["status"], "ok")
            self.assertIn("报名截止日期为12月6日。[1]", final["text"])
            self.assertNotIn("999", final["text"])
            failure = next(event for event in events if event["type"] == "verification")
            self.assertIn("数字", failure["reason"])
            self.assertEqual(final["blocked_claims"], [{"text": "报名费是999元。[1]", "reason": failure["reason"]}])
            self.assertNotIn("其余陈述", final["text"])
            reopened = QuestionService(workspace_path=database)
            self.assertEqual(reopened.workspace.turns(session)[0]["blocked_claims"], final["blocked_claims"])

    def test_pdf_continuation_preserves_empty_cell_and_separate_record(self):
        rows, structured, _ = _pdf_grid_rows([*MEMBERS, ["软件组", "", "待认领职责。", ""]])
        self.assertTrue(structured)
        self.assertEqual(len(rows), 4)
        self.assertIn("项目文档撰写", rows[1][2])
        self.assertEqual(rows[1][3], "")
        self.assertEqual(rows[2][1], "李阳")
        self.assertEqual(rows[3][2], "待认领职责。")

    def test_rows_are_prioritized_and_sources_arrive_before_generation(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "report.pdf"
            path.write_bytes(b"report")
            backend = RecordingBackend()
            service = QuestionService(backend=backend, workspace_path=Path(directory) / "kb.sqlite3")
            with patch.object(service.ingest.parser, "parse", return_value=table_blocks()):
                service.add_document(path)
            session = service.workspace.create_session()
            for deep in (False, True):
                for query, page, label in (("赵家铭负责什么工作", 9, "赵家铭"),
                                           ("11 月 17 日赵家铭负责什么", 8, "2026.11.17")):
                    with self.subTest(query=query, deep=deep):
                        request = f"{deep}-{page}"
                        stream = service.session_events(session, request, query, Event(), deep=deep)
                        before = len(backend.prompts)
                        event = next(e for e in stream if e["type"] == "sources")
                        self.assertEqual(len(backend.prompts), before)
                        source = event["sources"][1]
                        self.assertEqual((source.page, source.row_label), (page, label))
                        self.assertIn(label, source.text[source.start:source.end])
                        final = list(stream)[-1]
                        self.assertEqual(final["status"], "ok")
                        self.assertNotIn("先读资料", final["text"])
                        self.assertNotIn("其余陈述", final["text"])
                        self.assertEqual(final["text"].count("[1]"), 3 if page == 9 else 1)
                        self.assertEqual(final["citations"][1], source)
                        turn = next(t for t in service.workspace.turns(session) if t["id"] == request)
                        self.assertEqual(turn["provided_sources"]["1"]["section"], source.section)
                        if page == 9:
                            self.assertNotIn("| 小组 | 成员 | 职责 | 成果 |", backend.prompts[-1])

    def test_same_file_rebuild_refreshes_revision_and_failed_rebuild_keeps_it(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "report.pdf"
            path.write_bytes(b"report")
            service = QuestionService(workspace_path=Path(directory) / "kb.sqlite3")
            old = _to_blocks("fixture", [_Raw("旧索引", page_no=9)])
            with patch.object(service.ingest.parser, "parse", return_value=old):
                original = service.add_document(path)
            with patch.object(service.ingest.parser, "parse", return_value=table_blocks()):
                self.assertEqual(service.add_document(path).status, "duplicate")
                rebuilt = service.rebuild_document(original.doc_id)
            self.assertEqual(rebuilt.doc_id, original.doc_id)
            self.assertEqual(rebuilt.status, "replaced")
            with patch.object(service.ingest.parser, "parse", side_effect=ValueError("解析失败")):
                with self.assertRaisesRegex(ValueError, "解析失败"):
                    service.rebuild_document(original.doc_id)
            reopened = QuestionService(workspace_path=service.workspace.path)
            self.assertTrue(any(chunk.kind == "table_row" for chunk in reopened._chunks().values()))

    def test_supplement_only_announces_evidence_sent_to_model(self):
        class RewriteBackend(RecordingBackend):
            def chat(self, messages, **options):
                prompt = messages[-1]["content"]
                self.prompts.append(prompt)
                if len(self.prompts) == 1:
                    yield "赵家铭负责处理发票。"
                else:
                    yield "赵家铭负责历史数据查询。[1]"

        with TemporaryDirectory() as directory:
            path = Path(directory) / "report.pdf"
            path.write_bytes(b"report")
            backend = RewriteBackend()
            service = QuestionService(backend=backend)
            with patch.object(service.ingest.parser, "parse", return_value=table_blocks()):
                service.add_document(path)
            events = list(service.events("supplement", "赵家铭负责什么工作", deep=True))
            initial, supplement = [e["sources"] for e in events if e["type"] == "sources"]
            self.assertEqual(set(initial), {1})
            self.assertEqual(min(supplement), 2)
            self.assertLessEqual(len(supplement), 2)
            chunks = service._chunks()
            for number, source in supplement.items():
                self.assertIn(f"[{number}]\n{chunks[source.chunk_id].text}", backend.prompts[1])
            self.assertEqual(events[-1]["citations"], initial)
