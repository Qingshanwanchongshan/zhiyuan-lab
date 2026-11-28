"""Measure table QA and general QA on the same prompts for each GGUF model."""

import argparse
import json
import random
import re
from collections import Counter
from pathlib import Path

from lab_data import score
from prepare_table_training import OUTPUT, ROOT, read_rows
from zhiyuan_rag.core.local_backend import LlamaCppBackend


def evaluate(model, run, label, resume=False):
    previous = read_rows(ROOT.parent / "zhiyuan-rag" / "zhiyuan-validation.jsonl")
    rng = random.Random(20261125)
    control = [row for answerable in (True, False)
               for row in rng.sample([row for row in previous if row["answerable"] is answerable], 6)]
    table = read_rows(OUTPUT / "validation.jsonl")
    questions = table + control
    result_path = run / f"eval-{label}.jsonl"
    results = read_rows(result_path) if resume else []
    if [row["id"] for row in results] != [row["id"] for row in questions[:len(results)]]:
        raise ValueError("Saved answers no longer match the evaluation questions")
    if len(results) < len(questions):
        backend = LlamaCppBackend(model, context=1024, threads=4)
    with result_path.open("a" if resume else "x", encoding="utf-8", newline="\n") as stream:
        for index, row in enumerate(questions[len(results):], len(results) + 1):
            messages = [dict(message) for message in row["messages"][:-1]]
            messages[-1]["content"] += "\n/no_think"
            raw = "".join(backend.chat(messages, temperature=0.0, max_tokens=64)).strip()
            answer = re.sub(r"<think>.*?</think>\s*", "", raw, flags=re.S).strip()
            result = score(row, answer)
            group = "table" if index <= len(table) else "general"
            skill = row["source"].get("skill", "answerable" if row["answerable"] else "unanswerable")
            format_name = row["source"].get("format")
            entry = {"id": row["id"], "group": group, "skill": skill, "format": format_name,
                "question": row["question"], "expected": row["messages"][-1]["content"],
                "answer": answer, "raw": raw, **result}
            results.append(entry)
            stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
            stream.flush()
            if index % 6 == 0:
                print(f"{label} {index}/{len(questions)}", flush=True)

    totals = Counter()
    hits = Counter()
    for row in results:
        keys = [row["group"], f"{row['group']}:{row['skill']}"]
        if row["format"]:
            keys.append(f"format:{row['format']}")
        for key in keys:
            totals[key] += 1
            hits[key] += int(row["pass"])
    summary = {key: {"passed": hits[key], "total": totals[key]} for key in sorted(totals)}
    (run / f"eval-{label}-summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--label", choices=("old", "new"), required=True)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    print(json.dumps(evaluate(args.model, args.run, args.label, args.resume), ensure_ascii=False), flush=True)
