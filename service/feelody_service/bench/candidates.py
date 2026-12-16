"""모델 후보 목록. 저장소 이름과 파일 패턴만 적고, 라이선스는 내려받을 때 Hugging Face 모델 카드에서 읽어 기록한다.

선택 규칙 (결과를 보기 전에 정함):
  1) 스키마 제약 모드에서 동작 확인용 문장 JSON 성공률 100%
  2) analyze 한 번의 p90 지연이 CPU 2개(스레드 2)에서 15초 이하 (요청 전체 30초 목표의 절반)
     ※ 처음에는 4 vCPU 기준이었으나, 배포 대상인 Lambda 3,008MB는 약 1.7 vCPU라서
       측정을 한 번도 돌리기 전에 CPU 2개 기준으로 바꿨다.
  3) 1)·2)를 만족하는 모델 중 매개변수가 가장 큰 모델 (같으면 더 빠른 모델)
  상업적 이용이 막힌 라이선스(예: 비상업 전용)는 후보에서 뺀다.
"""

KOE5 = {"repo": "nlpai-lab/KoE5", "revision": "4123c07264e930bdbc8ca651cc27201278f60099"}

LLM_CANDIDATES = [
    {"key": "qwen3-1.7b", "params_b": 1.7, "repos": ["unsloth/Qwen3-1.7B-GGUF", "bartowski/Qwen_Qwen3-1.7B-GGUF"],
     "pattern": "Q4_K_M", "no_think": True, "origin": "Qwen/Qwen3-1.7B"},
    {"key": "kanana-1.5-2.1b", "params_b": 2.1, "repos": [
        "mradermacher/kanana-1.5-2.1b-instruct-2505-GGUF", "QuantFactory/kanana-1.5-2.1b-instruct-2505-GGUF"],
     "search": "kanana-1.5-2.1b-instruct", "pattern": "Q4_K_M", "no_think": False,
     "origin": "kakaocorp/kanana-1.5-2.1b-instruct-2505"},
    {"key": "gemma-3-1b", "params_b": 1.0, "repos": ["ggml-org/gemma-3-1b-it-GGUF", "unsloth/gemma-3-1b-it-GGUF",
                                                      "bartowski/google_gemma-3-1b-it-GGUF"],
     "pattern": "Q4_K_M", "no_think": False, "origin": "google/gemma-3-1b-it"},
    {"key": "qwen3-4b-2507", "params_b": 4.0, "repos": ["unsloth/Qwen3-4B-Instruct-2507-GGUF",
                                                         "bartowski/Qwen_Qwen3-4B-Instruct-2507-GGUF"],
     "pattern": "Q4_K_M", "no_think": False, "origin": "Qwen/Qwen3-4B-Instruct-2507"},
]

# 상업적 이용이 막혀 처음부터 뺀 모델 (README에 이유를 적는다)
EXCLUDED = {"LGAI-EXAONE/EXAONE-4.0-1.2B": "EXAONE AI Model License (비상업 연구용)"}

RERANKER_CANDIDATES = [{"key": "kure-reranker-nano", "repo": "nlpai-lab/KURE-Reranker-nano"}]


def by_key(key: str) -> dict:
    for c in LLM_CANDIDATES:
        if c["key"] == key:
            return c
    raise KeyError(key)
