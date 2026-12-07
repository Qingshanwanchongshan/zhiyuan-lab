"""Regression tests for full-document reading, Markdown/table-preserving verification,
formal HTML rendering, and pre/post-training comparison interface."""

import os
import re
from threading import Event
import unittest

from zhiyuan_rag.core.pretrain_backend import OpenAICompatibleBackend
from zhiyuan_rag.services.qa_service import QuestionService
from zhiyuan_rag.ui.markdown_renderer import markdown_to_html, render_turn_header_html

from ._util import temp_dir


SAMPLE_POLICY = """# 国际学院学生学术创新加分认定细则

## 一、学术创新竞赛分级与加分上限

国家级竞赛分为 S、A+、A 三级：A+级竞赛获奖加分认定上限为 2.5 分，A级竞赛获奖加分认定上限为 2 分。
省部级竞赛分为 B+、B 两级：B+级竞赛获奖加分认定上限为 1.5 分，B级竞赛获奖加分认定上限为 1 分。
其他竞赛认定为 C 级，加分认定上限为 0.8 分。

## 二、科研成果加分

包括高水平期刊论文、学术会议论文和国家发明专利，个人最高加分认定上限为 3 分。

## 附件5 竞赛加分列表

| 级别 | 代表竞赛 | 加分上限 |
| --- | --- | --- |
| S级 | 中国国际“互联网+”大学生创新创业大赛（金奖）、全国大学生电子设计竞赛（国家级一等奖） | 推免专项 |
| A+级 | 全国大学生数学建模竞赛、全国大学生机器人大赛、挑战杯 | 2.5分 |
| A级 | 全国大学生机械创新设计大赛、全国大学生信息安全竞赛 | 2分 |
| B+级 | 省部级重点学科竞赛 | 1.5分 |
| B级 | 北京市大学生数学建模与计算机应用竞赛 | 1分 |
| C级 | 其他经学院认定竞赛 | 0.8分 |
"""


class StructuredTableBackend:
    """Mock backend capturing prompts and returning a formal Markdown + table answer."""

    def __init__(self, reply=None):
        self.prompts = []
        self.reply = reply

    def chat(self, messages, **options):
        prompt = messages[-1]["content"]
        self.prompts.append(prompt)
        if self.reply is not None:
            yield self.reply
            return
        m_grade = re.search(r"\[(\d+)\]\n[^\[]*国家级竞赛分为", prompt)
        m_table = re.search(r"\[(\d+)\]\n[^\[]*推免专项", prompt)
        g = m_grade.group(1) if m_grade else "1"
        t = m_table.group(1) if m_table else "2"
        yield (
            "### 核心结论\n\n"
            f"国家级竞赛分为 **S、A+、A 三级**，省部级竞赛分为 **B+、B 两级**，其他竞赛认定为 **C 级**。[{g}]\n\n"
            "资料未提供 **S+ 级别** 的定义或加分标准。\n\n"
            "### 竞赛分级与加分上限一览\n\n"
            "| 级别 | 代表竞赛 | 加分上限 |\n"
            "| --- | --- | --- |\n"
            f"| S级 | 中国国际“互联网+”大学生创新创业大赛（金奖） [{t}] | 推免专项 [{t}] |\n"
            f"| A+级 | 全国大学生数学建模竞赛 [{t}] | 2.5分 [{g}][{t}] |\n"
            f"| A级 | 全国大学生机械创新设计大赛 [{t}] | 2分 [{g}][{t}] |\n"
            f"| B+级 | 省部级重点学科竞赛 [{t}] | 1.5分 [{g}][{t}] |\n"
            f"| B级 | 北京市大学生数学建模与计算机应用竞赛 [{t}] | 1分 [{g}][{t}] |\n"
            f"| C级 | 其他经学院认定竞赛 [{t}] | 0.8分 [{g}][{t}] |\n"
            f"| 虚构级 | 虚构大赛 [{t}] | 999分 [{t}] |\n"
        )


