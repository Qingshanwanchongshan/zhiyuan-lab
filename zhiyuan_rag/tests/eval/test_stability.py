"""稳定性压测的短时自测：不跑 30 分钟，用注入时钟验证报告与判据。"""

import unittest

from zhiyuan_rag.infra.telemetry import RSSMonitor
from zhiyuan_rag.optimizer.stability import run_stability


class FakeClock:
    """每次读取推进固定秒数，让压测瞬间结束。"""

    def __init__(self, step=10.0):
        self.value = 0.0
        self.step = step

    def __call__(self):
        current = self.value
        self.value += self.step
        return current


def fake_ask(question):
    def ask():
        yield {"type": "delta", "text": "答案"}
        yield {"type": "done", "status": "ok", "text": "答案", "citations": {"1": object()}}

    return ask


class StabilityTest(unittest.TestCase):
    def test_short_run_produces_report(self):
        megabyte = 1024 * 1024
        values = iter(range(100, 200))
        monitor = RSSMonitor(
            interval=0.02, threshold_mb_per_min=0.5, min_samples=2, min_span_seconds=0,
            sampler=lambda: next(values, 200) * megabyte, clock=FakeClock(step=1.0),
        )
        report = run_stability(
            fake_ask, ["问题一", "问题二"], minutes=0.1, interval=0.0,
            monitor=monitor, clock=FakeClock(step=1.0), sleep=lambda seconds: None,
        )
        self.assertGreater(report["turns"], 0)
        self.assertEqual(report["failures"], 0)
        self.assertIn("ok", report["status"])
        self.assertIn("latency_ms", report)
        self.assertTrue(report["leak"])
        self.assertIn("疑似内存泄漏", report["verdict"])
        self.assertIn("memory", report)

    def test_failures_are_counted(self):
        def broken(question):
            def ask():
                raise RuntimeError("模型崩溃")
                yield  # pragma: no cover

            return ask

        monitor = RSSMonitor(threshold_mb_per_min=0.5, min_samples=1, min_span_seconds=0)
        report = run_stability(
            broken, ["q"], minutes=0.05, interval=0.0, monitor=monitor,
            clock=FakeClock(step=1.0), sleep=lambda seconds: None,
        )
        self.assertGreater(report["failures"], 0)
        self.assertIn("失败", report["verdict"])


if __name__ == "__main__":
    unittest.main()
