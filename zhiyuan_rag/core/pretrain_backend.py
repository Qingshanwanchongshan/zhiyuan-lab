"""Reserved backend interface for connecting a pre-training (untrained base) model.

Supports:
- ``none``: Interface reserved, not connected yet.
- ``llama_cpp``: Local GGUF model via ``LlamaCppBackend``.
- ``vision_server``: Local GGUF + projector via ``VisionBackend``.
- ``openai_api``: Any OpenAI-compatible ``/v1/chat/completions`` endpoint
  (e.g. Ollama, vLLM, llama-server, or remote API).
"""

from __future__ import annotations

import json
from pathlib import Path
import urllib.error
import urllib.request

from .splitter import estimate_tokens


class OpenAICompatibleBackend:
    """Streaming chat client for any OpenAI-compatible HTTP endpoint."""

    backend_kind = "openai_api"

    def __init__(
        self,
        api_url: str,
        model_name: str = "",
        api_key: str = "",
        *,
        display_name: str = "",
        timeout: int = 180,
    ):
        url = (api_url or "").strip().rstrip("/")
        if not url:
            raise ValueError("请填写训练前模型的 API 地址。")
        if not url.endswith("/chat/completions"):
            if url.endswith("/v1"):
                url = f"{url}/chat/completions"
            elif "/v1/" not in url:
                url = f"{url}/v1/chat/completions"
        self.url = url
        self.model_name = (model_name or "").strip() or "default"
        self.api_key = (api_key or "").strip()
        self.display_name = (display_name or "").strip() or self.model_name
        self.timeout = timeout
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def count_tokens(self, text: str) -> int:
        return estimate_tokens(text)

    def chat(self, messages, temperature: float = 0.2, max_tokens: int = 1024):
        payload = {
            "model": self.model_name,
            "messages": list(messages),
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
        }
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = urllib.request.Request(
            self.url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
        )
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                content_type = (response.headers.get("Content-Type") or "").lower()
                if "application/json" in content_type and "text/event-stream" not in content_type:
                    body = json.loads(response.read().decode("utf-8", errors="replace"))
                    for choice in body.get("choices", []):
                        text = (choice.get("message") or {}).get("content")
                        if text:
                            yield text
                    return
                for raw in response:
                    if not raw.startswith(b"data: "):
                        continue
                    data = raw[6:].strip()
                    if data == b"[DONE]":
                        break
                    event = json.loads(data)
                    if "error" in event:
                        raise RuntimeError(str(event["error"]))
                    for choice in event.get("choices", []):
                        text = (choice.get("delta") or {}).get("content")
                        if text:
                            yield text
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"训练前模型请求失败 ({exc.code})：{detail[:300]}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"无法连接训练前模型接口：{exc.reason}") from exc

    def close(self):
        return None


def build_pretrain_backend(snapshot) -> tuple[object | None, str]:
    """Instantiate the configured pre-training model backend, or (None, label) if not connected."""
    if snapshot is None:
        return None, "训练前基座模型"
    kind = str(snapshot.get("model.pretrain_backend", "none") or "none").strip()
    label = str(snapshot.get("model.pretrain_label", "训练前基座模型") or "训练前基座模型").strip()
    if kind == "none":
        return None, label

    context = int(snapshot.get("model.context", 8192))
    threads = int(snapshot.get("model.threads", 0)) or None
    if kind == "openai_api":
        api_url = str(snapshot.get("model.pretrain_api_url", "") or "").strip()
        if not api_url:
            return None, label
        backend = OpenAICompatibleBackend(
            api_url=api_url,
            model_name=str(snapshot.get("model.pretrain_model_name", "") or ""),
            api_key=str(snapshot.get("model.pretrain_api_key", "") or ""),
            display_name=label,
        )
        return backend, label

    raw_path = str(snapshot.get("model.pretrain_path", "") or "").strip()
    if not raw_path or not Path(raw_path).is_file():
        return None, label

    if kind == "vision_server":
        from .vision_backend import VisionBackend

        projector = str(snapshot.get("model.pretrain_projector", "") or snapshot.get("model.projector", "") or "").strip()
        server = str(snapshot.get("model.server", "") or "").strip()
        if not projector or not server or not Path(projector).is_file() or not Path(server).is_file():
            return None, label
        backend = VisionBackend(raw_path, projector, server, context=context, threads=threads)
        backend.display_name = label or Path(raw_path).name
        return backend, label or Path(raw_path).name

    if kind == "llama_cpp":
        from .local_backend import LlamaCppBackend

        backend = LlamaCppBackend(raw_path, context=context, threads=threads)
        backend.display_name = label or Path(raw_path).name
        return backend, label or Path(raw_path).name

    return None, label
