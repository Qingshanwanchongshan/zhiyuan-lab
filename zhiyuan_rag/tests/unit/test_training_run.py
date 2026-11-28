"""Regression coverage for training events that include a saved path."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

import psutil

from zhiyuan_rag.optimizer.training_run import event, stop_process_tree


class TrainingRunTests(unittest.TestCase):
    def test_stops_worker_when_windows_cannot_enumerate_processes(self):
        process = Mock(pid=123, poll=Mock(return_value=None))
        process_api = Mock(spec=psutil)
        process_api.Error = psutil.Error
        process_api.Process.return_value.children.side_effect = OSError(1455, "Page file too small")

        stop_process_tree(process, process_api)

        process.kill.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=4)

    def test_saved_artifact_path_is_logged_as_event_data(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            log_file = root / "trainer-events.jsonl"
            checkpoint = root / "checkpoints" / "step-000050"
            candidate = root / ".adapter.partial"

            event(log_file, "checkpoint_saved", step=50, path=str(checkpoint))
            event(log_file, "candidate_saved", step=500, path=str(candidate))

            records = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(
                [(record["event"], record["step"], record["path"]) for record in records],
                [("checkpoint_saved", 50, str(checkpoint)), ("candidate_saved", 500, str(candidate))],
            )
