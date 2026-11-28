"""可观测性单测：contextvars、耗时埋点、RSS 斜率与问答日志字段。"""

import logging
import time
import unittest

from zhiyuan_rag.infra import telemetry
from zhiyuan_rag.infra.config import ConfigManager
from zhiyuan_rag.infra.telemetry import (
    Metrics, ObservedService, RSSMonitor, bind, context_fields, fit_slope, instrument, span, trace,
)

from .._util import temp_dir


class SlopeTest(unittest.TestCase):
    def test_exact_linear_slope(self):
        megabyte = 1024 * 1024
        points = [(0, 100 * megabyte), (60, 101 * megabyte), (120, 102 * megabyte)]
        slope, _intercept, r2 = fit_slope(points)
        self.assertAlmostEqual(slope, megabyte / 60, places=3)
        self.assertAlmostEqual(r2, 1.0, places=6)

    def test_insufficient_points(self):
        self.assertEqual(fit_slope([(0, 1)]), (0.0, 0.0, 0.0))
        self.assertEqual(fit_slope([]), (0.0, 0.0, 0.0))


class MonitorTest(unittest.TestCase):
    def test_leak_detected(self):
        monitor = RSSMonitor(threshold_mb_per_min=0.5, min_samples=5, min_span_seconds=60)
        megabyte = 1024 * 1024
        for minute in range(6):
            monitor.record((100 + minute) * megabyte, at=float(minute * 60))
        report = monitor.report()
        self.assertTrue(report.leak)
        self.assertAlmostEqual(report.slope_mb_per_min, 1.0, places=2)
        self.assertEqual(report.samples, 6)

    def test_stable_memory_is_not_a_leak(self):
        monitor = RSSMonitor(threshold_mb_per_min=0.5, min_samples=5, min_span_seconds=60)
        megabyte = 1024 * 1024
        for minute in range(6):
            monitor.record(100 * megabyte + (minute % 2) * 64 * 1024, at=float(minute * 60))
        report = monitor.report()
        self.assertFalse(report.leak)
        self.assertIn("低于阈值", report.reason)

    def test_not_enough_samples_gives_unknown(self):
        monitor = RSSMonitor(threshold_mb_per_min=0.5, min_samples=5, min_span_seconds=60)
        monitor.record(100 * 1024 * 1024, at=0.0)
        monitor.record(101 * 1024 * 1024, at=10.0)
        report = monitor.report()
        self.assertIsNone(report.leak)
        self.assertIn("样本不足", report.reason)

    def test_noisy_growth_is_not_conclusive(self):
        monitor = RSSMonitor(threshold_mb_per_min=0.5, min_samples=5, min_span_seconds=60)
        megabyte = 1024 * 1024
        values = [100, 400, 101, 399, 102, 398]
        for index, value in enumerate(values):
            monitor.record(value * megabyte, at=float(index * 60))
        report = monitor.report()
        self.assertNotEqual(report.leak, True)

    def test_background_monitor_collects(self):
        monitor = RSSMonitor(interval=0.05, min_samples=2, min_span_seconds=0.0)
        monitor.start()
        time.sleep(0.3)
        report = monitor.stop()
        self.assertGreaterEqual(report.samples, 2)
        self.assertGreater(report.peak_mb, 0)


class ContextTest(unittest.TestCase):
    def test_bind_and_restore(self):
        self.assertEqual(context_fields(), {})
        with bind(request_id="r-1", session_id="s-1", stage="generate", attempt=1):
            self.assertEqual(context_fields(), {
                "request_id": "r-1", "session_id": "s-1", "stage": "generate", "attempt": 1,
            })
        self.assertEqual(context_fields(), {})

    def test_span_and_trace_record_duration(self):
        with self.assertLogs("zhiyuan.test", level="DEBUG") as captured:
            logger = logging.getLogger("zhiyuan.test")

            @trace("unit.sync", logger=logger)
            def add(a, b):
                return a + b

            @trace("unit.generator", logger=logger)
            def stream():
                yield 1
                yield 2

            self.assertEqual(add(1, 2), 3)
            self.assertEqual(list(stream()), [1, 2])
            with span("unit.span", logger=logger) as timer:
                timer.set(note="ok")
                timer.mark("mid")
            self.assertIn("unit.sync", captured.output[0])
            self.assertTrue(any("unit.span" in line for line in captured.output))

    def test_trace_propagates_exception(self):
        @trace("unit.fail", logger=logging.getLogger("zhiyuan.test"))
        def explode():
            raise RuntimeError("boom")

        with self.assertLogs("zhiyuan.test", level="ERROR"):
            with self.assertRaises(RuntimeError):
                explode()


class MetricsTest(unittest.TestCase):
    def test_summary(self):
        metrics = Metrics()
        for value in (10, 20, 30, 40):
            metrics.observe("qa.total_ms", value)
        metrics.increment("qa.status.ok")
        summary = metrics.summary()
        self.assertEqual(summary["qa.total_ms"]["count"], 4)
        self.assertEqual(summary["qa.total_ms"]["mean"], 25.0)
        self.assertEqual(summary["count.qa.status.ok"], 1.0)


class FakeService:
    def __init__(self, runtime_config=None):
        self.runtime_config = runtime_config
        self.store = type("Store", (), {"documents": {}})()

    def events(self, request_id, query, cancelled=None, **options):
        yield {"request_id": request_id, "type": "stage", "stage": "rrf", "status": "complete",
               "items": [{"chunk_id": "c-1"}, {"chunk_id": "c-2"}]}
        yield {"request_id": request_id, "type": "delta", "text": "答案"}
        yield {"request_id": request_id, "type": "budget", "tokens": 120, "limit": 2048}
        yield {"request_id": request_id, "type": "done", "status": "ok", "text": "答案",
               "citations": {"1": object()}}


class ObservedServiceTest(unittest.TestCase):
    def test_events_are_logged_with_business_fields(self):
        with temp_dir("observed") as directory:
            snapshot = ConfigManager(user_path=directory / "config.json", env={}).snapshot
            service = FakeService(snapshot)
            with self.assertLogs("zhiyuan.qa", level="INFO") as captured:
                events = list(instrument(service).events("r-9", "报名截止日期？", history=[]))
            self.assertEqual(events[-1]["status"], "ok")
            record = captured.records[-1]
            fields = record.fields
            self.assertEqual(fields["request_id"], "r-9")
            self.assertEqual(fields["top_k"], 8)
            self.assertEqual(fields["hit_ids"], ["c-1", "c-2"])
            self.assertEqual(fields["status"], "ok")
            self.assertEqual(fields["citations"], 1)
            self.assertEqual(fields["tokens_in"], 120)
            self.assertGreaterEqual(fields["total_ms"], 0)
            self.assertIsNotNone(fields["first_token_ms"])

    def test_instrument_is_idempotent(self):
        service = FakeService(None)
        wrapped = instrument(service)
        self.assertIs(wrapped, instrument(wrapped))
        self.assertIs(wrapped.store, service.store)


if __name__ == "__main__":
    unittest.main()
