"""explain 노드: 일기 감정 카드와 곡 카드(감정, 흐름)를 이어 추천 이유를 만든다.

기본은 템플릿이다. 가사를 지어내지 않도록 곡 카드에 적힌 감정과 흐름만 쓴다.
FEELODY_EXPLAIN=llm 이면 1위 곡만 analyze와 같은 소형 LLM으로 두 문장을 쓴다(실패하면 템플릿).
"""
from __future__ import annotations

from .llm import LLM, build_explain_prompt
from .schemas import EmotionCard

VALENCE = {-2: "매우 어두운", -1: "어두운", 0: "담담한", 1: "밝은", 2: "아주 밝은"}
ENERGY = {0: "잔잔한", 1: "적당한", 2: "격렬한"}


def _josa(word: str, with_batchim: str, without: str) -> str:
    ch = word[-1] if word else ""
    if "가" <= ch <= "힣":
        return with_batchim if (ord(ch) - 0xAC00) % 28 else without
    return with_batchim


def template_reason(diary_card: EmotionCard | None, song: dict) -> str:
    s_emo = ", ".join(song["emotions"][:3])
    arc = song["arc"].rstrip(".")
    if diary_card is None:
        return f"일기 내용과 가까운 감정을 담은 곡입니다. 이 노래는 {s_emo}의 감정을 담고 있고, {arc}."
    shared = [e for e in song["emotions"] if e in diary_card.emotions]
    if shared:
        w = ", ".join(shared)
        head = f"일기에서 읽힌 '{w}'{_josa(w, '이', '가')} 이 노래에도 담겨 있습니다."
    else:
        d = ", ".join(diary_card.emotions[:3])
        head = f"일기에서 읽힌 감정({d})과 비슷한 결의 감정({s_emo})을 담은 노래입니다."
    tone = ""
    if song.get("valence") is not None and abs(song["valence"] - diary_card.valence) <= 1:
        tone = f" 분위기도 {VALENCE.get(song['valence'], '')} 쪽으로 일기와 비슷합니다."
    return f"{head} 노래의 감정 흐름: {arc}.{tone}"


def llm_reason(llm: LLM, diary_card: EmotionCard, song: dict) -> str | None:
    try:
        text = llm.chat(build_explain_prompt(diary_card, song), json_schema=None, temperature=0.3,
                        max_tokens=160).strip()
    except Exception:  # noqa: BLE001 - 설명 실패는 추천을 막지 않는다
        return None
    text = text.replace("<think>", "").replace("</think>", "").strip()
    return text if 10 <= len(text) <= 400 else None
