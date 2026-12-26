"""Exercise the two-model workflow without requiring any local weights."""

import json
import os
from pathlib import Path
from threading import Event
import time
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QFileDialog

from ..optimizer import quant_bench as bench
from ..services.qa_service import QuestionService
from ..ui.bench_view import BenchView
from ..ui.benchmark_results import read_runs
from ..ui.lab_page import ComparePage
from ._util import temp_dir


class TextModel:
    def __init__(self, name):
        self.model = Mock()
        self.name = name
        self.prompts = []

    def count_tokens(self, text):
        return len(text)

    def chat(self, messages, **kwargs):
        self.prompts.append(messages[-1]["content"])
        if len(messages) == 1:
            yield self.name
        else:
            yield "周五 14:00 在三楼会议室进行项目评审。[1]"


class ModelPair(unittest.TestCase):
    def setUp(self):
        directory = temp_dir("model_pair")
        self.folder = directory.__enter__()
        self.addCleanup(directory.__exit__, None, None, None)
        self.paths = {"comparison": self.folder / "Q4_K_M.gguf", "original": self.folder / "baseline.gguf"}
        for model in self.paths.values():
            model.touch()
        self.questions = [{"id": "one", "question": "问题一"}, {"id": "two", "question": "问题二"}]
        self.output = self.folder / "report.json"
        self.live = TextModel("工作台")
        self.service = QuestionService(backend=self.live)
        self.a, self.b = TextModel("原本回答"), TextModel("对比回答")

    def report(self):
        return json.loads(self.output.read_text(encoding="utf-8"))

    def events(self, **options):
        return bench.benchmark(self.service, self.questions, self.paths, self.output, **options)

    def add_document(self):
        notice = self.folder / "评审通知.txt"
        notice.write_text("周五 14:00 在三楼会议室进行项目评审。", encoding="utf-8")
        self.service.add_document(notice)
        self.questions = [{"id": "1", "question": "周五的项目评审几点开始？",
                           "evidence": ["三楼会议室"], "answers": ["14:00"]}]


class BenchmarkTests(ModelPair):
    def test_requires_two_inputs_and_protects_weights(self):
        with self.assertRaises(ValueError):
            bench.validate_models({"original": self.paths["original"]})
        with self.assertRaises(ValueError):
            bench.validate_models(dict(self.paths, third=self.paths["comparison"]))
        with self.assertRaises(ValueError):
            bench.validate_models(self.paths, self.paths["comparison"])
        with self.assertRaises(FileNotFoundError):
            bench.validate_models(dict(self.paths, original=self.folder / "missing.gguf"))
        with self.assertRaises(ValueError):
            bench.validate_models(dict(self.paths, comparison=Path(__file__)))

    def test_fixed_order_same_questions_and_no_extra_retrieval_runs(self):
        with patch.object(bench, "LlamaCppBackend", side_effect=[self.a, self.b]) as load:
            for event in self.events():
                self.assertIs(self.service.backend, self.live)
        self.assertEqual(event["status"], "completed")
        self.assertEqual([c.args[0] for c in load.call_args_list],
                         [self.paths["original"], self.paths["comparison"]])
        runs = self.report()["runs"]
        self.assertEqual([(r["side"], r["mode"]) for r in runs],
                         [("original", "direct"), ("comparison", "direct")])
        for result, model in zip(runs, (self.a, self.b)):
            self.assertEqual(model.prompts, ["问题一", "问题二"])
            self.assertEqual(result["summary"]["samples"], 2)
            self.assertEqual(result["samples"][0]["answer"], model.name)
            self.assertIsNone(result["samples"][0]["correct"])
            model.model.close.assert_called_once()

    def test_identical_document_scope_and_role_bound_annotations(self):
        self.add_document()
        key = ("comparison", "deep", "1", "周五 14:00 在三楼会议室进行项目评审。[1]")
        with patch.object(bench, "LlamaCppBackend", side_effect=[self.a, self.b]):
            list(self.events(annotations={key: False}))
        a, b = self.report()["runs"]
        self.assertEqual(self.a.prompts, self.b.prompts)
        for run in (a, b):
            self.assertEqual(run["mode"], "deep")
            self.assertTrue(run["samples"][0]["correct"])
            self.assertEqual(run["summary"]["recall_at_5"], 1)
        self.assertIsNone(a["summary"]["hallucination"])
        self.assertEqual(b["summary"]["hallucination"], 0)

    def test_cancel_midway_releases_model_and_keeps_partial_results(self):
        stop = Event()
        with patch.object(bench, "LlamaCppBackend", return_value=self.a) as load:
            for event in self.events(cancellation=stop):
                if event.get("current") == 1:
                    stop.set()
        self.assertEqual(event["status"], "cancelled")
        load.assert_called_once()
        self.a.model.close.assert_called_once()
        self.assertIs(self.service.backend, self.live)
        runs, roles = read_runs(self.report())
        self.assertEqual(roles, {"original": 0})
        self.assertEqual(len(runs[0]["samples"]), 1)

    def test_second_load_failure_keeps_first_result_and_live_backend(self):
        with patch.object(bench, "LlamaCppBackend", side_effect=[self.a, ValueError("invalid")]):
            with self.assertRaisesRegex(RuntimeError, "对比模型加载失败"):
                list(self.events())
        self.assertIs(self.service.backend, self.live)
        self.a.model.close.assert_called_once()
        self.assertEqual(self.report()["status"], "failed")
        self.assertEqual(self.report()["runs"][0]["summary"]["samples"], 2)

    def test_error_during_inference_releases_backend(self):
        with patch.object(bench, "LlamaCppBackend", return_value=self.a), \
                patch.object(bench, "evaluate", side_effect=RuntimeError("stopped")):
            with self.assertRaisesRegex(RuntimeError, "stopped"):
                list(self.events())
        self.a.model.close.assert_called_once()
        self.assertIs(self.service.backend, self.live)
        self.assertEqual(self.report()["status"], "failed")

    def test_rejects_invalid_or_duplicate_roles_and_bad_metrics(self):
        first = {"side": "original", "summary": {}}
        for item in [first, dict(first, side="other"), {"summary": {}},
                     dict(first, side="comparison", summary={"token_rate": float("nan")})]:
            with self.assertRaises(ValueError):
                read_runs({"runs": [first, item]})


