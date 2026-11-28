"""配置层单测：默认值、三层合并、校验回退、原子热重载与坏文件隔离。"""

import json
import unittest

from zhiyuan_rag.infra.config import ConfigError, ConfigManager

from .._util import temp_dir


def make_manager(directory, **kwargs):
    return ConfigManager(user_path=directory / "config.json", env={}, **kwargs)


class ConfigDefaultsTest(unittest.TestCase):
    def test_defaults_load_without_issues(self):
        with temp_dir("config_default") as directory:
            manager = make_manager(directory)
            self.assertEqual(manager.get("retrieval.top_k"), 8)
            self.assertEqual(manager.get("context.budget"), 2048)
            self.assertEqual(manager.get("log.level"), "INFO")
            self.assertFalse(manager.snapshot.issues)
            self.assertEqual(manager.snapshot.origin("retrieval.top_k"), "default")
            self.assertFalse(manager.user_path.exists())

    def test_snapshot_is_immutable(self):
        with temp_dir("config_frozen") as directory:
            snapshot = make_manager(directory).snapshot
            with self.assertRaises(TypeError):
                snapshot.data["retrieval"]["top_k"] = 99
            with self.assertRaises(TypeError):
                snapshot.section("retrieval")["top_k"] = 99
            copied = snapshot.as_dict()
            copied["retrieval"]["top_k"] = 99
            self.assertEqual(snapshot.get("retrieval.top_k"), 8)

    def test_dotted_and_section_access(self):
        with temp_dir("config_access") as directory:
            manager = make_manager(directory)
            self.assertEqual(manager.get("model.context"), 4096)
            self.assertEqual(manager.get("missing.key", "fallback"), "fallback")
            self.assertEqual(manager.section("generation")["max_tokens"], 512)

    def test_restart_flags_follow_schema(self):
        with temp_dir("config_restart") as directory:
            manager = make_manager(directory)
            self.assertTrue(manager.restart_keys["retrieval.top_k"])
            self.assertFalse(manager.restart_keys["model.path"])
            self.assertFalse(manager.restart_keys["context.budget"])


class ConfigMergeTest(unittest.TestCase):
    def test_nested_merge_keeps_siblings(self):
        with temp_dir("config_merge") as directory:
            (directory / "config.json").write_text(
                json.dumps({"retrieval": {"top_k": 5}}), encoding="utf-8",
            )
            manager = make_manager(directory)
            self.assertEqual(manager.get("retrieval.top_k"), 5)
            self.assertEqual(manager.get("retrieval.rrf_k"), 60)
            self.assertEqual(manager.snapshot.origin("retrieval.top_k"), "user")

    def test_string_number_is_coerced(self):
        with temp_dir("config_coerce") as directory:
            (directory / "config.json").write_text(
                json.dumps({"retrieval": {"top_k": "6"}}), encoding="utf-8",
            )
            manager = make_manager(directory)
            self.assertEqual(manager.get("retrieval.top_k"), 6)
            self.assertTrue(any("自动转换" in str(issue) for issue in manager.snapshot.issues))

    def test_invalid_type_falls_back_to_default(self):
        with temp_dir("config_bad_type") as directory:
            (directory / "config.json").write_text(
                json.dumps({"generation": {"temperature": "abc"}}), encoding="utf-8",
            )
            manager = make_manager(directory)
            self.assertEqual(manager.get("generation.temperature"), 0.2)
            self.assertTrue(manager.snapshot.has_errors)
            self.assertTrue(any("已回退默认值" in str(issue) for issue in manager.snapshot.issues))

    def test_out_of_range_is_clamped(self):
        with temp_dir("config_clamp") as directory:
            (directory / "config.json").write_text(
                json.dumps({"generation": {"temperature": 3}, "retrieval": {"top_k": 99}}),
                encoding="utf-8",
            )
            manager = make_manager(directory)
            self.assertEqual(manager.get("generation.temperature"), 1.5)
            self.assertEqual(manager.get("retrieval.top_k"), 20)
            messages = [str(issue) for issue in manager.snapshot.issues]
            self.assertTrue(any("收敛" in message for message in messages))

    def test_invalid_enum_falls_back(self):
        with temp_dir("config_enum") as directory:
            (directory / "config.json").write_text(
                json.dumps({"log": {"level": "VERBOSE"}}), encoding="utf-8",
            )
            manager = make_manager(directory)
            self.assertEqual(manager.get("log.level"), "INFO")

    def test_unknown_key_is_dropped(self):
        with temp_dir("config_unknown") as directory:
            (directory / "config.json").write_text(
                json.dumps({"retrieval": {"nope": 1}}), encoding="utf-8",
            )
            manager = make_manager(directory)
            self.assertNotIn("nope", manager.section("retrieval"))
            self.assertTrue(any("未知配置项" in str(issue) for issue in manager.snapshot.issues))

    def test_environment_override(self):
        with temp_dir("config_env") as directory:
            manager = ConfigManager(
                user_path=directory / "config.json",
                env={"ZHIYUAN_RETRIEVAL_TOP_K": "7", "ZHIYUAN_LOG_LEVEL": "DEBUG"},
            )
            self.assertEqual(manager.get("retrieval.top_k"), 7)
            self.assertEqual(manager.get("log.level"), "DEBUG")
            self.assertEqual(manager.snapshot.origin("retrieval.top_k"), "environment")

    def test_invalid_environment_value_is_ignored(self):
        with temp_dir("config_env_bad") as directory:
            manager = ConfigManager(
                user_path=directory / "config.json",
                env={"ZHIYUAN_RETRIEVAL_TOP_K": "many"},
            )
            self.assertEqual(manager.get("retrieval.top_k"), 8)


