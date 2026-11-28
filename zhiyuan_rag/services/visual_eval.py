"""Repeatable image-question evaluation with explicit literal-match metrics."""

from dataclasses import asdict
from datetime import datetime
import json
from pathlib import Path
import time


def evaluate(service, dataset, output, request_id, cancelled):
    dataset, output = Path(dataset), Path(output)
    output.mkdir(parents=True, exist_ok=False)
    questions = []
    for line_number, line in enumerate(dataset.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        item = json.loads(line)
        if not isinstance(item.get("id"), str) or not isinstance(item.get("question"), str):
            raise ValueError(f"第 {line_number} 行缺少字符串 id 或 question")
        images = item.get("images", [])
        if not isinstance(images, list) or any(not isinstance(path, str) for path in images):
            raise ValueError(f"第 {line_number} 行 images 必须是图片路径列表")
        item["images"] = [str((dataset.parent / path).resolve(strict=True)) for path in images]
        expected = item.get("answers", [])
        if not isinstance(expected, list) or any(not isinstance(span, str) or not span for span in expected):
            raise ValueError(f"第 {line_number} 行 answers 必须是非空短语列表")
        questions.append(item)
    ids = [item["id"] for item in questions]
    if len(set(ids)) != len(ids) or not questions:
        raise ValueError("题集不能为空，id 必须唯一")
    backend = service.backend
    manifest = {"dataset": str(dataset), "model": str(getattr(backend, "model_path", "")),
                "created": datetime.now().astimezone().isoformat(), "questions": len(questions),
                "metric": "all expected answer phrases appear literally; excludes unannotated items"}
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    results = []
    with (output / "answers.jsonl").open("w", encoding="utf-8") as stream:
        for index, item in enumerate(questions, 1):
            if cancelled.is_set():
                break
            started = time.monotonic()
            first = None
            final = {}
            for event in service.events(request_id, item["question"], cancelled, images=item["images"]):
                if event["type"] == "delta" and first is None:
                    first = time.monotonic() - started
                if event["type"] in {"done", "error"}:
                    final = event
            expected = item.get("answers", [])
            answer = final.get("text", "")
            result = {"id": item["id"], "question": item["question"], "answer": answer,
                      "status": final.get("status", "error"), "seconds": time.monotonic() - started,
                      "first_token_seconds": first,
                      "literal_pass": all(span in answer for span in expected) if expected else None,
                      "sources": {str(key): asdict(source) for key, source in final.get("provided_sources", {}).items()}}
            results.append(result)
            stream.write(json.dumps(result, ensure_ascii=False) + "\n")
            stream.flush()
            yield {"request_id": request_id, "type": "eval_progress", "text": f"已完成 {index}/{len(questions)} 题", "result": result}
    scored = [item for item in results if item["literal_pass"] is not None]
    summary = {"completed": len(results), "planned": len(questions), "annotated": len(scored),
               "literal_pass": sum(item["literal_pass"] for item in scored),
               "cancelled": cancelled.is_set(), "errors": sum(item["status"] == "error" for item in results)}
    (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    yield {"request_id": request_id, "type": "eval_done", "text": f"结果已保存 {output}", "summary": summary}
