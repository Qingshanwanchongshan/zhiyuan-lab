"""路径与资源探测单测：双路径解析、便携模式、模型候选与自检报告。"""

import os
import sys
import unittest
from unittest import mock

from zhiyuan_rag.infra import resource

from .._util import temp_dir


class PathTest(unittest.TestCase):
    def test_source_mode_paths(self):
        self.assertFalse(resource.is_frozen())
        self.assertEqual(resource.bundle_dir(), resource.executable_dir())
        self.assertTrue(resource.bundle_dir().name == "zhiyuan_rag")
        self.assertTrue(resource.resource_path("config", "default_config.json").is_file())

    def test_frozen_mode_uses_meipass(self):
        with temp_dir("resource_frozen") as directory:
            meipass = directory / "meipass"
            exe_dir = directory / "app"
            meipass.mkdir()
            exe_dir.mkdir()
            with mock.patch.object(sys, "frozen", True, create=True), \
                    mock.patch.object(sys, "_MEIPASS", str(meipass), create=True), \
                    mock.patch.object(sys, "executable", str(exe_dir / "zhiyuan.exe")):
                self.assertTrue(resource.is_frozen())
                self.assertEqual(resource.bundle_dir(), meipass)
                self.assertEqual(resource.executable_dir(), exe_dir)

    def test_data_dir_env_override(self):
        with temp_dir("resource_data") as directory:
            with mock.patch.dict(os.environ, {"ZHIYUAN_DATA_DIR": str(directory)}):
                self.assertEqual(resource.app_data_dir(), directory.resolve())

    def test_portable_flag_and_env(self):
        with temp_dir("resource_portable") as directory:
            (directory / "portable.flag").write_text("", encoding="utf-8")
            with mock.patch.dict(os.environ, {}, clear=True), \
                    mock.patch.object(resource, "executable_dir", return_value=directory), \
                    mock.patch.object(resource, "bundle_dir", return_value=directory):
                self.assertTrue(resource.portable_requested())
                with mock.patch.dict(os.environ, {"ZHIYUAN_PORTABLE": "0"}):
                    self.assertFalse(resource.portable_requested())

    def test_logs_dir_creates_directory(self):
        with temp_dir("resource_logs") as directory:
            target = resource.logs_dir(directory / "nested")
            self.assertTrue(target.is_dir())


class ModelResolutionTest(unittest.TestCase):
    def test_explicit_file_is_found(self):
        with temp_dir("model_explicit") as directory:
            model = directory / "model.gguf"
            model.write_bytes(b"gguf" * 10)
            resolution = resource.resolve_model(str(model))
            self.assertTrue(resolution.found)
            self.assertEqual(resolution.path, model.resolve())
            self.assertGreater(resolution.size_bytes, 0)

    def test_empty_file_is_rejected(self):
        with temp_dir("model_empty") as directory:
            model = directory / "model.gguf"
            model.write_bytes(b"")
            resolution = resource.resolve_model(str(model))
            self.assertFalse(resolution.found)
            self.assertIn("不完整", resolution.reason)

    def test_relative_name_searches_candidates(self):
        with temp_dir("model_search") as directory:
            models = directory / "models"
            models.mkdir()
            target = models / "wanted.gguf"
            target.write_bytes(b"gguf")
            resolution = resource.resolve_model("wanted.gguf", search_dirs=[models])
            self.assertTrue(resolution.found)
            self.assertEqual(resolution.path, target.resolve())

    def test_missing_model_lists_other_gguf(self):
        with temp_dir("model_other") as directory:
            other = directory / "other.gguf"
            other.write_bytes(b"gguf")
            resolution = resource.resolve_model("missing.gguf", search_dirs=[directory])
            self.assertFalse(resolution.found)
            self.assertIn(other.resolve(), resolution.candidates)
            self.assertIn("发现", resolution.reason)

    def test_absolute_missing_path_reports_path(self):
        with temp_dir("model_abs") as directory:
            resolution = resource.resolve_model(str(directory / "none.gguf"))
            self.assertFalse(resolution.found)
            self.assertIn("不存在", resolution.reason)

    def test_no_model_configured(self):
        resolution = resource.resolve_model(None)
        self.assertFalse(resolution.found)
        self.assertIn("未配置", resolution.reason)


class EnvironmentReportTest(unittest.TestCase):
    def test_describe_environment(self):
        with temp_dir("report") as directory:
            with mock.patch.dict(os.environ, {"ZHIYUAN_DATA_DIR": str(directory)}):
                report = resource.describe_environment(
                    None, config_path=directory / "config.json",
                    workspace_path=directory / "workspace.sqlite3",
                ).as_dict()
            self.assertEqual(report["data_dir"], str(directory.resolve()))
            self.assertFalse(report["frozen"])
            self.assertTrue(report["writable"])
            self.assertIn("python", report)
            self.assertIn("model", report)
            self.assertIsInstance(report["missing_packages"], list)


if __name__ == "__main__":
    unittest.main()
