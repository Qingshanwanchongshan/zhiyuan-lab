"""Managed local llama.cpp server with text and image chat support."""

import atexit
import base64
import io
import json
from pathlib import Path
import secrets
import socket
import subprocess
from threading import RLock
import time
import urllib.error
import urllib.request

from .splitter import estimate_tokens


def image_content(path):
    from PIL import Image, ImageOps

    with Image.open(path) as original:
        image = ImageOps.exif_transpose(original).convert("RGB")
        image.thumbnail((2048, 2048))
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=92)
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{encoded}"}}


class VisionBackend:
    supports_images = True

    def __init__(self, model_path, projector_path, server_path, *, context=8192, threads=None,
                 lora_path=None, device=None, gpu_layers=None, cache_ram_mib=None, image_min_tokens=1024):
        self.model_path = Path(model_path).resolve(strict=True)
        self.projector_path = Path(projector_path).resolve(strict=True)
        self.server_path = Path(server_path).resolve(strict=True)
        self.context = context
        self.threads = threads
        self.lora_path = Path(lora_path).resolve(strict=True) if lora_path else None
        self.device = device
        self.gpu_layers = gpu_layers
        self.cache_ram_mib = cache_ram_mib
        self.image_min_tokens = image_min_tokens
        self.process = None
        self.lock = RLock()
        self.key = secrets.token_urlsafe(32)
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.log = None
        atexit.register(self.close)

    def count_tokens(self, text):
        return estimate_tokens(text)

    def _request(self, path, data=None, timeout=600):
        payload = json.dumps(data).encode("utf-8") if data is not None else None
        request = urllib.request.Request(
            self.url + path, data=payload,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.key}"},
        )
        return self.opener.open(request, timeout=timeout)

    def _start(self):
        if self.process is not None and self.process.poll() is None:
            return
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        log_dir = self.model_path.parent / "logs"
        log_dir.mkdir(exist_ok=True)
        self.log_path = log_dir / f"server-{port}.log"
        self.log = self.log_path.open("ab")
        args = [str(self.server_path), "-m", str(self.model_path), "--mmproj", str(self.projector_path),
                "--host", "127.0.0.1", "--port", str(port), "--api-key", self.key,
                "-c", str(self.context), "-ngl", "auto" if self.gpu_layers is None else str(self.gpu_layers),
                "--parallel", "1", "--image-min-tokens", str(self.image_min_tokens)]
        if self.device:
            args += ["--device", self.device]
        if self.cache_ram_mib is not None:
            args += ["--cache-ram", str(self.cache_ram_mib)]
        if self.lora_path:
            args += ["--lora", str(self.lora_path)]
        if self.threads:
            args += ["-t", str(self.threads)]
        self.process = subprocess.Popen(
            args, cwd=self.server_path.parent, stdout=self.log, stderr=self.log,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        deadline = time.monotonic() + 300
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                self.close()
                raise RuntimeError(f"视觉模型启动失败，请查看 {self.log_path}")
            try:
                with self._request("/health", timeout=2) as response:
                    if json.load(response).get("status") == "ok":
                        return
            except (OSError, urllib.error.URLError):
                pass
            time.sleep(0.25)
        self.close()
        raise RuntimeError(f"视觉模型加载超时，请查看 {self.log_path}")

    def chat(self, messages, temperature=0.2, max_tokens=512, *, seed=None):
        with self.lock:
            self._start()
            payload = {"messages": list(messages), "temperature": temperature,
                       "max_tokens": max_tokens, "stream": True}
            if seed is not None:
                payload["seed"] = seed
            try:
                with self._request("/v1/chat/completions", payload) as response:
                    for raw in response:
                        if not raw.startswith(b"data: "):
                            continue
                        body = raw[6:].strip()
                        if body == b"[DONE]":
                            break
                        event = json.loads(body)
                        if "error" in event:
                            raise RuntimeError(str(event["error"]))
                        for choice in event.get("choices", []):
                            text = choice.get("delta", {}).get("content")
                            if text:
                                yield text
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")
                raise RuntimeError(f"视觉推理请求失败 ({exc.code}) {detail}") from exc

    def close(self):
        with self.lock:
            if self.process is not None and self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=5)
            self.process = None
            if self.log is not None:
                self.log.close()
                self.log = None
