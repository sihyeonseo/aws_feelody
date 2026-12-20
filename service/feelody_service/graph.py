"""LangGraph 그래프: analyze → (실패 시 한 번 재시도) → retrieve → rerank → explain.

    analyze ──ok──▶ retrieve ─▶ rerank ─▶ explain ─▶ END
       │  ▲
       └──┘ JSON 검증 실패 시 1회 재시도. 두 번 다 실패하면 일기 원문으로 검색(fallback).
"""
from __future__ import annotations

import logging
import operator
import threading
import time
from dataclasses import dataclass
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph

from .config import Settings
from .corrective import correct
from .explain import llm_reason, template_reason
from .llm import LLM, build_card_prompt, parse_card
from .rerank import Reranker, rerank
from .retrieval import HybridSongRetriever
from .schemas import CARD_JSON_SCHEMA, EmotionCard, card_text

log = logging.getLogger("feelody.graph")
MAX_ANALYZE_ATTEMPTS = 2


def _merge_timings(a: dict, b: dict) -> dict:
    out = dict(a or {})
    for k, v in (b or {}).items():
        out[k] = round(out.get(k, 0.0) + v, 1)
    return out


class State(TypedDict, total=False):
    diary: str
    card: EmotionCard | None
    attempts: int
    query: str
    allowed: set | None  # SQL 연도 조건에 맞는 곡 id (없으면 거르지 않음)
    grade: dict
    fallback: bool
    candidates: list[dict]
    ranked: list[dict]
    results: list[dict]
    timings_ms: Annotated[dict, _merge_timings]
    events: Annotated[list, operator.add]


@dataclass
class Components:
    llm: LLM
    retriever: HybridSongRetriever
    reranker: Reranker
    explain_mode: str = "template"
    max_chars: int = 2000
    embeddings_name: str = ""
    json_schema: bool = True
    load_info: dict | None = None  # 불러오기 시간 (미리 읽기 포함), /health에 표시
    corrective: bool = True  # 검색 결과 자체 점검 + 질의 확장 재검색 (corrective.py)
    corrective_threshold: float = 0.4
    songs_db: Any = None  # SongsDB (songs_db.py). 연도 조건과 /songs에 쓴다


def _ms(t0: float) -> float:
    return (time.perf_counter() - t0) * 1000


def build_graph(c: Components):
    def analyze(state: State) -> dict:
        t0 = time.perf_counter()
        attempt = state.get("attempts", 0) + 1
        card, event = None, "analyze_ok"
        try:
            raw = c.llm.chat(build_card_prompt(state["diary"], c.max_chars), json_schema=CARD_JSON_SCHEMA if c.json_schema else None,
                             temperature=0.2 + 0.3 * (attempt - 1), max_tokens=400)
            card = parse_card(raw)
            if card is None:
                event = "analyze_invalid_json"
        except Exception as e:  # noqa: BLE001 - 모델 오류도 재시도/원문 검색으로 넘긴다
            event = f"analyze_error:{type(e).__name__}"
        return {"card": card, "attempts": attempt, "timings_ms": {"analyze": _ms(t0)}, "events": [event]}

    def after_analyze(state: State) -> str:
        if state.get("card") is not None or state["attempts"] >= MAX_ANALYZE_ATTEMPTS:
            return "retrieve"
        return "analyze"

    def retrieve(state: State) -> dict:
        t0 = time.perf_counter()
        card = state.get("card")
        query = card_text(card) if card is not None else state["diary"].strip()[: c.max_chars]
        cands = c.retriever.search(query, allowed=state.get("allowed"))
        return {"query": query, "fallback": card is None, "candidates": cands,
                "timings_ms": {"retrieve": _ms(t0)}, "events": ["fallback_raw_search"] if card is None else []}

    def grade(state: State) -> dict:
        """검색 결과 점검 → 필요하면 확장 질의로 한 번 더 검색 (corrective.py). LLM을 부르지 않는다."""
        t0 = time.perf_counter()
        if not c.corrective:
            return {"grade": {"grade": None, "rewritten": False}, "timings_ms": {"grade": _ms(t0)}}
        cands, info = correct(c.retriever, state.get("card"), state["candidates"], c.corrective_threshold,
                              state.get("allowed"))
        return {"candidates": cands, "grade": info, "timings_ms": {"grade": _ms(t0)},
                "events": ["corrective_rewrite"] if info["rewritten"] else []}

    def rerank_node(state: State) -> dict:
        t0 = time.perf_counter()
        ranked = rerank(c.reranker, state["query"], state["candidates"])
        return {"ranked": ranked, "timings_ms": {"rerank": _ms(t0)}}

    def explain(state: State) -> dict:
        t0 = time.perf_counter()
        card = state.get("card")
        results = []
        for i, s in enumerate(state["ranked"][:3]):
            reason = None
            if i == 0 and c.explain_mode == "llm" and card is not None:
                reason = llm_reason(c.llm, card, s)
            results.append({**s, "reason": reason or template_reason(card, s)})
        return {"results": results, "timings_ms": {"explain": _ms(t0)}}

    g = StateGraph(State)
    g.add_node("analyze", analyze)
    g.add_node("retrieve", retrieve)
    g.add_node("grade", grade)
    g.add_node("rerank", rerank_node)
    g.add_node("explain", explain)
    g.add_edge(START, "analyze")
    g.add_conditional_edges("analyze", after_analyze, {"analyze": "analyze", "retrieve": "retrieve"})
    g.add_edge("retrieve", "grade")
    g.add_edge("grade", "rerank")
    g.add_edge("rerank", "explain")
    g.add_edge("explain", END)
    return g.compile()


