"""정형 보고서 자동화: 기간을 받아 차트 곡의 감정 트렌드 보고서를 만들고, 문장 속 숫자를 원자료와 대조한다.

흐름 (GET /report/trend)
1. SQL 집계 (songs_db의 SQLite): 연도 × 감정 묶음 곡 수, 연도별 비중, 묶음 안 순위(RANK),
   전년 대비(LAG), 밝기(valence) 3년 이동 평균(AVG OVER ROWS) — 창 함수와 CTE
2. 표에서 사실(facts)을 뽑는다: 최다 묶음, 전반 → 후반 비중 변화가 가장 큰 묶음, 밝기 변화
3. 문장 생성: 템플릿(기본) 또는 LLM(style=llm, 사실 목록만 주고 다듬게 함)
4. 수치 검증: 문장에 나온 숫자가 모두 facts에 있는 값인지 확인한다.
   LLM 문장이 검증을 통과하지 못하면 내보내지 않고 템플릿 문장으로 대체한다(llm_rejected).
"""
from __future__ import annotations

import re

from .songs_db import SongsDB

TREND_SQL = """
WITH tot AS (
    SELECT year, COUNT(*) AS songs, AVG(valence) AS val
    FROM songs WHERE year BETWEEN ? AND ? GROUP BY year
), per AS (
    SELECT s.year, e.grp, COUNT(DISTINCT s.card_id) AS n
    FROM songs s JOIN card_emotions e ON e.card_id = s.card_id
    WHERE e.grp IS NOT NULL AND s.year BETWEEN ? AND ?
    GROUP BY s.year, e.grp
)
SELECT p.year, p.grp, p.n, t.songs,
       1.0 * p.n / t.songs AS share,
       RANK() OVER (PARTITION BY p.year ORDER BY p.n DESC) AS rnk,
       LAG(1.0 * p.n / t.songs) OVER (PARTITION BY p.grp ORDER BY p.year) AS prev_share
FROM per p JOIN tot t ON t.year = p.year
ORDER BY p.year, rnk, p.grp
"""

VALENCE_SQL = """
SELECT year, songs, ROUND(val, 3) AS valence,
       ROUND(AVG(val) OVER (ORDER BY year ROWS BETWEEN 2 PRECEDING AND CURRENT ROW), 3) AS valence_ma3
FROM (SELECT year, COUNT(*) AS songs, AVG(valence) AS val FROM songs WHERE year BETWEEN ? AND ? GROUP BY year)
ORDER BY year
"""

PERIOD_SQL = """
SELECT e.grp, COUNT(DISTINCT s.card_id) AS n
FROM songs s JOIN card_emotions e ON e.card_id = s.card_id
WHERE e.grp IS NOT NULL AND s.year BETWEEN ? AND ?
GROUP BY e.grp
"""

COUNT_SQL = "SELECT COUNT(*) AS n, AVG(valence) AS val FROM songs WHERE year BETWEEN ? AND ?"

_NUM = re.compile(r"[+-]?\d+(?:\.\d+)?")


def _pct(x: float) -> str:
    return f"{x * 100:.1f}"


def _q(db: SongsDB, sql: str, args: list) -> list[dict]:
    with db.lock:
        return [dict(r) for r in db.conn.execute(sql, args).fetchall()]


