"""30 分钟稳定性压测：反复问答 + RSS 斜率判定 + 报告落盘。

成员 E 维护。用法::

    python -m zhiyuan_rag.optimizer.stability --minutes 30 --interval 5 \
        --documents notice.md --questions questions.jsonl --output stability.json

报告字段：轮次、成功/失败、端到端耗时分位、峰值内存、RSS 斜率与 ``leak`` 结论。
压测只读现有知识库；题集缺省时使用内置短问题。
"""

from __future__ import annotations

from argparse import ArgumentParser
from datetime import datetime
import json
import logging
from pathlib import Path
import time
from typing import Callable, Iterable

from ..infra.telemetry import Metrics, RSSMonitor

LOGGER = logging.getLogger("zhiyuan.stability")
DEFAULT_QUESTIONS = (
    "这份资料主要讲了什么？",
    "报名截止日期是哪天？",
    "有哪些注意事项？",
    "文档中提到的费用是多少？",
)


def _load_questions(path) -> list[str]:
    if not path:
        return list(DEFAULT_QUESTIONS)
    questions = []
    with Path(path).open("r", encoding="utf-8-sig") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                payload = {"question": line}
            question = payload.get("question") or payload.get("q")
            if question:
                questions.append(str(question))
    if not questions:
        raise ValueError(f"题集为空：{path}")
    return questions


def _drain(ask: Callable[[str], Iterable[dict]]) -> dict:
    """消费一次问答事件流，返回状态与引用数。"""
    status = "unknown"
    citations = 0
    text = []
    for event in ask():
        kind = event.get("type")
        if kind == "delta":
            text.append(event.get("text") or "")
        elif kind == "done":
            status = event.get("status", "ok")
            citations = len(event.get("citations") or {})
        elif kind == "error":
            status = "error"
    return {"status": status, "citations": citations, "chars": len("".join(text))}


def run_stability(ask_factory: Callable[[str], Callable[[], Iterable[dict]]], questions,
                  *, minutes: float = 30.0, interval: float = 5.0,
                  monitor: RSSMonitor | None = None, clock=time.monotonic,
                  sleep=time.sleep, progress: Callable[[dict], None] | None = None) -> dict:
    """按墙钟时间循环提问，返回可 JSON 序列化的报告。

    ``ask_factory(question)`` 返回一个无参函数，调用后得到事件迭代器，便于测试替换。
    """
    questions = list(questions) or list(DEFAULT_QUESTIONS)
    monitor = monitor or RSSMonitor(interval=max(0.1, interval / 5))
    started_monitor = not monitor.running
    if started_monitor:
        monitor.start()
    duration = max(0.0, float(minutes) * 60)
    started_at = datetime.now().astimezone()
    started = clock()
    deadline = started + duration
    metrics = Metrics()
    turns = 0
    failures = 0
    statuses: dict[str, int] = {}
    next_question = 0
    try:
        monitor.sample()
        while clock() < deadline:
            question = questions[next_question % len(questions)]
            next_question += 1
            begin = clock()
            try:
                result = _drain(ask_factory(question))
            except Exception as exc:  # 单次失败不能中断压测
                LOGGER.exception("第 %s 轮问答失败", turns + 1)
                result = {"status": "error", "citations": 0, "chars": 0}
                failures += 1
                result["error"] = str(exc)
            elapsed_ms = (clock() - begin) * 1000
            turns += 1
            statuses[result["status"]] = statuses.get(result["status"], 0) + 1
            if result["status"] == "error":
                failures += 1
            metrics.observe("qa.total_ms", elapsed_ms)
            metrics.increment(f"qa.status.{result['status']}")
            monitor.sample()
            if progress is not None:
                progress({"turn": turns, "status": result["status"], "elapsed_ms": round(elapsed_ms, 1)})
            remaining = deadline - clock()
            if remaining <= 0:
                break
            sleep(min(interval, remaining))
    finally:
        monitor.sample()
        report = monitor.stop() if started_monitor else monitor.report()
    summary = {
        "started": started_at.isoformat(timespec="seconds"),
        "duration_seconds": round(clock() - started, 2),
        "turns": turns,
        "failures": failures,
        "status": statuses,
        "latency_ms": metrics.summary().get("qa.total_ms", {}),
        "memory": report.as_dict(),
        "leak": report.leak,
        "verdict": _verdict(report, turns, failures),
    }
    return summary


