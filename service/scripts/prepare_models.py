"""이미지 빌드 때 한 번 실행: 모델을 받고, KoE5를 ONNX int8로 바꿔 검증하고, 곡 카드 FAISS 인덱스를 만든다.

    python scripts/prepare_models.py --out /opt/models --llm qwen3-1.7b
    python scripts/prepare_models.py --out /opt/models --fake      # 모델 없이 동작 확인용 이미지

결과 폴더:
  koe5-onnx/model_int8.onnx, tokenizer.json, check.json  ← 변환 전후 코사인 유사도
  index/                                                ← FAISS + docstore (곡 카드 2,242개)
  llm/*.gguf                                            ← analyze·explain용 소형 LLM
  manifest.json                                         ← 모델 이름·리비전·라이선스·크기
"""
from __future__ import annotations

import argparse
import random
import shutil
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from export_onnx import cosine_report, export_encoder, quantize_int8, write_json  # noqa: E402
from feelody_service.bench.candidates import KOE5, RERANKER_CANDIDATES, by_key  # noqa: E402
from feelody_service.bench.sanity_inputs import SANITY_INPUTS  # noqa: E402
from feelody_service.cards import load_song_cards  # noqa: E402
from feelody_service.config import Settings  # noqa: E402
from feelody_service.retrieval import build_faiss, song_documents  # noqa: E402
from feelody_service.schemas import card_text  # noqa: E402


def torch_embed(model_dir, texts, batch=16):
    import torch
    from transformers import AutoModel, AutoTokenizer
    tok = AutoTokenizer.from_pretrained(model_dir)
    m = AutoModel.from_pretrained(model_dir).eval()
    out = []
    with torch.no_grad():
        for i in range(0, len(texts), batch):
            enc = tok(texts[i:i + batch], padding=True, truncation=True, max_length=512, return_tensors="pt")
            h = m(**enc).last_hidden_state
            mask = enc["attention_mask"].unsqueeze(-1).float()
            v = (h * mask).sum(1) / mask.sum(1).clamp(min=1e-9)
            out.append(torch.nn.functional.normalize(v, dim=-1).numpy())
    return np.concatenate(out)


def prepare_koe5(out: Path, src: str | None, n_cards: int, cards: list[dict], force: str | None = None) -> dict:
    from feelody_service.embeddings import KoE5OnnxEmbeddings
    if src is None:
        from huggingface_hub import snapshot_download
        src = snapshot_download(KOE5["repo"], revision=KOE5["revision"],
                                allow_patterns=["*.json", "*.safetensors", "*.model", "*.txt"])
    d = out / "koe5-onnx"
    t = time.time()
    fp32 = export_encoder(src, d, "encoder")
    rng = random.Random(2711)
    sample = rng.sample(cards, min(n_cards, len(cards)))
    texts = ["query: " + s for s in SANITY_INPUTS] + ["passage: " + card_text(c) for c in sample]
    ref = torch_embed(src, texts)
    report = {"source": KOE5, "export_s": round(time.time() - t, 1), "texts": len(texts)}
    shutil.copy(d / "tokenizer.json", d / "fp32" / "tokenizer.json")
    fp = KoE5OnnxEmbeddings(d / "fp32", model_file="model.onnx")._encode(texts)
    report["torch_vs_onnx_fp32"] = cosine_report(ref, fp)
    # 작은 것부터 시도하고, 미리 정한 기준(평균 코사인 ≥ 0.98, 최소 ≥ 0.95)을 처음 넘는 것을 쓴다.
    # 기준을 넘는 int8이 없으면 fp32를 쓴다(크지만 원본과 같다). 기준은 결과를 보기 전에 정했다.
    variants = [
        ("int8_all", dict(per_channel=False)),
        ("int8_all_per_channel", dict(per_channel=True)),
        # XLM-R 계열은 FFN 출력 층의 활성값 이상치 때문에 동적 양자화 오차가 크다고 알려져 있어 그 층만 fp32로 둔다
        ("int8_keep_ffn_out_fp32", dict(per_channel=True, exclude_pattern=r"/layer\.\d+/output/dense/")),
        ("int8_matmul_only", dict(per_channel=True, op_types=["MatMul"])),
        ("int8_matmul_only_keep_ffn_out_fp32", dict(per_channel=True, op_types=["MatMul"],
                                                    exclude_pattern=r"/layer\.\d+/output/dense/")),
    ]
    if force:
        # 메모리가 작은 곳(Lambda 3,008MB)용: 품질 기준과 상관없이 정한 방식을 쓰고, 측정값은 그대로 기록한다
        variants = [v for v in variants if v[0] == force]
        if not variants:
            raise SystemExit(f"알 수 없는 --koe5-variant: {force}")
        report["forced"] = force
    S_ref = ref[:len(SANITY_INPUTS)] @ ref[len(SANITY_INPUTS):].T
    chosen = None
    for name, kw in variants:
        q = quantize_int8(fp32, d / "model_int8.onnx", **kw)
        e = KoE5OnnxEmbeddings(d, model_file="model_int8.onnx")._encode(texts)
        r = cosine_report(ref, e)
        # 검색 순위가 얼마나 유지되는지: 동작 확인용 질의마다 표본 카드 안 상위 20개 겹침
        S_q = e[:len(SANITY_INPUTS)] @ e[len(SANITY_INPUTS):].T
        r["top20_overlap"] = round(float(np.mean([len(set(np.argsort(-a)[:20]) & set(np.argsort(-b)[:20])) / 20
                                                  for a, b in zip(S_ref, S_q)])), 3)
        r["size_mb"] = round(q.stat().st_size / 2**20)
        report[f"torch_vs_{name}"] = r
        print(name, r, flush=True)
        r["meets_threshold"] = r["mean"] >= 0.98 and r["min"] >= 0.95
        if r["meets_threshold"] or force:
            chosen = name
            break
    if chosen is None:
        # 기준을 넘는 int8이 없음 → fp32 model.onnx (2GB가 넘어 외부 데이터 파일과 함께 옮긴다)
        (d / "model_int8.onnx").unlink()
        for f in fp32.parent.glob("*"):
            if f.name != "tokenizer.json":
                shutil.move(str(f), str(d / f.name))
        chosen = "fp32"
    report["chosen"] = chosen
    report["chosen_size_mb"] = round(sum(f.stat().st_size for f in d.iterdir()
                                         if f.is_file() and f.name not in ("tokenizer.json", "check.json")) / 2**20)
    report["passed"] = bool(report.get(f"torch_vs_{chosen}", {}).get("meets_threshold", chosen == "fp32"))
    shutil.rmtree(d / "fp32")
    shutil.rmtree(d / "hf_tokenizer", ignore_errors=True)
    write_json(d / "check.json", report)
    print("KoE5 ONNX 검증:", report, flush=True)
    return report


