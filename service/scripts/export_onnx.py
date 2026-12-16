"""transformers 모델을 ONNX로 내보내고 int8로 양자화한다 (이미지 빌드·학습 스크립트에서 함께 쓴다).

torch와 transformers는 빌드 단계에만 필요하다. 실행 이미지에는 onnxruntime과 tokenizers만 들어간다.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import numpy as np


def export_encoder(model_dir: str | Path, out_dir: Path, kind: str = "encoder", opset: int = 17) -> Path:
    """kind=encoder: last_hidden_state 출력, kind=cross: logits 출력. fp32 ONNX 경로를 돌려준다."""
    import torch
    from transformers import AutoModel, AutoModelForSequenceClassification, AutoTokenizer

    out_dir.mkdir(parents=True, exist_ok=True)
    tok = AutoTokenizer.from_pretrained(model_dir)
    cls = AutoModel if kind == "encoder" else AutoModelForSequenceClassification
    model = cls.from_pretrained(model_dir).eval()
    model.config.return_dict = False
    enc = tok(["query: 예시 문장입니다", "passage: 두 번째"], ["짝 문장", "둘"] if kind == "cross" else None,
              padding=True, return_tensors="pt")
    names = [n for n in ("input_ids", "attention_mask", "token_type_ids") if n in enc]
    out_name = "last_hidden_state" if kind == "encoder" else "logits"
    fp32_dir = out_dir / "fp32"
    fp32_dir.mkdir(exist_ok=True)
    fp32 = fp32_dir / "model.onnx"
    with torch.no_grad():
        torch.onnx.export(model, tuple(enc[n] for n in names), str(fp32), input_names=names, output_names=[out_name],
                          dynamic_axes={**{n: {0: "batch", 1: "seq"} for n in names}, out_name: {0: "batch"}},
                          opset_version=opset, do_constant_folding=True, dynamo=False)
    tok.save_pretrained(str(out_dir / "hf_tokenizer"))
    shutil.copy(out_dir / "hf_tokenizer" / "tokenizer.json", out_dir / "tokenizer.json")
    return fp32


def quantize_int8(fp32: Path, out: Path, per_channel: bool = False, op_types: list[str] | None = None,
                  exclude_pattern: str | None = None) -> Path:
    """동적 int8 양자화. op_types로 양자화할 연산 종류를, exclude_pattern(정규식)으로 fp32로 남길 노드를 고른다."""
    import re

    import onnx
    from onnxruntime.quantization import QuantType, quantize_dynamic

    exclude = []
    if exclude_pattern:
        g = onnx.load(str(fp32), load_external_data=False).graph
        exclude = [n.name for n in g.node if re.search(exclude_pattern, n.name)]
    quantize_dynamic(str(fp32), str(out), weight_type=QuantType.QInt8, per_channel=per_channel,
                     op_types_to_quantize=op_types, nodes_to_exclude=exclude or None)
    return out


def cosine_report(a: np.ndarray, b: np.ndarray) -> dict:
    cos = (a * b).sum(1) / (np.linalg.norm(a, axis=1) * np.linalg.norm(b, axis=1))
    return {"n": int(len(cos)), "mean": round(float(cos.mean()), 5), "min": round(float(cos.min()), 5),
            "p05": round(float(np.percentile(cos, 5)), 5)}


def write_json(path: Path, obj) -> None:
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