def _verdict(report, turns: int, failures: int) -> str:
    if turns == 0:
        return "未执行任何问答，请检查题集与服务"
    if failures:
        return f"存在 {failures} 次失败，需排查日志"
    if report.leak is True:
        return "疑似内存泄漏：" + report.reason
    if report.leak is None:
        return "内存结论未知：" + report.reason
    return "通过：" + report.reason


def _build_service(args):
    """按命令行参数装配最小服务；默认无模型时用原文摘录模式。"""
    from ..core.embedder import create_embedder
    from ..core.fts_index import FTS5Index
    from ..core.local_backend import LlamaCppBackend
    from ..infra.config import ConfigManager
    from ..services.qa_service import QuestionService

    manager = ConfigManager(user_path=args.config, overrides=(
        {"model.path": args.model} if args.model else {}
    ))
    snapshot = manager.snapshot
    embedder = None
    if args.embedding_model and args.vocab:
        embedder = create_embedder("onnx", model_path=args.embedding_model, vocab_path=args.vocab)
    backend = LlamaCppBackend(args.model) if args.model else None
    keyword = FTS5Index() if args.keyword == "fts5" else None
    workspace = Path(args.workspace).expanduser() if args.workspace else None
    service = QuestionService(
        embedder=embedder, backend=backend, keyword_index=keyword,
        workspace_path=workspace, runtime_config=snapshot,
    )
    return service


def main(argv=None) -> int:
    parser = ArgumentParser(description="知源稳定性压测")
    parser.add_argument("--minutes", type=float, default=30.0, help="压测时长（分钟），默认 30")
    parser.add_argument("--interval", type=float, default=5.0, help="两轮之间的间隔秒数")
    parser.add_argument("--documents", nargs="*", default=[], help="先导入这些文档")
    parser.add_argument("--questions", help="UTF-8 JSONL 题集，每行含 question")
    parser.add_argument("--workspace", help="独立工作区数据库，避免污染正式知识库")
    parser.add_argument("--config", help="用户配置文件")
    parser.add_argument("--model", help="本地 GGUF（可选）")
    parser.add_argument("--embedding-model", help="BGE ONNX（可选）")
    parser.add_argument("--vocab", help="与 ONNX 配对的词表")
    parser.add_argument("--keyword", choices=["bm25", "fts5"], default="bm25")
    parser.add_argument("--output", type=Path, help="报告 JSON 路径")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args(argv)
    logging.basicConfig(level=getattr(logging, args.log_level.upper(), logging.INFO),
                        format="%(asctime)s %(levelname)s %(name)s | %(message)s")

    service = _build_service(args)
    for document in args.documents:
        result = service.add_document(document)
        LOGGER.info("导入 %s：%s", document, result.message)
    questions = _load_questions(args.questions)

    def ask_factory(question):
        def ask():
            return service.events("stability", question)
        return ask

    report = run_stability(
        ask_factory, questions, minutes=args.minutes, interval=args.interval,
        progress=lambda item: LOGGER.info("第 %(turn)s 轮 %(status)s %(elapsed_ms)s ms", item)
        if item["turn"] % 10 == 0 else None,
    )
    report["documents"] = [str(path) for path in args.documents]
    report["questions"] = len(questions)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        Path(args.output).write_text(text + "\n", encoding="utf-8")
        LOGGER.info("报告已写入 %s", args.output)
    print(text)
    return 0 if report["leak"] is not True and not report["failures"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
