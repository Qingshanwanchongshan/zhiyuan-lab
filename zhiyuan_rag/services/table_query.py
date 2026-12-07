"""Deterministic structured table query engine for zero-hallucination table analytics."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import re

from .document_tools import table_rows
from .qa_service import Source


def _parse_decimal(value: str) -> Decimal | None:
    text = str(value or "").strip().replace(",", "").replace("，", "")
    # Extract leading/sole number (tolerates units like '分', '元', '人', '%')
    match = re.fullmatch(r"([+-]?\d+(?:\.\d+)?)\s*(%|分|元|万元|人|名|项|天|小时|次)?", text)
    if not match:
        return None
    try:
        num = Decimal(match[1])
    except InvalidOperation:
        return None
    if not num.is_finite():
        return None
    return num / Decimal(100) if match[2] == "%" else num


def _fmt_num(value: Decimal) -> str:
    text = format(value.normalize() if value == value.to_integral() else value.quantize(Decimal("0.0001")), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


@dataclass(frozen=True)
class WorkspaceTable:
    doc_id: str
    title: str
    block_index: int
    page_no: int
    section: str
    headers: list[str]
    rows: list[list[str]]
    raw_text: str


def list_workspace_tables(service, doc_id: str | None = None) -> list[WorkspaceTable]:
    """Enumerate all Markdown/structured tables across the active workspace or one document."""
    service.sync_workspace()
    results: list[WorkspaceTable] = []
    doc_ids = [doc_id] if doc_id is not None else list(service.store.documents.keys())
    for key in doc_ids:
        record = service.store.documents.get(key)
        if record is None:
            continue
        title = service.origins.get(key, record.title)
        for index, block in enumerate(service.store.blocks.get(key, [])):
            if block.kind not in {"table", "degraded_table"}:
                continue
            parsed = block.meta.get("table_rows") or table_rows(block.text)
            if not parsed or len(parsed) < 2:
                continue
            headers = [str(c).strip() for c in parsed[0]]
            body = [[str(c).strip() for c in row] for row in parsed[1:]]
            width = len(headers)
            body = [row + [""] * (width - len(row)) if len(row) < width else row[:width] for row in body]
            results.append(WorkspaceTable(
                doc_id=key,
                title=title,
                block_index=index,
                page_no=block.page_no,
                section=block.heading_path[-1] if block.heading_path else "",
                headers=headers,
                rows=body,
                raw_text=block.text,
            ))
    return results


def _match_filter(cell_value: str, condition) -> bool:
    if isinstance(condition, dict):
        op = str(condition.get("op", "contains")).lower()
        target = condition.get("value", "")
    else:
        op = "contains"
        target = condition
    cell = str(cell_value or "").strip()
    if op == "eq":
        return cell.casefold() == str(target).strip().casefold()
    if op == "contains":
        return str(target).strip().casefold() in cell.casefold()
    left = _parse_decimal(cell)
    right = _parse_decimal(str(target))
    if left is None or right is None:
        return False
    if op == "gt":
        return left > right
    if op == "gte":
        return left >= right
    if op == "lt":
        return left < right
    if op == "lte":
        return left <= right
    raise ValueError(f"不支持的过滤操作符：{op}")


def _resolve_column(headers: list[str], name: str) -> int:
    target = name.strip().casefold()
    for idx, col in enumerate(headers):
        if col.strip().casefold() == target:
            return idx
    for idx, col in enumerate(headers):
        if target in col.strip().casefold():
            return idx
    raise ValueError(f"表格中不存在列「{name}」，可选列：{'、'.join(headers)}")


def _table_source(table: WorkspaceTable, row_label: str = "") -> Source:
    return Source(
        title=table.title,
        page=table.page_no,
        text=table.raw_text,
        start=0,
        end=len(table.raw_text),
        chunk_id="",
        section=table.section,
        row_label=row_label or f"表格 #{table.block_index + 1}",
    )


def query_table(
    service,
    *,
    doc_id: str | None = None,
    table_index: int = 0,
    filters: dict | None = None,
    agg: str = "list",
    target_column: str | None = None,
    group_by: str | None = None,
    sort_by: str | None = None,
    descending: bool = True,
    limit: int = 15,
) -> tuple[str, list[Source]]:
    """Run deterministic filtering, ranking, and Decimal aggregation over a workspace table."""
    tables = list_workspace_tables(service, doc_id=doc_id)
    if not tables:
        raise ValueError("当前范围内没有可查询的结构化表格")
    if not (0 <= table_index < len(tables)):
        raise ValueError(f"表格序号超出范围（共有 {len(tables)} 张表，序号 0 至 {len(tables) - 1}）")
    table = tables[table_index]

    # Filter rows
    matched_indices = list(range(len(table.rows)))
    if filters:
        for col_name, cond in filters.items():
            col_idx = _resolve_column(table.headers, str(col_name))
            matched_indices = [i for i in matched_indices if _match_filter(table.rows[i][col_idx], cond)]
    matched_rows = [(i + 1, table.rows[i]) for i in matched_indices]

    agg_mode = (agg or "list").strip().lower()
    header_desc = f"来源：《{table.title}》（共 {len(table.rows)} 行，命中 {len(matched_rows)} 行）"

    if not matched_rows:
        return f"{header_desc}\n未找到满足条件的表格记录。", [_table_source(table)]

    if agg_mode == "count":
        return f"{header_desc}\n满足条件的记录数：{len(matched_rows)} 条。", [_table_source(table)]

    if agg_mode in {"sum", "avg", "max", "min"}:
        if not target_column:
            raise ValueError(f"聚合方式 {agg_mode} 需要指定 target_column")
        col_idx = _resolve_column(table.headers, target_column)
        col_title = table.headers[col_idx]
        parsed: list[tuple[int, Decimal, list[str]]] = []
        skipped = 0
        for row_no, row in matched_rows:
            val = _parse_decimal(row[col_idx])
            if val is None:
                skipped += 1
            else:
                parsed.append((row_no, val, row))
        if not parsed:
            raise ValueError(f"列「{col_title}」在命中行中没有可计算的数值")
        total = sum((v for _, v, _ in parsed), Decimal(0))
        note = f"（已忽略 {skipped} 条非数值行）" if skipped else ""
        if agg_mode == "sum":
            body = f"列「{col_title}」合计：{_fmt_num(total)}（基于 {len(parsed)} 条数值记录）{note}"
        elif agg_mode == "avg":
            avg_val = total / Decimal(len(parsed))
            body = f"列「{col_title}」平均值：{_fmt_num(avg_val)}（合计 {_fmt_num(total)} / {len(parsed)} 条）{note}"
        elif agg_mode == "max":
            best_no, best_val, best_row = max(parsed, key=lambda x: x[1])
            row_desc = "｜".join(f"{h}：{v}" for h, v in zip(table.headers, best_row))
            body = f"列「{col_title}」最大值：{_fmt_num(best_val)}（第 {best_no} 行：{row_desc}）{note}"
        else:
            best_no, best_val, best_row = min(parsed, key=lambda x: x[1])
            row_desc = "｜".join(f"{h}：{v}" for h, v in zip(table.headers, best_row))
            body = f"列「{col_title}」最小值：{_fmt_num(best_val)}（第 {best_no} 行：{row_desc}）{note}"
        return f"{header_desc}\n{body}", [_table_source(table, f"列「{col_title}」统计")]

    if agg_mode in {"group_count", "group_sum"}:
        if not group_by:
            raise ValueError(f"分组统计 {agg_mode} 需要指定 group_by 列")
        g_idx = _resolve_column(table.headers, group_by)
        g_title = table.headers[g_idx]
        if agg_mode == "group_count":
            counts: dict[str, int] = defaultdict(int)
            for _, row in matched_rows:
                counts[row[g_idx] or "（空）"] += 1
            ordered = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
            lines = [f"- {k}：{v} 条" for k, v in ordered]
            return f"{header_desc}\n按「{g_title}」分组计数：\n" + "\n".join(lines), [_table_source(table)]
        if not target_column:
            raise ValueError("group_sum 需要同时指定 target_column")
        t_idx = _resolve_column(table.headers, target_column)
        t_title = table.headers[t_idx]
        sums: dict[str, Decimal] = defaultdict(lambda: Decimal(0))
        valid_counts: dict[str, int] = defaultdict(int)
        for _, row in matched_rows:
            val = _parse_decimal(row[t_idx])
            if val is not None:
                key_label = row[g_idx] or "（空）"
                sums[key_label] += val
                valid_counts[key_label] += 1
        ordered = sorted(sums.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
        lines = [f"- {k}：{_fmt_num(v)}（{valid_counts[k]} 条）" for k, v in ordered]
        return f"{header_desc}\n按「{g_title}」汇总「{t_title}」：\n" + "\n".join(lines), [_table_source(table)]

    # Default: list / rank
    if sort_by:
        s_idx = _resolve_column(table.headers, sort_by)

        def sort_key(pair):
            val = _parse_decimal(pair[1][s_idx])
            return (1, val) if val is not None else (0, Decimal(0))

        matched_rows.sort(key=sort_key, reverse=bool(descending))
    shown = matched_rows[:max(1, min(int(limit), 30))]
    lines = [
        f"- 第 {row_no} 行：" + "｜".join(f"{h}：{v}" for h, v in zip(table.headers, row))
        for row_no, row in shown
    ]
    return f"{header_desc}\n" + "\n".join(lines), [_table_source(table)]
