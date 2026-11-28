"""NumPy 手写 K-Means IVF 向量索引（core/ivf_index.py）。

报告要求（5.3 第 2 条、G2）：
- 纯 NumPy 实现 K-Means 分桶，不依赖 faiss；
- nlist 取约 √N，检索只扫 nprobe 个桶；
- 支持增量入桶与定期重训；
- 保留暴力检索作为基线，用于 Recall@5 与延迟对照。

向量约定为已 L2 归一化，内积即余弦相似度。
"""
from __future__ import annotations

from pathlib import Path
from typing import Sequence

import numpy as np

from .interfaces import Hit


class KMeans:
    """k-means++ 初始化 + Lloyd 迭代，空簇用最远点重播。"""

    def __init__(self, n_clusters: int, n_iter: int = 25, tol: float = 1e-4, seed: int = 42) -> None:
        self.n_clusters = n_clusters
        self.n_iter = n_iter
        self.tol = tol
        self.rng = np.random.default_rng(seed)
        self.centroids: np.ndarray | None = None

    def _init_centroids(self, x: np.ndarray) -> np.ndarray:
        n = x.shape[0]
        k = min(self.n_clusters, n)
        centers = np.empty((k, x.shape[1]), dtype=x.dtype)
        centers[0] = x[self.rng.integers(n)]
        closest = np.sum((x - centers[0]) ** 2, axis=1)
        for i in range(1, k):
            probs = closest / closest.sum() if closest.sum() > 0 else None
            idx = self.rng.choice(n, p=probs) if probs is not None else self.rng.integers(n)
            centers[i] = x[idx]
            closest = np.minimum(closest, np.sum((x - centers[i]) ** 2, axis=1))
        return centers

    def fit(self, x: np.ndarray) -> np.ndarray:
        x = np.asarray(x, dtype=np.float32)
        n = x.shape[0]
        if n == 0:
            self.centroids = np.zeros((0, x.shape[1]), dtype=np.float32)
            return self.centroids
        centers = self._init_centroids(x)
        for _ in range(self.n_iter):
            labels, dists = self._assign(x, centers)
            new_centers = centers.copy()
            for c in range(centers.shape[0]):
                members = x[labels == c]
                if len(members):
                    new_centers[c] = members.mean(axis=0)
                else:
                    far = int(np.argmax(dists))
                    new_centers[c] = x[far]
            shift = float(np.linalg.norm(new_centers - centers))
            centers = new_centers
            if shift <= self.tol:
                break
        self.centroids = centers
        return centers

    @staticmethod
    def _assign(x: np.ndarray, centers: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        # (n, k) 距离矩阵，分块防止大库爆内存
        n = x.shape[0]
        labels = np.empty(n, dtype=np.int32)
        dists = np.empty(n, dtype=np.float32)
        chunk = 4096
        for start in range(0, n, chunk):
            part = x[start : start + chunk]
            d = (
                np.sum(part**2, axis=1, keepdims=True)
                - 2 * part @ centers.T
                + np.sum(centers**2, axis=1)[None, :]
            )
            idx = np.argmin(d, axis=1)
            labels[start : start + chunk] = idx
            dists[start : start + chunk] = d[np.arange(len(part)), idx]
        return labels, dists

    def predict(self, x: np.ndarray) -> np.ndarray:
        if self.centroids is None:
            raise RuntimeError("先 fit")
        return self._assign(np.asarray(x, dtype=np.float32), self.centroids)[0]


class IVFIndex:
    def __init__(
        self,
        dim: int = 512,
        nlist: int | None = None,
        nprobe: int = 12,
        retrain_at: int | None = None,
        seed: int = 42,
        name: str = "ivf",
        brute_threshold: int = 0,
    ) -> None:
        self.dim = dim
        self.nlist = nlist
        self.nprobe = nprobe
        self.retrain_at = retrain_at
        self.seed = seed
        self.name = name
        self.brute_threshold = brute_threshold
        self._vectors = np.zeros((0, dim), dtype=np.float32)
        self._ids: list[str] = []
        self._centroids: np.ndarray | None = None
        self._buckets: list[np.ndarray] = []
        self._trained_size = 0

    # ------------------------------------------------------------------
    @staticmethod
    def _normalize(x: np.ndarray) -> np.ndarray:
        x = np.asarray(x, dtype=np.float32)
        norms = np.linalg.norm(x, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return x / norms

    def _auto_nlist(self, n: int) -> int:
        if self.nlist:
            return max(1, min(self.nlist, n))
        return max(1, min(n, int(np.sqrt(max(n, 1)))))

    def _assign_buckets(self) -> None:
        assert self._centroids is not None
        k = self._centroids.shape[0]
        self._buckets = [np.empty(0, dtype=np.int64) for _ in range(k)]
        if len(self._ids) == 0:
            return
        labels = KMeans._assign(self._vectors, self._centroids)[0]
        order = np.argsort(labels, kind="stable")
        sorted_labels = labels[order]
        boundaries = np.searchsorted(sorted_labels, np.arange(k + 1))
        for c in range(k):
            self._buckets[c] = order[boundaries[c] : boundaries[c + 1]]

    # ------------------------------------------------------------------
    def build(self, vectors: np.ndarray, ids: Sequence[str]) -> None:
        vectors = self._normalize(vectors)
        if len(ids) != len(vectors):
            raise ValueError("ids 与 vectors 数量不一致")
        self._vectors = vectors
        self._ids = list(ids)
        self._trained_size = len(ids)
        if len(self._ids) == 0:
            self._centroids = np.zeros((0, self.dim), dtype=np.float32)
            self._buckets = []
            return
        k = self._auto_nlist(len(self._ids))
        self._centroids = KMeans(k, seed=self.seed).fit(vectors)
        self._assign_buckets()

    def add(self, vectors: np.ndarray, ids: Sequence[str]) -> None:
        vectors = self._normalize(vectors)
        if len(ids) != len(vectors) or vectors.shape[1] != self.dim:
            raise ValueError("新增向量的行数或维度不匹配")
        if not len(ids):
            return
        if self._centroids is None or self._centroids.shape[0] == 0:
            self.build(vectors, ids)
            return
        offset = len(self._ids)
        labels, _ = KMeans._assign(vectors, self._centroids)
        self._vectors = np.vstack([self._vectors, vectors])
        self._ids.extend(ids)
        for bucket in np.unique(labels):
            self._buckets[bucket] = np.concatenate(
                [self._buckets[bucket], offset + np.flatnonzero(labels == bucket)]
            )
        interval = self.retrain_at or max(256, self._trained_size // 2)
        if len(self._ids) - self._trained_size >= interval:
            self.retrain()

    def retrain(self) -> None:
        if not self._ids:
            return
        old_k = self._centroids.shape[0] if self._centroids is not None else 0
        k = self._auto_nlist(len(self._ids))
        if k < old_k:  # 不缩容，避免已有桶失效
            k = old_k
        self._centroids = KMeans(k, seed=self.seed).fit(self._vectors)
        self._assign_buckets()
        self._trained_size = len(self._ids)

    # ------------------------------------------------------------------
    def search(self, vec: np.ndarray, nprobe: int | None = None, top_k: int = 20) -> list[Hit]:
        if len(self._ids) < self.brute_threshold:
            return self.search_bruteforce(vec, top_k)
        return self.search_ivf(vec, nprobe, top_k)

    def search_ivf(self, vec: np.ndarray, nprobe: int | None = None, top_k: int = 20) -> list[Hit]:
        if self._centroids is None or not self._ids:
            return []
        nprobe = nprobe or self.nprobe
        if top_k <= 0:
            return []
        if nprobe >= len(self._buckets):
            return self.search_bruteforce(vec, top_k)
        q = np.asarray(vec, dtype=np.float32).reshape(-1)
        if q.shape[0] != self.dim:
            raise ValueError(f"查询维度 {q.shape[0]} 与索引 {self.dim} 不一致")
        q = q / (np.linalg.norm(q) or 1.0)

        centroid_scores = self._centroids @ q
        probe = max(1, min(nprobe, self._centroids.shape[0]))
        chosen = np.argpartition(-centroid_scores, probe - 1)[:probe]

        candidate_idx = np.concatenate([self._buckets[c] for c in chosen])
        if candidate_idx.size == 0:
            return []
        scores = self._vectors[candidate_idx] @ q
        order = np.argsort(-scores)[:top_k]
        return [
            Hit(
                chunk_id=self._ids[int(candidate_idx[i])],
                score=round(float(scores[i]), 4),
                source=self.name,
                rank=r + 1,
            )
            for r, i in enumerate(order)
        ]

    def search_bruteforce(self, vec: np.ndarray, top_k: int = 20) -> list[Hit]:
        """暴力基线，用于 Recall@5 与加速比对照。"""
        if not self._ids or top_k <= 0:
            return []
        q = np.asarray(vec, dtype=np.float32).reshape(-1)
        q = q / (np.linalg.norm(q) or 1.0)
        scores = self._vectors @ q
        order = np.argsort(-scores)[:top_k]
        return [
            Hit(chunk_id=self._ids[int(i)], score=round(float(scores[i]), 4), source="brute", rank=r + 1)
            for r, i in enumerate(order)
        ]

    # ------------------------------------------------------------------
    def save(self, path: str | Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(
            path,
            vectors=self._vectors,
            ids=np.array(self._ids, dtype=object),
            centroids=self._centroids if self._centroids is not None else np.zeros((0, self.dim)),
            nlist=np.array([self.nlist or 0]),
            nprobe=np.array([self.nprobe]),
        )

    def load(self, path: str | Path) -> None:
        data = np.load(Path(path), allow_pickle=True)
        self._vectors = data["vectors"].astype(np.float32)
        self._ids = [str(x) for x in data["ids"].tolist()]
        centroids = data["centroids"].astype(np.float32)
        self._centroids = centroids if centroids.size else None
        self._trained_size = len(self._ids)
        self._buckets = []
        if self._centroids is not None:
            self._assign_buckets()

    @property
    def size(self) -> int:
        return len(self._ids)

    @property
    def n_buckets(self) -> int:
        return 0 if self._centroids is None else int(self._centroids.shape[0])
