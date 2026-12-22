"""지식그래프(kg.py)와 정형 보고서(report.py) 테스트. 실제 곡 카드 2,242개를 쓴다(가짜 모델)."""
import pytest
from fastapi.testclient import TestClient

from feelody_service.app import create_app
from feelody_service.cards import load_song_cards
from feelody_service.config import Settings
from feelody_service.emotions import GROUPS
from feelody_service.kg import FE, SongGraph, evidence_paths
from feelody_service.report import build_facts, template_text, trend_report, verify
from feelody_service.songs_db import SongsDB

DIARY = "동작 확인용 문장입니다. 오늘은 시험이 끝나서 홀가분했지만 결과가 걱정된다."


@pytest.fixture(scope="module")
def cards():
    return load_song_cards(Settings().song_cards)


@pytest.fixture(scope="module")
def kg(cards):
    return SongGraph(cards)


@pytest.fixture(scope="module")
def db(cards):
    return SongsDB(cards)


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("FEELODY_MODELS_DIR", str(tmp_path))
    monkeypatch.setenv("FEELODY_FAKE_MODELS", "1")
    monkeypatch.setenv("FEELODY_RATE_PER_MINUTE", "50")
    return TestClient(create_app(Settings()))


def test_graph_matches_cards_and_ontology(kg, cards):
    st = kg.stats()
    assert st["nodes"]["Song"] == len(cards)
    assert st["nodes"]["EmotionGroup"] == len(GROUPS)
    assert st["nodes"]["Artist"] == len({c["songs"][0]["artist"].strip() for c in cards})
    assert st["relations"]["expresses"] == len({(c["id"], e.strip()) for c in cards for e in c["emotions"] if e.strip()})
    assert st["relations"]["performedBy"] == len(cards)
    # 스키마(온톨로지)가 그래프에 함께 실려 있다
    assert (FE.inGroup, None, None) in kg.g


def test_related_songs_share_groups(kg, cards):
    cid = cards[0]["id"]
    rel = kg.related(cid, 5)
    assert len(rel) == 5 and all(r["card_id"] != cid for r in rel)
    counts = [len(r["shared_groups"]) for r in rel]
    assert counts == sorted(counts, reverse=True) and counts[0] >= 1
    with pytest.raises(KeyError):
        kg.related("0000000000000000")


def test_artist_profile_and_injection_safe(kg, cards):
    artist = cards[0]["songs"][0]["artist"]
    p = kg.artist_profile(artist)
    assert p["songs"] >= 1 and p["groups"]
    with pytest.raises(KeyError):  # SPARQL 문법 문자를 넣어도 값으로만 쓰인다
        kg.artist_profile('x" } ?s ?p ?o { "')


def test_neo4j_rows_are_consistent(kg, cards):
    rows = kg.neo4j_rows()
    labels = {n["label"] for n in rows["nodes"]}
    assert labels == {"Song", "Artist", "Emotion", "EmotionGroup", "Decade"}
    ids = {n["props"]["id"] for n in rows["nodes"]}
    assert all(r["src"] in ids and r["dst"] in ids for r in rows["rels"])
    assert {r["type"] for r in rows["rels"]} == {"PERFORMED_BY", "EXPRESSES", "IN_GROUP", "IN_DECADE"}


def test_evidence_paths():
    p = evidence_paths(["불안", "피곤함"], ["긴장감", "피곤함", "사랑"])
    assert p[0] == {"diary": "피곤함", "group": "체념·지침", "song": "피곤함", "exact": True}
    assert {"diary": "불안", "group": "불안·긴장", "song": "긴장감", "exact": False} in p
    assert evidence_paths(["행복"], ["슬픔"]) == []


def test_report_facts_match_sql_and_verify(db, cards):
    f = build_facts(db, 2000, 2025)
    assert f["songs"] == sum(1 for c in cards if 2000 <= (c["songs"][0].get("year") or 0) <= 2025)
    text = template_text(f)
    assert verify(text, f)["verified"]
    bad = text.replace(f["top_share"], "99.9")
    assert not verify(bad, f)["verified"]


def test_report_rejects_llm_numbers_not_in_facts(db):
    class OneReply:
        def __init__(self, text):
            self.text = text

        def chat(self, *a, **k):
            return self.text

    r = trend_report(db, 2010, 2019, llm=OneReply("2010~2019년에는 사랑·설렘이 77.7%로 가장 많았다."))
    assert r["style"] == "template" and r["llm_rejected"] == ["77.7"] and r["check"]["verified"]
    f = build_facts(db, 2010, 2019)
    ok = OneReply(f"{f['year_from']}~{f['year_to']}년 차트에서는 '{f['top_group']}'이 {f['top_share']}%로 가장 많았다.")
    r2 = trend_report(db, 2010, 2019, llm=ok)
    assert r2["style"] == "llm" and r2["llm_rejected"] is None
    # 창 함수 결과: 연도마다 순위 1~3, 전년 비중(LAG)은 첫해만 비어 있다
    assert all(1 <= x["rnk"] <= 3 for x in r["by_year"])
    assert all(x["prev_share"] is None for x in r["by_year"] if x["year"] == 2010)
    assert len(r["valence_by_year"]) == 10


def test_graph_report_api_and_evidence(client, cards):
    assert client.get("/graph/stats").json()["nodes"]["Song"] == len(cards)
    assert len(client.get("/graph/related", params={"card_id": cards[0]["id"], "limit": 3}).json()) == 3
    assert client.get("/graph/related", params={"card_id": "zz' OR 1=1"}).status_code == 422
    assert client.get("/graph/artist", params={"name": "없는가수이름"}).status_code == 404
    r = client.get("/report/trend", params={"year_from": 2005, "year_to": 2015})
    assert r.status_code == 200 and r.json()["check"]["verified"]
    assert client.get("/report/trend", params={"year_from": 2015, "year_to": 2015}).status_code == 422
    rec = client.post("/recommend", json={"diary": DIARY}).json()
    assert "evidence" in rec["top"]
