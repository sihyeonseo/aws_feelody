"""노드 단위 테스트. 모델은 가짜(FakeLLM, HashEmbeddings)로 바꾼다."""
import json

import pytest

from feelody_service.cards import load_song_cards
from feelody_service.config import Settings
from feelody_service.embeddings import HashEmbeddings
from feelody_service.explain import template_reason
from feelody_service.graph import Components, Recommender, build_graph
from feelody_service.llm import FakeLLM, parse_card
from feelody_service.rerank import PassthroughReranker, rerank
from feelody_service.retrieval import HybridSongRetriever, bigram_tokens, build_faiss, song_documents
from feelody_service.schemas import EmotionCard, card_text

GOOD = json.dumps({"emotions": ["그리움", "미련"], "arc": "미련으로 시작해 놓아주기로 마음먹는다.", "valence": -1,
                   "energy": 1, "summary": "헤어진 사람을 아직 그리워한다. 이제는 보내 주려 한다."}, ensure_ascii=False)


@pytest.fixture(scope="module")
def retriever(tmp_path_factory):
    s = Settings()
    docs = song_documents(load_song_cards(s.song_cards))
    vs = build_faiss(docs, HashEmbeddings(), tmp_path_factory.mktemp("idx"))
    return HybridSongRetriever(docs, vs, k=20)


class ScoreByLength:
    name = "fake-len"

    def score(self, query, passages):
        return [float(len(p)) for p in passages]


def make(retriever, replies, reranker=None, explain="template"):
    llm = FakeLLM(replies)
    return llm, Recommender(Components(llm=llm, retriever=retriever, reranker=reranker or PassthroughReranker(),
                                       explain_mode=explain))


def test_parse_card_valid_and_invalid():
    assert parse_card("설명 없이 " + GOOD).emotions == ["그리움", "미련"]
    assert parse_card("<think>음</think>" + GOOD) is not None
    assert parse_card("JSON 아님") is None
    assert parse_card('{"emotions": [], "arc": "x", "valence": 0, "energy": 0, "summary": "y"}') is None
    assert parse_card(GOOD.replace('"valence": -1', '"valence": 5')) is None


def test_card_text_matches_research_format():
    c = EmotionCard.model_validate_json(GOOD)
    assert card_text(c) == "그리움, 미련. 미련으로 시작해 놓아주기로 마음먹는다. 헤어진 사람을 아직 그리워한다. 이제는 보내 주려 한다."


def test_bigram_tokens():
    assert bigram_tokens("그리움, 미련!") == ["그리", "리움", "미련"]


def test_retrieve_returns_20_unique(retriever):
    out = retriever.search(card_text(EmotionCard.model_validate_json(GOOD)))
    assert len(out) == 20
    assert len({o["card_id"] for o in out}) == 20
    assert all(o["retrieval_score"] > 0 for o in out)
    scores = [o["retrieval_score"] for o in out]
    assert scores == sorted(scores, reverse=True)


def test_rerank_interface_swaps_model(retriever):
    cands = retriever.search("그리움 미련")
    assert [c["card_id"] for c in rerank(PassthroughReranker(), "q", cands)] == [c["card_id"] for c in cands]
    by_len = rerank(ScoreByLength(), "q", cands)
    assert [len(c["text"]) for c in by_len] == sorted((len(c["text"]) for c in cands), reverse=True)


def test_analyze_ok_first_try(retriever):
    llm, rec = make(retriever, [GOOD])
    out = rec.recommend("헤어진 사람을 아직도 기다린다.")
    assert out["attempts"] == 1 and not out["fallback"] and len(llm.calls) == 1
    assert out["card"].emotions == ["그리움", "미련"]
    assert len(out["results"]) == 3
    assert set(out["timings_ms"]) >= {"analyze", "retrieve", "rerank", "explain", "total"}


def test_analyze_retries_once_then_ok(retriever):
    llm, rec = make(retriever, ["깨진 출력 {", GOOD])
    out = rec.recommend("헤어진 사람을 아직도 기다린다.")
    assert out["attempts"] == 2 and not out["fallback"]
    assert out["events"][:2] == ["analyze_invalid_json", "analyze_ok"]


def test_analyze_fails_twice_falls_back_to_raw(retriever):
    llm, rec = make(retriever, ["no", "still no"])
    out = rec.recommend("헤어진 사람을 아직도 기다린다.")
    assert out["attempts"] == 2 and out["fallback"] and out["card"] is None
    assert "fallback_raw_search" in out["events"]
    assert len(out["results"]) == 3 and out["results"][0]["reason"]


def test_llm_exception_is_handled(retriever):
    class Boom(FakeLLM):
        def chat(self, *a, **k):
            raise RuntimeError("x")
    rec = Recommender(Components(llm=Boom(), retriever=retriever, reranker=PassthroughReranker()))
    assert rec.recommend("아무 일기나 써 본다.")["fallback"]


def test_explain_template_uses_shared_emotions():
    card = EmotionCard.model_validate_json(GOOD)
    song = {"title": "t", "artist": "a", "emotions": ["그리움", "슬픔"], "arc": "이별 뒤 그리워한다.", "valence": -1}
    r = template_reason(card, song)
    assert "'그리움'이" in r and "이별 뒤 그리워한다" in r
    assert "슬픔" in template_reason(None, song)


def test_explain_llm_mode(retriever):
    llm, rec = make(retriever, [GOOD, "두 사람의 감정이 닮았습니다. 그래서 추천합니다."], explain="llm")
    out = rec.recommend("헤어진 사람을 아직도 기다린다.")
    assert out["results"][0]["reason"] == "두 사람의 감정이 닮았습니다. 그래서 추천합니다."
    assert out["results"][1]["reason"] != out["results"][0]["reason"]


def test_graph_compiles_with_expected_nodes(retriever):
    g = build_graph(Components(llm=FakeLLM(), retriever=retriever, reranker=PassthroughReranker()))
    assert {"analyze", "retrieve", "rerank", "explain"} <= set(g.get_graph().nodes)
