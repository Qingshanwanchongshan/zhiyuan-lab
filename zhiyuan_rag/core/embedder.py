"""向量化（core/embedder.py）。

正式方案：bge-small-zh-v1.5 的 ONNX 版本，CPU 推理，512 维，L2 归一化。
为了不把整个项目卡在模型文件上，这里同时提供一个确定性的 HashingEmbedder，
用于单测、离线演示和模型缺失时的降级；两者的输出接口一致，上层不用改。

ONNX 路径需要两个文件：
- model.onnx（bge-small-zh-v1.5 导出的 ONNX）
- vocab.txt（BERT WordPiece 词表）
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Sequence

import numpy as np

_CJK = re.compile(r"[\u4e00-\u9fff]")
_PUNCT = re.compile(r"([!\"#$%&'()*+,\-./:;<=>?@\[\\\]^_`{|}~，。！？；：、（）【】《》])")


class HashingEmbedder:
    """字符 n-gram 哈希向量，确定性、无依赖，仅用于测试/降级。"""

    def __init__(self, dim: int = 512) -> None:
        self.dim = dim
        self.fingerprint = f"blake2b-character-ngrams-v1:{dim}"

    def encode(self, texts: Sequence[str], batch_size: int = 32) -> np.ndarray:
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for row, text in enumerate(texts):
            vec = out[row]
            text = (text or "").lower()
            for n in (1, 2, 3):
                for i in range(len(text) - n + 1):
                    gram = text[i : i + n]
                    h = int.from_bytes(hashlib.blake2b(gram.encode("utf-8"), digest_size=8).digest(), "little")
                    vec[h % self.dim] += 1.0 / n
            norm = np.linalg.norm(vec)
            if norm:
                vec /= norm
        return out


class BertWordPieceTokenizer:
    """最小可用的 BERT WordPiece 分词器，只依赖 vocab.txt。"""

    def __init__(self, vocab_path: str | Path, lower: bool = True, max_len: int = 512) -> None:
        self.vocab = {}
        with open(vocab_path, encoding="utf-8") as fh:
            for idx, line in enumerate(fh):
                self.vocab[line.rstrip("\n")] = idx
        self.unk = self.vocab.get("[UNK]", 100)
        self.cls = self.vocab.get("[CLS]", 101)
        self.sep = self.vocab.get("[SEP]", 102)
        self.pad = self.vocab.get("[PAD]", 0)
        self.lower = lower
        self.max_len = max_len

    def _basic(self, text: str) -> list[str]:
        if self.lower:
            text = text.lower()
        text = _PUNCT.sub(r" \1 ", text)
        return _CJK.sub(r" \g<0> ", text).split()

    def _wordpiece(self, token: str) -> list[str]:
        if token in self.vocab:
            return [token]
        out = []
        start = 0
        while start < len(token):
            end = len(token)
            found = None
            while start < end:
                piece = token[start:end]
                if start > 0:
                    piece = "##" + piece
                if piece in self.vocab:
                    found = piece
                    break
                end -= 1
            if found is None:
                return ["[UNK]"]
            out.append(found)
            start = end
        return out

    def encode(self, text: str) -> tuple[list[int], list[int]]:
        ids = [self.cls]
        for token in self._basic(text):
            for piece in self._wordpiece(token):
                ids.append(self.vocab.get(piece, self.unk))
                if len(ids) >= self.max_len - 1:
                    break
            if len(ids) >= self.max_len - 1:
                break
        ids.append(self.sep)
        return ids, [1] * len(ids)


class OnnxEmbedder:
    """bge-small-zh-v1.5 ONNX 推理，均值池化 + L2 归一化。"""

    def __init__(
        self,
        model_path: str | Path,
        vocab_path: str | Path,
        dim: int = 512,
        max_len: int = 512,
    ) -> None:
        import onnxruntime as ort  # 延迟导入

        self.dim = dim
        digest = hashlib.sha256()
        for path in (model_path, vocab_path):
            with Path(path).open("rb") as stream:
                digest.update(hashlib.file_digest(stream, "sha256").digest())
        self.fingerprint = f"onnx-v2:{dim}:{max_len}:{digest.hexdigest()}"
        self.tokenizer = BertWordPieceTokenizer(vocab_path, max_len=max_len)
        self.session = ort.InferenceSession(str(model_path), providers=["CPUExecutionProvider"])
        self._input_names = {i.name for i in self.session.get_inputs()}

    def encode(self, texts: Sequence[str], batch_size: int = 32) -> np.ndarray:
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for start in range(0, len(texts), batch_size):
            batch = texts[start : start + batch_size]
            encoded = [self.tokenizer.encode(t or "") for t in batch]
            max_len = max(len(ids) for ids, _ in encoded)
            input_ids = np.full((len(batch), max_len), self.tokenizer.pad, dtype=np.int64)
            mask = np.zeros((len(batch), max_len), dtype=np.int64)
            for row, (ids, m) in enumerate(encoded):
                input_ids[row, : len(ids)] = ids
                mask[row, : len(ids)] = m
            feeds = {"input_ids": input_ids, "attention_mask": mask}
            if "token_type_ids" in self._input_names:
                feeds["token_type_ids"] = np.zeros_like(input_ids)
            hidden = self.session.run(None, feeds)[0]
            if hidden.ndim == 2:
                pooled = hidden
            elif hidden.ndim == 3:
                mask_f = mask[:, :, None].astype(np.float32)
                pooled = (hidden * mask_f).sum(axis=1) / np.maximum(mask_f.sum(axis=1), 1e-9)
            else:
                raise ValueError("ONNX 模型没有返回可用的向量或词元表示")
            norms = np.linalg.norm(pooled, axis=1, keepdims=True)
            norms[norms == 0] = 1.0
            out[start : start + len(batch)] = pooled / norms
        return out


def create_embedder(kind: str = "hash", **kwargs):
    """工厂：kind=onnx 时要求 model_path/vocab_path；否则返回哈希降级实现。"""
    if kind == "onnx":
        return OnnxEmbedder(**kwargs)
    return HashingEmbedder(dim=kwargs.get("dim", 512))
