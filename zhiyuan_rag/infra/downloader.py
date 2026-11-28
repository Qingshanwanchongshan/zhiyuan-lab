"""HTTP Range downloader with resumable partial files and streaming SHA-256."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
from typing import Callable
from urllib.error import HTTPError
from urllib.request import Request, urlopen


class DownloadError(RuntimeError):
    pass


class RangeDownloader:
    def __init__(self, block_size: int = 1 << 20, timeout: float = 30.0):
        if block_size <= 0:
            raise ValueError("block_size 必须为正数")
        self.block_size = block_size
        self.timeout = timeout

    def download(self, url: str, destination: str | Path, *, expected_sha256: str | None = None,
                 progress: Callable[[int, int | None], None] | None = None) -> Path:
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        partial = destination.with_suffix(destination.suffix + ".part")
        metadata_path = destination.with_suffix(destination.suffix + ".part.json")
        metadata = self._metadata(metadata_path)
        if metadata and metadata.get("url") != url:
            partial.unlink(missing_ok=True)
            metadata_path.unlink(missing_ok=True)
            metadata = {}
        offset = partial.stat().st_size if partial.exists() else 0
        headers = {"User-Agent": "Zhiyuan/1.0", "Accept-Encoding": "identity"}
        if offset:
            headers["Range"] = f"bytes={offset}-"
            if metadata.get("etag"):
                headers["If-Range"] = metadata["etag"]
            elif metadata.get("last_modified"):
                headers["If-Range"] = metadata["last_modified"]
        request = Request(url, headers=headers)
        try:
            response = urlopen(request, timeout=self.timeout)
        except HTTPError as exc:
            if exc.code == 416 and offset:
                return self._finish(partial, destination, metadata_path, expected_sha256, progress)
            raise DownloadError(f"HTTP 下载失败：{exc.code}") from exc
        with response:
            status = getattr(response, "status", response.getcode())
            content_range = response.headers.get("Content-Range", "")
            resumed = status == 206 and self._range_start(content_range) == offset
            if offset and not resumed:
                offset = 0
            mode = "ab" if resumed else "wb"
            digest = hashlib.sha256()
            if resumed:
                with partial.open("rb") as existing:
                    for block in iter(lambda: existing.read(self.block_size), b""):
                        digest.update(block)
            total = self._total_size(response.headers, offset if resumed else 0)
            current_meta = {
                "url": url,
                "etag": response.headers.get("ETag"),
                "last_modified": response.headers.get("Last-Modified"),
                "total": total,
            }
            metadata_path.write_text(json.dumps(current_meta, ensure_ascii=False), encoding="utf-8")
            completed = offset
            with partial.open(mode) as stream:
                while True:
                    block = response.read(self.block_size)
                    if not block:
                        break
                    stream.write(block)
                    digest.update(block)
                    completed += len(block)
                    if progress:
                        progress(completed, total)
                stream.flush()
                os.fsync(stream.fileno())
        if total is not None and completed != total:
            raise DownloadError(f"下载长度不完整：{completed}/{total}")
        actual = digest.hexdigest()
        if expected_sha256 and actual.lower() != expected_sha256.lower():
            raise DownloadError(f"SHA256 校验失败：期望 {expected_sha256}，实际 {actual}")
        os.replace(partial, destination)
        metadata_path.unlink(missing_ok=True)
        return destination

    def _finish(self, partial: Path, destination: Path, metadata_path: Path,
                expected: str | None, progress) -> Path:
        if not partial.exists():
            raise DownloadError("服务端拒绝续传且本地分片不存在")
        digest = hashlib.sha256()
        with partial.open("rb") as stream:
            for block in iter(lambda: stream.read(self.block_size), b""):
                digest.update(block)
        actual = digest.hexdigest()
        if expected and actual.lower() != expected.lower():
            raise DownloadError("本地分片 SHA256 校验失败")
        if progress:
            progress(partial.stat().st_size, partial.stat().st_size)
        os.replace(partial, destination)
        metadata_path.unlink(missing_ok=True)
        return destination

    @staticmethod
    def _range_start(value: str) -> int | None:
        match = re.match(r"bytes (\d+)-\d+/\d+", value)
        return int(match.group(1)) if match else None

    @staticmethod
    def _total_size(headers, offset: int) -> int | None:
        content_range = headers.get("Content-Range", "")
        match = re.match(r"bytes \d+-\d+/(\d+)", content_range)
        if match:
            return int(match.group(1))
        length = headers.get("Content-Length")
        return offset + int(length) if length is not None else None

    @staticmethod
    def _metadata(path: Path) -> dict:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return {}
