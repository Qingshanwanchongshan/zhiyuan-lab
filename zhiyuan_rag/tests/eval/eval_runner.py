"""检索效果评测：Recall@k、MRR 与延迟分位，输出逐题 JSONL + 汇总 JSON。

成员 E 维护。评测与单测分家：单测断言确定性不变量，评测用固定小语料跑统计指标。

用法::

    python -m zhiyuan_rag.tests.eval.eval_runner --documents notice.md \
        --questions questions.jsonl --output eval.json
"""

from __future__ import annotations

from argparse import ArgumentParser
from datetime import datetime
import json
from pathlib import Path
import time

DEFAULT_THRESHOLD = 0.6


def load_questions(path) -> list[dict]:
    entries = []
    with Path(path).open("r", encoding="utf-8-sig") as handle:
        for number, line in enumerate(handle, 1):
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"第 {number} 行不是合法 JSON：{exc}") from exc
            if not item.get("question"):
                raise ValueError(f"第 {number} 行缺少 question")
            item.setdefault("id", f"q{number}")
            item.setdefault("answerable", True)
            item.setdefault("answers", [])
            item.setdefault("evidence", [])
            entries.append(item)
    if not entries:
        raise ValueError(f"题集为空：{path}")
    return entries


def _matches(text: str, phrases) -> bool:
    folded = text.casefold()
    return any(str(phrase).casefold() in folded for phrase in phrases if phrase)


def evaluate(service, questions, *, k: int = 5, progress=None) -> tuple[list[dict], dict]:
    """逐题检索并计算指标；``answers`` 用于命中判定，``evidence`` 用于引用召回。"""
    rows = []
    latencies = []
    hits = 0
    answerable = 0
    reciprocal = 0.0
    evidence_hits = 0
    evidence_total = 0
    for entry in questions:
        started = time.perf_counter()
        ranked = service.retrieve(entry["question"], refresh=False)[0]
        latency = (time.perf_counter() - started) * 1000
        latencies.append(latency)
        chunks = service._chunks()
        top = [chunks[hit.chunk_id].text for hit in ranked[:k]]
        joined = "\n".join(top)
        rank = None
        phrases = entry.get("answers") or []
        if phrases:
            answerable += 1
            for position, text in enumerate(top, 1):
                if _matches(text, phrases):
                    rank = position
                    break
            if rank is not None:
                hits += 1
                reciprocal += 1.0 / rank
        elif entry.get("answerable", True):
            answerable += 1
            rank = 1 if top else None
            if rank:
                hits += 1
                reciprocal += 1.0 / rank
        evidence = entry.get("evidence") or []
        if evidence:
            evidence_total += 1
            if _matches(joined, evidence):
                evidence_hits += 1
        rows.append({
            "id": entry["id"],
            "question": entry["question"],
            "answerable": bool(entry.get("answerable", True)),
            "rank": rank,
            "hit": rank is not None,
            "latency_ms": round(latency, 2),
            "top_chunk_ids": [hit.chunk_id for hit in ranked[:k]],
        })
        if progress is not None:
            progress(rows[-1])
    ordered = sorted(latencies)
    summary = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "questions": len(rows),
        "answerable": answerable,
        "k": k,
        "recall_at_k": round(hits / answerable, 4) if answerable else None,
        "mrr": round(reciprocal / answerable, 4) if answerable else None,
        "evidence_recall": round(evidence_hits / evidence_total, 4) if evidence_total else None,
        "latency_ms": {
            "mean": round(sum(ordered) / len(ordered), 2) if ordered else 0,
            "p50": round(ordered[len(ordered) // 2], 2) if ordered else 0,
            "p95": round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))], 2) if ordered else 0,
            "max": round(ordered[-1], 2) if ordered else 0,
        },
    }
    return rows, summary


def write_outputs(rows, summary, output_path):
    """``output_path`` 为汇总 JSON；逐题明细写同名 ``.jsonl``。"""
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    detail = target.with_suffix(".jsonl")
    with detail.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return target, detail


def main(argv=None) -> int:
    from ...infra.config import ConfigManager
    from ...infra import logger as logmod
    from ...services.qa_service import QuestionService

    parser = ArgumentParser(description="知源检索评测")
    parser.add_argument("--documents", nargs="+", required=True, help="参与评测的文档")
    parser.add_argument("--questions", required=True, help="UTF-8 JSONL 题集")
    parser.add_argument("--output", required=True, help="汇总 JSON 路径（逐题写同名 .jsonl）")
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--workspace", help="临时工作区；缺省使用内存")
    parser.add_argument("--config", help="用户配置")
    parser.add_argument("--log-level", default="WARNING")
    args = parser.parse_args(argv)
    logmod.setup_logging({"log.level": args.log_level}, force=True)

    manager = ConfigManager(user_path=args.config)
    service = QuestionService(workspace_path=args.workspace, runtime_config=manager.snapshot)
    for document in args.documents:
        result = service.add_document(document)
        if result.status not in {"imported", "replaced", "duplicate"}:
            print(f"导入失败：{document}：{result.message}")
            return 1
    questions = load_questions(args.questions)
    rows, summary = evaluate(service, questions, k=args.k)
    write_outputs(rows, summary, args.output)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