def prepare_reranker(out: Path) -> dict:
    from huggingface_hub import snapshot_download
    from transformers import AutoConfig, AutoTokenizer

    from hf_fetch import model_license
    rc = RERANKER_CANDIDATES[0]
    src = snapshot_download(rc["repo"])
    rd = out / "reranker"
    fp32 = export_encoder(src, rd, "cross")
    quantize_int8(fp32, rd / "model.onnx")
    n_labels = AutoConfig.from_pretrained(src).num_labels
    write_json(rd / "reranker.json", {"name": rc["repo"] + " ONNX int8", "max_length": 512,
                                      "pad_token": AutoTokenizer.from_pretrained(src).pad_token,
                                      "output": "logit" if n_labels == 1 else "softmax1"})
    shutil.rmtree(rd / "fp32")
    shutil.rmtree(rd / "hf_tokenizer", ignore_errors=True)
    return {"repo": rc["repo"], "license": model_license(rc["repo"]),
            "size_mb": round((rd / "model.onnx").stat().st_size / 2**20)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--llm", default="qwen3-1.7b")
    ap.add_argument("--fake", action="store_true")
    ap.add_argument("--koe5-src", help="이미 받은 KoE5 폴더 (테스트용)")
    ap.add_argument("--reranker", action="store_true", help="공개 cross-encoder도 ONNX로 넣기")
    ap.add_argument("--check-cards", type=int, default=300)
    ap.add_argument("--koe5-variant", default="", help="품질 기준 대신 이 int8 방식을 강제 (예: int8_all)")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    cards = load_song_cards(Settings().song_cards)
    docs = song_documents(cards)
    manifest = {"song_cards": len(cards), "fake": a.fake}
    t = time.time()
    if a.fake:
        from feelody_service.embeddings import HashEmbeddings
        build_faiss(docs, HashEmbeddings(), out / "index")
        manifest["embeddings"] = "hash-bigram-256 (가짜)"
    else:
        manifest["koe5_check"] = prepare_koe5(out, a.koe5_src, a.check_cards, cards, a.koe5_variant or None)
        from feelody_service.embeddings import KoE5OnnxEmbeddings
        t1 = time.time()
        build_faiss(docs, KoE5OnnxEmbeddings(out / "koe5-onnx"), out / "index")
        manifest["index_build_s"] = round(time.time() - t1, 1)
        manifest["embeddings"] = f"{KOE5['repo']}@{KOE5['revision'][:8]} ONNX {manifest['koe5_check']['chosen']}"
        sys.path.insert(0, str(HERE))
        from hf_fetch import fetch_gguf, model_license
        manifest["koe5_license"] = model_license(KOE5["repo"])
        g = fetch_gguf(by_key(a.llm), out / "llm_dl")
        if "error" in g:
            raise SystemExit(f"LLM 다운로드 실패: {g}")
        (out / "llm").mkdir(exist_ok=True)
        shutil.move(g["path"], out / "llm" / Path(g["file"]).name)
        shutil.rmtree(out / "llm_dl")
        manifest["llm"] = {k: v for k, v in g.items() if k != "path"}
        if a.reranker:  # 실패해도 서비스 기본값(passthrough)에는 영향이 없으므로 빌드를 멈추지 않는다
            try:
                manifest["reranker"] = prepare_reranker(out)
            except Exception as e:  # noqa: BLE001
                manifest["reranker"] = {"error": f"{type(e).__name__}: {e}"[:300]}
                shutil.rmtree(out / "reranker", ignore_errors=True)
            print("reranker:", manifest["reranker"], flush=True)
    manifest["prepare_s"] = round(time.time() - t, 1)
    write_json(out / "manifest.json", manifest)
    print(manifest)


if __name__ == "__main__":
    main()
