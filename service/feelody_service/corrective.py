"""검색 결과 자체 점검 + 질의 확장 재검색 (Corrective RAG 방식, LLM 호출 없음).

grade: 일기 감정 카드의 감정 묶음과 검색 상위 5곡의 감정 묶음이 겹치는 비율(self_p5)을 잰다.
       정답 라벨이 아니라 analyze가 만든 카드 자신과 비교하므로 실행 중에도 쓸 수 있다.
rewrite: self_p5가 기준보다 낮으면, 카드의 감정 묶음마다 대표 감정 단어를 붙인 확장 질의로 한 번 더 검색하고
         두 결과를 RRF로 합친다. 재검색은 한 번만 한다.
Lambda CPU에서는 LLM 호출 한 번이 20초 넘게 걸려서(README "AWS Lambda 실측") 질의 재작성을 LLM 대신 규칙으로 했다.
기준값 0.4는 평가 결과를 보기 전에 정했다. 효과는 rag_eval(합성 평가 세트)로 잰다.
"""
from __future__ import annotations

from .emotions import expansion_words, groups_of
from .schemas import EmotionCard

DEFAULT_THRESHOLD = 0.4


def self_precision_at5(card: EmotionCard, candidates: list[dict]) -> float:
    target = groups_of(card.emotions)
    top = candidates[:5]
    if not target or not top:
        return 0.0
    return sum(1 for c in top if groups_of(c.get("emotions", [])) & target) / len(top)


def expanded_query(card: EmotionCard) -> str:
    words = list(dict.fromkeys([*card.emotions, *expansion_words(sorted(groups_of(card.emotions)))]))
    return f"{', '.join(words)}. {card.arc}"


def rrf_merge(a: list[dict], b: list[dict], k: int, c: int = 60) -> list[dict]:
    score: dict[str, float] = {}
    item: dict[str, dict] = {}
    for lst in (a, b):
        for r, d in enumerate(lst):
            cid = d["card_id"]
            score[cid] = score.get(cid, 0.0) + 1.0 / (r + 1 + c)
            item.setdefault(cid, d)
    order = sorted(score, key=lambda x: -score[x])[:k]
    return [{**item[cid], "retrieval_score": round(score[cid], 6)} for cid in order]


def correct(retriever, card: EmotionCard | None, candidates: list[dict], threshold: float = DEFAULT_THRESHOLD,
            allowed: set[str] | None = None) -> tuple[list[dict], dict]:
    """(최종 후보, 정보). 카드가 없거나(원문 검색) 점검을 통과하면 후보를 그대로 돌려준다."""
    if card is None:
        return candidates, {"grade": None, "rewritten": False}
    g = self_precision_at5(card, candidates)
    if g >= threshold:
        return candidates, {"grade": round(g, 3), "rewritten": False}
    extra = retriever.search(expanded_query(card), allowed=allowed)
    merged = rrf_merge(candidates, extra, k=len(candidates) or retriever.k)
    return merged, {"grade": round(g, 3), "rewritten": True, "grade_after": round(self_precision_at5(card, merged), 3)}