class DocReadingFormattingCompareTests(unittest.TestCase):
    def test_full_document_reading_and_table_verification_preserve_structure(self):
        with temp_dir("full-doc-table") as directory:
            doc_path = directory / "国际学院学生学术创新加分认定细则.md"
            doc_path.write_text(SAMPLE_POLICY, encoding="utf-8")
            backend = StructuredTableBackend()
            service = QuestionService(backend=backend, budget=8192)
            service.add_document(doc_path)

            events = list(service.events("q1", "这个文件里面只有A+级别吗？还有哪些级别？"))
            final = events[-1]
            self.assertEqual(final["status"], "ok")
            # Prompt must contain ALL levels from the entire document in order
            prompt = backend.prompts[0]
            for level in ("S级", "A+级", "A级", "B+级", "B级", "C级", "发明专利"):
                self.assertIn(level, prompt)
            # Verified answer must preserve headings and contiguous Markdown table (no \n\n between rows)
            answer = final["text"]
            self.assertIn("### 核心结论", answer)
            self.assertIn("### 竞赛分级与加分上限一览", answer)
            self.assertIn("| 级别 | 代表竞赛 | 加分上限 |\n| --- | --- | --- |\n| S级", answer)
            self.assertIn("S+ 级别", answer)
            self.assertNotIn("999分", answer)
            self.assertTrue(final["citations"])

    def test_agent_doc_read_full_tool_and_safety_net(self):
        with temp_dir("agent-full") as directory:
            doc_path = directory / "国际学院学生学术创新加分认定细则.md"
            doc_path.write_text(SAMPLE_POLICY, encoding="utf-8")
            # Planner returns invalid JSON so deterministic fallback triggers doc_read_full
            class FallbackAgentBackend:
                def __init__(self):
                    self.answer_prompts = []

                def chat(self, messages, **options):
                    if "工具规划器" in messages[0]["content"]:
                        yield "not json"
                        return
                    prompt = messages[-1]["content"]
                    self.answer_prompts.append(prompt)
                    m_grade = re.search(r"\[(\d+)\]\n[^\[]*国家级竞赛分为", prompt)
                    m_sci = re.search(r"\[(\d+)\]\n[^\[]*高水平期刊论文", prompt)
                    g = m_grade.group(1) if m_grade else "1"
                    s = m_sci.group(1) if m_sci else "2"
                    yield (
                        "### 核心结论\n\n"
                        f"国家级竞赛分为 S、A+、A 三级，省部级竞赛分为 B+、B 两级，其他竞赛认定为 C 级。[{g}]\n\n"
                        f"科研成果个人最高加分认定上限为 3 分。[{s}]"
                    )

            backend = FallbackAgentBackend()
            service = QuestionService(backend=backend, budget=8192)
            service.add_document(doc_path)
            events = list(service.events("ag1", "国际学院学生学术创新加分认定细则 大致内容都给我列出来", agent=True))
            tools_run = [e["tool"] for e in events if e["type"] == "tool" and e.get("status") == "complete"]
            self.assertIn("doc_read_full", tools_run)
            self.assertEqual(events[-1]["status"], "ok")
            self.assertIn("S级", backend.answer_prompts[0])
            self.assertIn("C级", backend.answer_prompts[0])

    def test_markdown_renderer_renders_formal_tables_and_citation_pills(self):
        md = (
            "### 分级标准\n\n"
            "| 级别 | 上限 |\n"
            "| --- | ---: |\n"
            "| A+级 | 2.5分 [1] |\n"
            "| A级 | 2分 [2] |\n\n"
            "> | 项目 | 要求 |\n"
            "> | --- | --- |\n"
            "> | 报名表 | 签字提交 [1] |\n\n"
            "**未闭合加粗测试"
        )
        for dark in (False, True):
            html = markdown_to_html(md, dark=dark, linkable={1, 2})
            self.assertIn("<table", html)
            self.assertIn("<thead>", html)
            self.assertIn("align=\"right\"", html)
            self.assertIn("href=\"cite:1\"", html)
            self.assertIn("href=\"cite:2\"", html)
            self.assertNotIn("| --- |", html)
            self.assertNotIn("**", html)
        header = render_turn_header_html("测试问题", badge="已核验引用", dark=False)
        self.assertIn("测试问题", header)
        self.assertIn("已核验引用", header)
        self.assertNotIn('width="18%"', header)

    def test_uncited_structured_report_auto_grounds_valid_rows_and_blocks_hallucination(self):
        with temp_dir("auto-ground") as directory:
            doc_path = directory / "国际学院学生学术创新加分认定细则.md"
            doc_path.write_text(SAMPLE_POLICY, encoding="utf-8")
            uncited_report = (
                "### 一、分级与加分标准\n\n"
                "- 国家级竞赛分为 S、A+、A 三级，A+级上限 2.5 分，A级上限 2 分。\n"
                "- 省部级竞赛分为 B+、B 两级，B+级上限 1.5 分，B级上限 1 分。\n\n"
                "| 级别 | 代表竞赛 | 加分上限 |\n"
                "| --- | --- | --- |\n"
                "| A+级 | 全国大学生数学建模竞赛、全国大学生机器人大赛 | 2.5分 |\n"
                "| B级 | 北京市大学生数学建模与计算机应用竞赛 | 1分 |\n"
                "| 虚构级 | 虚构国际大赛 | 999分 |\n"
            )
            backend = StructuredTableBackend(reply=uncited_report)
            service = QuestionService(backend=backend, budget=8192)
            service.add_document(doc_path)
            events = list(service.events("ag-auto", "国际学院学生学术创新加分认定细则 大致内容都给我列出来"))
            final = events[-1]
            self.assertEqual(final["status"], "ok")
            self.assertIn("| A+级 |", final["text"])
            self.assertIn("| B级 |", final["text"])
            self.assertNotIn("999分", final["text"])
            self.assertTrue(final["citations"])

    def test_pretrain_posttrain_compare_interface_reserved_and_pluggable(self):
        with temp_dir("compare-interface") as directory:
            doc_path = directory / "notice.md"
            doc_path.write_text("# 通知\n\n报名截止日期为 12 月 6 日。", encoding="utf-8")
            post_backend = StructuredTableBackend(reply="报名截止日期为 12 月 6 日。[1]")
            service = QuestionService(backend=post_backend)
            service.add_document(doc_path)

            # 1. Reserved state (no pre-training model connected)
            self.assertFalse(service.pretrain_model_info()["connected"])
            events = list(service.compare_model_events("cmp1", "报名截止日期是哪天？", Event()))
            pre_done = next(e for e in events if e.get("side") == "pretrain" and e["type"] == "done")
            post_done = next(e for e in events if e.get("side") == "posttrain" and e["type"] == "done")
            self.assertEqual(pre_done["status"], "not_connected")
            self.assertIn("接口已预留", pre_done["text"])
            self.assertEqual(post_done["status"], "ok")
            self.assertIn("12 月 6 日", post_done["text"])

            # 2. Hot-plug pre-training model via set_pretrain_backend
            pre_backend = StructuredTableBackend(reply="报名截止日期为 12 月 6 日。[1]")
            service.set_pretrain_backend(pre_backend, label="Qwen3-8B 基座（训练前）")
            info = service.pretrain_model_info()
            self.assertTrue(info["connected"])
            self.assertEqual(info["label"], "Qwen3-8B 基座（训练前）")

            events2 = list(service.compare_model_events("cmp2", "报名截止日期是哪天？", Event()))
            pre_done2 = next(e for e in events2 if e.get("side") == "pretrain" and e["type"] == "done")
            self.assertEqual(pre_done2["status"], "ok")
            self.assertIn("12 月 6 日", pre_done2["text"])

            # 3. Verify OpenAI-compatible URL normalization
            client = OpenAICompatibleBackend("http://127.0.0.1:8080/v1", "base-model")
            self.assertEqual(client.url, "http://127.0.0.1:8080/v1/chat/completions")

    def test_main_window_places_compare_page_last_in_navigation(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from zhiyuan_rag.ui.main_window import MainWindow

        app = QApplication.instance() or QApplication([])
        with temp_dir("nav-last") as directory:
            svc = QuestionService(workspace_path=directory / "workspace.sqlite3")
            win = MainWindow(svc)
            try:
                nav_items = [win.navigation.item(i).text() for i in range(win.navigation.count())]
                self.assertEqual(nav_items[-1], "训练前后对比")
                self.assertIn("pretrain", win.lab.results)
                self.assertIn("posttrain", win.lab.results)
                # Ensure switching theme updates both chat and compare page without error
                win.apply_theme(True)
                win.apply_theme(False)
            finally:
                win.close()
                app.processEvents()


if __name__ == "__main__":
    unittest.main()
