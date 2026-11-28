import unittest

import numpy as np

from zhiyuan_rag.core.ivf_index import IVFIndex, KMeans

from ._util import temp_dir


def make_data(n=600, k=10, dim=32, seed=0):
    rng = np.random.default_rng(seed)
    centers = rng.normal(size=(k, dim)).astype(np.float32)
    labels = rng.integers(k, size=n)
    x = centers[labels] + 0.05 * rng.normal(size=(n, dim)).astype(np.float32)
    x /= np.linalg.norm(x, axis=1, keepdims=True)
    return x.astype(np.float32)


class IVFTest(unittest.TestCase):
    def setUp(self):
        self.x = make_data()
        self.ids = [f"c{i}" for i in range(len(self.x))]
        self.index = IVFIndex(dim=32, nlist=10, nprobe=4)
        self.index.build(self.x, self.ids)

    def test_exact_when_probing_all(self):
        hits = self.index.search(self.x[0], nprobe=10, top_k=5)
        self.assertEqual(hits[0].chunk_id, "c0")
        self.assertEqual(len(hits), 5)

    def test_recall_against_bruteforce(self):
        brute = self.index.search_bruteforce(self.x[0], top_k=5)
        ivf = self.index.search(self.x[0], nprobe=4, top_k=5)
        overlap = len({h.chunk_id for h in brute} & {h.chunk_id for h in ivf})
        self.assertGreaterEqual(overlap / 5, 0.8)

    def test_save_load(self):
        with temp_dir("ivf") as tmp:
            path = tmp / "index.npz"
            self.index.save(path)
            other = IVFIndex(dim=32)
            other.load(path)
            self.assertEqual(other.size, self.index.size)
            self.assertEqual(
                [h.chunk_id for h in other.search(self.x[3], nprobe=10, top_k=3)],
                [h.chunk_id for h in self.index.search(self.x[3], nprobe=10, top_k=3)],
            )

    def test_auto_nlist_and_add(self):
        x = make_data(n=100, dim=8, seed=1)
        idx = IVFIndex(dim=8)
        idx.build(x, [f"x{i}" for i in range(100)])
        self.assertEqual(idx.n_buckets, 10)
        idx.add(x[:20], [f"y{i}" for i in range(20)])
        self.assertEqual(idx.size, 120)

    def test_kmeans_shapes(self):
        km = KMeans(4, seed=1)
        centers = km.fit(self.x[:100])
        self.assertEqual(centers.shape, (4, 32))
        labels = km.predict(self.x[:10])
        self.assertEqual(labels.shape, (10,))


if __name__ == "__main__":
    unittest.main()
