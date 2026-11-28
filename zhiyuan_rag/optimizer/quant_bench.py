"""固定题集量化对比和检索消融。"""

from argparse import ArgumentParser
from contextlib import contextmanager
import json
from pathlib import Path
import platform
from statistics import median
from threading import Event, Thread
from time import perf_counter
from uuid import uuid4

import numpy as np

from ..core.embedder import create_embedder
from ..core.local_backend import LlamaCppBackend
from ..core.reranker import CrossEncoderScores
from ..services.qa_service import QuestionService

MODES = {
    "vector": {"vector_only": True},
    "hybrid": {},
    "deep": {"deep": True},
}


@contextmanager
def memory_sample():
    import psutil

    process = psutil.Process()
    peak = [process.memory_info().rss]
    stop = Event()

    def sample():
        while not stop.wait(0.02):
            peak[0] = max(peak[0], process.memory_info().rss)

    thread = Thread(target=sample)
    thread.start()
    try:
        yield peak
    finally:
        stop.set()
        thread.join()
        peak[0] = max(peak[0], process.memory_info().rss)


def evaluate(service, questions, mode, cancellation=None):
    cancellation = cancellation or Event()
    chunks = service._chunks()
    for question in questions:
        if cancellation.is_set():
            return
        request_id = uuid4().hex
        first = last = None
        first_text = ""
        raw = []
        gold = set(question.get("evidence", []))
        best = []
        best_score = None
        fused_seen = False
        terminal = {"status": "failed", "text": ""}
        with memory_sample() as peak:
            start = perf_counter()
            for event in service.events(request_id, question["question"], cancellation, refresh=False, **MODES[mode]):
                kind = event["type"]
                if kind == "stage" and event["items"]:
                    ids = [item["chunk_id"] for item in event["items"][:5]]
                    if event["stage"] == "rrf":
                        best_score = event["items"][0]["score"]
                        fused_seen = True
                    if event["stage"] in {"rerank", "rrf"} or event["stage"] == "vector" and not fused_seen:
                        best = ids
                elif kind == "delta":
                    raw.append(event["text"])
                    last = perf_counter()
                    if first is None and event["text"].strip():
                        first = last
                        first_text = "".join(raw)
                elif kind in {"done", "error"}:
                    terminal = event
        ranked_text = [chunks[key].text for key in best]
        sources = terminal.get("citations", {})
        cited = [source.text[source.start:source.end] for source in sources.values()]
        answer = terminal["text"]
        status = terminal.get("status", "failed")
        answers = question.get("answers", [])
        correct = status == "no_evidence" if not question.get("answerable", True) else (
            status == "ok" and bool(answers) and all(item in answer for item in answers)
        )
        output_tokens = service.backend.count_tokens("".join(raw)) if raw else 0
        first_tokens = service.backend.count_tokens(first_text) if first_text else 0
        yield {
            "request_id": request_id, "question_id": question["id"], "mode": mode,
            "status": status, "answer": answer, "correct": correct,
            "first_output_s": first - start if first is not None else None,
            "generation_tokens": output_tokens,
            "token_rate": (output_tokens - first_tokens) / (last - first) if (
                first is not None and last > first and output_tokens > first_tokens
            ) else None,
            "peak_rss_mib": peak[0] / (1024 * 1024),
            "recall_at_5": sum(any(item in text for text in ranked_text) for item in gold) / len(gold) if gold else None,
            "citation_accuracy": sum(any(item in text for item in gold) for text in cited) / len(cited) if cited and gold else None,
            "hallucination": None,
            "rrf_score": best_score, "citations": cited,
        }


def summarize(rows):
    valid = [row for row in rows if row["status"] in {"ok", "no_evidence"}]
    output = {"samples": len(valid), "failed_or_cancelled": len(rows) - len(valid)}
    for name in ("first_output_s", "token_rate", "peak_rss_mib", "recall_at_5",
                 "citation_accuracy", "hallucination"):
        values = [row[name] for row in valid if row[name] is not None]
        output[name] = (median(values) if name in {"first_output_s", "token_rate", "peak_rss_mib"}
                        else sum(values) / len(values)) if values else None
    scores = [row["rrf_score"] for row in valid if row["correct"] and row["rrf_score"] is not None
              and row["status"] == "ok"]
    output["rrf_p10"] = float(np.percentile(scores, 10)) if scores else None
    output["calibration_samples"] = len(scores)
    return output


def read_jsonl(path):
    return [
        json.loads(line) for line in Path(path).read_text(encoding="utf-8-sig").splitlines()
        if line.strip()
    ]