def build_facts(db: SongsDB, year_from: int, year_to: int) -> dict:
    if year_to - year_from < 1:
        raise ValueError("기간은 2년 이상이어야 합니다.")
    mid = (year_from + year_to) // 2
    total = _q(db, COUNT_SQL, [year_from, year_to])[0]
    if not total["n"]:
        raise ValueError("해당 기간의 곡이 없습니다.")
    first = _q(db, COUNT_SQL, [year_from, mid])[0]
    second = _q(db, COUNT_SQL, [mid + 1, year_to])[0]
    if not first["n"] or not second["n"]:
        raise ValueError("전반·후반 중 곡이 없는 구간이 있습니다.")
    whole = {r["grp"]: r["n"] for r in _q(db, PERIOD_SQL, [year_from, year_to])}
    a = {r["grp"]: r["n"] / first["n"] for r in _q(db, PERIOD_SQL, [year_from, mid])}
    b = {r["grp"]: r["n"] / second["n"] for r in _q(db, PERIOD_SQL, [mid + 1, year_to])}
    groups = sorted(set(a) | set(b))
    change = {g: b.get(g, 0.0) - a.get(g, 0.0) for g in groups}
    top = max(whole, key=lambda g: (whole[g], g))
    up = max(change, key=lambda g: (change[g], g))
    down = min(change, key=lambda g: (change[g], g))
    facts = {
        "year_from": year_from, "year_to": year_to, "mid": mid, "songs": total["n"],
        "first_songs": first["n"], "second_songs": second["n"],
        "top_group": top, "top_share": _pct(whole[top] / total["n"]),
        "up_group": up, "up_a": _pct(a.get(up, 0.0)), "up_b": _pct(b.get(up, 0.0)), "up_pp": f"{change[up] * 100:+.1f}",
        "down_group": down, "down_a": _pct(a.get(down, 0.0)), "down_b": _pct(b.get(down, 0.0)),
        "down_pp": f"{change[down] * 100:+.1f}",
        "val_a": f"{first['val']:.2f}", "val_b": f"{second['val']:.2f}",
    }
    return facts


def template_text(f: dict) -> str:
    direction = "밝아졌다" if float(f["val_b"]) > float(f["val_a"]) else (
        "어두워졌다" if float(f["val_b"]) < float(f["val_a"]) else "변하지 않았다")
    return (f"{f['year_from']}~{f['year_to']}년 차트 곡 {f['songs']}곡에서 가장 많이 나타난 감정 묶음은 "
            f"'{f['top_group']}'(곡의 {f['top_share']}%)이다. 전반({f['year_from']}~{f['mid']}년) 대비 "
            f"후반({f['mid'] + 1}~{f['year_to']}년)에 가장 크게 늘어난 묶음은 '{f['up_group']}'"
            f"({f['up_a']}% → {f['up_b']}%, {f['up_pp']}%p), 가장 크게 줄어든 묶음은 '{f['down_group']}'"
            f"({f['down_a']}% → {f['down_b']}%, {f['down_pp']}%p)이다. 곡 밝기(valence, -2~2) 평균은 "
            f"{f['val_a']}에서 {f['val_b']}로 {direction}.")


def allowed_numbers(f: dict) -> set[str]:
    nums = set()
    for v in f.values():
        for m in _NUM.findall(str(v)):
            nums.add(m)
            nums.add(m.lstrip("+"))
    nums.update({str(f["mid"] + 1), "-2", "2", "2.0"})  # 기간 경계, 밝기 척도
    return nums


def verify(text: str, f: dict) -> dict:
    """문장 속 숫자가 모두 사실 목록의 값인지 확인한다 (환각 수치 차단)."""
    ok = allowed_numbers(f)
    found = _NUM.findall(text.replace("~", " ~ "))
    bad = [n for n in found if n not in ok and n.lstrip("+") not in ok]
    return {"verified": not bad, "numbers_checked": len(found), "unverified": bad}


def llm_prompt(f: dict) -> str:
    return ("다음 사실만 써서 한국어 보고서 문단(3문장 이내)을 써라. 숫자는 주어진 값을 그대로 쓰고 새 숫자를 만들지 마라.\n"
            + "\n".join(f"- {k}: {v}" for k, v in f.items()))


def trend_report(db: SongsDB, year_from: int, year_to: int, llm=None) -> dict:
    f = build_facts(db, year_from, year_to)
    table = _q(db, TREND_SQL, [year_from, year_to, year_from, year_to])
    for r in table:
        r["share"] = round(r["share"], 4)
        r["prev_share"] = None if r["prev_share"] is None else round(r["prev_share"], 4)
    valence = _q(db, VALENCE_SQL, [year_from, year_to])
    text, style, rejected = template_text(f), "template", None
    if llm is not None:
        cand = llm.chat(llm_prompt(f), json_schema=None, temperature=0.2, max_tokens=300).strip()
        check = verify(cand, f)
        if check["verified"] and cand:
            text, style = cand, "llm"
        else:
            rejected = check["unverified"] or ["empty"]
    return {"facts": f, "text": text, "style": style, "llm_rejected": rejected, "check": verify(text, f),
            "by_year": [r for r in table if r["rnk"] <= 3], "valence_by_year": valence}
