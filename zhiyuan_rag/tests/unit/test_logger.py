"""日志层单测：双通道、JSON 字段、脱敏、轮转、审计与异常钩子。"""

import json
import logging
import unittest

from zhiyuan_rag.infra import logger as logmod
from zhiyuan_rag.infra.telemetry import bind

from .._util import temp_dir


class Settings(dict):
    """模拟 ConfigSnapshot 的 ``get('a.b', default)``。"""

    def get(self, dotted, default=None):
        node = self
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node


class LoggingTest(unittest.TestCase):
    def tearDown(self):
        logging.shutdown()

    def test_dual_channels_and_context(self):
        with temp_dir("log_dual") as directory:
            paths = logmod.setup_logging({"log.level": "INFO"}, log_dir=directory, force=True)
            with bind(request_id="r-1", session_id="s-2", stage="retrieve"):
                logging.getLogger("zhiyuan.test").info(
                    "检索完成", extra={"fields": {"top_k": 8, "hit_ids": [3, 7]}},
                )
            text = (directory / "app.log").read_text(encoding="utf-8")
            self.assertIn("检索完成", text)
            self.assertIn("r-1", text)
            payload = json.loads((directory / "app.jsonl").read_text(encoding="utf-8").strip().splitlines()[-1])
            self.assertEqual(payload["level"], "INFO")
            self.assertEqual(payload["request_id"], "r-1")
            self.assertEqual(payload["session_id"], "s-2")
            self.assertEqual(payload["stage"], "retrieve")
            self.assertEqual(payload["fields"]["top_k"], 8)
            self.assertEqual(payload["fields"]["hit_ids"], [3, 7])
            self.assertTrue(logmod.configured())
            self.assertEqual(logmod.current_paths(), paths)

    def test_sensitive_values_are_redacted(self):
        with temp_dir("log_redact") as directory:
            logmod.setup_logging({"log.level": "DEBUG"}, log_dir=directory, force=True)
            logging.getLogger("zhiyuan.test").info(
                "登录 password=hunter2 token=abc123 手机 13812345678 邮箱 alice@example.com",
                extra={"fields": {"password": "hunter2", "api_key": "sk-secret-value"}},
            )
            text = (directory / "app.log").read_text(encoding="utf-8")
            payload = json.loads((directory / "app.jsonl").read_text(encoding="utf-8").strip().splitlines()[-1])
            for secret in ("hunter2", "abc123", "13812345678", "alice@example.com", "sk-secret-value"):
                self.assertNotIn(secret, text)
                self.assertNotIn(secret, json.dumps(payload, ensure_ascii=False))
            self.assertEqual(payload["fields"]["password"], "***")
            self.assertIn("138****5678", text)

    def test_audit_has_fixed_fields_and_sink(self):
        with temp_dir("log_audit") as directory:
            logmod.setup_logging({"log.level": "INFO"}, log_dir=directory, force=True)
            sinks = []
            logmod.register_audit_sink(lambda action, result, detail: sinks.append((action, result, detail)))
            payload = logmod.audit(
                "删除文档", actor="u-1", target="doc-9", result="denied",
                detail="password=abc 无权操作", extra={"ip": "10.0.0.9", "token": "t-1"},
            )
            self.assertEqual(payload["actor"], "u-1")
            self.assertEqual(payload["action"], "删除文档")
            self.assertEqual(payload["result"], "denied")
            self.assertEqual(payload["target"], "doc-9")
            self.assertEqual(payload["token"], "***")
            for key in ("ts", "machine", "app_version"):
                self.assertIn(key, payload)
            self.assertEqual(sinks[-1][:2], ("删除文档", "denied"))
            rows = logmod.query_audit()
            self.assertEqual(rows[0]["action"], "删除文档")
            self.assertNotIn("abc", rows[0]["detail"])

    def test_rotation_creates_backup(self):
        with temp_dir("log_rotate") as directory:
            settings = Settings({
                "log": {"level": "INFO", "max_bytes": 1048576, "keep_files": 2, "audit_days": 7},
            })
            logmod.setup_logging(settings, log_dir=directory, force=True)
            logger = logging.getLogger("zhiyuan.rotate")
            chunk = "x" * 4096
            for _ in range(300):
                logger.info(chunk)
            self.assertTrue((directory / "app.log.1").exists())
            self.assertLessEqual(len(list(directory.glob("app.log.*"))), 2)

    def test_repeated_setup_does_not_duplicate_handlers(self):
        with temp_dir("log_repeat") as directory:
            logmod.setup_logging({"log.level": "INFO"}, log_dir=directory, force=True)
            first = len(logging.getLogger().handlers)
            logmod.setup_logging({"log.level": "DEBUG"}, log_dir=directory, force=True)
            second = len(logging.getLogger().handlers)
            self.assertEqual(first, second)
            self.assertEqual(logging.getLogger().level, logging.DEBUG)

    def test_invalid_level_falls_back(self):
        with temp_dir("log_level") as directory:
            logmod.setup_logging({"log.level": "NOT-A-LEVEL"}, log_dir=directory, force=True)
            self.assertEqual(logging.getLogger().level, logging.INFO)

    def test_sanitize_helpers(self):
        self.assertEqual(logmod.sanitize_text("token=abc"), "token=***")
        self.assertEqual(logmod.sanitize_text("Bearer abcdefghijkl"), "Bearer ***")
        self.assertEqual(logmod.sanitize({"password": "x", "note": "ok"})["password"], "***")
        self.assertEqual(logmod.sanitize({"items": [{"secret": "x"}]})["items"][0]["secret"], "***")

    def test_install_exception_hooks_logs(self):
        import sys

        original = logmod.sys.excepthook
        try:
            with temp_dir("log_hook") as directory:
                logmod.setup_logging({"log.level": "INFO"}, log_dir=directory, force=True)
                logmod.install_exception_hooks(None)
                try:
                    raise ValueError("boom")
                except ValueError:
                    exc_info = sys.exc_info()
                logmod.sys.excepthook(*exc_info)
                text = (directory / "app.log").read_text(encoding="utf-8")
                self.assertIn("未捕获异常", text)
                self.assertIn("boom", text)
        finally:
            logmod.sys.excepthook = original


if __name__ == "__main__":
    unittest.main()
