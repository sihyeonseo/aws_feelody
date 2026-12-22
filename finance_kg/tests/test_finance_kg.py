"""finance_kg 테스트: 작은 가짜 KIND 표(가상의 기업)로 정제 · 그래프 · 보고서를 확인한다."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from finance_kg.graph import CompanyGraph  # noqa: E402
from finance_kg.kind import keywords_of, parse, sector_of  # noqa: E402
from finance_kg.report import build_db, build_facts, template_text, trend_report, verify  # noqa: E402

HEAD = ["회사명", "시장구분", "종목코드", "업종", "주요제품", "상장일", "결산월", "대표자명", "홈페이지", "지역"]
ROWS = [
    ["가나반도체", "코스닥", "100001", "반도체 제조업", "반도체 검사장비, AI 비전", "2018-03-02", "12월", "-", "-", "경기도"],
    ["다라전자", "유가", "100002", "전자부품 제조업", "반도체 패키징 기판", "2019-05-10", "12월", "-", "-", "충청남도"],
    ["마바소프트", "코스닥", "100003", "소프트웨어 개발 및 공급업", "AI 플랫폼, 반도체 설계 SW", "2023-07-01", "12월", "-", "-", "서울특별시"],
    ["사아제1호스팩", "코스닥", "100004", "금융 지원 서비스업", "기업인수합병", "2024-02-01", "12월", "-", "-", "서울특별시"],
    ["자차바이오", "코스닥", "100005", "의약품 제조업", "바이오 의약품, 인공지능 신약", "2024-09-09", "3월", "-", "-", "인천광역시"],
    ["카타물산", "코넥스", "100006", "기타 전문 도매업", "수출입 무역", "2020-11-11", "12월", "-", "-", "부산광역시"],
    ["잘못된날짜", "코스닥", "100007", "의약품 제조업", "의약품", "2024-13-40", "12월", "-", "-", "서울특별시"],
    ["다라전자중복", "유가", "100002", "전자부품 제조업", "기판", "2019-05-10", "12월", "-", "-", "충청남도"],
    ["영문코드", "코스닥", "0012G0", "소프트웨어 개발 및 공급업", "AI 데이터 플랫폼", "2026-12-18", "12월", "-", "-", "서울특별시"],
]


def html(rows=ROWS):
    tr = lambda cells, tag: "<tr>" + "".join(f"<{tag}>{c}</{tag}>" for c in cells) + "</tr>"  # noqa: E731
    return "<table>" + tr(HEAD, "th") + "".join(tr(r, "td") for r in rows) + "</table>"


@pytest.fixture(scope="module")
def companies():
    cos, info = parse(html())
    return cos


def test_parse_cleans_rows():
    cos, info = parse(html())
    assert info["kept"] == 7 and info["dropped"]["bad_date"] == 1 and info["dropped"]["duplicate"] == 1
    by = {c.ticker: c for c in cos}
    assert by["0012G0"].market == "코스닥" and by["100002"].market == "유가증권"
    assert by["100005"].fiscal_month == 3
    assert "대표자명" not in by["100001"].to_dict()


def test_sector_and_keywords():
    assert sector_of("반도체 제조업") == "제조"
    assert sector_of("소프트웨어 개발 및 공급업") == "정보통신"
    assert sector_of("금융 지원 서비스업") == "금융 · 보험"
    kws = keywords_of("반도체 검사장비, AI 비전, 인공지능 및 이차전지 소재")
    assert "AI" in kws and "2차전지" in kws and "소재" not in kws and kws.count("AI") == 1


def test_graph_counts_and_sparql(companies):
    cg = CompanyGraph(companies)
    st = cg.stats()
    assert st["nodes"]["Company"] == 7 and st["nodes"]["Market"] == 3
    assert st["relations"]["inIndustry"] == 7 and st["relations"]["listedOn"] == 7
    # 3곳 이상에 나온 키워드만 노드가 된다: 반도체(3), AI(4)
    assert {r["keyword"] for r in cg.cross_industry_keywords()} == set()  # 10곳 미만이라 비어 있음
    prof = cg.keyword_profile("반도체")
    assert sum(r["companies"] for r in prof) == 3
    assert cg.keyword_profile("없는키워드") == []
    rows = cg.neo4j_rows()
    ids = {n["props"]["id"] for n in rows["nodes"]}
    assert all(r["src"] in ids and r["dst"] in ids for r in rows["rels"])


def test_report_sql_and_verification(companies):
    con = build_db(companies)
    f = build_facts(con, 2017, 2026)
    assert f["companies"] == 7
    text = template_text(f)
    assert verify(text, f)["verified"]
    assert not verify(text.replace(str(f["companies"]), "999"), f)["verified"]
    r = trend_report(con, 2017, 2026)
    assert [y["year"] for y in r["yearly"]] == [2018, 2019, 2020, 2023, 2024, 2026]
    assert r["yearly"][0]["prev_n"] is None and r["yearly"][1]["prev_n"] == 1
    with pytest.raises(ValueError):
        build_facts(con, 2020, 2021)
