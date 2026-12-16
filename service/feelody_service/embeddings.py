"""KoE5(nlpai-lab/KoE5)를 ONNX(int8, 품질 기준 미달이면 fp32)로 돌리는 LangChain Embeddings.

KoE5는 multilingual-e5-large를 한국어로 더 학습한 모델이라 E5처럼
질의에는 "query: ", 문서에는 "passage: "를 붙이고 평균 풀링 후 L2 정규화한다.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

import numpy as np
from langchain_core.embeddings import Embeddings

QUERY_PREFIX = "query: "
PASSAGE_PREFIX = "passage: "


def mean_pool(hidden: np.ndarray, mask: np.ndarray) -> np.ndarray:
    m = mask[..., None].astype(np.float32)
    v = (hidden * m).sum(1) / np.clip(m.sum(1), 1e-9, None)
    return v / np.clip(np.linalg.norm(v, axis=1, keepdims=True), 1e-12, None)


class KoE5OnnxEmbeddings(Embeddings):
    def __init__(self, model_dir: Path, model_file: str | None = None, max_length: int = 512,
                 batch_size: int = 16, threads: int = 0):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        model_dir = Path(model_dir)
        # 빌드 때 int8이 품질 기준을 넘으면 model_int8.onnx, 못 넘으면 fp32 model.onnx (prepare_models.py)
        model_file = model_file or ("model_int8.onnx" if (model_dir / "model_int8.onnx").exists() else "model.onnx")
        self.name = f"KoE5-onnx/{model_file}"
        self.tok = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
        self.tok.enable_truncation(max_length=max_length)
        self.tok.enable_padding(pad_id=self.tok.token_to_id("<pad>") or 1, pad_token="<pad>")
        so = ort.SessionOptions()
        so.intra_op_num_threads = threads or (os.cpu_count() or 1)
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        # 메모리 아레나를 끄면 한 번 쓴 버퍼를 붙잡아 두지 않는다 (Lambda 3,008MB 안에 모델 파일이 함께 들어가야 함)
        so.enable_cpu_mem_arena = False
        self.sess = ort.InferenceSession(str(model_dir / model_file), so, providers=["CPUExecutionProvider"])
        self.input_names = {i.name for i in self.sess.get_inputs()}
        self.batch_size = batch_size

    def _encode(self, texts: list[str]) -> np.ndarray:
        out = []
        for i in range(0, len(texts), self.batch_size):
            enc = self.tok.encode_batch(texts[i:i + self.batch_size])
            ids = np.array([e.ids for e in enc], dtype=np.int64)
            mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
            feed = {"input_ids": ids, "attention_mask": mask}
            if "token_type_ids" in self.input_names:
                feed["token_type_ids"] = np.zeros_like(ids)
            hidden = self.sess.run(None, feed)[0]
            out.append(mean_pool(hidden, mask))
        return np.concatenate(out).astype(np.float32)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._encode([PASSAGE_PREFIX + t for t in texts]).tolist()

    def embed_query(self, text: str) -> list[float]:
        return self._encode([QUERY_PREFIX + text])[0].tolist()


class HashEmbeddings(Embeddings):
    """테스트·가짜 모드용. 글자 bigram을 해시해 만든 벡터 (의미 모델이 아니다)."""

    name = "hash-bigram-256"

    def __init__(self, dim: int = 256):
        self.dim = dim

    def _one(self, text: str) -> list[float]:
        v = np.zeros(self.dim, dtype=np.float32)
        for w in text.split():
            for j in range(max(1, len(w) - 1)):
                h = int(hashlib.md5(w[j:j + 2].encode()).hexdigest()[:8], 16)
                v[h % self.dim] += 1.0
        n = np.linalg.norm(v)
        return (v / n if n else v).tolist()

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._one(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._one(text)