def load_questions(path, limit=30):
    questions = read_jsonl(path)[:limit]
    ids = set()
    for item in questions:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
            raise ValueError("每道题必须有字符串 ID")
        if item["id"] in ids or not isinstance(item.get("question"), str) or not item["question"].strip():
            raise ValueError("题目 ID 必须唯一，问题不能为空")
        for key in ("evidence", "answers"):
            values = item.get(key, [])
            if not isinstance(values, list) or not all(isinstance(value, str) and value.strip() for value in values):
                raise ValueError(f"{item['id']} 的 {key} 必须是非空短语组成的列表")
        ids.add(item["id"])
    if not questions:
        raise ValueError("题集不能为空")
    return questions


def benchmark(service, questions, models, output, *, threads=4, annotations=None, cancellation=None):
    cancellation = cancellation or Event()
    annotations = annotations or {}
    output = Path(output)
    service.sync_workspace()
    report = {
        "run_id": uuid4().hex, "platform": platform.platform(), "threads": threads,
        "embedding": service.embedding_key,
        "reranker": "BGE" if service.pair_scores else "embedding",
        "source_files": [item.title for item in service.store.documents.values()],
        "runs": [], "status": "running",
    }
    for path in models.values():
        if not Path(path).is_file():
            raise FileNotFoundError(path)
        if Path(path).resolve() == output.resolve():
            raise ValueError("结果文件不能覆盖模型文件")

    def save():
        temporary = output.with_name(f".{output.name}.{report['run_id']}.part")
        temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(output)

    original_backend = service.backend
    try:
        for quant, path in models.items():
            if cancellation.is_set():
                break
            yield {"type": "progress", "text": f"正在加载 {quant}"}
            started = perf_counter()
            backend = LlamaCppBackend(path, threads=threads)
            load_s = perf_counter() - started
            service.backend = backend
            try:
                warmup = list(service.events("warmup", questions[0]["question"], cancellation, direct=True))
                if warmup[-1]["type"] == "error":
                    raise RuntimeError(f'{quant} 模型预热失败：{warmup[-1]["text"]}')
                modes = ("deep", "hybrid", "vector") if quant == "Q4_K_M" else ("deep",)
                for mode in modes:
                    if cancellation.is_set():
                        break
                    rows = []
                    for index, row in enumerate(evaluate(service, questions, mode, cancellation), 1):
                        row["hallucination"] = annotations.get((quant, mode, row["question_id"], row["answer"]))
                        rows.append(row)
                        yield {"type": "progress", "text": f"{quant} · {mode} · {index}/{len(questions)}"}
                    report["runs"].append({
                        "quant": quant, "mode": mode, "load_s": load_s,
                        "model": Path(path).name, "summary": summarize(rows), "samples": rows,
                    })
                    save()
            finally:
                service.backend = original_backend
                backend.model.close()
    except Exception:
        report["status"] = "failed"
        if report["runs"]:
            save()
        raise
    report["status"] = "cancelled" if cancellation.is_set() else "completed"
    save()
    yield {"type": "bench_done", "path": str(output), "status": report["status"]}


def main():
    parser = ArgumentParser(description="量化对比和检索消融")
    parser.add_argument("--documents", nargs="+", required=True)
    parser.add_argument("--questions", required=True, help="UTF-8 JSONL")
    parser.add_argument("--annotations", help="含 quant、mode、question_id、answer、hallucination 的人工标注 JSONL")
    parser.add_argument("--output", required=True, help="保存逐题记录及汇总的 JSON")
    parser.add_argument("--q2", required=True)
    parser.add_argument("--q4", required=True)
    parser.add_argument("--q8", required=True)
    parser.add_argument("--embedding-model")
    parser.add_argument("--vocab")
    parser.add_argument("--reranker")
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--limit", type=int, default=30)
    args = parser.parse_args()
    if bool(args.embedding_model) != bool(args.vocab) or args.limit <= 0 or args.threads <= 0:
        parser.error("向量模型必须同时提供词表，题数和线程数须为正数")
    try:
        questions = load_questions(args.questions, args.limit)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    annotations = {}
    if args.annotations:
        for item in read_jsonl(args.annotations):
            label = item["hallucination"]
            if not isinstance(label, bool):
                parser.error("人工标注的 hallucination 必须为布尔值")
            annotations[(item["quant"], item["mode"], item["question_id"], item["answer"])] = label
    embedder = create_embedder("onnx", model_path=args.embedding_model, vocab_path=args.vocab) if args.vocab else None
    reranker = CrossEncoderScores(args.reranker) if args.reranker else None
    service = QuestionService(embedder=embedder, pair_scores=reranker)
    for document in args.documents:
        service.add_document(document)
    models = {"Q2_K": args.q2, "Q4_K_M": args.q4, "Q8_0": args.q8}
    for event in benchmark(service, questions, models, args.output, threads=args.threads, annotations=annotations):
        print(event.get("text", event.get("path")), flush=True)


if __name__ == "__main__":
    main()
