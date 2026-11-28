"""Run one-question-at-a-time generation with the two trained LoRA adapters."""

import argparse
import contextlib
import csv
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

from lab_data import Config, read_jsonl

ROOT = Path(__file__).resolve().parent
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def generate(config, output, max_tokens):
    import torch
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig, modeling_utils

    examples = read_jsonl(config.validation)
    tokenizer = AutoTokenizer.from_pretrained(config.base_model, local_files_only=True)
    with patch.object(modeling_utils, "caching_allocator_warmup", return_value=None):
        base = AutoModelForCausalLM.from_pretrained(
            config.base_model, local_files_only=True, device_map={"": 0},
            dtype=torch.bfloat16,
            quantization_config=BitsAndBytesConfig(
                load_in_4bit=True, bnb_4bit_quant_type="nf4",
                bnb_4bit_use_double_quant=True, bnb_4bit_compute_dtype=torch.bfloat16,
            ),
        )
    model = PeftModel.from_pretrained(base, config.adapter("300"), adapter_name="s300", local_files_only=True)
    model.load_adapter(config.adapter("500"), adapter_name="s500", local_files_only=True)
    model.eval()
    with output.open("x", encoding="utf-8", newline="\n") as stream, torch.inference_mode():
        for row in examples:
            prompt = tokenizer.apply_chat_template(
                row["messages"][:-1], tokenize=False, add_generation_prompt=True, enable_thinking=False,
            )
            inputs = tokenizer(prompt, add_special_tokens=False, return_tensors="pt").to("cuda")
            for version in ("300", "500"):
                model.set_adapter(f"s{version}")
                start = time.perf_counter()
                result = model.generate(
                    **inputs, do_sample=False, temperature=None, top_p=None, top_k=None,
                    max_new_tokens=max_tokens, use_cache=True, logits_to_keep=1,
                )
                output_tokens = result[0, inputs["input_ids"].shape[1]:].tolist()
                limit_reached = len(output_tokens) >= max_tokens and output_tokens[-1] != tokenizer.eos_token_id
                answer = tokenizer.decode(output_tokens, skip_special_tokens=True).strip()
                record = {"id": row["id"], "version": version, "answer": answer,
                          "output_tokens": len(output_tokens), "limit_reached": limit_reached,
                          "seconds": round(time.perf_counter() - start, 3)}
                stream.write(json.dumps(record, ensure_ascii=False) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
                print(f"{row['id']} model={version} tokens={len(output_tokens)}", flush=True)
    print(f"peak_reserved_gib={torch.cuda.max_memory_reserved() / 1024**3:.2f}", flush=True)


def status(directory, **content):
    target = directory / "status.json"
    previous = json.loads(target.read_text(encoding="utf-8")) if target.exists() else {}
    draft = directory / ".status.tmp"
    draft.write_text(json.dumps(previous | content, ensure_ascii=False, indent=2), encoding="utf-8")
    draft.replace(target)


def stop_worker(process):
    import psutil

    try:
        root = psutil.Process(process.pid)
        children = root.children(recursive=True)
    except psutil.NoSuchProcess:
        return
    for item in [*reversed(children), root]:
        with contextlib.suppress(psutil.NoSuchProcess):
            item.terminate()
    _, alive = psutil.wait_procs([root, *children], timeout=4)
    for item in alive:
        with contextlib.suppress(psutil.NoSuchProcess):
            item.kill()


def supervise(config_path, output_dir, max_tokens):
    import psutil

    output_dir.mkdir(parents=True)
    status(output_dir, state="running", message="正在逐题生成", max_new_tokens=max_tokens, batch_size=1,
           decoded_with="greedy", evaluation_scope="向模型提供验证题原文，比较生成效果")
    command = [sys.executable, "-B", "-u", str(Path(__file__).resolve()), "--worker",
               "--config", str(config_path), "--output", str(output_dir), "--max-new-tokens", str(max_tokens)]
    live = output_dir / "answers.jsonl"
    process = None
    started = time.monotonic()
    previous_size, last_progress, low = 0, started, 0
    try:
        with (output_dir / "eval.log").open("x", encoding="utf-8") as log:
            process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
            while process.poll() is None:
                free = 9999
                with contextlib.suppress(OSError, subprocess.SubprocessError, ValueError, StopIteration):
                    output = subprocess.check_output(
                        ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                        text=True, timeout=5, creationflags=NO_WINDOW,
                    )
                    free = int(next(csv.reader(output.splitlines()))[0])
                ram = psutil.virtual_memory().available / 1024**3
                low = low + 1 if free < 450 or ram < 3 else 0
                if low >= 2:
                    raise RuntimeError(f"资源监控停止评测，剩余显存 {free} MiB，可用内存 {ram:.1f} GiB")
                size = live.stat().st_size if live.exists() else 0
                if size != previous_size:
                    last_progress, previous_size = time.monotonic(), size
                if time.monotonic() - last_progress > 100:
                    raise RuntimeError("连续 100 秒没有新增答案，已停止本次评测")
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=5)
        if process.returncode:
            raise RuntimeError(f"生成进程退出，退出码 {process.returncode}。请查看 eval.log")
        rows = read_jsonl(live)
        expected = len(read_jsonl(Config(config_path).validation)) * 2
        if len(rows) != expected or len({(row["id"], row["version"]) for row in rows}) != expected:
            raise RuntimeError(f"评测答案记录数不完整，共 {len(rows)} / {expected} 条")
        status(output_dir, state="complete", message="两版模型均已完成", seconds=round(time.monotonic() - started, 1))
    except BaseException as error:
        if process is not None and process.poll() is None:
            stop_worker(process)
        status(output_dir, state="stopped", message=str(error), seconds=round(time.monotonic() - started, 1))
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "config.json")
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts" / "current")
    parser.add_argument("--max-new-tokens", type=int, default=64)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.max_new_tokens < 1:
        parser.error("--max-new-tokens must be positive")
    if args.worker:
        generate(Config(args.config), args.output / "answers.jsonl", args.max_new_tokens)
    else:
        supervise(args.config.resolve(), args.output.resolve(), args.max_new_tokens)
