"""곡 카드 메타데이터를 SQLite(메모리)에 넣고 SQL로 거른다.

- /songs 조회 API, MCP 도구(search_songs), /recommend의 연도 조건이 이 모듈을 쓴다.
- 2,242곡이라 시작할 때 메모리에 만든다(파일·서버 없음, 비용 0).
- 모든 조건은 바인딩 변수(?)로 넘긴다. 문자열을 SQL에 이어 붙이지 않는다.
"""
from __future__ import annotations

import sqlite3
import threading

from .emotions import group_of

SCHEMA = """
CREATE TABLE songs (
    card_id TEXT PRIMARY KEY,
    title   TEXT NOT NULL,
    artist  TEXT NOT NULL,
    year    INTEGER,
    valence INTEGER,
    energy  INTEGER,
    arc     TEXT
);
CREATE TABLE card_emotions (
    card_id TEXT NOT NULL REFERENCES songs(card_id),
    emotion TEXT NOT NULL,
    grp     TEXT
);
CREATE INDEX idx_songs_year ON songs(year);
CREATE INDEX idx_emotions_grp ON card_emotions(grp, card_id);
"""


class SongsDB:
    def __init__(self, cards: list[dict]):
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        self.conn.executescript(SCHEMA)
        songs, emos = [], []
        for c in cards:
            s = c["songs"][0]
            songs.append((c["id"], s["title"], s["artist"], s.get("year"), c.get("valence"), c.get("energy"), c["arc"]))
            emos.extend((c["id"], e, group_of(e)) for e in c["emotions"])
        self.conn.executemany("INSERT INTO songs VALUES (?,?,?,?,?,?,?)", songs)
        self.conn.executemany("INSERT INTO card_emotions VALUES (?,?,?)", emos)
        self.conn.commit()

    def _where(self, group: str | None, year_from: int | None, year_to: int | None,
               artist: str | None, valence_min: int | None, valence_max: int | None) -> tuple[str, list]:
        conds, args = [], []
        if group:
            conds.append("s.card_id IN (SELECT card_id FROM card_emotions WHERE grp = ?)")
            args.append(group)
        if year_from is not None:
            conds.append("s.year >= ?")
            args.append(year_from)
        if year_to is not None:
            conds.append("s.year <= ?")
            args.append(year_to)
        if artist:
            conds.append("s.artist LIKE ? ESCAPE '\\'")
            args.append("%" + artist.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
        if valence_min is not None:
            conds.append("s.valence >= ?")
            args.append(valence_min)
        if valence_max is not None:
            conds.append("s.valence <= ?")
            args.append(valence_max)
        return (" WHERE " + " AND ".join(conds)) if conds else "", args

    def search(self, group: str | None = None, year_from: int | None = None, year_to: int | None = None,
               artist: str | None = None, valence_min: int | None = None, valence_max: int | None = None,
               limit: int = 20) -> list[dict]:
        where, args = self._where(group, year_from, year_to, artist, valence_min, valence_max)
        sql = f"""
            SELECT s.card_id, s.title, s.artist, s.year, s.valence, s.energy, s.arc,
                   (SELECT group_concat(emotion, ',') FROM card_emotions e WHERE e.card_id = s.card_id) AS emotions
            FROM songs s{where}
            ORDER BY s.year DESC, s.title
            LIMIT ?"""
        with self.lock:
            rows = self.conn.execute(sql, [*args, max(1, min(int(limit), 100))]).fetchall()
        return [{**dict(r), "emotions": (r["emotions"] or "").split(",")} for r in rows]

    def allowed_ids(self, year_from: int | None = None, year_to: int | None = None) -> set[str] | None:
        """연도 조건에 맞는 곡 id. 조건이 없으면 None(거르지 않음)."""
        if year_from is None and year_to is None:
            return None
        where, args = self._where(None, year_from, year_to, None, None, None)
        with self.lock:
            return {r[0] for r in self.conn.execute(f"SELECT s.card_id FROM songs s{where}", args)}

    def group_counts(self) -> list[dict]:
        with self.lock:
            rows = self.conn.execute(
                "SELECT grp, COUNT(DISTINCT card_id) AS n FROM card_emotions WHERE grp IS NOT NULL "
                "GROUP BY grp ORDER BY n DESC").fetchall()
        return [dict(r) for r in rows]
