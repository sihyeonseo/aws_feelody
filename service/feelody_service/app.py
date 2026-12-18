"""FastAPI 앱. 어디서나 uvicorn으로 실행한다.

- 로컬·Hugging Face Spaces: uvicorn이 8080 포트에서 바로 받는다.
- AWS Lambda: Lambda Web Adapter가 Function URL 요청을 같은 8080 포트로 넘긴다(코드 차이 없음).

개인정보: 일기 원문은 저장하지도, 로그에 남기지도 않는다. 로그에는 글자 수와 노드별 시간만 남는다.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from collections import defaultdict, deque
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse

from . import __version__
from .config import Settings
from .graph import Recommender, load_components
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
        return app.state.recommender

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
        out = get_recommender().recommend(diary)
        songs = [Song(card_id=r["card_id"], title=r["title"], artist=r["artist"], year=r.get("year"),
                      emotions=r["emotions"], arc=r["arc"], score=round(r["rerank_score"], 6), reason=r["reason"])
                 for r in out["results"]]
        # 원문 없이 메타데이터만 기록한다.
        log.info(json.dumps({"rid": rid, "chars": len(diary), "fallback": out["fallback"],
                             "attempts": out["attempts"], "events": out["events"], "timings_ms": out["timings_ms"]},
                            ensure_ascii=False))
        return RecommendResponse(top=songs[0], others=songs[1:], diary_card=out["card"],
                                 fallback_raw_search=out["fallback"], timings_ms=out["timings_ms"],
                                 models=out["models"])

    return app


app = create_app()

