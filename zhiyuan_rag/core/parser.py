"""多格式文档解析（core/parser.py）。

统一产出 Block：doc_id、page_no、heading_path、char_start/char_end、text。
- PDF：pdfplumber 取字符，按行聚类；先剔页眉页脚（重复率高 + 位置固定），
  再把表格交给 table_extractor 单独成块，正文按段落合并；
- DOCX：按正文顺序读段落与表格，标题层级来自 Heading 样式；
- Markdown：按 # 标题分段，管道表格单独成块；
- TXT：按空行分段落。

字符偏移都相对“整篇规范化文本”，块与块之间用一个换行符连接，
后面引用定位、父块回溯都靠这两个字段。
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median

from .interfaces import Block
from .table_extractor import Table, build_lines, extract_tables


@dataclass
class _Raw:
    text: str
    kind: str = "text"
    page_no: int = 0
    heading_path: tuple[str, ...] = ()
    meta: dict = field(default_factory=dict)


def _to_blocks(doc_id: str, raws: list[_Raw]) -> list[Block]:
    blocks: list[Block] = []
    pos = 0
    for raw in raws:
        text = raw.text
        if not text.strip():
            continue
        start = pos
        end = pos + len(text)
        blocks.append(
            Block(
                doc_id=doc_id,
                page_no=raw.page_no,
                heading_path=raw.heading_path,
                char_start=start,
                char_end=end,
                text=text,
                kind=raw.kind,
                meta=raw.meta,
            )
        )
        pos = end + 1  # 块之间用换行分隔
    return blocks


def _table_markdown(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    norm = [r + [""] * (width - len(r)) for r in rows]
    lines = ["| " + " | ".join(norm[0]) + " |", "| " + " | ".join("---" for _ in range(width)) + " |"]
    lines += ["| " + " | ".join(r) + " |" for r in norm[1:]]
    return "\n".join(lines)


def _table_summary(rows: list[list[str]], page_no: int = 0, caption: str = "") -> str:
    if not rows:
        return "空表"
    header = "、".join(c for c in rows[0] if c) or "无表头"
    first = "、".join(c for c in rows[1] if c) if len(rows) > 1 else ""
    bits = [f"{caption or '表格'}（第 {page_no} 页）", f"{len(rows)} 行 {len(rows[0])} 列", f"列名：{header}"]
    if first:
        bits.append(f"首行：{first}")
    return "；".join(bits)


def _join_pdf_lines(lines: list[str]) -> str:
    """PDF 换行多数不是语义换行：中文直接拼，英文补空格。"""
    out = ""
    for text in lines:
        if not out:
            out = text
            continue
        if out[-1].isascii() and text[0].isascii():
            out += " " + text
        else:
            out += text
    return out


RECORD_HEADERS = {"成员", "姓名", "会议日期", "日期"}


def _join_cell_lines(lines):
    parts = []
    for line in lines:
        line = line.strip()
        if line:
            if parts and re.match(r"^[^：:、，。]{1,8}组[：:]", line):
                parts.append("；")
            parts.append(line)
    return _join_pdf_lines(parts)


def _pdf_grid_rows(raw_rows):
    """保留缺失的单元格边界，用于区分续行和真正的空单元格。"""
    rows = [row for row in raw_rows if any(row)]
    if not rows:
        return [], False, False
    width = max(map(len, rows))
    padded = [list(row) + [None] * (width - len(row)) for row in rows]
    keep = [i for i in range(width) if any((row[i] or "").strip() for row in padded)]
    rows = [[row[i] for i in keep] for row in padded]
    headers = [(value or "").strip() for value in rows[0]]
    key = next((i for i, label in enumerate(headers) if label in RECORD_HEADERS), None)
    clean_header = len(headers) >= 2 and all(headers) and len(set(headers)) == len(headers)
    clean_grid = clean_header and all(cell is not None for row in rows[1:] for cell in row)
    structured = clean_grid
    logical = []
    if key is not None and clean_header:
        structured = True
        identities = {key, *(i for i, label in enumerate(headers) if label in {"小组", "组别"})}
        active = None
        for row in rows[1:]:
            if row[key] is None and active is not None and not any(row[i] for i in identities):
                for i, value in enumerate(row):
                    if value:
                        active[i].extend(value.splitlines())
            else:
                cells = [(value or "").splitlines() for value in row]
                logical.append(cells)
                active = cells if (row[key] or "").strip() else None
                if row[key] is None:
                    structured = False
        rows = [rows[0], *[[_join_cell_lines(cell) for cell in row] for row in logical]]
    rows = [[_join_cell_lines((value or "").splitlines()) for value in row] for row in rows]
    suspicious = not clean_header or not clean_grid
    return rows, structured, suspicious


class DocumentParser:
    """按扩展名分发；doc_id 为空时用文件名。"""

    def __init__(self, doc_id: str | None = None, min_heading_size_ratio: float = 1.15) -> None:
        self.doc_id = doc_id
        self.min_heading_size_ratio = min_heading_size_ratio
        self.vision_backend = None

    def parse(self, path: str | Path) -> list[Block]:
        p = Path(path)
        doc_id = self.doc_id or p.stem
        suffix = p.suffix.lower()
        self._heading_stack = []
        if suffix == ".pdf":
            raws = self._parse_pdf(p)
            if self.vision_backend is not None:
                raws = self._scan_pages(p, raws)
        elif suffix in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}:
            raws = self._parse_image(p)
        elif suffix == ".docx":
            raws = self._parse_docx(p)
        elif suffix in (".md", ".markdown"):
            raws = self._parse_markdown(p)
        else:
            raws = self._parse_txt(p)
        return _to_blocks(doc_id, raws)

    def _parse_image(self, path, page=1):
        from ..infra.resource import app_data_dir
        from ..services.visual_documents import recognize, store_attachment

        image = store_attachment(path, app_data_dir() / "attachments")
        regions = recognize(image, self.vision_backend)
        raws = []
        for region in regions:
            rows = region["rows"]
            width = max(map(len, rows), default=0)
            normalized = [row + [""] * (width - len(row)) for row in rows]
            raws.append(_Raw(
                text=_table_markdown(normalized) if normalized else region["text"],
                kind=region["kind"], page_no=page,
                meta={"image_path": str(image), "bbox": region["bbox"],
                      "recognition": "vision_unreviewed", "table_rows": normalized},
            ))
        return raws

    def _scan_pages(self, path, raws):
        from uuid import uuid4
        import pypdfium2 as pdfium
        from ..infra.resource import app_data_dir

        populated = {raw.page_no for raw in raws if raw.text.strip()}
        cache = app_data_dir() / "render-cache"
        cache.mkdir(parents=True, exist_ok=True)
        with pdfium.PdfDocument(path) as pdf:
            for index in range(len(pdf)):
                if index + 1 in populated:
                    continue
                image_path = cache / f"{uuid4().hex}.png"
                page = pdf[index]
                bitmap = page.render(scale=2)
                try:
                    bitmap.to_pil().save(image_path)
                    raws.extend(self._parse_image(image_path, index + 1))
                finally:
                    bitmap.close()
                    page.close()
                    image_path.unlink(missing_ok=True)
        return sorted(raws, key=lambda raw: raw.page_no)

    # ------------------------------------------------------------------
    # PDF
    # ------------------------------------------------------------------
    def _parse_pdf(self, path: Path) -> list[_Raw]:
        from pypdf import PdfReader

        with path.open("rb") as stream:
            reader = PdfReader(stream)
            if reader.is_encrypted:
                raise ValueError("暂不支持加密 PDF")
            try:
                import pdfplumber
            except ImportError:
                return [
                    _Raw(text=page.extract_text() or "", page_no=pno)
                    for pno, page in enumerate(reader.pages, start=1)
                ]
            return self._pdf_layout_pages(path, reader, pdfplumber)

    def _pdf_layout_pages(self, path: Path, reader, pdfplumber) -> list[_Raw]:
        pages: list[dict] = []
        with pdfplumber.open(str(path)) as pdf:
            for pno, page in enumerate(pdf.pages, start=1):
                chars = [c for c in page.chars if str(c.get("text", "")).strip()]
                pages.append(
                    {
                        "pno": pno,
                        "height": float(page.height),
                        "chars": chars,
                        "lines": build_lines(chars),
                        "tables": self._page_tables(page, pno),
                    }
                )

        repeated = self._repeated_edge_lines(pages)
        size_counter = Counter(round(float(c["size"]) * 2) / 2 for page in pages for c in page["chars"])
        line_sizes = Counter()
        long_sizes = []
        for page in pages:
            for ln in page["lines"]:
                sz = round(median(float(c["size"]) for seg in ln["segments"] for c in seg) * 2) / 2
                line_sizes[sz] += 1
                if len(ln["text"]) >= 20:
                    long_sizes.append(sz)
        total_lines = sum(line_sizes.values()) or 1
        body_size = median(long_sizes) if long_sizes else (
            size_counter.most_common(1)[0][0] if size_counter else 10.0
        )
        big_sizes = sorted(
            (
                s for s in size_counter
                if s >= body_size * 1.1 and s - body_size >= 1.0
                and not (line_sizes[s] >= 5 and line_sizes[s] / total_lines >= 0.25)
            ),
            reverse=True,
        )
        level_of = {s: min(idx + 1, 3) for idx, s in enumerate(big_sizes)}

        raws: list[_Raw] = []
        for page in pages:
            pno = page["pno"]
            height = page["height"]
            kept_lines = [
                ln for ln in page["lines"] if not self._is_edge_noise(ln, height, repeated, pno)
            ]
            lines = build_lines([c for ln in kept_lines for seg in ln["segments"] for c in seg])
            items = self._layout_items(lines, page["tables"])
            lh = max(6.0, median(ln["bottom"] - ln["top"] for ln in lines)) if lines else 10.0

            buffer: list[str] = []
            prev_bottom: float | None = None

            def flush() -> None:
                nonlocal buffer, prev_bottom
                if buffer:
                    raws.append(
                        _Raw(
                            text=_join_pdf_lines(buffer),
                            page_no=pno,
                            heading_path=self._current_heading(),
                        )
                    )
                    buffer = []
                prev_bottom = None

            for kind, obj in items:
                if kind == "table":
                    flush()
                    md = obj.to_markdown()
                    raws.append(
                        _Raw(
                            text=md,
                            kind="table" if obj.n_cols >= 2 else "degraded_table",
                            page_no=pno,
                            heading_path=self._current_heading(),
                            meta={"table_summary": obj.summary(), "caption": obj.caption,
                                  "table_rows": obj.rows if obj.structured else []},
                        )
                    )
                    continue

                line = obj
                level = self._pdf_heading_level(line, level_of, pno)
                if level:
                    flush()
                    title = line["text"].strip()
                    self._push_heading(title, level)
                    raws.append(
                        _Raw(text=title, page_no=pno, heading_path=self._current_heading())
                    )
                    continue

                if buffer and prev_bottom is not None and line["top"] - prev_bottom > lh * 1.8:
                    flush()
                buffer.append(line["text"])
                prev_bottom = line["bottom"]

            flush()
            if not page["lines"]:
                text = reader.pages[pno - 1].extract_text() or ""
                if text.strip():
                    raws.append(_Raw(text=text, page_no=pno))
        return raws

    @staticmethod
    def _page_tables(page, pno: int) -> list:
        """优先用 pdfplumber 的框线表格；无框的退回字符坐标聚类。"""
        def find(settings=None):
            try:
                found = page.find_tables(settings)
            except Exception:
                return []
            result = []
            for grid in found:
                try:
                    rows, structured, suspicious = _pdf_grid_rows(grid.extract())
                except Exception:
                    continue
                if len(rows) >= 2 and len(rows[0]) >= 2 and sum(bool(c) for r in rows for c in r) >= 4:
                    result.append((Table(rows=rows, bbox=tuple(grid.bbox), page_no=pno,
                                         structured=structured), suspicious))
            return result

        def overlaps(a, b):
            x, y, right, bottom = a.bbox
            u, v, end, lower = b.bbox
            intersection = max(0, min(right, end) - max(x, u)) * max(0, min(bottom, lower) - max(y, v))
            return intersection > 0.5 * min((right - x) * (bottom - y), (end - u) * (lower - v))

        found = find()
        repaired = []
        if not found or any(suspicious for _, suspicious in found):
            for table, _ in find(dict(snap_tolerance=5, join_tolerance=5, intersection_tolerance=5)):
                if table.structured and RECORD_HEADERS.intersection(table.rows[0]) and not any(
                    overlaps(table, original) for original, suspicious in found if not suspicious
                ):
                    repaired.append(table)
        tables = [original for original, _ in found if not any(overlaps(original, table) for table in repaired)]
        tables.extend(repaired)
        if not tables:
            tables = extract_tables(page.chars, page_no=pno)
        return tables

    @staticmethod
    def _layout_items(lines: list[dict], tables: list) -> list[tuple[str, object]]:
        """把表格区域从正文行里扣掉，并按纵坐标合并成一条阅读顺序。"""
        consumed: set[int] = set()
        for table in tables:
            x0, y0, x1, y1 = table.bbox
            for idx, ln in enumerate(lines):
                cx = (ln["x0"] + ln["x1"]) / 2
                cy = (ln["top"] + ln["bottom"]) / 2
                if x0 - 2 <= cx <= x1 + 2 and y0 - 2 <= cy <= y1 + 2:
                    consumed.add(idx)
            caps = [
                i
                for i, ln in enumerate(lines)
                if i not in consumed
                and ln["text"].strip().startswith(("表", "Table"))
                and 0 <= y0 - ln["bottom"] < 26
            ]
            if caps:
                ci = max(caps, key=lambda i: lines[i]["bottom"])
                consumed.add(ci)
                table.caption = lines[ci]["text"].strip()

        items: list[tuple[str, object]] = [("line", ln) for i, ln in enumerate(lines) if i not in consumed]
        items += [("table", t) for t in tables]
        items.sort(key=lambda it: it[1]["top"] if it[0] == "line" else it[1].bbox[1])
        return items

    def _repeated_edge_lines(self, pages: list[dict]) -> set[str]:
        """找出多页重复、且位于页面上下边缘的行文本。"""
        if len(pages) < 2:
            return set()
        counter: Counter[str] = Counter()
        for page in pages:
            h = page["height"]
            seen = set()
            for ln in page["lines"]:
                top = ln["top"]
                if top < h * 0.09 or ln["bottom"] > h * 0.91:
                    key = re.sub(r"\d+", "#", ln["text"].strip())
                    if key and key not in seen:
                        counter[key] += 1
                        seen.add(key)
        threshold = max(2, int(len(pages) * 0.5))
        return {k for k, v in counter.items() if v >= threshold}

    def _is_edge_noise(self, line: dict, height: float, repeated: set[str], pno: int) -> bool:
        at_edge = line["top"] < height * 0.09 or line["bottom"] > height * 0.91
        key = re.sub(r"\d+", "#", line["text"].strip())
        if at_edge and key in repeated:
            return True
        # 页脚纯页码或 2/10 格式
        if line["bottom"] > height * 0.90 and re.fullmatch(r"[-—\s]*\d{1,4}(?:\s*/\s*\d{1,4})?[-—\s]*", line["text"].strip()):
            return True
        return False

    def _pdf_heading_level(self, line: dict, level_of: dict[float, int], pno: int) -> int:
        """按字号分档 + 编号结构判标题：避免把正文折行或封面误判为章节。"""
        if pno <= 1:
            return 0
        text = line["text"].strip()
        if not text or len(text) > 36:
            return 0
        if text.endswith(("。", "，", "；", "：", ".", ",", ";", ":", "的", "了", "和", "与")):
            return 0
        # 行内出现句号/分号/冒号后仍有内容，通常是折行正文而非标题
        if re.search(r"[。；！？!?]", text):
            return 0
        if "，" in text and len(text) > 16:
            return 0
        numbered = bool(re.match(
            r"^(?:\d+(?:\.\d+)*[.、\s]|[一二三四五六七八九十]+[、.]|[（(][一二三四五六七八九十\d]+[）)]|第[一二三四五六七八九十\d]+[章节条款]|附件\s*\d+)",
            text,
        ))
        size = round(max(float(c["size"]) for seg in line["segments"] for c in seg) * 2) / 2
        level = level_of.get(size, 0)
        if not level:
            if numbered and len(text) <= 28:
                if re.match(r"^[一二三四五六七八九十]+[、.]|第[一二三四五六七八九十\d]+章|附件\s*\d+", text):
                    return 1
                if re.match(r"^[（(][一二三四五六七八九十]+[）)]", text):
                    return 2
                if re.match(r"^[（(]\d+[）)]", text) and len(text) <= 22:
                    return 3
            return 0
        if not numbered and len(text) > 26:
            return 0
        # 有编号的标题按编号深度定层级，比字号更可靠
        m = re.match(r"^(\d+(?:\.\d+)*)[.、]?\s+", text)
        if m:
            level = min(m.group(1).count(".") + 1, 4)
        return level

    # ------------------------------------------------------------------
    # DOCX
    # ------------------------------------------------------------------
    def _parse_docx(self, path: Path) -> list[_Raw]:
        import docx
        from docx.table import Table as DocxTable
        from docx.text.paragraph import Paragraph

        document = docx.Document(str(path))
        raws: list[_Raw] = []
        self._heading_stack: list[str] = []

        body = document.element.body
        for child in body.iterchildren():
            tag = child.tag.split("}")[-1]
            if tag == "p":
                para = Paragraph(child, document)
                text = para.text.strip()
                if not text:
                    continue
                level = self._docx_heading_level(para)
                if level:
                    self._heading_stack = self._heading_stack[: level - 1] + [text]
                raws.append(
                    _Raw(text=text, heading_path=tuple(self._heading_stack), meta={"style": para.style.name})
                )
            elif tag == "tbl":
                table = DocxTable(child, document)
                rows = [[cell.text.strip() for cell in row.cells] for row in table.rows]
                if not rows:
                    continue
                caption = raws[-1].text if raws and raws[-1].text.startswith("表") else ""
                raws.append(
                    _Raw(
                        text=_table_markdown(rows),
                        kind="table",
                        heading_path=tuple(self._heading_stack),
                        meta={"table_summary": _table_summary(rows, 0, caption)},
                    )
                )
        return raws

    @staticmethod
    def _docx_heading_level(para) -> int:
        name = (para.style.name or "").lower()
        m = re.search(r"(?:heading|标题)\s*(\d+)", name)
        if m:
            return min(int(m.group(1)), 6)
        # 大纲级别兜底
        try:
            ppr = para._p.pPr
            if ppr is not None and ppr.outlineLvl is not None:
                return min(int(ppr.outlineLvl.val) + 1, 6)
        except Exception:
            pass
        return 0

    # ------------------------------------------------------------------
    # Markdown / TXT
    # ------------------------------------------------------------------
    def _parse_markdown(self, path: Path) -> list[_Raw]:
        text = path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
        lines = text.split("\n")
        raws: list[_Raw] = []
        stack: list[str] = []
        i = 0
        while i < len(lines):
            line = lines[i]
            stripped = line.strip()
            if not stripped:
                i += 1
                continue
            m = re.match(r"^(#{1,6})\s+(.*)$", stripped)
            if m:
                level = len(m.group(1))
                title = m.group(2).strip()
                stack = stack[: level - 1] + [title]
                raws.append(_Raw(text=title, heading_path=tuple(stack)))
                i += 1
                continue
            if stripped.startswith("|"):
                block, i = self._read_md_table(lines, i)
                rows = self._parse_md_rows(block)
                if rows:
                    raws.append(
                        _Raw(
                            text=_table_markdown(rows),
                            kind="table",
                            heading_path=tuple(stack),
                            meta={"table_summary": _table_summary(rows)},
                        )
                    )
                continue
            para = [stripped]
            i += 1
            while i < len(lines):
                nxt = lines[i].strip()
                if not nxt or nxt.startswith("#") or nxt.startswith("|"):
                    break
                para.append(nxt)
                i += 1
            raws.append(_Raw(text="\n".join(para), heading_path=tuple(stack)))
        return raws

    @staticmethod
    def _read_md_table(lines: list[str], i: int) -> tuple[list[str], int]:
        block = []
        while i < len(lines) and lines[i].strip().startswith("|"):
            block.append(lines[i].strip())
            i += 1
        return block, i

    @staticmethod
    def _parse_md_rows(block: list[str]) -> list[list[str]]:
        rows: list[list[str]] = []
        for line in block:
            if re.fullmatch(r"\|[\s:\-|]+\|", line):
                continue
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if cells:
                rows.append(cells)
        return rows

    def _parse_txt(self, path: Path) -> list[_Raw]:
        text = path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
        raws: list[_Raw] = []
        for block in re.split(r"\n\s*\n", text):
            block = block.strip()
            if block:
                raws.append(_Raw(text=block))
        return raws

    # ------------------------------------------------------------------
    # 标题栈
    # ------------------------------------------------------------------
    def _current_heading(self) -> tuple[str, ...]:
        return tuple(getattr(self, "_heading_stack", ()))

    def _push_heading(self, title: str, level: int = 1) -> None:
        stack = list(getattr(self, "_heading_stack", ()))
        stack = stack[: max(0, level - 1)]
        stack.append(title)
        self._heading_stack = stack[-3:]
