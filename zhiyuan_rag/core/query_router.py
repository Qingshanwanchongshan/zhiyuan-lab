"""规则路由与带来源名次的加权 RRF。"""

import re
from collections import defaultdict

from .interfaces import Hit, QueryPlan


class RuleQueryRouter:
    def route(self, query: str) -> QueryPlan:
        query = query.strip()
        if re.search(
            r"你知道(?:些)?什么|有什么(?:内容|资料|文档|文件)|讲了什么|写了什么|主要内容|总结一下|概括一下|概览|介绍一下|目录是什么|全部内容",
            query, re.I,
        ):
            return QueryPlan("overview", (query,), 0.5, 0.5)
        if re.search(r"比较|区别|对比|差异|\bcompare\b", query, re.I):
            return QueryPlan("compare", (query,), 0.65, 0.35)
        parts = tuple(
            part.strip() for part in re.split(r"[；;？?]|以及|并且", query) if part.strip()
        )
        if len(parts) > 1:
            return QueryPlan("multi", (query, *parts[:3]), 0.5, 0.5)
        if re.search(r"列举|列出|有哪些|清单|\blist\b", query, re.I):
            return QueryPlan("list", (query,), 0.5, 0.5)
        return QueryPlan("fact", (query,), 0.35, 0.65)


def weighted_rrf(keyword: list[Hit], vector: list[Hit], plan: QueryPlan, k: int = 60):
    scores = defaultdict(float)
    detail = defaultdict(dict)
    for name, hits, weight in (
        ("keyword", keyword, plan.keyword_weight),
        ("vector", vector, plan.vector_weight),
    ):
        weight = min(0.7, max(0.3, weight))
        for rank, hit in enumerate(hits, 1):
            if name in detail[hit.chunk_id]:
                continue
            contribution = weight / (k + rank)
            scores[hit.chunk_id] += contribution
            detail[hit.chunk_id][name] = {
                "rank": rank, "weight": weight, "contribution": contribution,
            }
    return [
        Hit(chunk_id, scores[chunk_id], "rrf", rank, detail[chunk_id])
        for rank, chunk_id in enumerate(
            sorted(scores, key=lambda chunk_id: (-scores[chunk_id], chunk_id)), 1
        )
    ]
