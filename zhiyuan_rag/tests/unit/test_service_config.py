"""配置注入问答服务的单测：参数确实生效，而不是只读进字典。"""

import json
import unittest

from zhiyuan_rag.infra.config import ConfigManager
from zhiyuan_rag.services.qa_service import QuestionService

from .._util import temp_dir


class RecordingBackend:
    def __init__(self):
        self.kwargs = None
        self.calls = 0

    def chat(self, messages, **kwargs):
        self.calls += 1
        self.kwargs = kwargs
        yield "报名截止日期为12月6日。[1]"


class ServiceConfigTest(unittest.TestCase):
    def test_config_drives_service_parameters(self):
        with temp_dir("service_config") as directory:
            config_path = directory / "config.json"
            config_path.write_text(json.dumps({
                "retrieval": {"top_k": 3, "rrf_k": 40},
                "context": {"budget": 1200, "history_turns": 2},
                "generation": {"temperature": 0.7, "max_tokens": 128},
                "verification": {"overlap": 0.4, "similarity": 0.5},
            }), encoding="utf-8")
            manager = ConfigManager(user_path=config_path, env={})
            backend = RecordingBackend()
            service = QuestionService(
                backend=backend, workspace_path=directory / "workspace.sqlite3",
                runtime_config=manager.snapshot,
            )
            self.assertEqual(service.budget, 1200)
            self.assertEqual(service.setting("retrieval.top_k"), 3)
            self.assertAlmostEqual(service.verifier.overlap, 0.4)
            self.assertAlmostEqual(service.verifier.similarity, 0.5)

            document = directory / "notice.md"
            document.write_text("# 通知\n\n报名截止日期为12月6日。", encoding="utf-8")
            service.add_document(document)
            events = list(service.events("cfg", "报名截止日期是哪天？"))
            self.assertEqual(events[-1]["status"], "ok")
            self.assertEqual(backend.kwargs.get("temperature"), 0.7)
            self.assertEqual(backend.kwargs.get("max_tokens"), 128)

    def test_config_without_runtime_keeps_constructor_defaults(self):
        service = QuestionService()
        self.assertEqual(service.budget, 2600)
        self.assertEqual(service.setting("retrieval.top_k", 8), 8)
        self.assertIsNone(service.confidence)


if __name__ == "__main__":
    unittest.main()
