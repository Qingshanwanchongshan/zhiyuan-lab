"""可注入交叉编码器的精排，以及父块候选的 MMR 去冗余。"""

from dataclasses import replace

import numpy as np


class CrossEncoderScores:
    def __init__(self, model_path):
        from sentence_transformers import CrossEncoder

        self.model = CrossEncoder(model_path, device="cpu", local_files_only=True)

    def __call__(self, query, texts):
        return self.model.predict([(query, text) for text in texts], show_progress_bar=False)


class MMRCrossReranker:
    def __init__(self, chunks, embedder, pair_scores=None, diversity=0.65):
        self.chunks = chunks
        self.embedder = embedder
        self.pair_scores = pair_scores
        self.diversity = diversity

    def rerank(self, query, hits, top_n=8):
        hits = list(hits)[:20]
        if not hits or top_n <= 0:
            return []
        texts = [self.chunks[hit.chunk_id].text for hit in hits]
        vectors = self.embedder.encode(texts)
        if self.pair_scores:
            raw = np.asarray(self.pair_scores(query, texts), dtype=float)
        else:
            raw = vectors @ self.embedder.encode([query])[0]
        if raw.shape != (len(hits),) or not np.isfinite(raw).all():
            raise ValueError("精排分数无效")
        spread = np.ptp(raw)
        relevance = (raw - raw.min()) / spread if spread else np.ones(len(raw))
        similarity = np.clip(vectors @ vectors.T, 0, 1)
        parents = [self.chunks[hit.chunk_id].parent_id for hit in hits]
        for i, parent in enumerate(parents):
            if parent:
                similarity[i, [j for j, value in enumerate(parents) if value == parent]] = 1
        selected = []
        remaining = list(range(len(hits)))
        result = []
        while remaining and len(result) < top_n:
            def merit(i):
                redundancy = max((similarity[i, j] for j in selected), default=0)
                return self.diversity * relevance[i] - (1 - self.diversity) * redundancy

            best = max(remaining, key=merit)
            hit = hits[best]
            result.append(replace(
                hit, rank=len(result) + 1, score=float(raw[best]), source="rerank",
                detail={**hit.detail, "rrf_score": hit.score, "mmr": float(merit(best))},
            ))
            selected.append(best)
            remaining.remove(best)
        return result
