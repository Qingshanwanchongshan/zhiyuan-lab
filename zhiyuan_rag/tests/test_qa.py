import re
from threading import Event
import unittest

from zhiyuan_rag.core.fts_index import FTS5Index
from zhiyuan_rag.services.qa_service import QuestionService

from ._util import temp_dir


class RevisedAnswer:
    def __init__(self):
        self.calls = 0

    def chat(self, messages):
        self.calls += 1
        yield "报名截止日期为12月8日。[1]" if self.calls == 1 else "报名截止日期为12月6日。[1]"


class QuestionServiceTest(unittest.TestCase):
    def test_labeled_footer_citations_are_checked_and_attributed_per_claim(self):
        maintenance = "仪器维护每月执行一次。"
        training = "培训会在周五举行。"

        class FooterBackend:
            def chat(self, messages, **options):
                prompt = messages[-1]["content"]
                numbers = {fact: re.search(rf"\[(\d+)\]\n[^\[]*{re.escape(fact)}", prompt)[1]
                           for fact in (maintenance, training)}
                yield (f"1. {maintenance}\n2. {training}\n3. 培训费是999元。\n"
                       f"参考资料：【资料{numbers[maintenance]}】、[编号{numbers[training]}]")

        service = QuestionService(backend=FooterBackend())
        with temp_dir("citation-footer") as directory:
            for index, fact in enumerate((maintenance, training)):
                path = directory / f"notice-{index}.txt"
                path.write_text(fact, encoding="utf-8")
                service.add_document(path)
            events = list(service.events("footer", "仪器维护的频率和培训会的时间是什么？"))
            final = events[-1]
            self.assertEqual(final["status"], "ok")
            self.assertEqual(len(final["citations"]), 2)
            for fact in (maintenance, training):
                line = next(line for line in final["text"].splitlines() if fact in line)
                refs = re.findall(r"\[(\d+)\]", line)
                self.assertEqual(len(refs), 1)
                self.assertIn(fact, final["citations"][int(refs[0])].text)
            self.assertNotIn("999", final["text"])
            self.assertTrue(any(e.get("reason") == "引用中未匹配到答句的数字" for e in events))

    def test_verification_can_be_disabled_in_both_retrieval_modes(self):
        backend = RevisedAnswer()
        with temp_dir("verification-mode") as directory:
            path = directory / "notice.txt"
            path.write_text("报名截止日期为12月6日。", encoding="utf-8")
            service = QuestionService(backend=backend, workspace_path=directory / "workspace.sqlite3")
            service.add_document(path)
            session = service.workspace.create_session()
            for deep in (False, True):
                with self.subTest(deep=deep):
                    backend.calls = 0
                    events = list(service.session_events(
                        session, f"unverified-{deep}", "报名截止日期是哪天？", Event(), deep=deep, verify=False,
                    ))
                    self.assertEqual(backend.calls, 1)
                    self.assertFalse({e["type"] for e in events} & {"verification", "supplement"})
                    final = events[-1]
                    self.assertEqual(final["status"], "unverified")
                    self.assertIn("12月8日", final["text"])
                    self.assertEqual(final["citations"], {})
                    self.assertIn(1, final["provided_sources"])
            self.assertTrue(all(t["status"] == "unverified" for t in service.workspace.turns(session)))

    def test_uncited_quick_answer_falls_back_to_source_quotes(self):
        class UncitedAnswer:
            def chat(self, messages, **options):
                yield "Arduino 采集温湿度。温度高于 38 °C 时启动风扇。"

        service = QuestionService(backend=UncitedAnswer())
        with temp_dir("uncited") as directory:
            path = directory / "device.txt"
            rules = "温度高于 28 °C 时，Arduino 启动风扇。温度低于或等于 28 °C 时，Arduino 关闭风扇。"
            path.write_text("Arduino 定时采集温湿度。" + rules, encoding="utf-8")
            service.add_document(path)
            events = list(service.events("uncited", "Arduino负责哪些内容"))
            final = events[-1]
            self.assertTrue(any(e.get("reason") == "缺少引用编号" for e in events))
            self.assertEqual(final["status"], "excerpt")
            self.assertNotIn("38", final["text"])
            self.assertTrue(final["citations"])
            for line in final["text"].splitlines():
                if line.startswith("> "):
                    quote, ref = line[2:].rsplit(" [", 1)
                    source = final["citations"][int(ref.rstrip("]"))]
                    self.assertIn(quote, source.text[source.start:source.end])

    def test_citation_refusal_and_update(self):
        service = QuestionService(keyword_index=FTS5Index())
        with temp_dir("qa") as directory:
            path = directory / "notice.md"
            path.write_text("# 活动通知\n\n😀报名截止日期为12月6日。", encoding="utf-8")
            document = service.add_document(path)
            events = list(service.events("test", "报名截止日期是哪天？"))
            self.assertTrue(all(event["request_id"] == "test" for event in events))
            self.assertEqual(events[-1]["status"], "ok")
            source = events[-1]["citations"][1]
            self.assertIn("😀报名截止日期", source.text[source.start:source.end])
            self.assertEqual(list(service.events("test", "报名费是多少？"))[-1]["status"], "no_evidence")
            self.assertEqual(list(service.events(
                "test", "报名截止日期是哪天？", scope=(document.doc_id, ("不存在",), ""),
            ))[-1]["status"], "no_evidence")
            path.write_text("", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "没有可索引"):
                service.add_document(path)
            self.assertTrue(service.remove_document(document.doc_id))
            self.assertEqual(service.ingest.vector_index.size, 0)
            self.assertEqual(service.ingest.keyword_index.search("报名截止"), [])
            self.assertNotIn(document.doc_id, service.store.vectors)

    def test_reflection_replaces_draft_and_cancellation_terminates_once(self):
        backend = RevisedAnswer()
        service = QuestionService(backend=backend)
        with temp_dir("reflection") as directory:
            path = directory / "notice.txt"
            path.write_text("报名截止日期为12月6日。", encoding="utf-8")
            service.add_document(path)
            events = list(service.events("rewrite", "报名截止日期是哪天？", deep=True))
            self.assertEqual(backend.calls, 2)
            self.assertIn("12月6日", events[-1]["text"])
            self.assertNotIn("12月8日", events[-1]["text"])
            self.assertEqual([event["status"] for event in events if event["type"] == "verification"],
                             ["low_confidence", "supported"])
            stop = Event()
            stream = service.events("cancel", "报名截止日期是哪天？", stop)
            for event in stream:
                if event["type"] == "delta":
                    stop.set()
                    break
            remaining = list(stream)
            self.assertEqual([event.get("status") for event in remaining], ["cancelled"])