class Recommender:
    """그래프와 모델을 들고 있는 객체. llama.cpp는 동시 호출에 안전하지 않아 요청을 하나씩 처리한다."""

    def __init__(self, components: Components):
        self.c = components
        self.graph = build_graph(components)
        self._lock = threading.Lock()

    def recommend(self, diary: str, year_from: int | None = None, year_to: int | None = None) -> dict[str, Any]:
        t0 = time.perf_counter()
        allowed = self.c.songs_db.allowed_ids(year_from, year_to) if self.c.songs_db is not None else None
        with self._lock:
            state = self.graph.invoke({"diary": diary, "attempts": 0, "timings_ms": {}, "events": [],
                                       "allowed": allowed})
        timings = dict(state["timings_ms"])
        timings["total"] = round(_ms(t0), 1)
        return {"results": state["results"], "ranking": [r["card_id"] for r in state["ranked"]],
                "card": state.get("card"), "fallback": state["fallback"], "grade": state.get("grade"),
                "attempts": state["attempts"], "events": state["events"], "timings_ms": timings,
                "models": {"llm": self.c.llm.name, "embeddings": self.c.embeddings_name,
                           "reranker": self.c.reranker.name}}


def load_components(s: Settings) -> Components:
    """설정대로 모델과 인덱스를 읽는다. 가짜 모드는 테스트·로컬 컨테이너 확인용이다."""
    from .cards import load_song_cards
    from .embeddings import HashEmbeddings, KoE5OnnxEmbeddings
    from .llm import FakeLLM, LlamaCppLLM
    from .rerank import load_reranker
    from .retrieval import build_faiss, load_faiss, song_documents

    t0 = time.perf_counter()
    info: dict = {}
    if s.prefetch and not s.fake_models and s.models_dir.exists():
        from .prefetch import prefetch
        info["prefetch"] = prefetch(s.models_dir, s.prefetch_threads)
        log.info("모델 파일 미리 읽기: %s", info["prefetch"])
    cards = load_song_cards(s.song_cards)
    docs = song_documents(cards)
    if s.fake_models:
        emb, llm = HashEmbeddings(), FakeLLM(name="fake-llm")
        vs = load_faiss(s.index_dir, emb) if (s.index_dir / "index.faiss").exists() else build_faiss(
            docs, emb, s.index_dir)
    else:
        emb = KoE5OnnxEmbeddings(s.koe5_dir)
        vs = load_faiss(s.index_dir, emb)
        llm = LlamaCppLLM(s.resolve_llm_path(), n_ctx=s.llm_ctx, n_threads=s.llm_threads)
    retriever = HybridSongRetriever(docs, vs, k=s.top_k, bm25_weight=s.bm25_weight)
    from .songs_db import SongsDB
    songs_db = SongsDB(cards)
    reranker = load_reranker(s.reranker, s.reranker_dir)
    info["load_s"] = round(time.perf_counter() - t0, 2)
    log.info("모델 로드 %.1f초 (llm=%s, emb=%s, reranker=%s)", info["load_s"], llm.name,
             getattr(emb, "name", ""), reranker.name)
    return Components(llm=llm, retriever=retriever, reranker=reranker, explain_mode=s.explain_mode,
                      max_chars=s.max_chars, embeddings_name=getattr(emb, "name", type(emb).__name__),
                      json_schema=s.llm_json_schema, load_info=info, corrective=s.corrective,
                      corrective_threshold=s.corrective_threshold, songs_db=songs_db)
