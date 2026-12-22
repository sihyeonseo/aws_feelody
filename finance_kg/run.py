"""KIND 수집 → 정제 → 지식그래프(RDF/SPARQL) → (선택) Neo4j 적재 · Cypher 대조 → 상장 트렌드 보고서.

    python -m finance_kg.run --out finance_kg/results            # KIND에서 받아 실행
    python -m finance_kg.run --html kind.html --out /tmp/r        # 저장한 HTML로 실행
    NEO4J_PASSWORD=... python -m finance_kg.run --neo4j bolt://localhost:7687 --out ...
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path

from .graph import RELS, CompanyGraph
from .kind import fetch, parse
from .report import build_db, trend_report

KEYWORDS = ["반도체", "2차전지", "AI", "바이오"]

CY_LABEL_COUNT = "MATCH (n:{lab}) RETURN count(n) AS n"
CY_REL_COUNT = "MATCH ()-[r:{typ}]->() RETURN count(r) AS n"
# 키워드 → 기업 → 업종 → 대분류 (MATCH를 나눠 관계 고유성 문제를 피한다)
CY_KEYWORD_SECTOR = """
MATCH (k:Keyword {name: $kw})<-[:MENTIONS]-(c:Company)
MATCH (c)-[:IN_INDUSTRY]->(:Industry)-[:IN_SECTOR]->(s:Sector)
RETURN s.name AS sector, count(DISTINCT c) AS n ORDER BY n DESC, sector
"""
# 같은 키워드를 공유하지만 업종이 다른 기업 쌍 (반도체 예시)
CY_PEERS = """
MATCH (a:Company)-[:MENTIONS]->(k:Keyword {name: $kw})
MATCH (b:Company)-[:MENTIONS]->(k)
MATCH (a)-[:IN_INDUSTRY]->(ia:Industry), (b)-[:IN_INDUSTRY]->(ib:Industry)
WHERE a.ticker < b.ticker AND ia <> ib
RETURN count(*) AS pairs
"""


def neo4j_check(cg: CompanyGraph, uri: str) -> tuple[list[str], list[str]]:
    from neo4j import GraphDatabase

    rows, st = cg.neo4j_rows(), cg.stats()
    drv = GraphDatabase.driver(uri, auth=(os.environ.get("NEO4J_USER", "neo4j"), os.environ["NEO4J_PASSWORD"]))
    md, errors = ["## Neo4j 적재 · Cypher 대조", "", "| 항목 | Neo4j | RDF |", "|---|---:|---:|"], []
    labels = sorted({n["label"] for n in rows["nodes"]})
    ends = {"LISTED_ON": ("Company", "Market"), "IN_INDUSTRY": ("Company", "Industry"),
            "IN_SECTOR": ("Industry", "Sector"), "LOCATED_IN": ("Company", "Region"), "MENTIONS": ("Company", "Keyword")}
    with drv.session() as s:
        s.run("MATCH (n) WHERE n:Company OR n:Market OR n:Industry OR n:Sector OR n:Region OR n:Keyword DETACH DELETE n")
        for lab in labels:
            s.run(f"CREATE CONSTRAINT fk_{lab.lower()}_id IF NOT EXISTS FOR (n:{lab}) REQUIRE n.id IS UNIQUE")
            items = [n["props"] for n in rows["nodes"] if n["label"] == lab]
            for i in range(0, len(items), 2000):
                s.run(f"UNWIND $rows AS r MERGE (n:{lab} {{id: r.id}}) SET n += r", rows=items[i:i + 2000])
        for typ, (a, b) in ends.items():
            items = [{"s": r["src"], "d": r["dst"]} for r in rows["rels"] if r["type"] == typ]
            for i in range(0, len(items), 2000):
                s.run(f"UNWIND $rows AS r MATCH (x:{a} {{id: r.s}}), (y:{b} {{id: r.d}}) MERGE (x)-[:{typ}]->(y)",
                      rows=items[i:i + 2000])
        for lab in labels:
            n = s.run(CY_LABEL_COUNT.format(lab=lab)).single()["n"]
            md.append(f"| {lab} | {n} | {st['nodes'][lab]} |")
            if n != st["nodes"][lab]:
                errors.append(f"{lab} {n} != {st['nodes'][lab]}")
        for p, typ in RELS.items():
            n = s.run(CY_REL_COUNT.format(typ=typ)).single()["n"]
            md.append(f"| {typ} | {n} | {st['relations'][p]} |")
            if n != st["relations"][p]:
                errors.append(f"{typ} {n} != {st['relations'][p]}")
        for kw in KEYWORDS:
            cy = {r["sector"]: r["n"] for r in s.run(CY_KEYWORD_SECTOR, kw=kw)}
            sp: dict[str, int] = {}
            for r in cg.keyword_profile(kw):
                sp[r["sector"]] = sp.get(r["sector"], 0) + r["companies"]
            if cy != sp:
                errors.append(f"keyword {kw}: cypher {cy} != sparql {sp}")
        pairs = s.run(CY_PEERS, kw="반도체").single()["pairs"]
    drv.close()
    md += ["", f"'반도체' 키워드를 공유하지만 업종이 다른 기업 쌍: {pairs}쌍 (업종 분류만으로는 보이지 않는 연결)",
           "", f"대조 결과: {'통과' if not errors else '실패 ' + '; '.join(errors)}"]
    return md, errors


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--html", default="")
    ap.add_argument("--out", required=True)
    ap.add_argument("--neo4j", default="")
    ap.add_argument("--year-from", type=int, default=0)
    ap.add_argument("--year-to", type=int, default=0)
    a = ap.parse_args(argv)
    html = Path(a.html).read_text(encoding="utf-8") if a.html else fetch()
    companies, clean = parse(html)
    cg = CompanyGraph(companies)
    st = cg.stats()
    con = build_db(companies)
    last = max(int(c.listed[:4]) for c in companies)
    y1 = a.year_to or last
    y0 = a.year_from or y1 - 9
    rep = trend_report(con, y0, y1)
    spac_recent = con.execute(
        "SELECT COUNT(*) FROM companies WHERE sector = '금융 · 보험' AND year BETWEEN ? AND ? "
        "AND (name LIKE '%스팩%' OR name LIKE '%기업인수목적%')",
        [rep["facts"]["mid"] + 1, y1]).fetchone()[0]
    fin_recent = con.execute("SELECT COUNT(*) FROM companies WHERE sector = '금융 · 보험' AND year BETWEEN ? AND ?",
                             [rep["facts"]["mid"] + 1, y1]).fetchone()[0]
    profiles = {kw: cg.keyword_profile(kw)[:5] for kw in KEYWORDS}
    md = [f"# 상장기업 지식그래프 · 상장 트렌드 보고서 (KIND {date.today().isoformat()} 수집)", "",
          f"정제: {clean['rows']}행 → {clean['kept']}개 기업 (버린 행: {clean['dropped']})", "",
          "## 지식그래프", "", "| 노드 | 수 |", "|---|---:|"]
    md += [f"| {k} | {v} |" for k, v in sorted(st["nodes"].items())]
    md += ["", "| 관계 | 수 |", "|---|---:|"] + [f"| {RELS[k]} | {v} |" for k, v in st["relations"].items()]
    md += ["", f"트리플 {st['triples']:,}개", "", "### 여러 업종에 걸친 제품 키워드 (SPARQL)", "",
           "| 키워드 | 업종 수 | 기업 수 |", "|---|---:|---:|"]
    md += [f"| {r['keyword']} | {r['industries']} | {r['companies']} |" for r in cg.cross_industry_keywords()]
    md += ["", "### 키워드별 대분류 · 시장 상위 (SPARQL)", ""]
    for kw, rows in profiles.items():
        md.append(f"- {kw}: " + ", ".join(f"{r['sector']}/{r['market']} {r['companies']}곳" for r in rows))
    md += ["", f"## 상장 트렌드 보고서 ({y0}~{y1}년, 템플릿 문장 · 수치 검증)", "", "> " + rep["text"], "",
           f"수치 검증: {rep['check']['numbers_checked']}개 숫자 확인, "
           f"{'모두 사실 목록과 일치' if rep['check']['verified'] else '불일치 ' + str(rep['check']['unverified'])}", "",
           f"참고: 후반 '금융 · 보험' 신규 상장 {fin_recent}곳 중 {spac_recent}곳이 스팩(기업인수목적회사)입니다.", "",
           "| 연도 | 상장 | 전년 | 3년 이동 평균 |", "|---:|---:|---:|---:|"]
    md += [f"| {r['year']} | {r['n']} | {r['prev_n'] if r['prev_n'] is not None else '-'} | {r['ma3']} |"
           for r in rep["yearly"]]
    errors: list[str] = []
    if a.neo4j:
        nmd, errors = neo4j_check(cg, a.neo4j)
        md += [""] + nmd
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    (out / "summary.json").write_text(json.dumps({"clean": clean, "graph": st, "report": rep,
                                                  "spac_recent": spac_recent, "fin_recent": fin_recent,
                                                  "keyword_profiles": profiles}, ensure_ascii=False, indent=1),
                                      encoding="utf-8")
    print("\n".join(md))
    return 1 if errors or not rep["check"]["verified"] else 0


if __name__ == "__main__":
    sys.exit(main())
