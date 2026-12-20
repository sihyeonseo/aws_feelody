"""Feelody MCP 서버: AI 에이전트(Claude Desktop 등)가 Feelody를 도구로 쓰게 한다.

도구 4개 (모두 배포된 Feelody HTTP API를 부른다. 이 서버는 모델을 들고 있지 않다)
- recommend_song(diary, year_from, year_to): 일기 → 감정 카드 → 하이브리드 검색 → 추천 3곡 (LangGraph 파이프라인)
- search_songs(emotion_group, year_from, year_to, artist, limit): 조건 검색 (서버에서 SQLite)
- list_emotion_groups(): 감정 묶음 11개와 곡 수
- health(): 서버 상태·메모리·모델 불러오기 여부

실행 (stdio):
    pip install "mcp>=1.10"
    FEELODY_API_URL=https://<Function URL> python mcp/feelody_mcp.py
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request

API = os.environ.get("FEELODY_API_URL", "http://localhost:8080").rstrip("/")
TIMEOUT = float(os.environ.get("FEELODY_API_TIMEOUT", "180"))  # Lambda 첫 요청은 모델 불러오기로 40~90초


def _call(method: str, path: str, params: dict | None = None, body: dict | None = None) -> object:
    q = {k: v for k, v in (params or {}).items() if v not in (None, "")}
    url = f"{API}{path}" + (f"?{urllib.parse.urlencode(q)}" if q else "")
    data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:  # noqa: S310 - 주소는 설정한 Feelody API뿐
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return {"error": e.code, "detail": json.loads(e.read().decode() or "{}").get("detail")}


def recommend_song(diary: str, year_from: int | None = None, year_to: int | None = None) -> dict:
    """일기(10~2,000자)에 어울리는 노래 3곡과 이유. year_from/year_to로 곡 발표 연도를 제한할 수 있다."""
    out = _call("POST", "/recommend", body={"diary": diary, "year_from": year_from, "year_to": year_to})
    if isinstance(out, dict) and "top" in out:
        songs = [out["top"], *out["others"]]
        return {"songs": [{k: s[k] for k in ("title", "artist", "year", "emotions", "reason")} for s in songs],
                "diary_emotions": (out.get("diary_card") or {}).get("emotions"),
                "timings_ms": out.get("timings_ms")}
    return out  # 오류 그대로


def search_songs(emotion_group: str | None = None, year_from: int | None = None, year_to: int | None = None,
                 artist: str | None = None, limit: int = 10) -> dict:
    """감정 묶음·연도·가수로 곡을 찾는다. emotion_group은 list_emotion_groups()의 이름 중 하나."""
    out = _call("GET", "/songs", params={"group": emotion_group, "year_from": year_from, "year_to": year_to,
                                         "artist": artist, "limit": limit})
    return {"songs": out} if isinstance(out, list) else out


def list_emotion_groups() -> dict:
    """감정 묶음 11개, 묶음별 곡 수, 예시 감정 단어."""
    out = _call("GET", "/emotion-groups")
    return {"groups": out} if isinstance(out, list) else out


def health() -> dict:
    """서버 상태: 모델을 불러왔는지(첫 요청이 느린지), 메모리 사용량."""
    return _call("GET", "/health")


TOOLS = [recommend_song, search_songs, list_emotion_groups, health]


def main() -> None:
    from mcp.server.fastmcp import FastMCP

    server = FastMCP("feelody")
    for fn in TOOLS:
        server.tool()(fn)
    server.run()


if __name__ == "__main__":
    main()
