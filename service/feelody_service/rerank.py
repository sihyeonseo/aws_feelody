"""rerank 노드: 검색 후보 20곡을 다시 정렬한다.

모델만 바꿔 끼울 수 있게 `Reranker` 인터페이스를 분리했다.
- PassthroughReranker: 검색(RRF) 점수를 그대로 쓴다. 지금 기본값.
- OnnxCrossEncoderReranker: (일기 카드, 곡 카드) 쌍을 읽는 cross-encoder를 ONNX로 돌린다.
  공개 모델(nlpai-lab/KURE-Reranker-nano 등)을 내보내 쓰거나,
  training/distill_reranker.py 로 teacher 점수에서 증류한 모델을 같은 형식으로 끼운다.

모델 폴더 형식 (training/README.md 참고):
  model.onnx       입력 input_ids, attention_mask(, token_type_ids) → 출력 logits [N, 1] 또는 [N, 2]
  tokenizer.json   HuggingFace tokenizers 형식 (쌍 입력 후처리 포함)
  reranker.json    {"name": "...", "max_length": 512, "output": "logit" | "softmax1"}
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Protocol

import numpy as np


class Reranker(Protocol):
    name: str

    def score(self, query: str, passages: list[str]) -> list[float]: ...


def rerank(reranker: Reranker, query: str, candidates: list[dict]) -> list[dict]:
    """후보마다 rerank_score를 붙이고 점수 내림차순(동점은 검색 순서)으로 정렬한다."""
    scores = reranker.score(query, [c["text"] for c in candidates])
    ranked = [{**c, "rerank_score": float(s)} for c, s in zip(candidates, scores)]
    order = sorted(range(len(ranked)), key=lambda i: (-ranked[i]["rerank_score"], i))
    return [ranked[i] for i in order]


class PassthroughReranker:
    """검색 순서를 유지한다. 점수는 순위가 높을수록 크게(1/순위)."""

    name = "passthrough(retrieval-rrf)"

    def score(self, query: str, passages: list[str]) -> list[float]:
        return [1.0 / (i + 1) for i in range(len(passages))]


class OnnxCrossEncoderReranker:
    def __init__(self, model_dir: Path, batch_size: int = 8, threads: int = 0):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        model_dir = Path(model_dir)
        meta = json.loads((model_dir / "reranker.json").read_text(encoding="utf-8"))
        self.name = meta.get("name", model_dir.name)
        self.output = meta.get("output", "logit")
        self.tok = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
        self.tok.enable_truncation(max_length=int(meta.get("max_length", 512)))
        pad = meta.get("pad_token", "<pad>")
        self.tok.enable_padding(pad_id=self.tok.token_to_id(pad) or 0, pad_token=pad)
        so = ort.SessionOptions()
        so.intra_op_num_threads = threads or (os.cpu_count() or 1)
        self.sess = ort.InferenceSession(str(model_dir / meta.get("file", "model.onnx")), so,
                                         providers=["CPUExecutionProvider"])
        self.input_names = {i.name for i in self.sess.get_inputs()}
        self.batch_size = batch_size

    def score(self, query: str, passages: list[str]) -> list[float]:
        out: list[float] = []
        for i in range(0, len(passages), self.batch_size):
            enc = self.tok.encode_batch([(query, p) for p in passages[i:i + self.batch_size]])
            ids = np.array([e.ids for e in enc], dtype=np.int64)
            feed = {"input_ids": ids, "attention_mask": np.array([e.attention_mask for e in enc], dtype=np.int64)}
            if "token_type_ids" in self.input_names:
                feed["token_type_ids"] = np.array([e.type_ids for e in enc], dtype=np.int64)
            logits = self.sess.run(None, feed)[0]
            if self.output == "softmax1" and logits.shape[-1] == 2:
                e = np.exp(logits - logits.max(-1, keepdims=True))
                s = (e / e.sum(-1, keepdims=True))[:, 1]
            else:
                s = logits.reshape(len(ids), -1)[:, 0]
            out.extend(float(x) for x in s)
        return out


def load_reranker(kind: str, model_dir: Path) -> Reranker:
    if kind == "onnx":
        return OnnxCrossEncoderReranker(model_dir)
    if kind == "passthrough":
        return PassthroughReranker()
    raise ValueError(f"알 수 없는 재순위 방식: {kind}")
