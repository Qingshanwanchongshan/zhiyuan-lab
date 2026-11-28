"""父子层级切分（core/splitter.py）。

策略（报告 5.3 第 2 条）：
- 先按 heading_path 分段，段内再切约 200 字的子块；
- 连续子块合并成约 800 字的父块，父块不跨章节；
- 子块存向量用于检索，父块存原文用于上下文召回；
- 命中子块后回溯父块，再按 char 区间裁相邻段落（由上层做）。

保留完整表格，并为结构可靠的表格补充带列名的行级子块。
"""
from __future__ import annotations

from typing import Sequence

from .interfaces import Block, Chunk

SENT_END = "。！？!?；;…\n"
SOFT_BREAK = "，,、 \t）)】」"


def estimate_tokens(text: str) -> int:
    """粗略 token 数：中文按字计，英文按 4 字符 1 token 折中。"""
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = len(text) - cjk
    return cjk + max(1, other // 4) if other else cjk


def _split_text(text: str, target: int) -> list[tuple[int, int]]:
    """把一段文本切成约 target 字的片段，尽量落在句末标点上。"""
    n = len(text)
    if n <= target:
        return [(0, n)]

    pieces: list[tuple[int, int]] = []
    start = 0
    while start < n:
        end = min(n, start + target)
        if end < n:
            lo = start + int(target * 0.6)
            hi = min(n, start + int(target * 1.3))
            cut = None
            for i in range(hi - 1, lo - 1, -1):
                if text[i] in SENT_END:
                    cut = i + 1
                    break
            if cut is None:
                for i in range(hi - 1, lo - 1, -1):
                    if text[i] in SOFT_BREAK:
                        cut = i + 1
                        break
            if cut is not None:
                end = cut
        pieces.append((start, end))
        start = end
    return pieces


class TextSplitter:
    """按父子层级把 Block 序列切成 Chunk 序列。"""

    def split(
        self,
        blocks: Sequence[Block],
        child: int = 200,
        parent: int = 800,
    ) -> list[Chunk]:
        if child <= 0 or parent < child:
            raise ValueError("child/parent 参数不合法")

        raw_children: list[Chunk] = []
        table_rows: list[Chunk] = []
        seq = 0
        for block in blocks:
            text = block.text or ""
            if not text.strip():
                continue

            if block.kind in {"table", "degraded_table"}:
                spans = [(0, len(text))]
                splittable = False
            else:
                spans = _split_text(text, child)
                splittable = True

            for piece_no, (start, end) in enumerate(spans):
                piece = text[start:end]
                if not piece.strip():
                    continue
                seq += 1
                raw_children.append(
                    Chunk(
                        chunk_id=f"{block.doc_id}#c{seq:05d}",
                        doc_id=block.doc_id,
                        text=piece,
                        page_no=block.page_no,
                        heading_path=block.heading_path,
                        char_start=block.char_start + start,
                        char_end=block.char_start + end,
                        token_count=estimate_tokens(piece),
                        kind=block.kind,
                        meta={
                            "block_kind": block.kind,
                            "new_block": piece_no == 0,
                            "splittable": splittable,
                            **{k: v for k, v in block.meta.items()
                               if k in {"table_summary", "image_path", "bbox", "recognition"}},
                        },
                    )
                )
            if block.kind == "table" and block.meta.get("table_rows"):
                table_rows.extend(self._table_rows(block, raw_children[-1]))

        return self._group_parents(raw_children, parent) + table_rows

    @staticmethod
    def _table_rows(block: Block, table: Chunk) -> list[Chunk]:
        headers, *rows = block.meta["table_rows"]
        header, separator, *lines = block.text.split("\n")
        if len(rows) != len(lines):
            return []
        start = block.char_start + len(header) + len(separator) + 2
        result = []
        for number, (cells, line) in enumerate(zip(rows, lines), 1):
            fields = dict(zip(headers, cells))
            end = start + len(line)
            text = "｜".join(f"{label}：{value}" for label, value in fields.items())
            result.append(Chunk(
                chunk_id=f"{table.chunk_id}-row-{number}", doc_id=block.doc_id,
                text=text, page_no=block.page_no, heading_path=block.heading_path,
                char_start=start, char_end=end, parent_id=table.chunk_id,
                token_count=estimate_tokens(text), kind="table_row",
                meta={"fields": fields, "row_number": number,
                      **{key: value for key, value in block.meta.items()
                         if key in {"image_path", "bbox", "recognition"}}},
            ))
            start = end + 1
        return result

    # ------------------------------------------------------------------
    def _group_parents(self, children: list[Chunk], parent_size: int) -> list[Chunk]:
        parents: list[Chunk] = []

        current: list[Chunk] = []
        current_len = 0
        current_section: tuple[str, ...] | None = None
        pseq = 0

        def flush() -> None:
            nonlocal current, current_len, pseq
            if not current:
                return
            pseq += 1
            parts: list[str] = []
            for i, ch in enumerate(current):
                if i and ch.meta.get("new_block"):
                    parts.append("\n")
                parts.append(ch.text)
            text = "".join(parts)
            pid = f"{current[0].doc_id}#p{pseq:05d}"
            parent_chunk = Chunk(
                chunk_id=pid,
                doc_id=current[0].doc_id,
                text=text,
                page_no=current[0].page_no,
                heading_path=current[0].heading_path,
                char_start=current[0].char_start,
                char_end=current[-1].char_end,
                parent_id=None,
                token_count=estimate_tokens(text),
                kind="parent",
                meta={"children": [c.chunk_id for c in current]},
            )
            for ch in current:
                ch.parent_id = pid
            parents.append(parent_chunk)
            current = []
            current_len = 0

        for ch in children:
            if current and (
                ch.heading_path != current_section
                or ch.doc_id != current[0].doc_id
                or ch.page_no != current[0].page_no
            ):
                flush()
            if current and current_len + len(ch.text) > parent_size:
                flush()
            if not current:
                current_section = ch.heading_path
            current.append(ch)
            current_len += len(ch.text) + (1 if ch.meta.get("new_block") else 0)
            if current_len >= parent_size:
                flush()

        flush()
        return parents + children
