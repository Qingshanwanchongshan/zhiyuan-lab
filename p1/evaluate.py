"""Run one P1 arm against audited JSONL items using the application backend."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
from time import perf_counter

from p1.scoring import VERSION, score
from zhiyuan_rag.core.vision_backend import VisionBackend, image_content

PROMPT_VERSION = "p1-visual-v1"
INSTRUCTIONS = {
    "scan": "只输出一个数值及原单位，无单位时只输出数值。无法从图中确认时只输出：无法确定",
    "missing": "只输出一个数值及原单位，无单位时只输出数值。无法从图中确认时只输出：无法确定",
    "table": '只输出 JSON 对象 {"row":"行标题","column":"列标题","value":"数值","unit":"单位"}，各字段为字符串。无单位用空字符串。无法从图中确认时只输出：无法确定',
}


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def message_record(messages):
    recorded = []
    for message in messages:
        parts = []
        for part in message["content"]:
            if part["type"] == "image_url":
                uri = part["image_url"]["url"]
                parts.append({"type": "image_url", "data_url_sha256": hashlib.sha256(uri.encode()).hexdigest()})
            else:
                parts.append(part)
        recorded.append({**message, "content": parts})
    return recorded


def run(dataset, output, config):
    rows = [json.loads(line) for line in dataset.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    if not rows or len({row["id"] for row in rows}) != len(rows):
        raise ValueError("expected a nonempty dataset with unique IDs")
    if config["review_policy"] != "single_pass":
        raise ValueError("this entry point implements single_pass")
    decode = {key: config[key] for key in ("temperature", "seed", "max_tokens")}
    if decode["temperature"] != 0 or decode["seed"] != 42:
        raise ValueError("P1 requires temperature=0 and seed=42")
    backend = VisionBackend(**config["backend"])
    manifest = {"config": config, "dataset_sha256": digest(dataset), "prompt_version": PROMPT_VERSION,
                "scorer_version": VERSION, "scorer_sha256": digest(Path(__file__).with_name("scoring.py")),
                "artifacts": {key: {"path": str(path), "sha256": digest(path)}
                              for key in ("model_path", "projector_path", "lora_path", "server_path")
                              if (path := getattr(backend, key)) is not None}}
    output.mkdir(parents=True, exist_ok=False)
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    counts = {}
    try:
        with (output / "answers.jsonl").open("w", encoding="utf-8") as stream:
            for row in rows:
                # Missing and scan items use the same generic instruction. Table
                # items use the explicit response format on the question itself.
                images = [image_content(dataset.parent / path) for path in row["images"]]
                prompt = INSTRUCTIONS["table" if row.get("response_format") == "table" else "scan"]
                messages = [{"role": "user", "content": [
                    *images, {"type": "text", "text": f"{row['question']}\n{prompt}"},
                ]}]
                request = {**decode, "stream": True, "messages": message_record(messages)}
                started = perf_counter()
                try:
                    answer = "".join(backend.chat(messages, **decode))
                except (OSError, RuntimeError) as exc:
                    result = {"id": row["id"], "request": request, "error": str(exc),
                              "seconds": perf_counter() - started}
                    stream.write(json.dumps(result, ensure_ascii=False) + "\n")
                    raise
                inference_seconds = perf_counter() - started
                outcome = score(row, answer)
                counts.setdefault(row["kind"], Counter())[outcome] += 1
                result = {"id": row["id"], "request": request, "answer": answer,
                          "outcome": outcome, "seconds": inference_seconds}
                stream.write(json.dumps(result, ensure_ascii=False) + "\n")
                stream.flush()
        summary = {"completed": len(rows), "outcomes_by_kind": counts}
        (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    finally:
        backend.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("dataset", "output", "config"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    run(args.dataset, args.output, json.loads(args.config.read_text(encoding="utf-8-sig")))
