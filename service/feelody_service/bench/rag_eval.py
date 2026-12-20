"""RAG 평가 하네스: 합성 평가 세트(eval/synthetic/diaries_ko.jsonl)로 파이프라인 단계별 품질을 잰다.

    FEELODY_MODELS_DIR=/opt/models python -m feelody_service.bench.rag_eval \\
        --data eval/synthetic/diaries_ko.jsonl --out rag_eval.json --md rag_eval.md

무엇을 재나 (정답 = 문장마다 직접 붙인 감정 묶음, emotions.py)
- analyze: JSON 성공률, 재시도 수, 감정 묶음 적중(카드 감정 단어의 묶음 중 하나라도 정답이면 적중), 감정 방향 부호 일치
- retrieve: 상위 곡의 감정 묶음이 정답 묶음과 겹치면 "관련 곡"으로 보고 P@5, Hit@1, MRR@20
  - 조건 비교: 일기 원문 그대로 검색 / 카드 + BM25만 / 카드 + 밀집만 / 카드 + 하이브리드(배포 설정) /
    카드 + 하이브리드 + 자체 점검 재검색(corrective.py)
  - 기준선: 곡 2,242개 중 정답 묶음을 가진 곡의 비율(무작위로 고르면 기대되는 P@5)
- 두 조건의 차이는 문장 단위 짝지은 부트스트랩(2,000번)으로 95% 구간을 낸다
- analyze 지연 p50/p90

한계: 문장과 라벨 모두 개발자가 만든 합성 데이터(44개)이고, 곡의 감정 묶음도 LLM(Gemma)이 만든 곡 카드에서 나온다.
사용자 만족도가 아니라 "감정이 맞는 곡을 찾는가"의 일치도다.
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import time
from pathlib import Path

from ..config import Settings
from ..corrective import correct
from ..emotions import groups_of
from ..graph import load_components
from ..llm import build_card_prompt, parse_card
from ..schemas import CARD_JSON_SCHEMA, card_text

CONDITIONS = ["raw_hybrid", "card_bm25", "card_dense", "card_hybrid", "card_hybrid_corrective"]
COMPARISONS = [("card_hybrid", "raw_hybrid"), ("card_hybrid", "card_bm25"), ("card_hybrid", "card_dense"),
               ("card_hybrid_corrective", "card_hybrid")]


def load_rows(path: Path) -> list[dict]:
    return [json.loads(x) for x in Path(path).read_text(encoding="utf-8").splitlines() if x.strip()]


def rank_metrics(ranked: list[dict], gold: set[str]) -> dict:
    rel = [bool(groups_of(r.get("emotions", [])) & gold) for r in ranked[:20]]
    first = next((i for i, x in enumerate(rel) if x), None)
    return {"p5": sum(rel[:5]) / 5, "hit1": float(bool(rel[:1] and rel[0])),
            "mrr20": 0.0 if first is None else 1.0 / (first + 1)}


def paired_bootstrap(a: list[float], b: list[float], n: int = 2000, seed: int = 2711) -> dict:
    rng = random.Random(seed)
    d = [x - y for x, y in zip(a, b)]
    m = len(d)
    means = sorted(sum(d[rng.randrange(m)] for _ in range(m)) / m for _ in range(n))
    return {"diff": round(sum(d) / m, 4), "ci95": [round(means[int(0.025 * n)], 4), round(means[int(0.975 * n) - 1], 4)]}


def analyze(c, text: str, attempts: int = 2):
    """graph.py의 analyze 노드와 같은 방식(스키마 제약, 실패 시 온도를 올려 1회 재시도)."""
    t0 = time.perf_counter()
    card, used = None, 0
    for i in range(attempts):
        used = i + 1
        try:
            raw = c.llm.chat(build_card_prompt(text, c.max_chars), json_schema=CARD_JSON_SCHEMA if c.json_schema else None,
                             temperature=0.2 + 0.3 * i, max_tokens=400)
            card = parse_card(raw)
        except Exception:  # noqa: BLE001
            card = None
        if card is not None:
            break
    return card, used, (time.perf_counter() - t0) * 1000


def evaluate(c, rows: list[dict], all_cards: list[dict]) -> dict:
    per = []
    for row in rows:
        gold = set(row["groups"])
        card, used, ms = analyze(c, row["text"])
        q_raw = row["text"]
        ranks = {"raw_hybrid": c.retriever.search(q_raw)}
        if card is not None:
            q = card_text(card)
            ranks["card_bm25"] = c.retriever.search_single(q, "bm25")
            ranks["card_dense"] = c.retriever.search_single(q, "dense")
            ranks["card_hybrid"] = c.retriever.search(q)
            ranks["card_hybrid_corrective"], info = correct(c.retriever, card, ranks["card_hybrid"], c.corrective_threshold)
        else:  # 카드가 없으면 서비스처럼 원문 검색으로 대체
            for k in CONDITIONS[1:]:
                ranks[k] = ranks["raw_hybrid"]
            info = {"grade": None, "rewritten": False}
        pred = groups_of(card.emotions) if card else set()
        per.append({
            "id": row["id"], "gold": sorted(gold), "json_ok": card is not None, "attempts": used,
            "analyze_ms": round(ms, 1), "pred_emotions": card.emotions if card else None, "pred_valence": card.valence if card else None, "pred_groups": sorted(pred),
            "group_hit": bool(pred & gold),
            "valence_sign_ok": (card is not None) and ((card.valence > 0) - (card.valence < 0)) == (
                (row["valence"] > 0) - (row["valence"] < 0)),
            "corrective": info,
            "metrics": {k: rank_metrics(v, gold) for k, v in ranks.items()},
            "top5": {k: [f"{r['title']} - {r['artist']}" for r in v[:5]] for k, v in ranks.items()
                     if k in ("raw_hybrid", "card_hybrid_corrective")},
        })
    base = statistics.mean(sum(1 for x in all_cards if groups_of(x["emotions"]) & set(r["gold"])) / len(all_cards)
                           for r in per)
    n = len(per)
    ms = sorted(p["analyze_ms"] for p in per)
    summary = {
        "n": n,
        "analyze": {"json_ok": sum(p["json_ok"] for p in per) / n, "retries": sum(p["attempts"] - 1 for p in per),
                    "group_hit": sum(p["group_hit"] for p in per) / n,
                    "valence_sign_ok": sum(p["valence_sign_ok"] for p in per) / n,
                    "latency_ms_p50": round(statistics.median(ms)), "latency_ms_p90": round(ms[int(0.9 * (n - 1))])},
        "random_baseline_p5": round(base, 4),
        "retrieval": {k: {m: round(statistics.mean(p["metrics"][k][m] for p in per), 4) for m in ("p5", "hit1", "mrr20")}
                      for k in CONDITIONS},
        "corrective_triggered": sum(bool(p["corrective"].get("rewritten")) for p in per),
        "comparisons": {f"{a} - {b}": {m: paired_bootstrap([p["metrics"][a][m] for p in per],
                                                          [p["metrics"][b][m] for p in per]) for m in ("p5", "mrr20")}
                        for a, b in COMPARISONS},
    }
    return {"summary": summary, "per_item": per}


def to_markdown(res: dict, meta: dict) -> str:
    s = res["summary"]
    a = s["analyze"]
    lines = [f"# RAG 평가 (합성 평가 세트 {s['n']}문장)", "",
             f"모델: {meta.get('llm')} / {meta.get('embeddings')} / 재순위 {meta.get('reranker')}. "
             f"자체 점검 기준 {meta.get('threshold')}.", "",
             "## analyze", "",
             "| JSON 성공 | 재시도 | 감정 묶음 적중 | 감정 방향 부호 일치 | 지연 p50 / p90 |", "|---:|---:|---:|---:|---:|",
             f"| {a['json_ok']:.0%} | {a['retries']} | {a['group_hit']:.0%} | {a['valence_sign_ok']:.0%} | "
             f"{a['latency_ms_p50'] / 1000:.1f}초 / {a['latency_ms_p90'] / 1000:.1f}초 |", "",
             "## retrieve (관련 곡 = 정답 감정 묶음을 가진 곡)", "",
             f"무작위 기준선 P@5: {s['random_baseline_p5']:.3f}", "",
             "| 조건 | P@5 | Hit@1 | MRR@20 |", "|---|---:|---:|---:|"]
    names = {"raw_hybrid": "일기 원문 → 하이브리드", "card_bm25": "감정 카드 → BM25만", "card_dense": "감정 카드 → 밀집만",
             "card_hybrid": "감정 카드 → 하이브리드 (배포)", "card_hybrid_corrective": "감정 카드 → 하이브리드 + 자체 점검 재검색"}
    for k in CONDITIONS:
        r = s["retrieval"][k]
        lines.append(f"| {names[k]} | {r['p5']:.3f} | {r['hit1']:.3f} | {r['mrr20']:.3f} |")
    lines += ["", f"자체 점검 재검색이 실제로 돈 문장: {s['corrective_triggered']} / {s['n']}", "",
              "## 차이 (문장 단위 짝지은 부트스트랩 95% 구간)", "", "| 비교 | P@5 차이 [95% 구간] | MRR@20 차이 [95% 구간] |",
              "|---|---:|---:|"]
    for k, v in s["comparisons"].items():
        lines.append(f"| {k} | {v['p5']['diff']:+.3f} [{v['p5']['ci95'][0]:+.3f}, {v['p5']['ci95'][1]:+.3f}] | "
                     f"{v['mrr20']['diff']:+.3f} [{v['mrr20']['ci95'][0]:+.3f}, {v['mrr20']['ci95'][1]:+.3f}] |")
    lines += ["", "합성 문장·라벨은 개발자가 만들었고, 곡의 감정 묶음은 LLM이 만든 곡 카드에서 나온다. 추천 품질(사용자 만족)이 아니라 감정 일치도다."]
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--md", default="")
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()
    s = Settings()
    c = load_components(s)
    rows = load_rows(Path(a.data))
    if a.limit:
        rows = rows[: a.limit]
    from ..cards import load_song_cards
    res = evaluate(c, rows, load_song_cards(s.song_cards))
    meta = {"llm": c.llm.name, "embeddings": c.embeddings_name, "reranker": c.reranker.name,
            "threshold": c.corrective_threshold, "data": a.data}
    res["meta"] = meta
    Path(a.out).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    md = to_markdown(res, meta)
    if a.md:
        Path(a.md).write_text(md, encoding="utf-8")
    print(md)


if __name__ == "__main__":
    main()
