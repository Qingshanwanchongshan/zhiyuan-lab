"""Document Change Radar: detects version diffs, stale checklists, and overlap warnings."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

from .document_tools import compare_revisions


@dataclass(frozen=True)
class ImpactReport:
    doc_id: str
    title: str
    current_revision: int | None
    previous_revision: int | None
    diff_summary: str
    diff_counts: dict[str, int]
    stale_checklists: list[dict]
    related_documents: list[dict]

    def summary_text(self) -> str:
        lines = [f"文档《{self.title}》变更体检："]
        if self.previous_revision is not None and self.current_revision is not None:
            lines.append(f"- 版本变更：v{self.previous_revision} → v{self.current_revision}（{self.diff_summary}）")
        else:
            lines.append("- 版本变更：首次入库版本")
        if self.stale_checklists:
            names = "、".join(item["title"] for item in self.stale_checklists[:5])
            lines.append(f"- 受影响清单：{len(self.stale_checklists)} 份需复核（{names}）")
        if self.related_documents:
            names = "、".join(f"《{item['title']}》({int(item['overlap']*100)}%)" for item in self.related_documents[:3])
            lines.append(f"- 高度相关/潜在冲突文档：{names}")
        if not self.stale_checklists and not self.related_documents and self.previous_revision is None:
            lines.append("- 未发现过期清单或高重叠冲突文档。")
        return "\n".join(lines)


def _shingles(text: str) -> set[str]:
    norm = re.sub(r"\s+", "", text or "").casefold()
    if len(norm) < 3:
        return {norm} if norm else set()
    return {norm[i:i + 3] for i in range(len(norm) - 2)}


def analyze_document_impact(service, doc_id: str, *, overlap_threshold: float = 0.35) -> ImpactReport:
    """Inspect revision diff, stale checklists, and overlapping docs after an ingest/sync."""
    service.sync_workspace()
    record = service.store.documents.get(doc_id)
    if record is None:
        raise ValueError("文档不存在于当前工作区")

    current_rev = None
    previous_rev = None
    diff_counts = {"insert": 0, "delete": 0, "replace": 0}
    diff_summary = "无历史对比版本"
    stale_checklists: list[dict] = []

    if service.workspace is not None:
        with service.workspace.connect() as db:
            revs = [row[0] for row in db.execute(
                "SELECT id FROM revisions WHERE doc_id=? ORDER BY id DESC LIMIT 2", (doc_id,),
            )]
            if revs:
                current_rev = revs[0]
            if len(revs) >= 2:
                previous_rev = revs[1]
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "campus_checklists" in tables:
                cols = {col["name"] for col in db.execute("PRAGMA table_info(campus_checklists)")}
                if "doc_id" in cols and "revision" in cols:
                    rows = db.execute(
                        "SELECT id, title, revision, created FROM campus_checklists WHERE doc_id=?",
                        (doc_id,),
                    ).fetchall()
                    for row in rows:
                        if current_rev is not None and row["revision"] and row["revision"] < current_rev:
                            stale_checklists.append({
                                "id": row["id"],
                                "title": row["title"],
                                "checklist_revision": row["revision"],
                                "current_revision": current_rev,
                                "created": row["created"],
                            })
        if previous_rev is not None and current_rev is not None:
            changes = compare_revisions(service.workspace, previous_rev, current_rev)
            for change in changes:
                kind = change["kind"]
                if kind in diff_counts:
                    diff_counts[kind] += 1
            parts = [
                f"{label} {diff_counts[key]} 处"
                for key, label in (("insert", "新增"), ("delete", "删除"), ("replace", "修改"))
                if diff_counts[key]
            ]
            diff_summary = "、".join(parts) if parts else "正文无实质变化"

    target_text = "\n".join(b.text for b in service.store.blocks.get(doc_id, []))
    target_grams = _shingles(target_text)
    related = []
    if target_grams:
        for other_id, other_rec in service.store.documents.items():
            if other_id == doc_id:
                continue
            other_text = "\n".join(b.text for b in service.store.blocks.get(other_id, []))
            other_grams = _shingles(other_text)
            union = target_grams | other_grams
            score = len(target_grams & other_grams) / len(union) if union else 0.0
            if score >= overlap_threshold:
                related.append({"doc_id": other_id, "title": other_rec.title, "overlap": round(score, 3)})
        related.sort(key=lambda item: -item["overlap"])

    return ImpactReport(
        doc_id=doc_id,
        title=record.title,
        current_revision=current_rev,
        previous_revision=previous_rev,
        diff_summary=diff_summary,
        diff_counts=diff_counts,
        stale_checklists=stale_checklists,
        related_documents=related[:5],
    )
