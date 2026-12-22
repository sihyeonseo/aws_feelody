"""감정 카드와 API 입출력 형식 (pydantic)."""
from __future__ import annotations

from pydantic import BaseModel, Field, field_validator


class EmotionCard(BaseModel):
    """곡 카드(data/song_cards)와 같은 형식의 감정 카드."""

    emotions: list[str] = Field(min_length=1, max_length=6)
    arc: str = Field(min_length=2, max_length=300)
    valence: int = Field(ge=-2, le=2)
    energy: int = Field(ge=0, le=2)
    summary: str = Field(min_length=5, max_length=600)

    @field_validator("emotions")
    @classmethod
    def _clean_emotions(cls, v: list[str]) -> list[str]:
        out = []
        for e in v:
            e = str(e).strip()
            if e and e not in out and len(e) <= 20:
                out.append(e)
        if not out:
            raise ValueError("감정 단어가 비었습니다")
        return out[:4]

    @field_validator("arc", "summary")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("빈 문자열")
        return v


# llama.cpp의 JSON 스키마 제약 디코딩에 넘기는 스키마 (pydantic 검증은 따로 한 번 더 한다)
CARD_JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "emotions": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 4},
        "arc": {"type": "string"},
        "valence": {"type": "integer", "enum": [-2, -1, 0, 1, 2]},
        "energy": {"type": "integer", "enum": [0, 1, 2]},
        "summary": {"type": "string"},
    },
    "required": ["emotions", "arc", "valence", "energy", "summary"],
}


def card_text(c: dict | EmotionCard) -> str:
    """검색에 쓰는 카드 문장. 연구 저장소 feelody-recommender의 research/llm-reranking/src/exp03.py card_text와 같다."""
    if isinstance(c, EmotionCard):
        c = c.model_dump()
    return f"{', '.join(c['emotions'])}. {c['arc']} {c['summary']}"


class RecommendRequest(BaseModel):
    diary: str
    # 선택: 곡 발표 연도 조건 (SQLite로 거른 뒤 검색 결과에 적용, songs_db.py)
    year_from: int | None = Field(default=None, ge=1900, le=2100)
    year_to: int | None = Field(default=None, ge=1900, le=2100)


class Song(BaseModel):
    card_id: str
    title: str
    artist: str
    year: int | None = None
    emotions: list[str]
    arc: str
    score: float
    reason: str = ""
    evidence: list[dict] = []  # 근거 경로: 일기 감정 단어 → 감정 묶음 ← 곡 감정 단어 (kg.py)


class RecommendResponse(BaseModel):
    top: Song
    others: list[Song]
    diary_card: EmotionCard | None
    fallback_raw_search: bool
    timings_ms: dict[str, float]
    models: dict[str, str]
    retrieval_check: dict | None = None  # 검색 결과 자체 점검 결과 (corrective.py)