class ComparisonUITests(ModelPair):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def create(self, kind=BenchView):
        page = kind(self.service, lambda: False)
        page.resize(850, 600)
        page.show()
        self.app.processEvents()
        self.addCleanup(page.deleteLater)
        self.addCleanup(page.close)
        return page

    def wait(self, page):
        deadline = time.monotonic() + 10
        while page.runner.thread is not None and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.005)
        self.app.processEvents()
        self.assertIsNone(page.runner.thread)

    def save_path(self, path):
        return patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), ""))

    def test_single_question_two_slots_and_edit_again(self):
        page = self.create()
        self.assertFalse(page.results.isVisible())
        self.assertEqual(list(page.slots), ["original", "comparison"])
        page.run.click()
        self.assertIn("原本", page.status.text())
        for side, slot in page.slots.items():
            slot.picker.dropped.emit(str(self.paths[side]))
            self.assertEqual(slot.picker.filename, self.paths[side].name)
        page.input.setText("问题一")
        with self.save_path(self.output), patch.object(bench, "LlamaCppBackend", side_effect=[self.a, self.b]):
            page.run.click()
            self.assertTrue(page.stop.isVisible())
            self.wait(page)
        self.assertEqual(page.results.currentIndex(), 1)
        self.assertTrue(page.results.isVisible())
        self.assertEqual([text.toPlainText() for _, text in page.results.answers.values()], ["原本回答", "对比回答"])
        self.assertFalse(page.composer.isVisible())
        page.new.click()
        self.assertFalse(page.results.isVisible())
        self.assertEqual(page.input.text(), "问题一")
        self.assertEqual(page.slots["original"].path.text(), str(self.paths["original"]))
        self.assertTrue(page.run.isEnabled())

    def test_dataset_chart_export_and_return_to_prompt(self):
        page = self.create()
        for side, slot in page.slots.items():
            slot.path.setText(str(self.paths[side]))
        page.input.setText("暂存的问题")
        dataset = self.folder / "input.jsonl"
        dataset.write_text("\n".join(json.dumps(q) for q in self.questions), encoding="utf-8")
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(dataset), "")):
            page.choose_set.click()
        self.assertTrue(page.input.isReadOnly())
        with self.save_path(self.output), patch.object(bench, "LlamaCppBackend", side_effect=[self.a, self.b]):
            page.run.click()
            self.wait(page)
        self.assertEqual(page.results.currentIndex(), 0)
        self.assertEqual(page.results.questions.count(), 2)
        self.assertEqual(page.results.table.horizontalHeaderItem(2).text(), "对比")
        if page.results.figure is not None:
            page.results.mode.setCurrentIndex(1)
            chart = self.folder / "test.png"
            with self.save_path(chart):
                page.results.export.click()
            self.assertTrue(chart.read_bytes().startswith(b"\x89PNG"))
        page.new.click()
        page.choose_set.click()
        self.assertEqual(page.input.text(), "暂存的问题")
        self.assertFalse(page.input.isReadOnly())

    def test_order_independent_answers_and_partial_report(self):
        page = self.create()
        a = {"side": "original", "summary": {}, "samples": [{"question_id": "b", "answer": "A2"},
                                                             {"question_id": "a", "answer": "A1"}]}
        b = {"side": "comparison", "summary": {}, "samples": [{"question_id": "a", "answer": "B1"}]}
        self.output.write_text(json.dumps({"runs": [b, a]}), encoding="utf-8")
        page.read_file(self.output)
        self.assertEqual(page.selected, {"original": 1, "comparison": 0})
        for qid, expected in [("a", ("A1", "B1")), ("b", ("A2", ""))]:
            selector = page.results.questions
            selector.setCurrentIndex(selector.findData(qid))
            for side, text in zip(bench.SIDES, expected):
                self.assertEqual(page.results.answers[side][1].toPlainText(), text)
        self.output.write_text(json.dumps({"runs": [b], "status": "cancelled"}), encoding="utf-8")
        page.read_file(self.output)
        self.assertEqual(page.slots["original"].hint.text(), "未运行")
        self.assertEqual(page.results.answers["original"][1].toPlainText(), "")
        self.assertIn("已停止", page.status.text())

    def test_legacy_records_pick_and_swap_only_two(self):
        page = self.create()
        runs = [{"quant": name, "mode": mode, "summary": {"samples": 1, "first_output_s": i}}
                for i, (name, mode) in enumerate([("Q2_K", "deep"), ("Q4_K_M", "deep"),
                                                  ("Q4_K_M", "hybrid"), ("Q4_K_M", "vector"),
                                                  ("Q8_0", "deep")])]
        self.output.write_text(json.dumps({"runs": runs}), encoding="utf-8")
        page.read_file(self.output)
        self.assertEqual(page.selected, {"original": 0, "comparison": 4})
        page.slots["comparison"].legacy.activated.emit(1)
        page.slots["original"].legacy.activated.emit(1)
        self.assertEqual(page.selected, {"original": 1, "comparison": 0})
        self.assertEqual(page.results.table.columnCount(), 3)  # Metric and two model values.
        self.assertEqual(page.results.table.item(0, 1).text(), "1.00 s")
        self.output.write_text('{"runs": [null]}', encoding="utf-8")
        page.read_file(self.output)
        self.assertIn("无法读取", page.status.text())
        self.assertEqual(page.selected, {"original": 1, "comparison": 0})

    def test_same_model_refs_review_save_and_reset(self):
        self.add_document()
        page = self.create(ComparePage)
        query = self.questions[0]["question"]
        page.input.setText(query)
        page.run.click()
        self.wait(page)
        self.assertEqual(page.results["direct"][1].toPlainText(), "工作台")
        self.assertIn("14:00", page.results["rag"][1].toPlainText())
        self.assertTrue(page.sources_button.isEnabled())
        self.assertEqual(page.references.count(), 1)
        page.references.setCurrentRow(0)
        page.review["rag"]["correct"].setCurrentIndex(1)
        page.input.setText("第二道问题")
        with self.save_path(self.output):
            page.save.click()
        saved = self.report()
        self.assertEqual(saved["question"], query)
        self.assertEqual(set(saved["results"]), {"direct", "rag"})
        self.assertEqual(saved["results"]["rag"]["review"]["correct"], "是")
        self.assertEqual(saved["results"]["direct"]["side"], "original")
        self.assertIn("1", saved["results"]["rag"]["citations"])
        page.run.click()
        self.assertFalse(page.save.isEnabled())
        self.assertFalse(page.sources_button.isEnabled())
        self.assertEqual(page.review["rag"]["correct"].currentIndex(), 0)
        self.wait(page)
