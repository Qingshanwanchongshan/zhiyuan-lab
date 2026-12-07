import json
from threading import Event
import unittest
from unittest.mock import patch

from zhiyuan_rag.pipeline.crawler import CrawlRecord
from zhiyuan_rag.services.agent import Agent, MAX_STEPS, TOOLS, ToolArgumentError
from zhiyuan_rag.services.campus_checklist import CampusChecklist
from zhiyuan_rag.services.qa_service import QuestionService
from zhiyuan_rag.services.remote_node import question_service_handler

from ._util import temp_dir


class ScriptedBackend:
    def __init__(self, decisions, reply=""):
        self.decisions = iter(decisions)
        self.reply = reply
        self.planner_inputs = []
        self.answer_inputs = []

    def chat(self, messages, **_options):
        if "工具规划器" in messages[0]["content"]:
            self.planner_inputs.append(json.loads(messages[-1]["content"]))
            decision = next(self.decisions)
            yield json.dumps(decision, ensure_ascii=False) if isinstance(decision, dict) else decision
        else:
            self.answer_inputs.append(messages[-1]["content"])
            yield self.reply


def choose(tool, **arguments):
    return {"tool": tool, "arguments": arguments}


class AgentAcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(temp_dir("agent"))
        self.workspace_path = self.directory / "workspace.sqlite3"
        self.service = QuestionService(workspace_path=self.workspace_path)
        notice = self.directory / "报名通知.txt"
        notice.write_text("报名截止时间为12月10日。", encoding="utf-8")
        self.notice = self.service.add_document(notice).doc_id
        notice.write_text("报名截止时间为12月19日。", encoding="utf-8")
        self.service.replace_document(self.notice, notice)
        policy = self.directory / "竞赛加分制度.md"
        policy.write_text(
            "| 赛事级别 | 奖项 | 个人排名 | 基础分 | 系数（%） |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| 校级 | 一等奖 | 2-3名 | 10 | 60 |\n"
            "| 校级 | 一等奖 | 1名 | 10 | 80 |\n", encoding="utf-8",
        )
        self.policy = self.service.add_document(policy).doc_id
        CampusChecklist(self.service)
        with self.service.workspace.connect() as db:
            db.execute("INSERT INTO campus_checklists (id,title,created,profile,items) VALUES (?,?,?,?,?)",
                       ("checklist", "报名材料", "2026-12-02", "profile-test-private",
                        '[{"done": true}, {"done": false}]'))

    def agent(self, question="报名截止日期是哪天？", **options):
        return Agent(self.service, question, Event(), **options)

    def test_registered_tools_return_grounded_data(self):
        self.assertEqual(set(TOOLS), {
            "kb_hybrid_search", "web_scoped_search", "rule_score_calculator", "workspace_db_query", "doc_version_diff",
        })
        cases = (
            ("kb_hybrid_search", {}, "12月19日"),
            ("rule_score_calculator", {
                "document": "竞赛加分制度", "fields": {"赛事级别": "校级", "奖项": "一等奖", "个人排名": "第2名"},
            }, "加分 6 分"),
            ("workspace_db_query", {"view": "documents", "query": "报名"}, "入库文档有 1 份"),
            ("workspace_db_query", {"view": "checklists"}, "已勾选 1 / 2 项"),
            ("workspace_db_query", {"view": "revisions", "document": "报名通知"}, "2 个记录版本"),
            ("doc_version_diff", {"document": "报名通知"}, "12月10日"),
            ("doc_version_diff", {"document": "报名通知"}, "12月19日"),
        )
        for name, args, expected in cases:
            with self.subTest(tool=name, expected=expected):
                tool = self.agent("报名截止时间？竞赛加分制度中校级一等奖，个人排名第2名，可以加多少分？")
                result = tool.call(name, args)
                self.assertIn(expected, "\n".join(item.text for item in result))
                self.assertTrue(all(item.text for item in result))
                self.assertNotIn("profile-test-private", "\n".join(item.text for item in result))

    def test_rejects_unknown_fields_invalid_types_out_of_range_and_scope(self):
        cases = (
            ("unregistered", {}, "未注册"),
            ("kb_hybrid_search", {"query": []}, "文本"),
            ("kb_hybrid_search", {"query": " "}, "文本"),
            ("kb_hybrid_search", {"query": "a" * 601}, "文本"),
            ("kb_hybrid_search", {"query": None}, "参数结构"),
            ("web_scoped_search", {}, "未开启"),
            ("web_scoped_search", {"url": "https://outside.example"}, "参数结构"),
            ("workspace_db_query", {"view": "documents", "sql": "SELECT 1"}, "参数结构"),
            ("workspace_db_query", {"view": []}, "view"),
            ("workspace_db_query", {"view": "documents", "limit": True}, "整数"),
            ("workspace_db_query", {"view": "documents", "limit": 9}, "整数"),
            ("workspace_db_query", {"view": "documents", "document": "报名通知"}, "仅用于版本"),
            ("workspace_db_query", {"view": "documents", "query": "未在提问中提供的标题"}, "标题筛选词"),
            ("workspace_db_query", {"view": "documents", "query": "工作区"}, "标题筛选词"),
            ("workspace_db_query", {"view": "revisions", "query": "报名通知"}, "标题筛选"),
            ("workspace_db_query", {"view": "checklists"}, "文档筛选"),
            ("rule_score_calculator", {"fields": []}, "字段对象"),
            ("rule_score_calculator", {"fields": {"分数": "9"}}, "字段对象"),
            ("rule_score_calculator", {"fields": {"个人排名": "第1名"}}, "明确填写个人排名"),
            ("rule_score_calculator", {"fields": {}, "base_score": "9"}, "明确|写明"),
            ("doc_version_diff", {"document": "竞赛加分制度"}, "唯一"),
            ("doc_version_diff", {"old_revision": 1}, "new_revision"),
            ("doc_version_diff", {"old_revision": True, "new_revision": 2}, "old_revision"),
            ("doc_version_diff", {"old_revision": 1, "new_revision": 1}, "不同版本"),
            ("doc_version_diff", {"old_revision": 1, "new_revision": 3}, "同一文档"),
        )
        tool = self.agent("报名通知，个人排名第2名。", scope=(self.notice, None, ""))
        with patch("zhiyuan_rag.services.agent.search_pages") as search:
            for name, args, reason in cases:
                with self.subTest(tool=name, args=args), self.assertRaisesRegex(ToolArgumentError, reason):
                    tool.call(name, args)
            search.assert_not_called()

    def test_web_receives_only_the_current_user_question_and_configured_scope(self):
        config = ("https://search.example/search", ("public.example",))
        query = "公开招生公告是什么？"
        page = CrawlRecord("https://public.example/notice", "公开公告", "报名于12月19日截止", "public.example")
        self.service.backend = ScriptedBackend([
            choose("workspace_db_query", view="checklists"), choose("web_scoped_search", query="从工具查出的内容"),
            choose("web_scoped_search"), choose("finish"),
        ])
        with patch("zhiyuan_rag.services.agent.search_pages", return_value=[page]) as search:
            events = list(self.service.events(
                "web", query, agent=True, web=config, history=(("内部清单是什么", "内部数据只在本机使用"),),
            ))
        search.assert_called_once()
        self.assertEqual(search.call_args.args[:3], (query, *config))
        self.assertTrue(any(item.get("status") == "rejected" for item in events if item["type"] == "tool"))
        self.assertTrue(any(source.web_url == page.url for source in events[-1]["citations"].values()))

    def test_follow_up_planner_receives_only_current_cited_history(self):
        session = self.service.workspace.create_session()
        hits, _ = self.service.retrieve("报名截止时间", scope=(self.notice, None, ""))
        source = self.service.source(self.service._chunks()[hits[0].chunk_id])
        self.service.workspace.save_turn(session, "prior", "报名通知什么时候截止？", "ok", "12月19日。 [1]", {1: source})
        backend = self.service.backend = ScriptedBackend([
            choose("kb_hybrid_search", query="报名通知截止时间"), choose("finish"),
        ], reply="报名截止时间为12月19日。 [1]")
        list(self.service.session_events(session, "follow", "那具体是哪天？", Event(), agent=True))
        self.assertEqual(backend.planner_inputs[0]["history"][0]["content"], "报名通知什么时候截止？")
        self.assertNotIn("[1]", backend.planner_inputs[0]["history"][1]["content"])

        replacement = self.directory / "updated.txt"
        replacement.write_text("报名截止时间改为12月28日。", encoding="utf-8")
        self.service.replace_document(self.notice, replacement)
        backend = self.service.backend = ScriptedBackend([
            choose("kb_hybrid_search", query="报名通知截止时间"), choose("finish"),
        ])
        list(self.service.session_events(session, "stale", "最新日期是哪天？", Event(), agent=True))
        self.assertNotIn("history", backend.planner_inputs[0])

    def test_multistep_results_reach_planner_and_answer_and_trace_reopens(self):
        self.service.backend = backend = ScriptedBackend([
            choose("workspace_db_query", view="revisions", document="报名通知"),
            choose("doc_version_diff", document="报名通知", old_revision=1, new_revision=2),
            choose("kb_hybrid_search", query="报名截止时间"), choose("finish"),
        ], reply="报名截止时间为12月19日。 [4]")
        session = self.service.workspace.create_session()
        events = list(self.service.session_events(session, "multi", "对比报名通知并确认新截止时间", Event(), agent=True))
        self.assertEqual([item["tool"] for item in events if item.get("status") == "complete"],
                         ["workspace_db_query", "doc_version_diff", "kb_hybrid_search"])
        self.assertIn("版本 2", json.dumps(backend.planner_inputs[1]["results"], ensure_ascii=False))
        self.assertIn("12月10日", backend.answer_inputs[0])
        self.assertIn("12月19日", backend.answer_inputs[0])
        self.assertEqual(events[-1]["status"], "ok")
        persisted = QuestionService(workspace_path=self.workspace_path).workspace.turns(session)[0]
        self.assertEqual(persisted["tool_trace"][-1]["tool"], "kb_hybrid_search")
        self.assertIn("12月19日", persisted["answer"])
        self.assertTrue(persisted["citations"])

    def test_deterministic_fallback_routes_compound_question(self):
        question = "对比报名通知最近两个版本，查看清单完成进度。"
        events = list(self.service.events("rules", question, agent=True))
        self.assertEqual([item["tool"] for item in events if item.get("status") == "complete"],
                         ["doc_version_diff", "workspace_db_query"])
        self.assertEqual(events[-1]["status"], "excerpt")
        for text in ("12月10日", "12月19日", "已勾选 1 / 2 项"):
            self.assertIn(text, events[-1]["text"])

    def test_fallback_can_compare_explicit_versions_in_requested_order(self):
        question = "对比报名通知版本2与版本1的变化"
        events = list(self.service.events("ordered", question, agent=True))
        self.assertIn("版本 2 → 1", events[-1]["text"])
        self.assertLess(events[-1]["text"].index("12月19日"), events[-1]["text"].index("12月10日"))

    def test_remote_question_handler_does_not_enable_local_tools(self):
        handler = question_service_handler(self.service)
        payload = {"operation": "ask", "question": "统计工作区文档", "options": {"agent": True}}
        with self.assertRaisesRegex(ValueError, "本地问答工作台"):
            handler(payload)

    def test_invalid_planner_falls_back_and_empty_answer_keeps_results(self):
        self.service.backend = ScriptedBackend(["{bad JSON"])
        events = list(self.service.events("fallback", "统计工作区有几份文档", agent=True))
        self.assertEqual(events[0]["status"], "fallback")
        self.assertIn("入库文档有 2 份", events[-1]["text"])
        self.assertEqual(events[-1]["status"], "excerpt")

    def test_step_limit_and_repeated_call(self):
        self.service.backend = ScriptedBackend([
            choose("workspace_db_query", view="documents", limit=index) for index in range(1, MAX_STEPS + 1)
        ])
        events = list(self.service.events("limit", "查询工作区", agent=True))
        self.assertEqual(sum(item.get("status") == "running" for item in events), MAX_STEPS)
        self.assertTrue(any(item.get("status") == "limit" for item in events))
        duplicate = choose("workspace_db_query", view="documents")
        self.service.backend = ScriptedBackend([duplicate, duplicate])
        events = list(self.service.events("repeat", "统计工作区有几份文档", agent=True))
        self.assertEqual(sum(item.get("status") == "running" for item in events), 1)
        self.assertTrue(any(item.get("status") == "rejected" for item in events))

    def test_cancel_before_execution_and_keep_non_agent_entry(self):
        stop = Event()
        with patch.object(self.service, "retrieve", wraps=self.service.retrieve) as retrieve:
            stream = self.service.events("cancel", "报名时间", stop, agent=True)
            self.assertEqual(next(stream)["status"], "running")
            stop.set()
            self.assertEqual(list(stream)[-1]["status"], "cancelled")
            retrieve.assert_not_called()
        ordinary = list(self.service.events("ordinary", "报名截止时间"))
        self.assertFalse(any(item["type"] == "tool" for item in ordinary))
        self.assertIn("12月19日", ordinary[-1]["text"])

    def test_old_turns_are_readable_after_trace_migration(self):
        workspace = self.service.workspace
        session = workspace.create_session()
        workspace.save_turn(session, "legacy", "已有问题", "ok", "已有答案", {})
        with workspace.connect() as db:
            db.execute("ALTER TABLE turns DROP COLUMN tool_trace")
        saved = QuestionService(workspace_path=self.workspace_path).workspace.turns(session)[0]
        self.assertEqual(saved["answer"], "已有答案")
        self.assertEqual(saved["tool_trace"], [])
