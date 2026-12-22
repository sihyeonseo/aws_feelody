"""상장 트렌드 정형 보고서: SQLite 집계(CTE · 창 함수) → 사실 목록 → 문장 → 문장 속 숫자 검증.

주의: KIND 목록은 '지금 상장되어 있는' 기업만 담는다(상장폐지 기업 없음). 그래서 연도별 수는
'그해 상장해 지금까지 남아 있는 기업 수'이고, 오래된 해일수록 적게 잡힌다(생존 편향). 보고서 문장에 이 점을 적는다.
"""
from __future__ import annotations

import re
import sqlite3

from .kind import Company

SCHEMA = """
CREATE TABLE companies (ticker TEXT PRIMARY KEY, name TEXT, market TEXT, industry TEXT, sector TEXT, region TEXT,
                        listed TEXT, year INTEGER, fiscal_month INTEGER);
CREATE TABLE company_keywords (ticker TEXT REFERENCES companies(ticker), keyword TEXT);
CREATE INDEX idx_year ON companies(year);
CREATE INDEX idx_kw ON company_keywords(keyword, ticker);
"""

YEARLY_SQL = """
WITH y AS (SELECT year, COUNT(*) AS n FROM companies WHERE year BETWEEN ? AND ? GROUP BY year)
SELECT year, n,
       LAG(n) OVER (ORDER BY year) AS prev_n,
       ROUND(AVG(n) OVER (ORDER BY year ROWS BETWEEN 2 PRECEDING AND CURRENT ROW), 1) AS ma3
FROM y ORDER BY year
"""

SECTOR_RANK_SQL = """
WITH s AS (
  SELECT year, sector, COUNT(*) AS n FROM companies WHERE year BETWEEN ? AND ? GROUP BY year, sector
)
SELECT year, sector, n,
       ROUND(1.0 * n / SUM(n) OVER (PARTITION BY year), 4) AS share,
       RANK() OVER (PARTITION BY year ORDER BY n DESC) AS rnk
FROM s ORDER BY year, rnk, sector
"""

SHARE_SQL = """
SELECT {col} AS k, COUNT(*) AS n FROM companies WHERE year BETWEEN ? AND ? GROUP BY {col}
"""

KEYWORD_SQL = """
SELECT k.keyword AS k, COUNT(DISTINCT c.ticker) AS n
FROM companies c JOIN company_keywords k ON k.ticker = c.ticker
WHERE c.year BETWEEN ? AND ? GROUP BY k.keyword
"""

_NUM = re.compile(r"[+-]?\d+(?:\.\d+)?")


def build_db(companies: list[Company]) -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    con.executemany("INSERT INTO companies VALUES (?,?,?,?,?,?,?,?,?)",
                    [(c.ticker, c.name, c.market, c.industry, c.sector, c.region, c.listed, int(c.listed[:4]),
                      c.fiscal_month) for c in companies])
    con.executemany("INSERT INTO company_keywords VALUES (?,?)",
                    [(c.ticker, k) for c in companies for k in c.keywords])
    con.commit()
    return con


def _shares(con, sql: str, a: int, b: int) -> tuple[dict, int]:
    rows = con.execute(sql, [a, b]).fetchall()
    total = con.execute("SELECT COUNT(*) FROM companies WHERE year BETWEEN ? AND ?", [a, b]).fetchone()[0]
    return {r["k"]: r["n"] / total for r in rows} if total else {}, total


def _p(x: float) -> str:
    return f"{x * 100:.1f}"


