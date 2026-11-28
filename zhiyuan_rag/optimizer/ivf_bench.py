"""在同一语料和查询上对照 IVF 与全量扫描。"""

from argparse import ArgumentParser
import json
from pathlib import Path
from statistics import mean, median
from time import perf_counter

import numpy as np

from ..core.embedder import create_embedder
from ..services.qa_service import QuestionService
from .quant_bench import load_questions


def compare(index, vectors, probes, top_k=5):
    vectors = list(vectors)
    if not index.size or not vectors or not probes or min(probes) <= 0 or top_k <= 0:
        raise ValueError("索引、查询和 nprobe 需有效，Top-K 需为正数")
    exact = []
    baseline = []
    for vector in vectors:
        start = perf_counter()
        hits = index.search_bruteforce(vector, top_k)
        baseline.append((perf_counter() - start) * 1000)
        exact.append({hit.chunk_id for hit in hits})
    rows = []
    for probe in dict.fromkeys(probes):
        samples = []
        for vector, truth in zip(vectors, exact):
            start = perf_counter()
            hits = index.search_ivf(vector, probe, top_k)
            elapsed = (perf_counter() - start) * 1000
            samples.append({
                "latency_ms": elapsed,
                "recall": len(truth.intersection(hit.chunk_id for hit in hits)) / len(truth),
            })
        latency = median(item["latency_ms"] for item in samples)
        rows.append({
            "nprobe": probe, "effective_nprobe": min(probe, index.n_buckets),
            "recall_at_k": mean(item["recall"] for item in samples),
            "latency_ms_p50": latency, "speedup": median(baseline) / latency if latency else None,
            "samples": samples,
        })
    return {
        "vectors": index.size, "buckets": index.n_buckets, "queries": len(vectors),
        "top_k": top_k, "brute_ms_p50": median(baseline), "ivf": rows,
    }


def main():
    parser = ArgumentParser(description="IVF 与全量扫描对照")
    parser.add_argument("--documents", nargs="+", required=True)
    parser.add_argument("--questions", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--probes", nargs="+", type=int, default=[4, 8, 12, 16])
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--embedding-model")
    parser.add_argument("--vocab")
    args = parser.parse_args()
    if bool(args.embedding_model) != bool(args.vocab):
        parser.error("向量模型须同时提供词表")
    output = Path(args.output).resolve()
    if any(Path(path).resolve() == output for path in [args.questions, *args.documents]):
        parser.error("结果文件不能覆盖输入文件")
    embedder = create_embedder("onnx", model_path=args.embedding_model, vocab_path=args.vocab) if args.vocab else None
    service = QuestionService(embedder=embedder)
    for path in args.documents:
        service.add_document(path)
    questions = load_questions(args.questions, limit=None)
    vectors = np.asarray(service.ingest.embedder.encode([item["question"] for item in questions]))
    report = compare(service.ingest.vector_index, vectors, args.probes, args.top_k)
    report["query_ids"] = [item["id"] for item in questions]
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
