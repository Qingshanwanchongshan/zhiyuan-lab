"""语料清洗与去重（pipeline/data_cleaner.py）。

报告要求：采集回来的 HTML 先抽正文，再清洗去重，输出 JSONL 评测集/语料。
这里只做纯文本层面的处理，不碰数据库，方便单测和批处理。
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Iterable, Sequence

_SPACES = re.compile(r"[ \t\u00a0\u3000]+")
_BLANK_LINES = re.compile(r"\n{3,}")
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_PAGE_NO = re.compile(r"^[-—\s]*(第\s*)?\d{1,4}\s*(页|/|of)?\s*\d{0,4}[-—\s]*$", re.IGNORECASE)
_BOILERPLATE = (
    "版权所有",
    "all rights reserved",
    "转载请注明",
    "本文档仅供",
    "内部资料",
    "confidential",
)


def normalize_whitespace(text: str) -> str:
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    text = _CTRL.sub("", text)
    text = _SPACES.sub(" ", text)
    text = _BLANK_LINES.sub("\n\n", text)
    return text.strip()


def is_boilerplate_line(line: str) -> bool:
    s = line.strip()
    if not s:
        return True
    if _PAGE_NO.match(s):
        return True
    low = s.lower()
    return any(token in low for token in _BOILERPLATE)


def clean_text(text: str, drop_boilerplate: bool = True) -> str:
    text = normalize_whitespace(text)
    if drop_boilerplate:
        kept = [ln for ln in text.split("\n") if not is_boilerplate_line(ln)]
        text = "\n".join(kept).strip()
    return text


def content_hash(text: str) -> str:
    normalized = re.sub(r"\s+", "", text or "")
    return hashlib.sha1(normalized.encode("utf-8")).hexdigest()


def dedupe(records: Sequence[dict], key: str = "text") -> list[dict]:
    seen: set[str] = set()
    out: list[dict] = []
    for record in records:
        text = record.get(key, "") or ""
        digest = content_hash(text)
        if digest in seen:
            continue
        seen.add(digest)
        out.append(record)
    return out


def clean_records(
    records: Iterable[dict],
    key: str = "text",
    min_chars: int = 30,
    max_chars: int = 200_000,
) -> list[dict]:
    """清洗 + 长度过滤 + 去重；保留原有元数据。"""
    cleaned: list[dict] = []
    for record in records:
        text = clean_text(record.get(key, ""))
        if len(text) < min_chars or len(text) > max_chars:
            continue
        item = dict(record)
        item[key] = text
        item["content_hash"] = content_hash(text)
        cleaned.append(item)
    return dedupe(cleaned, key=key)


def to_jsonl(records: Iterable[dict], path: str | Path) -> int:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with open(path, "w", encoding="utf-8") as fh:
        for record in records:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            count += 1
    return count


def from_jsonl(path: str | Path) -> list[dict]:
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]
