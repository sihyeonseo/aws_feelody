"""환경 변수로 바꾸는 설정. 기본값은 컨테이너 이미지 안의 경로다."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


@dataclass(frozen=True)
class Settings:
    models_dir: Path = field(default_factory=lambda: Path(_env("FEELODY_MODELS_DIR", "/opt/models")))
    song_cards: Path = field(default_factory=lambda: Path(_env(
        "FEELODY_SONG_CARDS", str(ROOT / "data/song_cards/song_cards_gemma4_public.jsonl"))))
    # analyze 노드의 GGUF 파일. 비어 있으면 models_dir/llm/ 안의 첫 .gguf
    llm_path: str = field(default_factory=lambda: _env("FEELODY_LLM_PATH", ""))
    llm_threads: int = field(default_factory=lambda: int(_env("FEELODY_LLM_THREADS", "0")))  # 0 = 자동
    # 모델을 불러오기 전에 모델 폴더 전체를 여러 스레드로 미리 읽기 (Lambda 첫 요청을 줄이려고, prefetch.py)
    prefetch: bool = field(default_factory=lambda: _env("FEELODY_PREFETCH", "1") == "1")
    prefetch_threads: int = field(default_factory=lambda: int(_env("FEELODY_PREFETCH_THREADS", "8")))
    llm_ctx: int = field(default_factory=lambda: int(_env("FEELODY_LLM_CTX", "2048")))
    # analyze에서 JSON 스키마 제약 디코딩 사용 (끄면 더 빠르지만 형식 보장이 약해짐, bench_results 참고)
    llm_json_schema: bool = field(default_factory=lambda: _env("FEELODY_LLM_JSON_SCHEMA", "1") == "1")
    # 검색 결과 자체 점검 + 질의 확장 재검색 (corrective.py)
    corrective: bool = field(default_factory=lambda: _env("FEELODY_CORRECTIVE", "1") == "1")
    corrective_threshold: float = field(default_factory=lambda: float(_env("FEELODY_CORRECTIVE_THRESHOLD", "0.4")))
    reranker: str = field(default_factory=lambda: _env("FEELODY_RERANKER", "passthrough"))  # passthrough | onnx
    explain_mode: str = field(default_factory=lambda: _env("FEELODY_EXPLAIN", "template"))  # template | llm
    fake_models: bool = field(default_factory=lambda: _env("FEELODY_FAKE_MODELS", "0") == "1")
    top_k: int = 20
    bm25_weight: float = field(default_factory=lambda: float(_env("FEELODY_BM25_WEIGHT", "0.3")))
    max_chars: int = field(default_factory=lambda: int(_env("FEELODY_MAX_CHARS", "2000")))
    min_chars: int = 10
    rate_per_minute: int = field(default_factory=lambda: int(_env("FEELODY_RATE_PER_MINUTE", "6")))
    # 컨테이너 하나가 하루(UTC)에 받는 /recommend 최대 수. 0이면 제한 없음
    daily_limit: int = field(default_factory=lambda: int(_env("FEELODY_DAILY_LIMIT", "0")))

    @property
    def index_dir(self) -> Path:
        return self.models_dir / "index"

    @property
    def koe5_dir(self) -> Path:
        return self.models_dir / "koe5-onnx"

    @property
    def reranker_dir(self) -> Path:
        return Path(_env("FEELODY_RERANKER_DIR", str(self.models_dir / "reranker")))

    def resolve_llm_path(self) -> Path:
        if self.llm_path:
            return Path(self.llm_path)
        found = sorted((self.models_dir / "llm").glob("*.gguf"))
        if not found:
            raise FileNotFoundError(f"GGUF 모델이 없습니다: {self.models_dir / 'llm'}")
        return found[0]
