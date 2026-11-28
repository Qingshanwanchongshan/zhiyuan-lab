"""PDF 表格的坐标聚类还原（core/table_extractor.py）。

报告 5.3 第 1 条：无边框表格只能靠字符坐标做启发式判定——
先按 y 聚类成行，再按 x 聚类成列，列间距明显大于字符间距的位置判成跨列；
还原失败时降级为文本行，块上标 degraded，允许后续检索但答不了“第几行第几列”。

输入是 pdfplumber 的 page.chars（每项含 text/x0/x1/top/bottom/size），
所以本模块不直接依赖 pdfplumber，单测可以用人工构造的字符跑。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from statistics import median

from .interfaces import Block

CAPTION_PREFIX = ("表", "Table", "TABLE")


@dataclass
class Table:
    rows: list[list[str]]
    bbox: tuple[float, float, float, float]
    page_no: int = 0
    caption: str = ""
    line_span: tuple[int, int] = (0, 0)
    merged_cells: int = 0
    meta: dict = field(default_factory=dict)
    structured: bool = False

    @property
    def n_rows(self) -> int:
        return len(self.rows)

    @property
    def n_cols(self) -> int:
        return max((len(r) for r in self.rows), default=0)

    def to_markdown(self) -> str:
        if not self.rows:
            return ""
        width = self.n_cols
        norm = [r + [""] * (width - len(r)) for r in self.rows]
        header = "| " + " | ".join(c.replace("|", "\\|") for c in norm[0]) + " |"
        sep = "| " + " | ".join("---" for _ in range(width)) + " |"
        body = [
            "| " + " | ".join(c.replace("|", "\\|") for c in row) + " |"
            for row in norm[1:]
        ]
        return "\n".join([header, sep, *body])

    def summary(self) -> str:
        if not self.rows:
            return f"{self.caption or '表格'}（第 {self.page_no} 页）：空表"
        header = "、".join(c for c in self.rows[0] if c) or "无表头"
        first = "、".join(c for c in self.rows[1] if c) if len(self.rows) > 1 else ""
        parts = [
            f"{self.caption or '表格'}（第 {self.page_no} 页）",
            f"{self.n_rows} 行 {self.n_cols} 列",
            f"列名：{header}",
        ]
        if first:
            parts.append(f"首行：{first}")
        return "；".join(parts)


def _median_char_width(chars: list[dict]) -> float:
    widths = [float(c["x1"]) - float(c["x0"]) for c in chars if str(c.get("text", "")).strip()]
    return median(widths) if widths else 8.0


def build_lines(chars: list[dict], line_tol: float | None = None) -> list[dict]:
    """把字符按 y 聚成行，行内按 x 排序并补空格。"""
    chars = [c for c in chars if str(c.get("text", "")).strip()]
    if not chars:
        return []
    mw = _median_char_width(chars)
    tol = line_tol or max(2.0, mw * 0.5)

    ordered = sorted(chars, key=lambda c: (round(float(c["top"]), 1), float(c["x0"])))
    rows: list[list[dict]] = []
    for ch in ordered:
        top = float(ch["top"])
        if rows and abs(top - float(rows[-1][0]["top"])) <= tol:
            rows[-1].append(ch)
        else:
            rows.append([ch])

    lines: list[dict] = []
    for row in rows:
        row.sort(key=lambda c: float(c["x0"]))
        text_parts: list[str] = [str(row[0]["text"])]
        segments: list[list[dict]] = [[row[0]]]
        prev_x1 = float(row[0]["x1"])
        for ch in row[1:]:
            gap = float(ch["x0"]) - prev_x1
            if gap > max(4.0, mw * 1.2):
                segments.append([])
            if gap > max(3.0, mw * 0.45):
                text_parts.append(" ")
            text_parts.append(str(ch["text"]))
            segments[-1].append(ch)
            prev_x1 = float(ch["x1"])
        lines.append(
            {
                "text": "".join(text_parts).strip(),
                "top": min(float(c["top"]) for c in row),
                "bottom": max(float(c["bottom"]) for c in row),
                "x0": min(float(c["x0"]) for c in row),
                "x1": max(float(c["x1"]) for c in row),
                "segments": segments,
            }
        )
    return lines


def _column_regions(segments: list[list[dict]], gap_tol: float) -> list[tuple[float, float]]:
    """按字符段的 x 覆盖区间投影，空白间隔处切列；比按 x0 聚类稳。"""
    intervals = sorted((float(s[0]["x0"]), float(s[-1]["x1"])) for s in segments)
    merged: list[tuple[float, float]] = []
    for x0, x1 in intervals:
        if merged and x0 - merged[-1][1] <= gap_tol:
            merged[-1] = (merged[-1][0], max(merged[-1][1], x1))
        else:
            merged.append((x0, x1))
    return merged


def _segment_column(seg: list[dict], regions: list[tuple[float, float]]) -> int:
    x0, x1 = float(seg[0]["x0"]), float(seg[-1]["x1"])
    best, best_overlap = 0, -1.0
    for i, (a, b) in enumerate(regions):
        overlap = min(x1, b) - max(x0, a)
        if overlap > best_overlap:
            best, best_overlap = i, overlap
    if best_overlap <= 0:  # 完全落在空隙里，就近归列
        center = (x0 + x1) / 2
        best = min(range(len(regions)), key=lambda i: abs((regions[i][0] + regions[i][1]) / 2 - center))
    return best


def _is_table_line(line: dict) -> bool:
    segs = line["segments"]
    if len(segs) < 2:
        return False
    # 表单式行（“课程名称： xxx”）不算表格
    first = "".join(str(c["text"]) for c in segs[0]).strip()
    return not first.endswith(("：", ":"))


def extract_tables(
    chars: list[dict],
    page_no: int = 0,
    line_tol: float | None = None,
) -> list[Table]:
    lines = build_lines(chars, line_tol)
    if not lines:
        return []
    mw = _median_char_width(chars)

    tables: list[Table] = []
    i = 0
    while i < len(lines):
        if not _is_table_line(lines[i]):
            i += 1
            continue
        j = i
        while (
            j + 1 < len(lines)
            and _is_table_line(lines[j + 1])
            and lines[j + 1]["top"] - lines[j]["bottom"] <= max(6.0, mw * 1.5)
        ):
            j += 1
        if j - i + 1 < 2:  # 单行多段不算表格
            i += 1
            continue

        block = lines[i : j + 1]
        segs = [seg for line in block for seg in line["segments"]]
        regions = _column_regions(segs, gap_tol=max(3.0, mw * 0.6))
        if len(regions) < 2:
            i = j + 1
            continue

        rows: list[list[str]] = []
        merged = 0
        for line in block:
            cells = [""] * len(regions)
            for seg in line["segments"]:
                text = "".join(str(c["text"]) for c in seg).strip()
                ci = _segment_column(seg, regions)
                if cells[ci]:
                    cells[ci] += " " + text
                else:
                    cells[ci] = text
                width = float(seg[-1]["x1"]) - float(seg[0]["x0"])
                if width > (regions[ci][1] - regions[ci][0]) * 1.4:
                    merged += 1
            rows.append(cells)

        caption = ""
        if i > 0 and lines[i - 1]["text"].startswith(CAPTION_PREFIX):
            caption = lines[i - 1]["text"]
            i -= 1  # 表题也算表格的一部分，避免正文重复

        non_empty = sum(1 for row in rows for cell in row if cell)
        if non_empty < 4 or (len(regions) < 3 and len(rows) < 3):
            i = j + 1
            continue

        bbox = (
            min(line["x0"] for line in block),
            block[0]["top"],
            max(line["x1"] for line in block),
            block[-1]["bottom"],
        )
        tables.append(
            Table(
                rows=rows,
                bbox=bbox,
                page_no=page_no,
                caption=caption,
                line_span=(i, j),
                merged_cells=merged,
            )
        )
        i = j + 1

    return tables


class TableExtractor:
    """Protocol 适配器：把一页的表格转成 Block（偏移由解析器回填）。"""

    def __init__(self, doc_id: str = "", heading_path: tuple[str, ...] = (), page_no: int = 0) -> None:
        self.doc_id = doc_id
        self.heading_path = heading_path
        self.page_no = page_no

    def extract(self, page) -> list[Block]:
        chars = getattr(page, "chars", page if isinstance(page, list) else [])
        blocks: list[Block] = []
        for table in extract_tables(chars, page_no=self.page_no):
            md = table.to_markdown()
            blocks.append(
                Block(
                    doc_id=self.doc_id,
                    page_no=self.page_no,
                    heading_path=self.heading_path,
                    char_start=0,
                    char_end=len(md),
                    text=md,
                    kind="table" if table.n_cols >= 2 else "degraded_table",
                    meta={"table_summary": table.summary(), "merged_cells": table.merged_cells},
                )
            )
        return blocks
