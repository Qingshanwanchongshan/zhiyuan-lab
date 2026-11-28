"""Run a real image-reading smoke check against the installed Qwen3-VL model."""

import json
import os
from pathlib import Path
import time
from threading import Event

from PIL import Image, ImageDraw, ImageFont

from setup_multimodal import FILES, ROOT, RUNTIME_DIR
from zhiyuan_rag.core.vision_backend import VisionBackend, image_content
from zhiyuan_rag.services.qa_service import QuestionService


def main():
    output = ROOT / "artifacts" / "multimodal-smoke"
    output.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", (800, 400), "white")
    painter = ImageDraw.Draw(image)
    font_path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "arial.ttf"
    font = ImageFont.truetype(str(font_path), 64)
    painter.text((40, 40), "TEST CODE", font=font, fill="black")
    painter.text((40, 145), "73291", font=font, fill="black")
    painter.rectangle((490, 80, 740, 310), fill=(30, 90, 220))
    image_path = output / "visual-test.png"
    image.save(image_path)
    server = next(RUNTIME_DIR.rglob("llama-server.exe"))
    backend = VisionBackend(FILES[0][1], FILES[1][1], server, context=16384)
    question = "Read the five-digit code and identify the rectangle color. Answer in English in one short sentence."
    started = time.monotonic()
    answer = ""
    try:
        messages = [{"role": "user", "content": [image_content(image_path), {"type": "text", "text": question}]}]
        for text in backend.chat(messages, temperature=0, max_tokens=80):
            answer += text
            print(text, end="", flush=True)
        result = {"model": "Qwen3-VL-8B-Instruct", "quantization": "Q8_0", "projector": "F16",
                  "question": question, "image": str(image_path), "answer": answer,
                  "seconds_including_load": round(time.monotonic() - started, 2),
                  "code_correct": "73291" in answer, "color_correct": "blue" in answer.casefold()}
        (output / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print("\n" + json.dumps(result, ensure_ascii=False), flush=True)
        if not result["code_correct"] or not result["color_correct"]:
            raise RuntimeError("Real visual smoke check failed. See artifacts/multimodal-smoke/result.json")
        service = QuestionService(backend=backend, workspace_path=output / "workspace.sqlite3",
                                  runtime_config={"generation.max_tokens": 128})
        session = service.workspace.create_session()
        terminal = None
        for event in service.session_events(session, f"smoke-{time.time_ns()}", question, Event(), images=[image_path]):
            if event["type"] == "delta":
                print(event["text"], end="", flush=True)
            if event["type"] in {"done", "error"}:
                terminal = event
        if terminal is None or terminal["type"] == "error":
            raise RuntimeError(f"Visual question pipeline failed: {terminal}")
        answer = terminal["text"]
        result["pipeline"] = {"answer": answer, "status": terminal["status"],
                              "saved_turns": len(service.workspace.turns(session)),
                              "image_sources": sum(bool(source.image_path) for source in terminal.get("provided_sources", {}).values())}
        (output / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        if "73291" not in answer or "blue" not in answer.casefold() or result["pipeline"]["image_sources"] != 1:
            raise RuntimeError("Visual question pipeline returned an unexpected answer or lost its image source")
        print("\nReal visual inference and saved question pipeline passed", flush=True)
    finally:
        backend.close()


if __name__ == "__main__":
    main()