def build_facts(con: sqlite3.Connection, year_from: int, year_to: int, min_keyword: int = 5) -> dict:
    if year_to - year_from < 3:
        raise ValueError("기간은 4년 이상이어야 합니다.")
    mid = (year_from + year_to) // 2
    sec_a, na = _shares(con, SHARE_SQL.format(col="sector"), year_from, mid)
    sec_b, nb = _shares(con, SHARE_SQL.format(col="sector"), mid + 1, year_to)
    if not na or not nb:
        raise ValueError("전반 · 후반 중 상장 기업이 없는 구간이 있습니다.")
    mk_all, n_all = _shares(con, SHARE_SQL.format(col="market"), year_from, year_to)
    kw_a, _ = _shares(con, KEYWORD_SQL, year_from, mid)
    kw_b, _ = _shares(con, KEYWORD_SQL, mid + 1, year_to)
    kw_cnt = {r["k"]: r["n"] for r in con.execute(KEYWORD_SQL, [year_from, year_to])}
    kw_ok = [k for k, v in kw_cnt.items() if v >= min_keyword]
    sec_change = {k: sec_b.get(k, 0) - sec_a.get(k, 0) for k in set(sec_a) | set(sec_b)}
    kw_change = {k: kw_b.get(k, 0) - kw_a.get(k, 0) for k in kw_ok}
    yearly = [dict(r) for r in con.execute(YEARLY_SQL, [year_from, year_to])]
    peak = max(yearly, key=lambda r: (r["n"], -r["year"]))
    up_s = max(sec_change, key=lambda k: (sec_change[k], k))
    top_m = max(mk_all, key=lambda k: (mk_all[k], k))
    up_k = max(kw_change, key=lambda k: (kw_change[k], k)) if kw_change else None
    f = {"year_from": year_from, "year_to": year_to, "mid": mid, "companies": n_all, "first_n": na, "second_n": nb,
         "top_market": top_m, "top_market_share": _p(mk_all[top_m]),
         "peak_year": peak["year"], "peak_n": peak["n"],
         "up_sector": up_s, "up_sector_a": _p(sec_a.get(up_s, 0)), "up_sector_b": _p(sec_b.get(up_s, 0)),
         "up_sector_pp": f"{sec_change[up_s] * 100:+.1f}"}
    if up_k:
        f.update({"up_keyword": up_k, "up_keyword_a": _p(kw_a.get(up_k, 0)), "up_keyword_b": _p(kw_b.get(up_k, 0)),
                  "up_keyword_n": kw_cnt[up_k]})
    return f


def template_text(f: dict) -> str:
    s = (f"{f['year_from']}~{f['year_to']}년에 상장해 현재 상장 중인 기업은 {f['companies']}곳이며, "
         f"{f['top_market']} 시장이 {f['top_market_share']}%를 차지한다. 상장 수가 가장 많았던 해는 "
         f"{f['peak_year']}년({f['peak_n']}곳)이다. 전반({f['year_from']}~{f['mid']}년) 대비 후반"
         f"({f['mid'] + 1}~{f['year_to']}년)에 비중이 가장 크게 늘어난 산업은 '{f['up_sector']}'"
         f"({f['up_sector_a']}% → {f['up_sector_b']}%, {f['up_sector_pp']}%p)이다.")
    if "up_keyword" in f:
        s += (f" 주요 제품 키워드 중에서는 '{f['up_keyword']}' 언급 비중이 {f['up_keyword_a']}%에서 "
              f"{f['up_keyword_b']}%로 가장 크게 늘었다({f['up_keyword_n']}곳).")
    s += " 상장폐지 기업은 목록에 없어 앞선 해일수록 적게 잡힌다."
    return s


def allowed_numbers(f: dict) -> set[str]:
    nums = set()
    for v in f.values():
        for m in _NUM.findall(str(v)):
            nums.update({m, m.lstrip("+")})
    nums.add(str(f["mid"] + 1))
    return nums


def verify(text: str, f: dict) -> dict:
    ok = allowed_numbers(f)
    found = _NUM.findall(text.replace("~", " ~ "))
    bad = [n for n in found if n not in ok and n.lstrip("+") not in ok]
    return {"verified": not bad, "numbers_checked": len(found), "unverified": bad}


def trend_report(con: sqlite3.Connection, year_from: int, year_to: int) -> dict:
    f = build_facts(con, year_from, year_to)
    text = template_text(f)
    return {"facts": f, "text": text, "check": verify(text, f),
            "yearly": [dict(r) for r in con.execute(YEARLY_SQL, [year_from, year_to])],
            "sector_top3": [dict(r) for r in con.execute(SECTOR_RANK_SQL, [year_from, year_to]) if r["rnk"] <= 3]}
