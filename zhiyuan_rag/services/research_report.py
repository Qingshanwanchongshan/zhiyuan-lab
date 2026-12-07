"""Deep Research Report generator: multi-angle workspace synthesis with grounded citations."""
from __future__ import annotations

from datetime import datetime, timezone
import re
from threading import Event
from uuid import uuid4

from .agent import Agent
from .change_radar import analyze_document_impact
from .table_query import list_workspace_tables
from .workspace_memory import WorkspaceMemoryStore


def _split_subquestions(topic: str) -> list[str]:
    cleaned = topic.strip()
    if not cleaned:
        return []
    parts = [p.strip() for p in re.split(r"[；;？?\n]|以及|并且|同时", cleaned) if p.strip()]
    if len(parts) >= 2:
        return [cleaned, *parts[:3]]
    return [
        cleaned,
        f"{cleaned} 的关键数据、条件或表格明细是什么？",
        f"{cleaned} 存在哪些版本差异、注意事项或潜在冲突？",
    ]


def generate_research_report(
    service,
    topic: str,
    cancelled: Event | None = None,
    *,
    workspace_name: str = "当前工作区",
    scope=None,
    web=None,
    save_to_reports: bool = True,
) -> dict:
    """Run multi-step grounded synthesis across docs, tables, diffs, and memories."""
    cancelled = cancelled or Event()
    topic = topic.strip()
    if not topic:
        raise ValueError("请输入专题研究主题")
    service.sync_workspace()
    subquestions = _split_subquestions(topic)

    sections: list[dict] = []
    all_sources: list[dict] = []
    seen_snippets: set[tuple[str, str]] = set()
    ref_map: dict[tuple[str, str], int] = {}

    def register_source(src) -> int:
        snippet = src.text[src.start:src.end].strip()[:320]
        key = (src.title, snippet)
        if key not in ref_map:
            ref_map[key] = len(all_sources) + 1
            all_sources.append({
                "id": ref_map[key],
                "title": src.title,
                "page": src.page,
                "section": src.section,
                "row_label": src.row_label,
                "snippet": snippet,
                "web_url": src.web_url,
            })
        return ref_map[key]

    for subq in subquestions:
        if cancelled.is_set():
            break
        events_log = []
        agent = Agent(service, subq, cancelled, deep=True, scope=scope, web=web)

        def make_event(kind, **fields):
            events_log.append({"type": kind, **fields})
            return {"type": kind, **fields}

        gen = agent.run(make_event)
        findings = []
        try:
            while True:
                next(gen)
        except StopIteration as stop:
            findings = stop.value or []

        bullets = []
        for item in findings[:5]:
            text = item.text.strip()
            if not text:
                continue
            ref_no = register_source(item.source)
            dedupe_key = (item.source.title, text[:120])
            if dedupe_key in seen_snippets:
                continue
            seen_snippets.add(dedupe_key)
            bullets.append(f"- {text[:360]} [{ref_no}]")
        sections.append({"question": subq, "bullets": bullets})

    tables = list_workspace_tables(service, doc_id=scope[0] if scope else None)
    memories = WorkspaceMemoryStore(service.workspace).list(query="")[:5] if service.workspace is not None else []
    radar_notes = []
    for doc_id in list(service.store.documents.keys())[:4]:
        try:
            report = analyze_document_impact(service, doc_id)
            if report.previous_revision is not None or report.stale_checklists:
                radar_notes.append(report.summary_text())
        except Exception:
            continue

    now_str = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")
    md_lines = [
        f"# 专题研究报告 · {topic}",
        "",
        f"> 工作区：{workspace_name} ｜ 生成时间：{now_str} ｜ 涵盖文档：{len(service.store.documents)} 份 ｜ 结构化表格：{len(tables)} 张",
        "",
    ]
    for idx, sec in enumerate(sections, 1):
        md_lines.append(f"## {idx}. {sec['question']}")
        if sec["bullets"]:
            md_lines.extend(sec["bullets"])
        else:
            md_lines.append("- 未在该维度检索到直接依据。")
        md_lines.append("")

    if memories:
        md_lines.append("## 工作区人工确认记忆参考")
        for mem in memories:
            md_lines.append(f"- **{mem['title']}**：{mem['content'][:220]}")
        md_lines.append("")

    if radar_notes:
        md_lines.append("## 版本变更与一致性提醒")
        for note in radar_notes:
            md_lines.append(note)
            md_lines.append("")

    if all_sources:
        md_lines.append("## 逐字原文引用目录")
        for item in all_sources:
            loc = " · ".join(
                part for part in (
                    f"第 {item['page']} 页" if item["page"] else "正文",
                    item["section"],
                    item["row_label"],
                ) if part
            )
            md_lines.append(f"- **[{item['id']}]** 《{item['title']}》（{loc}）：{item['snippet'][:200]}")

    markdown = "\n".join(md_lines).strip() + "\n"

    report_id = ""
    if save_to_reports and service.workspace is not None and not cancelled.is_set():
        from .document_tools import DocumentTools

        DocumentTools(service)  # ensure analysis_reports table exists
        report_id = uuid4().hex
        first_doc = scope[0] if scope else next(iter(service.store.documents.keys()), "")
        with service.workspace.connect() as db:
            rev = service.workspace.document_revision(db, first_doc) or 0 if first_doc else 0
            db.execute(
                "INSERT INTO analysis_reports VALUES (?,?,?,?,?,?)",
                (report_id, f"专题研究 · {topic[:48]}", first_doc, rev, markdown,
                 datetime.now(timezone.utc).isoformat(timespec="seconds")),
            )
            service.workspace.log(db, "专题研究", "完成", topic[:80])

    return {
        "id": report_id,
        "topic": topic,
        "markdown": markdown,
        "sources": all_sources,
        "sections": len(sections),
    }