class ConfigUpdateTest(unittest.TestCase):
    def test_update_persists_only_user_changes(self):
        with temp_dir("config_update") as directory:
            manager = make_manager(directory)
            change = manager.update({"retrieval.top_k": 6, "generation.temperature": 0.5})
            self.assertTrue(change.persisted)
            self.assertIn("retrieval.top_k", change.changed)
            self.assertFalse(change.needs_restart())
            stored = json.loads((directory / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(stored, {
                "retrieval": {"top_k": 6}, "generation": {"temperature": 0.5},
            })
            again = make_manager(directory)
            self.assertEqual(again.get("retrieval.top_k"), 6)
            self.assertEqual(again.get("context.budget"), 2048)

    def test_invalid_update_keeps_old_snapshot(self):
        with temp_dir("config_update_bad") as directory:
            manager = make_manager(directory)
            with self.assertRaises(ConfigError):
                manager.update({"retrieval.top_k": "abc"})
            self.assertEqual(manager.get("retrieval.top_k"), 8)
            self.assertFalse((directory / "config.json").exists())

    def test_restart_required_is_reported(self):
        with temp_dir("config_update_restart") as directory:
            manager = make_manager(directory)
            change = manager.update({"model.path": "models/other.gguf"})
            self.assertTrue(change.needs_restart())
            self.assertEqual(change.reload_required, ("model.path",))

    def test_subscribers_are_notified_and_failures_isolated(self):
        with temp_dir("config_subscribe") as directory:
            manager = make_manager(directory)
            received = []

            def broken(change):
                raise RuntimeError("订阅方异常")

            manager.subscribe(broken)
            manager.subscribe(received.append)
            manager.update({"retrieval.top_k": 4})
            self.assertEqual(len(received), 1)
            self.assertEqual(received[0].snapshot.get("retrieval.top_k"), 4)
            manager.unsubscribe(received.append)
            manager.update({"retrieval.top_k": 5})
            self.assertEqual(len(received), 1)

    def test_reset_restores_defaults_and_backs_up(self):
        with temp_dir("config_reset") as directory:
            manager = make_manager(directory)
            manager.update({"retrieval.top_k": 3})
            manager.reset()
            self.assertEqual(manager.get("retrieval.top_k"), 8)
            self.assertFalse((directory / "config.json").exists())
            backups = list(directory.glob("config.json.bak-*"))
            self.assertEqual(len(backups), 1)

    def test_reload_picks_up_external_edit(self):
        with temp_dir("config_reload") as directory:
            manager = make_manager(directory)
            manager.update({"retrieval.top_k": 6})
            payload = json.loads((directory / "config.json").read_text(encoding="utf-8"))
            payload["retrieval"]["rrf_k"] = 40
            (directory / "config.json").write_text(json.dumps(payload), encoding="utf-8")
            change = manager.reload()
            self.assertIn("retrieval.rrf_k", change.changed)
            self.assertEqual(manager.get("retrieval.rrf_k"), 40)

    def test_corrupt_file_is_quarantined(self):
        with temp_dir("config_corrupt") as directory:
            (directory / "config.json").write_text("{not json", encoding="utf-8")
            manager = make_manager(directory)
            self.assertEqual(manager.get("retrieval.top_k"), 8)
            self.assertTrue(manager.snapshot.has_errors)
            self.assertTrue(any("解析失败" in str(issue) for issue in manager.snapshot.issues))
            self.assertEqual(len(list(directory.glob("config.json.bad-*"))), 1)
            self.assertFalse((directory / "config.json").exists())

    def test_export_writes_full_config(self):
        with temp_dir("config_export") as directory:
            manager = make_manager(directory)
            target = manager.export(directory / "full.json")
            payload = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(payload["retrieval"]["top_k"], 8)
            self.assertIn("monitor", payload)


if __name__ == "__main__":
    unittest.main()
