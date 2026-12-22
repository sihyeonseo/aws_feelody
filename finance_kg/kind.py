"""KRX KIND 상장법인 목록 수집 · 정제 (표준 라이브러리만).

원천: https://kind.krx.co.kr/corpgeneral/corpList.do?method=download (공개, 키 없음, EUC-KR HTML 표)
정제
- 종목코드: 6자리 문자열 그대로 (영문이 섞인 신규 코드 예: 0012G0 가 있어 숫자로 바꾸지 않는다)
- 시장: 유가 → 유가증권, 코스닥, 코넥스
- 상장일: YYYY-MM-DD 검증, 결산월: '12월' → 12
- 업종 → 대분류(Sector): 업종명 규칙 (SECTOR_RULES, 한국표준산업분류 대분류를 단순화)
- 주요 제품 → 키워드: 구분자로 자르고 불용어를 뺀 2글자 이상 토큰
- 대표자명 · 홈페이지는 쓰지 않는다 (분석에 필요 없음)
"""
from __future__ import annotations

import re
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import date
from html.parser import HTMLParser

KIND_URL = "https://kind.krx.co.kr/corpgeneral/corpList.do?method=download&searchType=13"
MARKETS = {"유가": "유가증권", "코스닥": "코스닥", "코넥스": "코넥스"}

# 순서대로 처음 맞는 규칙을 쓴다
SECTOR_RULES: list[tuple[str, str]] = [
    ("금융 · 보험", r"금융|보험|신탁|투자|은행|증권"),
    ("정보통신", r"소프트웨어|정보 ?서비스|컴퓨터 프로그래밍|통신업|출판업|방송|영상|오디오|게임|포털"),
    ("제조", r"제조업|건조업|가공 및 저장"),
    ("도매 · 소매", r"도매|소매|상품 중개|판매업"),
    ("건설 · 부동산", r"건설|건물|토목|부동산|공사업"),
    ("전문 · 과학 · 기술 서비스", r"연구개발|엔지니어링|전문 서비스|광고|시장조사|경영 컨설팅|기술 서비스|디자인"),
    ("운수 · 창고", r"운송|운수|창고|항공|해운|물류"),
    ("전기 · 가스 · 에너지", r"전기업|가스|증기|발전업|에너지"),
    ("교육 · 보건 · 여가", r"교육|보건|의료업|병원|스포츠|오락|여가|숙박|음식점"),
]

STOP = set("제조 판매 서비스 개발 제품 사업 기타 관련 생산 공급 유통 임대 외 등 및 용 각종 기반 전문 분야 부문 사업부 "
           "기술 솔루션 시스템 컨설팅 운영 업무 대행 위탁 지원 가공 소재 부품 장비 설비 기기 장치 제작 산업용 모듈".split())
SYNONYMS = {"이차전지": "2차전지", "인공지능": "AI", "도소매": "도매", "자동차부품": "자동차 부품"}
_SPLIT = re.compile(r"[,·/()\[\]{}&+;:<>\"'’‘“”]|\s및\s|\s등\s?|\s")
_TOKEN = re.compile(r"^[0-9A-Za-z가-힣][0-9A-Za-z가-힣\- ]*$")


def sector_of(industry: str) -> str:
    for name, pat in SECTOR_RULES:
        if re.search(pat, industry):
            return name
    return "기타"


def keywords_of(products: str) -> list[str]:
    out = []
    for tok in _SPLIT.split(products or ""):
        tok = tok.strip().strip("-")
        tok = re.sub(r"(의|를|을|용)$", "", tok) if len(tok) > 3 else tok
        if len(tok) < 2 or tok in STOP or not _TOKEN.match(tok) or tok.isdigit():
            continue
        tok = tok.upper() if tok.isascii() else tok
        tok = SYNONYMS.get(tok, tok)
        if tok not in out:
            out.append(tok)
    return out


@dataclass
class Company:
    ticker: str
    name: str
    market: str
    industry: str
    sector: str
    region: str
    listed: str
    fiscal_month: int | None
    products: str
    keywords: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


class _Table(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            self.rows.append(self._row)
            self._row = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def parse(html: str) -> tuple[list[Company], dict]:
    """HTML 표 → Company 목록과 정제 기록(버린 행 수와 이유)."""
    t = _Table()
    t.feed(html)
    header, *rows = t.rows
    idx = {h: i for i, h in enumerate(header)}
    need = ["회사명", "시장구분", "종목코드", "업종", "주요제품", "상장일", "결산월", "지역"]
    missing = [h for h in need if h not in idx]
    if missing:
        raise ValueError(f"KIND 표 머리글이 바뀌었습니다: {missing}")
    out, dropped, seen = [], {"bad_ticker": 0, "bad_date": 0, "bad_market": 0, "duplicate": 0}, set()
    for r in rows:
        if len(r) < len(header):
            continue
        g = lambda h: r[idx[h]].strip()  # noqa: E731
        ticker = g("종목코드").zfill(6)
        if not re.fullmatch(r"[0-9A-Z]{6}", ticker):
            dropped["bad_ticker"] += 1
            continue
        if ticker in seen:
            dropped["duplicate"] += 1
            continue
        try:
            listed = date.fromisoformat(g("상장일")).isoformat()
        except ValueError:
            dropped["bad_date"] += 1
            continue
        market = MARKETS.get(g("시장구분"))
        if market is None:
            dropped["bad_market"] += 1
            continue
        fm = re.match(r"(\d{1,2})월", g("결산월"))
        industry = g("업종") or "미분류"
        seen.add(ticker)
        out.append(Company(ticker=ticker, name=g("회사명"), market=market, industry=industry,
                           sector=sector_of(industry), region=g("지역") or "미상", listed=listed,
                           fiscal_month=int(fm.group(1)) if fm else None, products=g("주요제품"),
                           keywords=keywords_of(g("주요제품"))))
    return out, {"rows": len(rows), "kept": len(out), "dropped": dropped}


def fetch(url: str = KIND_URL, timeout: int = 60) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (finance_kg research script)"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("euc-kr", errors="replace")
