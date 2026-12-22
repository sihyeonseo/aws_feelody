"""지식그래프(kg.py, RDF)를 Neo4j로 옮기고 Cypher로 검사한다. CI의 Neo4j 컨테이너(neo4j:5-community)에서 돈다.

    NEO4J_URI=bolt://localhost:7687 NEO4J_USER=neo4j NEO4J_PASSWORD=... python scripts/kg_neo4j.py --md out.md

1. 제약 조건(노드 id 고유) → UNWIND 배치로 노드·관계 적재 (MERGE, 다시 돌려도 중복 없음)
2. 검사: 라벨별 노드 수·관계 수가 RDF 그래프(SPARQL 집계)와 같은지
3. 예시 질의 3개 (결과를 마크다운으로 남긴다)
   - 연대별로 가장 많이 나온 감정 묶음
   - 한 곡과 감정 묶음을 가장 많이 공유하는 곡 (2단계 경로) — SPARQL 결과와 같은지 비교
     MATCH를 둘로 나눈다: 한 패턴 안에서는 같은 관계를 두 번 지나지 않으므로(관계 고유성), 두 곡이 같은
     감정 단어를 공유하면 그 단어의 IN_GROUP 관계가 한 번만 쓰여 곡이 빠진다 (793곡 vs SPARQL 849곡으로 발견)
   - 감정 묶음이 가장 다양한 가수 (곡 3개 이상)
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from neo4j import GraphDatabase  # noqa: E402

from feelody_service.cards import load_song_cards  # noqa: E402
from feelody_service.config import Settings  # noqa: E402
from feelody_service.kg import SongGraph  # noqa: E402

LABELS = ["Song", "Artist", "Emotion", "EmotionGroup", "Decade"]

Q_DECADE_TOP = """
MATCH (d:Decade)<-[:IN_DECADE]-(s:Song)-[:EXPRESSES]->(:Emotion)-[:IN_GROUP]->(g:EmotionGroup)
WITH d.name AS decade, g.name AS grp, count(DISTINCT s) AS n
ORDER BY decade, n DESC
WITH decade, collect({grp: grp, n: n})[0] AS top
RETURN decade, top.grp AS grp, top.n AS n ORDER BY decade
"""

Q_RELATED = """
MATCH (a:Song {id: $id})-[:EXPRESSES]->(:Emotion)-[:IN_GROUP]->(g:EmotionGroup)
MATCH (g)<-[:IN_GROUP]-(:Emotion)<-[:EXPRESSES]-(b:Song)
WHERE b <> a
RETURN b.id AS id, b.name AS name, count(DISTINCT g) AS shared
ORDER BY shared DESC, name
"""

Q_DIVERSE = """
MATCH (ar:Artist)<-[:PERFORMED_BY]-(s:Song)-[:EXPRESSES]->(:Emotion)-[:IN_GROUP]->(g:EmotionGroup)
WITH ar, count(DISTINCT s) AS songs, count(DISTINCT g) AS groups
WHERE songs >= 3
RETURN ar.name AS artist, songs, groups ORDER BY groups DESC, songs DESC, artist LIMIT 5
"""


def load(session, rows: dict, batch: int = 2000):
    for lab in LABELS:
        session.run(f"CREATE CONSTRAINT {lab.lower()}_id IF NOT EXISTS FOR (n:{lab}) REQUIRE n.id IS UNIQUE")
    for lab in LABELS:
        items = [n["props"] for n in rows["nodes"] if n["label"] == lab]
        for i in range(0, len(items), batch):
            session.run(f"UNWIND $rows AS r MERGE (n:{lab} {{id: r.id}}) SET n += r", rows=items[i:i + batch])
    ends = {("PERFORMED_BY"): ("Song", "Artist"), "EXPRESSES": ("Song", "Emotion"),
            "IN_GROUP": ("Emotion", "EmotionGroup"), "IN_DECADE": ("Song", "Decade")}
    for typ, (src, dst) in ends.items():
        items = [{"s": r["src"], "d": r["dst"]} for r in rows["rels"] if r["type"] == typ]
        for i in range(0, len(items), batch):
            session.run(f"UNWIND $rows AS r MATCH (a:{src} {{id: r.s}}), (b:{dst} {{id: r.d}}) "
                        f"MERGE (a)-[:{typ}]->(b)", rows=items[i:i + batch])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--md", default="")
    a = ap.parse_args()
    kg = SongGraph(load_song_cards(Settings().song_cards))
    rows = kg.neo4j_rows()
    st = kg.stats()
    drv = GraphDatabase.driver(os.environ.get("NEO4J_URI", "bolt://localhost:7687"),
                               auth=(os.environ.get("NEO4J_USER", "neo4j"), os.environ["NEO4J_PASSWORD"]))
    errors, md = [], ["# Neo4j 적재·Cypher 검사", ""]
    with drv.session() as s:
        load(s, rows)
        load(s, rows)  # 두 번 적재해도 개수가 같아야 한다 (MERGE)
        md += ["| 라벨 | Neo4j | RDF(SPARQL) |", "|---|---:|---:|"]
        for lab in LABELS:
            n = s.run(f"MATCH (n:{lab}) RETURN count(n) AS n").single()["n"]
            md.append(f"| {lab} | {n} | {st['nodes'][lab]} |")
            if n != st["nodes"][lab]:
                errors.append(f"{lab}: neo4j {n} != rdf {st['nodes'][lab]}")
        rel_map = {"PERFORMED_BY": "performedBy", "EXPRESSES": "expresses", "IN_GROUP": "inGroup",
                   "IN_DECADE": "inDecade"}
        md += ["", "| 관계 | Neo4j | RDF |", "|---|---:|---:|"]
        for typ, p in rel_map.items():
            n = s.run(f"MATCH ()-[r:{typ}]->() RETURN count(r) AS n").single()["n"]
            md.append(f"| {typ} | {n} | {st['relations'][p]} |")
            if n != st["relations"][p]:
                errors.append(f"{typ}: neo4j {n} != rdf {st['relations'][p]}")
        md += ["", "## 연대별 최다 감정 묶음", "", "| 연대 | 묶음 | 곡 수 |", "|---|---|---:|"]
        md += [f"| {r['decade']} | {r['grp']} | {r['n']} |" for r in s.run(Q_DECADE_TOP)]
        sample = rows["nodes"][0]["props"]["id"] if rows["nodes"][0]["label"] == "Song" else next(
            n["props"]["id"] for n in rows["nodes"] if n["label"] == "Song")
        cid = sample.rsplit("/", 1)[-1]
        cy = [(r["id"].rsplit("/", 1)[-1], r["shared"]) for r in s.run(Q_RELATED, id=sample)]
        sp = [(x["card_id"], len(x["shared_groups"])) for x in kg.related(cid, 5000)]
        same = dict(cy) == dict(sp)
        md += ["", f"## 2단계 경로: 곡 {cid}와 감정 묶음을 공유하는 곡", "",
               f"Cypher {len(cy)}곡 / SPARQL {len(sp)}곡, 곡별 공유 묶음 수 일치: {'예' if same else '아니오'}"]
        if not same:
            errors.append("related: cypher != sparql")
        md += ["", "## 감정 묶음이 가장 다양한 가수 (곡 3개 이상)", "", "| 가수 | 곡 | 묶음 |", "|---|---:|---:|"]
        md += [f"| {r['artist']} | {r['songs']} | {r['groups']} |" for r in s.run(Q_DIVERSE)]
    drv.close()
    md += ["", f"검사 결과: {'통과' if not errors else '실패 ' + '; '.join(errors)}"]
    out = "\n".join(md) + "\n"
    print(out)
    if a.md:
        Path(a.md).write_text(out, encoding="utf-8")
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
