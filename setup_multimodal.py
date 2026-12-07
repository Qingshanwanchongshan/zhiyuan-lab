"""Download and verify the official Qwen3-VL weights and llama.cpp runtime."""

import hashlib
import json
from pathlib import Path
import time
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
import shutil
from datetime import datetime

ROOT = Path(__file__).resolve().parent
MODEL_DIR = ROOT / "models" / "Qwen3-VL-8B-Instruct"
RUNTIME_DIR = ROOT / "runtime" / "llama.cpp"
FILES = [
    ("https://huggingface.co/Qwen/Qwen3-VL-8B-Instruct-GGUF/resolve/main/Qwen3VL-8B-Instruct-Q8_0.gguf", MODEL_DIR / "Qwen3VL-8B-Instruct-Q8_0.gguf", "0d264b3941185d00a74f75c4245521dae088ff1efc90ab8d1754e83f5844adb0"),
    ("https://huggingface.co/Qwen/Qwen3-VL-8B-Instruct-GGUF/resolve/main/mmproj-Qwen3VL-8B-Instruct-F16.gguf", MODEL_DIR / "mmproj-Qwen3VL-8B-Instruct-F16.gguf", "ca524100ebf825c9a870db1c580d03879e0da0ab2541697e2458e64891cf9d38"),
    ("https://github.com/ggml-org/llama.cpp/releases/download/b12774/llama-b12774-bin-win-cuda-12.4-x64.zip", RUNTIME_DIR / "llama.zip", "7c2f8e99f7ffe244e5cba92e6c2b65f1d04fbabe8d4eb304d3fa200778ccf8f3"),
    ("https://github.com/ggml-org/llama.cpp/releases/download/b12774/cudart-llama-bin-win-cuda-12.4-x64.zip", RUNTIME_DIR / "cudart.zip", "8c79a9b226de4b3cacfd1f83d24f962d0773be79f1e7b75c6af4ded7e32ae1d6"),
]
SIZES = {"Qwen3VL-8B-Instruct-Q8_0.gguf": 8709519456,
         "mmproj-Qwen3VL-8B-Instruct-F16.gguf": 1159029824,
         "llama.zip": 357985904, "cudart.zip": 391443627}


def download_ranges(url, target, partial, total):
    offset = partial.stat().st_size if partial.exists() else 0
    step = 32 * 1024 * 1024

    def fetch(start):
        end = min(start + step, total) - 1
        piece = target.with_suffix(f".range-{start}")
        expected = end - start + 1
        if piece.exists() and piece.stat().st_size == expected:
            return piece
        for attempt in range(5):
            try:
                request = urllib.request.Request(url, headers={"Range": f"bytes={start}-{end}"})
                with urllib.request.urlopen(request, timeout=60) as response:
                    if response.status != 206 or response.headers.get("Content-Range") != f"bytes {start}-{end}/{total}":
                        raise ValueError("Server returned an unexpected byte range")
                    with piece.open("wb") as stream:
                        while block := response.read(1024 * 1024):
                            stream.write(block)
                if piece.stat().st_size != expected:
                    raise ValueError("Incomplete byte range")
                return piece
            except Exception:
                if attempt == 4:
                    raise
                time.sleep(2)

    with ThreadPoolExecutor(max_workers=6) as pool, partial.open("ab") as output:
        for piece in pool.map(fetch, range(offset, total, step)):
            with piece.open("rb") as source:
                while block := source.read(4 * 1024 * 1024):
                    output.write(block)
            output.flush()
            piece.unlink()
            print(f"{target.name}: {output.tell() / 1024**2:.0f} / {total / 1024**2:.0f} MiB", flush=True)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def download(url, target, checksum):
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() and digest(target) == checksum:
        print(f"Verified {target.name}", flush=True)
        return
    partial = target.with_suffix(target.suffix + ".part")
    if target.name in SIZES:
        download_ranges(url, target, partial, SIZES[target.name])
        if digest(partial) != checksum:
            raise ValueError(f"SHA256 mismatch for {target.name}")
        partial.replace(target)
        print(f"Verified {target.name}", flush=True)
        return
    for attempt in range(5):
        try:
            offset = partial.stat().st_size if partial.exists() else 0
            request = urllib.request.Request(url, headers={"Range": f"bytes={offset}-"})
            with urllib.request.urlopen(request, timeout=60) as response:
                append = response.status == 206 and offset > 0
                with partial.open("ab" if append else "wb") as stream:
                    previous = time.monotonic()
                    while block := response.read(4 * 1024 * 1024):
                        stream.write(block)
                        if time.monotonic() - previous >= 15:
                            print(f"{target.name}: {stream.tell() / 1024**2:.0f} MiB", flush=True)
                            previous = time.monotonic()
            if digest(partial) != checksum:
                raise ValueError(f"SHA256 mismatch for {target.name}")
            partial.replace(target)
            print(f"Verified {target.name}", flush=True)
            return
        except Exception as exc:
            print(f"Attempt {attempt + 1}: {exc}", flush=True)
            if attempt == 4:
                raise
            time.sleep(2)


def main():
    for url, target, checksum in FILES:
        download(url, target, checksum)
        if target.suffix == ".zip":
            with zipfile.ZipFile(target) as archive:
                for name in archive.namelist():
                    if not (RUNTIME_DIR / name).resolve().is_relative_to(RUNTIME_DIR.resolve()):
                        raise ValueError("Unsafe archive member")
                archive.extractall(RUNTIME_DIR)
    print("Qwen3-VL-8B-Instruct files ready", flush=True)
    from zhiyuan_rag.infra.config import ConfigManager

    config_path = ROOT / "zhiyuan_rag" / "data" / "config.json"
    if config_path.exists():
        backup = config_path.with_name(f"config.before-qwen3vl-{datetime.now():%Y%m%d-%H%M%S}.json")
        shutil.copy2(config_path, backup)
    server = next(RUNTIME_DIR.rglob("llama-server.exe"))
    manager = ConfigManager(user_path=config_path)
    manager.update({"model.backend": "vision_server", "model.path": str(FILES[0][1]),
                    "model.projector": str(FILES[1][1]), "model.server": str(server),
                    "model.context": 16384, "model.auto_load": True,
                    "context.budget": 10240, "generation.max_tokens": 2048, "retrieval.top_k": 12})
    print(f"Activated Qwen3-VL-8B-Instruct in {config_path}", flush=True)


if __name__ == "__main__":
    main()
