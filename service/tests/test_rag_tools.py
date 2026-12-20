"""감정 묶음, SQLite 곡 검색, 자체 점검 재검색, /songs·연도 조건, CloudWatch 지표, 평가 하네스 (가짜 모델)."""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from feelody_service.app import create_app
from feelody_service.cards import load_song_cards
from feelody_service.config import Settings
from feelody_service.corrective import correct, expanded_query, rrf_merge, self_precision_at5
from feelody_service.emotions import GROUPS, group_of, groups_of
from feelody_service.schemas import EmotionCard
from feelody_service.songs_db import SongsDB

ROOT = Path(__file__).resolve().parents[2]
DIARY = "동작 확인용 문장입니다. 오늘은 시험이 끝나서 홀가분했지만 결과가 걱정된다."


@pytest.fixture(scope="module")
def cards():
    return load_song_cards(Settings().song_cards)


@pytest.fixture(scope="module")
def db(cards):
    return SongsDB(cards)


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("FEELODY_MODELS_DIR", str(tmp_path))
    monkeypatch.setenv("FEELODY_FAKE_MODELS", "1")
    monkeypatch.setenv("FEELODY_RATE_PER_MINUTE", "50")
    return TestClient(create_app(Settings()))


def test_every_song_card_has_an_emotion_group(cards):
    words = [e for c in cards for e in c["emotions"]]
    assert sum(group_of(e) is not None for e in words) / len(words) > 0.9
    assert all(groups_of(c["emotions"]) for c in cards)
    assert group_of("깊은 그리움") == "그리움·미련" and group_of("모르는단어") is None


def test_sql_filters_and_no_injection(db):
    rows = db.search(group="외로움", year_from=2015, year_to=2019, limit=50)
    assert rows and all(2015 <= r["year"] <= 2019 for r in rows)
    assert all(groups_of(r["emotions"]) & {"외로움"} for r in rows)
    assert db.search(artist="' OR 1=1 --") == []
    assert db.search(artist="%") == []  # LIKE 와일드카드도 글자로 취급
    assert db.allowed_ids() is None
    assert len(db.allowed_ids(2010, 2019)) > 0
    assert sum(r["n"] for r in db.group_counts()) >= len(db.search(limit=100))


class FixedRetriever:
    k = 20

    def __init__(self, first, second):
        self.first, self.second, self.queries = first, second, []

    def search(self, query, allowed=None):
        self.queries.append(query)
        return self.second


def song(cid, emotions):
    return {"card_id": cid, "emotions": emotions, "title": cid, "artist": "a", "text": cid}


def test_corrective_rewrites_only_when_top5_mismatches():
    card = EmotionCard(emotions=["외로움", "고독"], arc="혼자인 하루가 이어진다.", valence=-1, energy=0,
                       summary="퇴근하고 아무와도 말하지 않은 하루였다.")
    bad = [song(f"b{i}", ["설렘"]) for i in range(5)]
    good = [song(f"g{i}", ["외로움"]) for i in range(5)]
    assert self_precision_at5(card, bad) == 0.0 and self_precision_at5(card, good) == 1.0
    r = FixedRetriever(bad, good)
    merged, info = correct(r, card, bad)
    assert info["rewritten"] and info["grade_after"] > info["grade"] and len(r.queries) == 1
    assert "고립감" in r.queries[0] or "소외감" in r.queries[0]  # 묶음 대표 단어로 확장
    same, info2 = correct(FixedRetriever(good, bad), card, good)
    assert not info2["rewritten"] and same == good
    assert correct(r, None, bad)[1]["grade"] is None  # 원문 검색(카드 없음)은 건드리지 않음
    assert [d["card_id"] for d in rrf_merge(bad[:2], [bad[1], good[0]], k=3)][0] == "b1"
    assert "외로움" in expanded_query(card)


def test_songs_api_and_emotion_groups(client):
    g = client.get("/emotion-groups").json()
    assert [x["group"] for x in g] == list(GROUPS) and all(x["songs"] > 0 for x in g)
    r = client.get("/songs", params={"group": "사랑·설렘", "year_from": 2020, "limit": 5})
    assert r.status_code == 200 and len(r.json()) == 5 and all(s["year"] >= 2020 for s in r.json())
    assert client.get("/songs", params={"group": "없는묶음"}).status_code == 422
    assert client.get("/songs", params={"limit": 999}).status_code == 422
    assert client.get("/health").json()["models_loaded"] is False  # /songs는 모델을 불러오지 않는다


def test_recommend_year_filter_and_retrieval_check(client):
    r = client.post("/recommend", json={"diary": DIARY, "year_from": 2020, "year_to": 2025})
    assert r.status_code == 200, r.text
    j = r.json()
    assert all(2020 <= s["year"] <= 2025 for s in [j["top"], *j["others"]])
    assert j["retrieval_check"] is not None and "rewritten" in j["retrieval_check"]
    assert client.post("/recommend", json={"diary": DIARY, "year_from": 2099}).status_code == 404
    assert client.post("/recommend", json={"diary": DIARY, "year_from": 1500}).status_code == 422


def test_emf_metrics_line_has_no_diary(client, monkeypatch, capsys):
    monkeypatch.setenv("FEELODY_EMF", "1")
    assert client.post("/recommend", json={"diary": DIARY}).status_code == 200
    lines = [x for x in capsys.readouterr().out.splitlines() if '"_aws"' in x]
    assert len(lines) == 1
    m = json.loads(lines[0])
    names = [x["Name"] for x in m["_aws"]["CloudWatchMetrics"][0]["Metrics"]]
    assert {"TotalMs", "AnalyzeMs", "RetrieveMs", "Fallback", "AnalyzeRetry", "CorrectiveRewrite"} <= set(names)
    assert len(names) <= 10 and "ColdLoadMs" in names  # 첫 요청이라 모델 불러오기 시간 포함
    assert "시험이 끝나서" not in lines[0]


def test_rag_eval_runs_on_synthetic_set(tmp_path, monkeypatch, cards):
    monkeypatch.setenv("FEELODY_MODELS_DIR", str(tmp_path))
    from feelody_service.bench.rag_eval import CONDITIONS, evaluate, load_rows, to_markdown
    from feelody_service.graph import load_components
    rows = load_rows(ROOT / "eval/synthetic/diaries_ko.jsonl")
    assert len(rows) == 44 and all(set(r["groups"]) <= set(GROUPS) for r in rows)
    c = load_components(Settings())
    res = evaluate(c, rows[:6], cards)
    s = res["summary"]
    assert s["n"] == 6 and s["analyze"]["json_ok"] == 1.0 and set(s["retrieval"]) == set(CONDITIONS)
    assert 0 < s["random_baseline_p5"] < 1
    assert "부트스트랩" in to_markdown(res, {"llm": "fake"})
