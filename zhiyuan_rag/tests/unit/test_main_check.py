"""启动自检的端到端单测：``--check`` 不依赖 Qt，输出可解析的 JSON。"""

import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

from .._util import temp_dir

PROJECT_ROOT = Path(__file__).resolve().parents[3]


class StartupCheckTest(unittest.TestCase):
    def _run(self, *arguments, cwd=None):
        environment = dict(os.environ)
        environment["PYTHONPATH"] = str(PROJECT_ROOT)
        environment["PYTHONIOENCODING"] = "utf-8"
        return subprocess.run(
            [sys.executable, "-m", "zhiyuan_rag.main", *arguments],
            cwd=str(cwd or PROJECT_ROOT), env=environment,
            capture_output=True, text=True, encoding="utf-8", timeout=120,
        )

    def test_check_outputs_json(self):
        with temp_dir("check") as directory:
            completed = self._run("--check", "--data-dir", str(directory))
            self.assertEqual(completed.returncode, 0, completed.stderr)
            payload = json.loads(completed.stdout)
            self.assertIn("python", payload)
            self.assertEqual(payload["data_dir"], str(directory.resolve()))
            self.assertTrue(payload["writable"])
            self.assertIn("config", payload)
            self.assertIn("log", payload)
            self.assertIn("model", payload)
            self.assertTrue(payload["ok"])

    def test_version_short_circuits(self):
        completed = self._run("--version")
        self.assertEqual(completed.returncode, 0)
        self.assertIn("知源", completed.stdout)

    def test_corrupt_config_still_starts_check(self):
        with temp_dir("check_bad_config") as directory:
            config = directory / "config.json"
            config.write_text("{broken", encoding="utf-8")
            completed = self._run("--check", "--data-dir", str(directory))
            self.assertEqual(completed.returncode, 0, completed.stderr)
            payload = json.loads(completed.stdout)
            self.assertTrue(payload["config"]["issues"])
            self.assertEqual(payload["config"]["effective"]["retrieval"]["top_k"], 8)


if __name__ == "__main__":
    unittest.main()
