"""teacher 점수(일기 id, 곡 id, 0~3점)로 작은 cross-encoder를 학습해 ONNX로 내보낸다.

결과 폴더는 서비스 rerank 노드(service/feelody_service/rerank.py, OnnxCrossEncoderReranker)가 그대로 읽는다.

    # Colab: train 일기의 teacher 점수 + 같은 일기의 감정 카드로 학습
    python training/distill_reranker.py --labels teacher_train.csv --diary-cards diary_cards.jsonl \
        --base <HF 모델> --out reranker_v1
    # 동작 확인 (가짜 데이터, 작은 무작위 모델, 인터넷 없이)
    python training/distill_reranker.py --fake --out /tmp/reranker

입력 형식 (training/README.md)
  --labels       CSV: diary_id, song_id(=lyric_group_id, 곡 카드 id), score(0~3) [, split]
                 split 열이 있으면 train 행만 학습에 쓰고 dev 행으로 검증한다.
  --diary-cards  JSONL: {"id": diary_id, "emotions": [...], "arc": "...", "valence": 0, "energy": 1, "summary": "..."}
                 서비스 analyze 노드가 만드는 것과 같은 카드. 질의 문장은 서비스와 똑같이 card_text()로 만든다.
  --song-cards   기본값 data/song_cards/song_cards_gemma4_public.jsonl
출력
  model.onnx(int8, 오차가 크면 fp32), tokenizer.json, reranker.json, train_report.json
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import shutil
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "service"))
sys.path.insert(0, str(ROOT / "service" / "scripts"))

from export_onnx import export_encoder, quantize_int8, write_json  # noqa: E402
from feelody_service.cards import load_song_cards  # noqa: E402
from feelody_service.schemas import card_text  # noqa: E402


def read_labels(path: Path) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        rows = [{"diary_id": r["diary_id"], "song_id": r.get("song_id") or r["lyric_group_id"],
                 "score": float(r["score"]), "split": r.get("split") or ""} for r in csv.DictReader(f)]
    bad = [r for r in rows if not 0 <= r["score"] <= 3]
    if bad:
        raise SystemExit(f"점수는 0~3이어야 합니다: {bad[:3]}")
    return rows


def make_fake(out: Path, song_cards: list[dict], n_diaries: int = 40, per: int = 8, seed: int = 0):
    """가짜 데이터: 곡 카드를 '일기 카드'처럼 쓰고, 감정 단어가 겹치면 높은 점수를 준다 (동작 확인 전용)."""
    rng = random.Random(seed)
    diaries = rng.sample(song_cards, n_diaries)
    cards, labels = [], []
    for i, d in enumerate(diaries):
        did = f"FAKE{i:03d}"
        cards.append({"id": did, **{k: d[k] for k in ("emotions", "arc", "valence", "energy", "summary")}})
        for s in rng.sample(song_cards, per):
            overlap = len(set(d["emotions"]) & set(s["emotions"]))
            labels.append({"diary_id": did, "song_id": s["id"], "score": float(min(3, overlap + (s is d))),
                           "split": "train" if i < n_diaries * 3 // 4 else "dev"})
    return cards, labels


def tiny_base(path: Path, texts: list[str]) -> str:
    """인터넷 없이 쓰는 작은 무작위 XLM-R cross-encoder (가짜 실행용)."""
    from tokenizers import Tokenizer, models, pre_tokenizers, processors, trainers
    from transformers import XLMRobertaConfig, XLMRobertaForSequenceClassification, XLMRobertaTokenizerFast
    tk = Tokenizer(models.Unigram())
    tk.pre_tokenizer = pre_tokenizers.Metaspace()
    tk.train_from_iterator(texts, trainers.UnigramTrainer(vocab_size=1500, unk_token="<unk>",
                                                          special_tokens=["<s>", "<pad>", "</s>", "<unk>", "<mask>"]))
    tk.post_processor = processors.TemplateProcessing(single="<s> $A </s>", pair="<s> $A </s> </s> $B </s>",
                                                      special_tokens=[("<s>", 0), ("</s>", 2)])
    tok = XLMRobertaTokenizerFast(tokenizer_object=tk, bos_token="<s>", eos_token="</s>", pad_token="<pad>",
                                  unk_token="<unk>", mask_token="<mask>", cls_token="<s>", sep_token="</s>")
    cfg = XLMRobertaConfig(vocab_size=tk.get_vocab_size(), hidden_size=64, num_hidden_layers=2, num_attention_heads=2,
                           intermediate_size=128, max_position_embeddings=520, pad_token_id=1, num_labels=1)
    XLMRobertaForSequenceClassification(cfg).save_pretrained(path)
    tok.save_pretrained(path)
    return str(path)


def p_at_1(pairs: list[tuple[str, float, float]]) -> float | None:
    """pairs: (diary_id, 예측 점수, 정답 점수). 일기별 예측 1위 곡의 정답 점수가 2 이상인 비율."""
    by = {}
    for d, p, y in pairs:
        by.setdefault(d, []).append((p, y))
    if not by:
        return None
    return float(np.mean([max(v, key=lambda t: t[0])[1] >= 2 for v in by.values()]))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--labels")
    ap.add_argument("--diary-cards")
    ap.add_argument("--song-cards", default=str(ROOT / "data/song_cards/song_cards_gemma4_public.jsonl"))
    ap.add_argument("--base", help="시작할 HF 모델 (cross-encoder 또는 인코더)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--epochs", type=int, default=2)
    ap.add_argument("--batch", type=int, default=16)
    ap.add_argument("--lr", type=float, default=2e-5)
    ap.add_argument("--max-length", type=int, default=384)
    ap.add_argument("--fake", action="store_true")
    ap.add_argument("--seed", type=int, default=2711)
    a = ap.parse_args()

    import torch
    from transformers import AutoModelForSequenceClassification, AutoTokenizer

    torch.manual_seed(a.seed)
    random.seed(a.seed)
    out = Path(a.out)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    songs = {c["id"]: c for c in load_song_cards(Path(a.song_cards))}
    if a.fake:
        cards, labels = make_fake(out, list(songs.values()))
        a.base = tiny_base(out / "_tiny_base", [card_text(c) for c in list(songs.values())[:800]])
        a.lr, a.epochs = 1e-3, 3
    else:
        if not (a.labels and a.diary_cards and a.base):
            raise SystemExit("--labels, --diary-cards, --base 가 필요합니다 (또는 --fake)")
        labels = read_labels(Path(a.labels))
        cards = [json.loads(l) for l in open(a.diary_cards, encoding="utf-8") if l.strip()]
    qtext = {c["id"]: card_text(c) for c in cards}
    rows = [r for r in labels if r["diary_id"] in qtext and r["song_id"] in songs]
    dropped = len(labels) - len(rows)
    has_split = any(r["split"] for r in rows)
    train = [r for r in rows if (r["split"] == "train") or not has_split]
    dev = [r for r in rows if r["split"] == "dev"] if has_split else []
    if not has_split:  # 일기 단위로 10%를 검증용으로
        ids = sorted({r["diary_id"] for r in rows})
        random.Random(a.seed).shuffle(ids)
        hold = set(ids[: max(1, len(ids) // 10)])
        dev = [r for r in rows if r["diary_id"] in hold]
        train = [r for r in rows if r["diary_id"] not in hold]

    tok = AutoTokenizer.from_pretrained(a.base)
    model = AutoModelForSequenceClassification.from_pretrained(a.base, num_labels=1, ignore_mismatched_sizes=True)
    opt = torch.optim.AdamW(model.parameters(), lr=a.lr, weight_decay=0.01)
    loss_fn = torch.nn.BCEWithLogitsLoss()  # 0~3점을 0~1 부드러운 정답으로 (teacher 점수 증류)

    def batches(rs, shuffle):
        rs = list(rs)
        if shuffle:
            random.shuffle(rs)
        for i in range(0, len(rs), a.batch):
            b = rs[i:i + a.batch]
            enc = tok([qtext[r["diary_id"]] for r in b], [card_text(songs[r["song_id"]]) for r in b],
                      truncation=True, max_length=a.max_length, padding=True, return_tensors="pt")
            yield b, enc, torch.tensor([r["score"] / 3 for r in b], dtype=torch.float32)

    def evaluate(rs):
        model.eval()
        preds = []
        with torch.no_grad():
            for b, enc, _ in batches(rs, False):
                preds += model(**enc).logits[:, 0].tolist()
        model.train()
        return preds

    t0, hist = time.time(), []
    model.train()
    for ep in range(a.epochs):
        tot = n = 0
        for _, enc, y in batches(train, True):
            loss = loss_fn(model(**enc).logits[:, 0], y)
            loss.backward()
            opt.step()
            opt.zero_grad()
            tot, n = tot + loss.item() * len(y), n + len(y)
        dp = evaluate(dev) if dev else []
        hist.append({"epoch": ep + 1, "train_loss": round(tot / max(n, 1), 4),
                     "dev_p_at_1": p_at_1([(r["diary_id"], p, r["score"]) for r, p in zip(dev, dp)])})
        print(hist[-1], flush=True)

    hf_dir = out / "_hf"
    model.save_pretrained(hf_dir)
    tok.save_pretrained(hf_dir)
    fp32 = export_encoder(hf_dir, out / "_onnx", "cross")
    meta = {"name": f"distilled:{Path(a.base).name}", "max_length": a.max_length, "pad_token": tok.pad_token,
            "output": "logit", "file": "model.onnx"}
    # ONNX 점수가 torch 점수와 같은지 확인: fp32(변환 자체)와 int8(양자화) 각각
    from feelody_service.rerank import OnnxCrossEncoderReranker
    check = (dev or train)[:64]
    tp = evaluate(check)

    def corr_of(model_dir: Path) -> float | None:
        rr = OnnxCrossEncoderReranker(model_dir)
        op = [rr.score(qtext[r["diary_id"]], [card_text(songs[r["song_id"]])])[0] for r in check]
        return round(float(np.corrcoef(tp, op)[0, 1]), 4) if len(check) > 2 else None

    shutil.copy(out / "_onnx" / "tokenizer.json", out / "_onnx" / "fp32" / "tokenizer.json")
    write_json(out / "_onnx" / "fp32" / "reranker.json", meta)
    corr_fp32 = corr_of(out / "_onnx" / "fp32")
    quantize_int8(fp32, out / "model.onnx")
    shutil.copy(out / "_onnx" / "tokenizer.json", out / "tokenizer.json")
    write_json(out / "reranker.json", meta)
    corr_int8 = corr_of(out)
    # 작은 모델은 int8 오차가 점수 차이보다 클 수 있다. 그러면 fp32를 그대로 쓴다.
    precision = "int8"
    if corr_int8 is not None and corr_int8 < 0.98:
        precision = "fp32"
        (out / "model.onnx").unlink()
        for f in (out / "_onnx" / "fp32").iterdir():
            if f.name not in ("tokenizer.json", "reranker.json"):
                shutil.copy(f, out / f.name)
    report = {"fake": a.fake, "base": a.base if not a.fake else "tiny-random-xlmr", "train_rows": len(train),
              "dev_rows": len(dev), "dropped_rows": dropped, "history": hist, "train_s": round(time.time() - t0, 1),
              "onnx_fp32_vs_torch_pearson": corr_fp32, "onnx_int8_vs_torch_pearson": corr_int8,
              "exported_precision": precision, "onnx_mb": round((out / "model.onnx").stat().st_size / 2**20, 2)}
    write_json(out / "train_report.json", report)
    for p in ("_hf", "_onnx", "_tiny_base"):
        shutil.rmtree(out / p, ignore_errors=True)
    print(json.dumps(report, ensure_ascii=False, indent=1))
    print(f"\n서비스에 끼우기: 이 폴더를 이미지의 /opt/models/reranker 로 복사하고 FEELODY_RERANKER=onnx")


if __name__ == "__main__":
    main()
