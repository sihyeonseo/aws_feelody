"""FastAPI 앱. 어디서나 uvicorn으로 실행한다.

- 로컬·Hugging Face Spaces: uvicorn이 8080 포트에서 바로 받는다.
- AWS Lambda: Lambda Web Adapter가 Function URL 요청을 같은 8080 포트로 넘긴다(코드 차이 없음).

개인정보: 일기 원문은 저장하지도, 로그에 남기지도 않는다. 로그에는 글자 수와 노드별 시간만 남는다.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from collections import defaultdict, deque
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse

from . import __version__
from .config import Settings
from .emotions import GROUPS
from .graph import Recommender, load_components
from .kg import evidence_paths
from .schemas import RecommendRequest, RecommendResponse, Song


def memory_mb() -> dict:
    """/proc에서 읽은 메모리(MB). Lambda처럼 로그 보기가 어려운 곳에서 메모리 부족을 확인하려고 둔다.
    rss_anon은 프로세스가 직접 잡은 메모리, rss_file은 mmap한 모델 파일 중 지금 메모리에 올라온 부분이다."""
    out: dict = {}
    for path, keys in (("/proc/self/status", ("VmRSS", "VmHWM", "RssAnon", "RssFile")),
                       ("/proc/meminfo", ("MemTotal", "MemAvailable", "Cached"))):
        try:
            for line in Path(path).read_text().splitlines():
                k, _, v = line.partition(":")
                if k in keys:
                    out[k] = int(v.split()[0]) // 1024
        except OSError:
            pass
    return out

def emit_metrics(out: dict, cold_load_ms: float | None) -> None:
    """CloudWatch Embedded Metric Format(EMF) 한 줄을 출력한다. Lambda가 로그에서 지표를 만든다(PutMetricData 호출 없음).
    사용자 지정 지표 7개(상시 무료 10개 안). 일기 원문은 넣지 않는다. Lambda 밖에서는 FEELODY_EMF=1일 때만 출력한다."""
    if not (os.environ.get("AWS_LAMBDA_FUNCTION_NAME") or os.environ.get("FEELODY_EMF") == "1"):
        return
    t = out["timings_ms"]
    values = {"TotalMs": t.get("total", 0.0), "AnalyzeMs": t.get("analyze", 0.0), "RetrieveMs": t.get("retrieve", 0.0),
              "Fallback": int(out["fallback"]), "AnalyzeRetry": max(0, out["attempts"] - 1),
              "CorrectiveRewrite": int(bool((out.get("grade") or {}).get("rewritten")))}
    if cold_load_ms is not None:
        values["ColdLoadMs"] = round(cold_load_ms, 1)
    units = {k: ("Milliseconds" if k.endswith("Ms") else "Count") for k in values}
    print(json.dumps({"_aws": {"Timestamp": int(time.time() * 1000), "CloudWatchMetrics": [{
        "Namespace": "Feelody", "Dimensions": [["Service"]],
        "Metrics": [{"Name": k, "Unit": u} for k, u in units.items()]}]}, "Service": "feelody", **values}), flush=True)


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("feelody.api")
STATIC = Path(__file__).parent / "static"
MAX_BODY_BYTES = 32_000


class RateLimiter:
    """요청 제한(컨테이너 메모리 안에서만): IP별 1분 창 + 컨테이너 하나의 하루 총량.

    전체 상한은 Lambda 예약 동시성(2)과 CloudWatch 경보로 막는다(infra/template.yaml).
    """

    def __init__(self, per_minute: int, per_day: int = 0):
        self.per_minute, self.per_day = per_minute, per_day
        self.hits: dict[str, deque] = defaultdict(deque)
        self.day: tuple[int, int] = (0, 0)  # (UTC 날짜 번호, 오늘 받은 요청 수)
        self.lock = threading.Lock()

    def allow_daily(self) -> bool:
        if self.per_day <= 0:
            return True
        today = int(time.time() // 86400)
        with self.lock:
            d, n = self.day
            n = n if d == today else 0
            if n >= self.per_day:
                return False
            self.day = (today, n + 1)
            return True

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self.lock:
            q = self.hits[key]
            while q and now - q[0] > 60:
                q.popleft()
            if len(q) >= self.per_minute:
                return False
            q.append(now)
            if len(self.hits) > 10_000:  # 메모리 보호
                self.hits.clear()
            return True


def client_ip(request: Request) -> str:
    """Function URL·Spaces 프록시는 실제 IP를 X-Forwarded-For 맨 뒤에 붙인다(앞쪽은 클라이언트가 조작할 수 있음)."""
    xff = request.headers.get("x-forwarded-for", "")
    if xff.strip():
        return xff.split(",")[-1].strip()
    return request.client.host if request.client else "unknown"


def create_app(settings: Settings | None = None, recommender: Recommender | None = None) -> FastAPI:
    s = settings or Settings()
    app = FastAPI(title="Feelody", version=__version__, docs_url=None, redoc_url=None)
    app.state.settings = s
    app.state.recommender = recommender
    app.state.limiter = RateLimiter(s.rate_per_minute, s.daily_limit)
    load_lock = threading.Lock()

    def get_recommender() -> Recommender:
        if app.state.recommender is None:
            with load_lock:
                if app.state.recommender is None:
                    t = time.perf_counter()
                    app.state.recommender = Recommender(load_components(s))
                    app.state.load_s = round(time.perf_counter() - t, 2)
                    app.state.cold_load_pending = True
        return app.state.recommender

    def get_songs_db():
        # /songs는 모델을 불러오지 않는다(곡 카드 파일만 읽어 SQLite에 넣음, 1초 미만)
        if getattr(app.state, "songs_db", None) is None:
            from .cards import load_song_cards
            from .songs_db import SongsDB
            app.state.songs_db = SongsDB(load_song_cards(s.song_cards))
        return app.state.songs_db

    def get_song_graph():
        # 지식그래프(rdflib, 약 3만 트리플)도 모델 없이 곡 카드만으로 만든다
        if getattr(app.state, "song_graph", None) is None:
            from .cards import load_song_cards
            from .kg import SongGraph
            app.state.song_graph = SongGraph(load_song_cards(s.song_cards))
        return app.state.song_graph

    app.state.get_recommender = get_recommender

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, __: RequestValidationError):
        # 기본 422 응답은 입력값을 그대로 돌려주므로, 일기가 응답·로그에 섞이지 않게 바꾼다.
        return JSONResponse(status_code=422, content={"detail": "요청 형식이 올바르지 않습니다. {\"diary\": \"...\"}"})

    @app.get("/health")
    def health():
        return {"status": "ok", "version": __version__, "models_loaded": app.state.recommender is not None,
                "fake_models": s.fake_models, "memory_mb": memory_mb(),
                "load": getattr(getattr(app.state.recommender, "c", None), "load_info", None)}

    @app.get("/emotion-groups")
    def emotion_groups():
        """감정 묶음 11개와 묶음별 곡 수."""
        counts = {r["grp"]: r["n"] for r in get_songs_db().group_counts()}
        return [{"group": g, "songs": counts.get(g, 0), "examples": ws[:5]} for g, ws in GROUPS.items()]

    @app.get("/songs")
    def songs(group: str | None = Query(default=None, max_length=20),
              year_from: int | None = Query(default=None, ge=1900, le=2100),
              year_to: int | None = Query(default=None, ge=1900, le=2100),
              artist: str | None = Query(default=None, max_length=50),
              limit: int = Query(default=20, ge=1, le=50)):
        """조건으로 곡을 찾는다 (SQLite, 바인딩 변수). MCP 도구 search_songs가 이 API를 부른다."""
        if group is not None and group not in GROUPS:
            raise HTTPException(422, f"group은 다음 중 하나: {', '.join(GROUPS)}")
        return get_songs_db().search(group=group, year_from=year_from, year_to=year_to, artist=artist, limit=limit)

    @app.get("/graph/stats")
    def graph_stats():
        """지식그래프 크기: 클래스별 노드 수, 관계별 간선 수, 트리플 수 (SPARQL 집계)."""
        return get_song_graph().stats()

    @app.get("/graph/related")
    def graph_related(card_id: str = Query(min_length=8, max_length=32, pattern=r"^[0-9a-f]+$"),
                      limit: int = Query(default=10, ge=1, le=30)):
        """감정 묶음을 많이 공유하는 곡 (곡 → 감정 단어 → 묶음 ← 감정 단어 ← 다른 곡, SPARQL 2단계 경로)."""
        try:
            return get_song_graph().related(card_id, limit)
        except KeyError:
            raise HTTPException(404, "없는 곡입니다.") from None

    @app.get("/graph/artist")
    def graph_artist(name: str = Query(min_length=1, max_length=50)):
        """가수의 감정 묶음 분포 (SPARQL)."""
        try:
            return get_song_graph().artist_profile(name)
        except KeyError:
            raise HTTPException(404, "없는 가수입니다. 이름을 정확히 입력해 주세요.") from None

    @app.get("/report/trend")
    def report_trend(year_from: int = Query(default=2000, ge=2000, le=2025),
                     year_to: int = Query(default=2025, ge=2000, le=2025),
                     style: str = Query(default="template", pattern="^(template|llm)$")):
        """기간별 감정 트렌드 보고서: SQL 창 함수 집계 → 문장 생성 → 문장 속 숫자 검증 (report.py)."""
        from .report import trend_report
        llm = get_recommender().c.llm if style == "llm" else None
        try:
            return trend_report(get_songs_db(), year_from, year_to, llm=llm)
        except ValueError as e:
            raise HTTPException(422, str(e)) from None

    @app.get("/", response_class=HTMLResponse)
    def index():
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        return html.replace("{{MAX_CHARS}}", str(s.max_chars))

    @app.post("/recommend", response_model=RecommendResponse)
    def recommend(req: RecommendRequest, request: Request):
        rid = uuid.uuid4().hex[:12]
        if int(request.headers.get("content-length") or 0) > MAX_BODY_BYTES:
            raise HTTPException(413, "요청이 너무 큽니다.")
        diary = req.diary.strip()
        if len(diary) < s.min_chars:
            raise HTTPException(422, f"일기를 {s.min_chars}자 이상 써 주세요.")
        if len(diary) > s.max_chars:
            raise HTTPException(413, f"일기는 {s.max_chars}자까지 입력할 수 있습니다.")
        if not app.state.limiter.allow(client_ip(request)):
            raise HTTPException(429, "요청이 너무 잦습니다. 1분 뒤에 다시 시도해 주세요.")
        if not app.state.limiter.allow_daily():
            raise HTTPException(429, "오늘 데모 사용량이 다 찼습니다. 내일 다시 시도해 주세요.")
        rec = get_recommender()
        cold = app.state.load_s * 1000 if getattr(app.state, "cold_load_pending", False) else None
        app.state.cold_load_pending = False
        out = rec.recommend(diary, year_from=req.year_from, year_to=req.year_to)
        if not out["results"]:
            raise HTTPException(404, "조건에 맞는 곡이 없습니다. 연도 범위를 넓혀 주세요.")
        songs = [Song(card_id=r["card_id"], title=r["title"], artist=r["artist"], year=r.get("year"),
                      emotions=r["emotions"], arc=r["arc"], score=round(r["rerank_score"], 6), reason=r["reason"],
                      evidence=evidence_paths(out["card"].emotions, r["emotions"]) if out["card"] else [])
                 for r in out["results"]]
        # 원문 없이 메타데이터만 기록한다.
        log.info(json.dumps({"rid": rid, "chars": len(diary), "fallback": out["fallback"],
                             "attempts": out["attempts"], "events": out["events"], "timings_ms": out["timings_ms"],
                             "grade": out.get("grade")}, ensure_ascii=False))
        emit_metrics(out, cold)
        return RecommendResponse(top=songs[0], others=songs[1:], diary_card=out["card"],
                                 fallback_raw_search=out["fallback"], timings_ms=out["timings_ms"],
                                 models=out["models"], retrieval_check=out.get("grade"))

    return app


app = create_app()

