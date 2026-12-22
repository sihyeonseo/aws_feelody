# aws_feelody — 일기 감정 → K-pop 한 곡 추천 데모

한국어 일기를 쓰면 그 안의 감정을 읽고 어울리는 K-pop 한 곡(과 함께 들어 볼 두 곡)을 추천하는 **서비스 데모**입니다.
연구는 [sihyeonseo/feelody-recommender](https://github.com/sihyeonseo/feelody-recommender)에서 했고, 이 저장소는 그 결과를
실제로 돌아가는 서비스로 만드는 엔지니어링을 보여 줍니다.

| 보여 주려는 역량 | 이 저장소에서 |
| --- | --- |
| LangChain / LangGraph RAG | `service/feelody_service/graph.py`: analyze → retrieve → grade → rerank → explain 그래프, 검증·재시도·대체 경로, LangChain `EnsembleRetriever`(BM25 + FAISS) |
| RAG 품질 평가 | 합성 평가 세트 44문장 + `bench/rag_eval.py`: 단계별 지표(JSON 성공, 감정 적중, P@5·Hit@1·MRR@20), 조건 비교, 무작위 기준선, 짝지은 부트스트랩 95% 구간 |
| 검색 고도화 (Corrective RAG) | `corrective.py`: 검색 상위 5곡을 일기 감정 카드와 비교해 점검하고, 낮으면 확장 질의로 재검색 후 RRF로 합침 |
| AI Agent · Tool calling (MCP) | `mcp/feelody_mcp.py`: 추천·조건 검색·감정 묶음·상태 도구 4개를 MCP로 제공, CI에서 실제 MCP 클라이언트로 호출 확인 |
| 지식그래프 · 온톨로지 | `kg.py` + `ontology/feelody.ttl`: OWL 클래스·속성과 SKOS 감정 체계로 곡·가수·감정 단어·감정 묶음·연대 그래프(RDF 약 3만 트리플), SPARQL API(`/graph/*`), 추천 근거 경로. CI에서 Neo4j에 적재해 Cypher 결과를 SPARQL과 대조 |
| 금융 공개 데이터 적용 | [`finance_kg/`](finance_kg/): KRX KIND 상장기업 2,773곳 수집 · 정제 → 온톨로지 · 지식그래프(트리플 33,502개) → Neo4j 대조 → 상장 트렌드 보고서(수치 검증). GitHub Actions에서 실행 |
| 정형 보고서 자동화 | `report.py`: 기간별 감정 트렌드 보고서(`GET /report/trend`). SQL 집계 → 템플릿 또는 LLM 문장 → 문장 속 숫자를 원자료와 대조, 검증 실패한 LLM 문장은 내보내지 않음 |
| SQL | `songs_db.py`: 곡 메타데이터 SQLite, 바인딩 변수로 조건 검색(`GET /songs`), 추천에 연도 조건. 보고서 집계는 CTE · `RANK()` · `LAG()` · 이동 평균(`AVG() OVER`) |
| 운영 모니터링 | CloudWatch EMF 지표 7개(지연·대체·재시도·재검색·콜드 스타트) + 대시보드, 템플릿으로 배포 |
| 작은 모델을 CPU에서 | GGUF 소형 LLM(llama.cpp), KoE5 임베딩을 ONNX int8로 변환·검증, 유료 LLM API 없음 |
| Docker | 다단계 빌드 하나로 로컬 `docker run` · AWS Lambda · Hugging Face Spaces 모두 실행 |
| AWS 서버리스 배포 | SAM 템플릿(Lambda 컨테이너 + Function URL), 무료 범위 설계, 비용 차단 장치 |
| CI/CD | GitHub Actions: 푸시마다 테스트·템플릿 검증·컨테이너 실행 확인, 수동 배포는 OIDC(액세스 키 없음) |

## 연구 저장소와의 관계

- [feelody-recommender](https://github.com/sihyeonseo/feelody-recommender): 일기(국립국어원 NIKL 말뭉치)와 가사로 검색·재순위 방법을 비교한 연구. 데이터 준비, 평가 점수표, 실험 기록이 있습니다.
- **aws_feelody(이 저장소)**: 연구에서 만든 **가사 없는 곡 감정 카드 2,242개**(`data/song_cards/`)와 카드 형식(감정 단어·흐름·정서가·에너지·요약)을 가져와 서비스로 만듭니다. 일기 원문과 가사 원문은 이 저장소에 없습니다.
- 품질 평가(`eval/07_service_eval.ipynb`)는 연구 저장소의 점수표를 읽기만 해서, 같은 일기에서 연구의 검색 방식과 비교하도록 만들었습니다.

## 구조

```mermaid
flowchart LR
  U[브라우저<br/>한국어 데모 페이지] -->|POST /recommend| API[FastAPI<br/>입력 길이·요청 제한]
  API --> A
  subgraph G[LangGraph]
    A[analyze<br/>소형 LLM → 감정 카드 JSON] -->|JSON 검증 실패| A
    A -->|성공 / 2번 실패 시 원문| R[retrieve<br/>BM25 + KoE5 FAISS<br/>RRF 상위 20]
    R --> GR[grade<br/>상위 5곡 감정 점검]
    GR -->|낮으면 확장 질의로 1번 더| R2[재검색 + RRF 합침]
    GR --> RR[rerank<br/>교체 가능한 인터페이스]
    R2 --> RR
    RR --> E[explain<br/>템플릿 설명]
  end
  E --> API
  C[(곡 감정 카드 2,242개<br/>가사 없음)] -.-> R
  C -.-> DB[(SQLite<br/>곡 메타데이터)]
  DB -.->|연도 조건| R
  API -->|GET /songs · /report/trend| DB
  C -.-> KG[(지식그래프<br/>RDF · SPARQL)]
  API -->|GET /graph/*| KG
  M[MCP 서버<br/>에이전트 도구 4개] -->|HTTP| API
  API -.->|EMF 지표| CW[CloudWatch<br/>대시보드]
```

```mermaid
flowchart LR
  P[git push / PR] --> CI[ci: 테스트 · cfn-lint · sam validate<br/>가짜 모델 컨테이너 docker run · Lambda RIE<br/>Neo4j 적재 · Cypher 대조]
  D[deploy 수동 실행] -- OIDC --> AWS[ECR 이미지 → CloudFormation<br/>Lambda + Function URL]
  H[deploy-hf-space 수동 실행] --> HF[Hugging Face Space<br/>같은 Dockerfile]
  B[model-bench 수동 실행] --> R[service/bench_results/]
  E[rag-eval 수동 실행<br/>합성 평가 세트 44문장] --> R
```

## 노드별 모델과 고른 이유

| 노드 | 모델·방법 | 이유 |
| --- | --- | --- |
| analyze | 소형 LLM GGUF Q4_K_M (llama.cpp, CPU). 아래 비교표의 규칙으로 선택 | 일기를 곡 카드와 **같은 형식의 감정 카드**로 바꿔야 카드끼리 비교가 잘 됩니다. JSON 스키마 제약 디코딩 + pydantic 검증, 실패 시 1회 재시도, 그래도 실패하면 일기 원문으로 검색 |
| retrieve | BM25(글자 bigram) + [KoE5](https://huggingface.co/nlpai-lab/KoE5) ONNX int8 + FAISS, LangChain `EnsembleRetriever`(가중 RRF, BM25 0.3) → 상위 20곡 | KoE5는 한국어 검색용 임베딩. int8로 줄이고 빌드 때 원본(torch)과 코사인 유사도를 재서 아래 규칙으로 방식을 고릅니다 |
| rerank | 기본 `passthrough`(검색 순서 유지). `Reranker` 인터페이스로 ONNX cross-encoder를 끼울 수 있음 | 연구에서 재순위의 이득이 아직 확인되지 않아 기본은 끄고, 이미지에도 넣지 않습니다(작은 이미지 = 낮은 저장 비용). `training/distill_reranker.py`로 증류한 모델을 코드 수정 없이 끼울 수 있습니다 |
| explain | 템플릿 (기본). `FEELODY_EXPLAIN=llm`이면 1위 곡만 LLM 설명 | 가사를 지어내지 않도록 곡 카드의 감정·흐름만 씁니다. 템플릿은 지연이 거의 0 |

## 측정 결과

아래 수치는 모두 **GitHub 호스티드 러너(4 vCPU)** 에서 `model-bench` 워크플로로 잰 값입니다. 입력은 직접 쓴 **동작 확인용 문장 6개**이고 성능(추천 품질) 평가가 아닙니다.
원자료: [`service/bench_results/`](service/bench_results/). 실제 Lambda에서 잰 값은 맨 아래 "AWS Lambda 실측"에 따로 적었습니다.

### analyze 후보 LLM 비교 (CPU 2개·스레드 2, Lambda 3,008MB ≈ 1.7 vCPU에 맞춤)

선택 규칙(측정 전에 정함): JSON 스키마 모드 성공 100% → analyze p90 ≤ 15초 → 그중 가장 큰 모델. 비상업 라이선스 모델(EXAONE 4.0 1.2B)은 처음부터 뺐습니다.

| 모델 (GGUF Q4_K_M) | 파일 크기 | 원본 라이선스 | JSON 성공 (스키마 제약) | analyze p50 / p90 | JSON 성공 (제약 없음) | 생성 속도 |
|---|---:|---|---:|---:|---:|---:|
| **Qwen3-1.7B** ✅ | 1,056MB | Apache-2.0 | 6/6 | **7.6초 / 7.9초** | 6/6 | 10.9 tok/s |
| Kanana 1.5 2.1B instruct | 1,452MB | Apache-2.0 | 6/6 | 9.6초 / 15.1초 ❌ | 5/6 | 8.7 tok/s |
| Gemma 3 1B it | 769MB | Gemma Terms of Use | 6/6 | 10.2초 / 14.0초 | 6/6 | 10.7 tok/s |
| Qwen3-4B-Instruct-2507 | 2,382MB | Apache-2.0 | 6/6 | 15.7초 / 18.7초 ❌ | 6/6 | 5.7 tok/s |

→ **Qwen3-1.7B**: p90 기준을 넘은 모델 중 가장 크고(Kanana는 15.1초로 근소하게 초과), 가장 빠릅니다. 6문장은 아주 작은 표본이라 JSON 성공률 100%는 "깨지지 않음을 확인" 정도의 의미입니다.

### KoE5 임베딩 ONNX 양자화 (빌드 때 자동 검사)

306개 문장(동작 확인용 6 + 곡 카드 300)으로 원본(torch)과 코사인 유사도, 검색 상위 20곡 겹침을 잽니다. 고르는 규칙은 배포 대상에 따라 둘입니다.

- **품질 문턱 규칙 (기본, 로컬·Hugging Face Spaces)**: 측정 전에 정한 기준 평균 ≥ 0.98, 최소 ≥ 0.95를 넘는 것 중 가장 작은 방식.
- **메모리 제약 규칙 (AWS Lambda)**: 이 계정의 Lambda 메모리 상한이 3,008MB라서, 파일 크기 650MB 이하인 방식 중 원본에 가장 가까운 것. 650MB는 Lambda에서 잰 메모리로 계산한 예산입니다(아래 "AWS Lambda 실측").

| 방식 | 평균 / 최소 코사인 | 상위 20곡 겹침 | 크기 | 품질 문턱 규칙 | 메모리 제약 규칙 (≤ 650MB) |
|---|---:|---:|---:|---|---|
| ONNX fp32 | 1.000 / 1.000 | – | 재지 않음(가장 큼) | 마지막 대안 | 크기 초과 |
| int8 전체 | 0.966 / 0.949 | 0.81 | 536MB | | |
| **int8 전체, 채널별** | 0.978 / 0.950 | 0.88 | 537MB | | **✅ 사용 (Lambda)** |
| **int8, FFN 출력 층만 fp32** | 0.987 / 0.979 | 0.88 | 825MB | **✅ 사용** | 크기 초과 |

두 규칙에서 상위 20곡 겹침은 같고(0.88), 차이는 평균 코사인 0.009입니다.

처음 빌드에서는 int8 전체가 품질 문턱을 못 넘어 빌드가 멈췄고(이 검사가 의도대로 작동), 기준은 그대로 둔 채 작은 것부터 차례로 시도하도록 바꿨습니다. 동적 양자화 결과는 실행마다 조금 달라서(채널별 평균이 첫 빌드 0.970, 두 번째 0.978) 매 빌드마다 다시 고르고, 어느 규칙으로 무엇을 골랐는지와 모든 방식의 측정값을 `koe5-onnx/check.json`에 남깁니다.

### 노드별 지연 (Qwen3-1.7B, 템플릿 설명, 6문장)

| 조건 | analyze p50 / 최대 | retrieve p50 / 최대 | rerank | explain | **전체 p50 / 최대** |
|---|---:|---:|---:|---:|---:|
| CPU 2개, 메모리 3,008MB (Lambda 기본 설정에 맞춤) | 9.2초 / 15.2초 | 0.22초 / 0.27초 | 0 | 0 | **9.5초 / 15.4초** |
| CPU 4개 | 8.5초 / 10.2초 | 0.13초 / 0.20초 | 0 | 0 | 8.7초 / 10.4초 |
| CPU 4개, explain=llm | 11.2초 / 11.8초 | 0.14초 / 0.15초 | 0 | 7.2초 / 7.5초 | 18.5초 / 19.4초 |

- 시간 대부분은 analyze(LLM 생성)입니다. 검색은 0.3초 미만, 재순위는 passthrough라 0입니다. JSON 재시도·원문 검색 대체는 6문장 모두 0회였습니다.
- 목표(한 요청 30초 이내)를 세 조건 모두 만족했습니다. LLM 설명을 켜면 약 7초 늘어 기본은 템플릿입니다.
- 공유 러너라 실행마다 흔들립니다(같은 CPU 4개인데 analyze p50이 8.5초와 11.2초).
- 모델 로드(같은 프로세스 안): 약 2.4초. 최대 RSS 약 3.6~3.7GB(mmap한 모델 파일 페이지 포함)이고, `--memory 3008m` 제한에서도 문제없이 돌았습니다.

### 콜드 스타트 (Lambda RIE + Lambda Web Adapter, 같은 이미지)

| 조건 | 컨테이너 시작 → `/health` | 컨테이너 시작 → 첫 `/recommend` 완료 | 이어진 요청 |
|---|---:|---:|---:|
| CPU 2개, 3,008MB | 2.3초 | 20.9초 | 9.0초, 10.6초 |
| CPU 4개 | 2.3초 | 16.1초 | 6.5초, 9.6초 |

### 이미지 크기

- 실제 모델 이미지(로컬·Spaces 구성): **2.02GB** (`docker image inspect`, 압축 전). 구성: LLM GGUF 1,056MB + KoE5 ONNX 825MB + 파이썬 실행 환경·FAISS 인덱스·곡 카드 나머지.
- Lambda용 이미지(Gemma 3 1B + KoE5 537MB): ECR 압축 크기 **1.33GB**.
- 가짜 모델 이미지(CI 동작 확인용): 164MB.
- 줄인 방법: 다단계 빌드(컴파일러·torch·transformers는 빌드 단계에만), 실행 이미지에서 pip·빌드 도구·테스트 폴더·정적 라이브러리 제거와 `.so` strip, 재순위 cross-encoder 제외, LLM 4bit·임베딩 int8.

## RAG 평가 (합성 평가 세트 44문장)

실제 일기(NIKL)는 공개할 수 없어서, 감정 묶음 11개마다 4문장씩 일기 44개를 새로 썼다([eval/synthetic](eval/synthetic/)). 정답 감정 묶음과 감정 방향은 결과를 보기 전에 붙였다. 배포와 같은 모델(Gemma 3 1B, KoE5 int8)로 GitHub Actions에서 CPU 2개·메모리 3,008MB로 돌렸다([rag-eval.yml](.github/workflows/rag-eval.yml), 결과 [rag_eval.md](service/bench_results/rag_eval.md)). "관련 곡"은 정답 감정 묶음을 하나라도 가진 곡이다.

| 검색 조건 | P@5 | Hit@1 | MRR@20 |
|---|---:|---:|---:|
| 무작위 기준선 | 0.330 | | |
| 일기 원문 → 하이브리드 | 0.754 | 0.773 | 0.856 |
| 감정 카드 → BM25만 | 0.623 | 0.705 | 0.790 |
| 감정 카드 → 밀집만 | 0.800 | 0.841 | 0.875 |
| **감정 카드 → 하이브리드 (배포)** | **0.764** | **0.773** | **0.840** |
| 감정 카드 → 하이브리드 + 자체 점검 재검색 | 0.764 | 0.773 | 0.840 |

문장 단위 짝지은 부트스트랩 95% 구간으로 본 결론:

- **검색은 무작위보다 확실히 낫다.** P@5 0.764는 기준선 0.330의 2배가 넘는다.
- **하이브리드는 BM25만 쓸 때보다 낫다.** P@5 +0.141 [+0.068, +0.214], 구간이 0을 넘는다.
- **밀집만 쓴 쪽과 하이브리드의 차이는 구분되지 않는다.** P@5 −0.036 [−0.082, +0.009]. 점수는 밀집만이 조금 높아서, 더 큰 평가 세트로 다시 볼 후보다.
- **감정 카드를 거쳐도 일기 원문 검색보다 나아지지 않았다.** P@5 +0.009 [−0.086, +0.114]. 이 세트에서는 LLM 분석 단계의 이득이 검색 정확도로 나타나지 않았다. 카드는 추천 이유 설명과 조건 검색에 쓰인다.
- **자체 점검 재검색은 한 번도 돌지 않았다(0/44).** 기준(상위 5곡 중 감정이 맞는 비율 0.4 미만)은 결과를 보기 전에 정했고, 결과를 보고 바꾸지 않았다. 검색이 이미 0.76 수준이라 이 세트에서는 효과를 잴 수 없었고, 안전장치로만 남겨 둔다.

analyze 단계(Gemma 3 1B): JSON 성공 100%(재시도 0), 감정 묶음 적중 75%, 지연 p50 18.7초 / p90 22.8초. **감정 방향(밝음·어두움) 부호 일치는 34%로 낮다.** 정답이 0인 문장은 6개 중 5개를 맞혔지만 어두운 문장은 24개 중 6개, 밝은 문장은 14개 중 4개만 맞혔다. 모델이 0을 자주 내는 것으로 보이며, 프롬프트의 JSON 예시가 `"valence": 0`이라 그 값을 따라 하는 것이 가설이다. 다음 평가부터 예측값(`pred_valence`)을 함께 저장해 확인한다.

한계: 문장과 정답 라벨을 개발자가 직접 만들었고(44문장), 곡의 감정 묶음도 LLM이 만든 곡 카드에서 나온다. 사용자 만족이 아니라 감정 일치도를 잰 것이다.

## 지식그래프 (온톨로지 · SPARQL · Neo4j)

곡 카드에 흩어져 있던 정보(가수, 연도, 자유 형식 감정 단어 395종)를 **온톨로지로 구조화**했습니다.

- **스키마** (`service/feelody_service/ontology/feelody.ttl`): OWL 클래스 5개(곡·가수·감정 단어·감정 묶음·연대)와 관계 4개
  (`performedBy`, `expresses`, `inGroup`, `inDecade`). 감정 체계는 SKOS 개념 체계로, 감정 단어가 묶음 11개 아래 하위 개념(`skos:broader`)입니다.
- **인스턴스** (`kg.py`): 곡 카드 2,242개에서 RDF 그래프를 만듭니다(rdflib). 질의는 SPARQL이고 값은 바인딩으로만 넘깁니다.
- **Neo4j 검사** (CI `kg-neo4j` 잡): 같은 그래프를 Neo4j 5 컨테이너에 `UNWIND` 배치 + `MERGE`로 두 번 적재하고(중복 없음 확인),
  라벨별 노드 수·관계 수와 2단계 경로 질의 결과를 SPARQL과 대조합니다.

| 노드 | 수 | 관계 | 수 |
|---|---:|---|---:|
| 곡 (Song) | 2,242 | 곡 → 가수 (PERFORMED_BY) | 2,242 |
| 가수 (Artist) | 721 | 곡 → 감정 단어 (EXPRESSES) | 8,639 |
| 감정 단어 (Emotion) | 395 | 감정 단어 → 묶음 (IN_GROUP) | 160 |
| 감정 묶음 (EmotionGroup) | 11 | 곡 → 연대 (IN_DECADE) | 2,242 |
| 연대 (Decade) | 3 | | |

Cypher 예시 결과: 연대별 최다 감정 묶음은 2000년대 슬픔·상실(564곡), 2010년대 사랑·설렘(387곡), 2020년대 희망·의지(177곡)입니다.

**대조 검사로 찾은 문제:** 처음 쓴 Cypher 2단계 경로 질의는 SPARQL보다 곡이 적었습니다(793곡 vs 849곡). Cypher는 한 `MATCH` 패턴 안에서
같은 관계를 두 번 지나지 않기 때문에(관계 고유성), 두 곡이 **같은 감정 단어**를 공유하면 그 단어의 `IN_GROUP` 관계를 두 번 써야 하는 경로가 빠졌습니다.
`MATCH`를 둘로 나눠 고쳤고, CI가 두 결과의 곡별 공유 묶음 수가 같은지 매번 확인합니다.

감정 단어 395종 중 160종이 묶음에 연결됩니다. 나오는 횟수로 세면 93.3%가 연결되고, 드물게 나오는 단어(6.7%)는 묶음 없이 남습니다. 묶음은 개발자가 정한 것이고 심리학 분류 체계가 아닙니다.

## 정형 보고서 자동화 (SQL 집계 → 문장 → 수치 검증)

`GET /report/trend`는 기간을 받아 감정 트렌드 보고서를 만듭니다. 리서치 보고서의 정형 코멘트처럼 **숫자는 SQL에서만 나오고, 문장은 그 숫자만 쓰도록** 만들었습니다.

1. **집계 (SQLite):** 연도 × 감정 묶음 곡 수(CTE), 연도 안 순위(`RANK() OVER`), 전년 대비 비중(`LAG()`), 밝기 3년 이동 평균(`AVG() OVER (ROWS 2 PRECEDING)`)
2. **사실 목록:** 최다 묶음, 전반 → 후반 비중이 가장 크게 늘고 준 묶음, 밝기 평균 변화
3. **문장:** 템플릿(기본) 또는 LLM(`style=llm`, 사실 목록만 주고 쓰게 함)
4. **수치 검증:** 문장 속 숫자를 모두 뽑아 사실 목록과 대조합니다. LLM 문장에 목록에 없는 숫자가 하나라도 있으면 내보내지 않고 템플릿 문장으로 바꿉니다(`llm_rejected`에 그 숫자를 남김).

2000~2025년 실제 결과(템플릿, 숫자 18개 검증 통과):

> 2000~2025년 차트 곡 2242곡에서 가장 많이 나타난 감정 묶음은 '슬픔·상실'(곡의 46.0%)이다. 전반(2000~2012년) 대비 후반(2013~2025년)에 가장 크게 늘어난 묶음은 '희망·의지'(28.4% → 38.7%, +10.3%p), 가장 크게 줄어든 묶음은 '슬픔·상실'(55.4% → 33.9%, -21.5%p)이다. 곡 밝기(valence, -2~2) 평균은 -0.37에서 0.04로 밝아졌다.

한계: 검증은 "숫자가 원자료에 있는가"만 봅니다. 숫자를 다른 묶음에 잘못 붙이는 오류는 잡지 못합니다. 곡의 감정은 LLM이 만든 곡 카드에서 나옵니다.

### 같은 파이프라인을 금융 공개 데이터에 적용 (`finance_kg/`)

KRX KIND 상장법인 목록(공개, 키 없음)을 받아 같은 단계를 거칩니다. 자세한 내용: [finance_kg/README.md](finance_kg/README.md).

- **정제:** 2,773행 → 2,773개 기업(영문이 섞인 신규 종목코드 유지, 날짜 · 시장 검증, 중복 제거). 업종 158개 → 산업 대분류 10개(규칙), 주요 제품 → 키워드(동의어 통일)
- **지식그래프:** 기업 2,773 · 업종 158 · 대분류 10 · 시장 3 · 지역 23 · 제품 키워드 542 노드, 트리플 33,502개. Neo4j 적재 후 노드 · 관계 11종 수와 키워드 → 기업 → 업종 → 대분류 경로를 SPARQL과 대조해 모두 일치
- **업종 분류로는 안 보이는 연결:** '반도체' 키워드는 19개 업종 99개 기업에 걸쳐 있고, 키워드는 같지만 업종이 다른 기업 쌍이 4,137쌍입니다
- **보고서 (2017~2026년, 숫자 16개 검증 통과):** 현재 상장 중인 기업 1,049곳 중 코스닥 79.9%, 상장 최다 2024년(132곳). 후반에 비중이 가장 크게 늘어난 산업은 '금융 · 보험'(3.8% → 15.0%)인데, 보고서가 따로 세어 보니 그중 67/83곳이 스팩(기업인수목적회사)이었습니다. 상장폐지 기업이 목록에 없다는 생존 편향도 문장에 적습니다

## AWS Lambda 실측 (시드니, 메모리 3,008MB)

이 계정은 Lambda 메모리를 3,008MB보다 크게 설정할 수 없습니다(6,144MB로 바꾸면 거부됨). 그래서 Lambda용 이미지는 더 작은 모델로 따로 빌드합니다.

| 구성 | 모델 파일 | 첫 요청 (콜드 스타트 포함) | 이어진 요청 | analyze / retrieve |
|---|---:|---:|---:|---:|
| Qwen3-1.7B + KoE5 825MB (로컬·Spaces 구성 그대로) | 1,881MB | 457.6초 | 300초 넘음 (시간 초과) | 435.6초 / 1.5초 (첫 요청) |
| Gemma 3 1B + KoE5 채널별 int8 537MB | 1,306MB | 201.2초 | 25.7초 | 23.9초 / 1.2초 |
| **위 + 모델 파일 미리 읽기 (8 스레드)** | **1,306MB** | **86.6초** (배포 직후) / **41.5초** (같은 이미지를 최근에 쓴 뒤) | **19.0초** | **23.4초 / 0.7초 (첫 요청)** |

- 왜 큰 구성이 그렇게 느렸나(추정): GitHub 러너에서 `--memory 3008m`로 제한했을 때는 9.5초였습니다. Lambda는 컨테이너 이미지를 필요할 때 원격에서 조금씩 읽어 오는데, 모델 파일과 실행 메모리가 3GB 안에 다 들어가지 않으면 LLM 가중치를 토큰마다 다시 읽어 오느라 수백 배 느려진 것으로 봅니다. 그때는 로그 화면이 열리지 않아 메모리를 직접 확인하지 못했습니다.
- 작은 구성의 메모리(`/health`의 `memory_mb`, 두 번째 요청 뒤): 프로세스 2,194MB = 직접 잡은 메모리(RssAnon) 1,370MB + 메모리에 올라온 모델 파일(RssFile) 824MB. 사용 가능 메모리 1,665MB가 남았습니다.
- 메모리 예산 650MB 계산: 3,008MB × 0.75 − LLM 파일 769MB − 임베딩 외 실행 메모리 약 830MB(RssAnon 1,370MB − 임베딩 약 537MB) ≈ 655MB. 나머지 25%는 커널과 모델을 불러오는 순간을 위한 여유입니다. 이 예산은 위 메모리를 잰 뒤에 정했습니다.
- 첫 요청을 줄인 방법: Lambda는 이미지를 필요할 때 원격에서 가져오는데, llama.cpp는 GGUF를 mmap해서 4KB 페이지 단위로 읽어 작은 원격 읽기가 아주 많아집니다. 모델을 불러오기 전에 모델 폴더 전체를 16MB 덩어리로 8개 스레드가 나눠 읽게 했더니(`service/feelody_service/prefetch.py`) 1,332MB를 54.5초(초당 24.5MB)에 읽었고, 모델 불러오기 전체가 61.7초, 첫 요청이 201초 → 86.6초가 됐습니다(배포 #7 뒤 직접 잰 값, 요청 1번).
- 스레드 수 비교: 하루 뒤 16 스레드로 바꿔 새 실행 환경에서 재니 미리 읽기 10.6초(초당 126MB), 첫 요청 40.9초였습니다. 그런데 곧바로 8 스레드로 되돌려 다시 재도 10.0초(초당 133MB), 41.5초로 같았습니다. 빨라진 건 스레드 수가 아니라 Lambda가 이 이미지를 최근에 읽어 둔 캐시 덕분으로 보고, 기본값은 8로 둡니다. 그래서 첫 요청은 배포 직후나 오래 쉰 뒤면 약 90초, 최근에 쓴 적이 있으면 약 40초입니다(캐시가 얼마나 유지되는지는 재지 않았습니다).
- 첫 요청 201초는 대부분 이미지의 모델 파일을 처음 읽어 오는 시간이었습니다. 이어진 요청 25.7초는 목표(30초 이내) 안이지만, GitHub 러너 CPU 2개에서 잰 Gemma 3 1B analyze(p50 10.2초)보다 느립니다. Lambda 3,008MB의 CPU 몫(약 1.7 vCPU)이 더 작기 때문으로 봅니다.
- Gemma 3 1B는 analyze 비교표에서 JSON 6/6, p90 14.0초로 기준을 넘은 모델 중 하나이고, 3GB에 들어가는 모델 중 가장 큽니다.

## 비용 구조 (AWS, 월 예상)

| 항목 | 월 예상 | 근거 |
|---|---:|---|
| ECR 이미지 저장 | **약 $0.13** | Lambda용 이미지 ECR 압축 크기 1.33GB × $0.10/GB-월 (배포 #6 실측). 수명 주기 규칙으로 최신 1개만 보관 |
| Lambda | $0 | 상시 무료 월 40만 GB-초. 비용 차단 장치가 하루 실행 3,600초에서 함수를 끄므로 최대 3,600초 × 2.94GB × 31일 ≈ 32.8만 GB-초 |
| Function URL, CloudWatch 로그(7일)·경보 2개, SNS, Budgets, 데이터 전송 | $0 | 모두 상시 무료 범위 |
| GitHub Actions | $0 | 공개 저장소 |
| **합계** | **약 $0.13/월** | 무료 플랜 크레딧에서 빠지므로 실제 청구는 0. 실제 ECR 크기는 deploy 실행 요약에 나옵니다 |

쉬는 동안 요금이 붙는 것(API Gateway, NAT, ALB, EC2, Fargate, App Runner, SageMaker, RDS, OpenSearch, Bedrock)은 쓰지 않습니다.
남용 방지: 예약 동시성 2, 일기 2,000자 제한, IP당 1분 6회, 컨테이너당 하루 200회, 실행 시간 차단 장치(1시간 900초·하루 3,600초 초과 시 동시성 0), 월 $1 예산 이메일 알림.
자세한 내용과 끄는 법·전부 지우는 법은 [docs/deploy-aws.md](docs/deploy-aws.md). 무료 플랜이 끝나면 같은 이미지를 [Hugging Face Spaces](docs/deploy-hf-spaces.md)에 무료로 올릴 수 있습니다.

## 로컬에서 실행하기 (Docker)

```bash
# 실제 모델 이미지 (Hugging Face에서 모델을 받으므로 처음 빌드는 30분 이상)
docker build -f service/Dockerfile -t feelody .
docker run --rm -p 8080:8080 feelody
# 브라우저에서 http://localhost:8080

# 모델 없이 동작만 확인 (가짜 LLM·가짜 임베딩, 몇 분)
docker build -f service/Dockerfile --build-arg FAKE_MODELS=1 -t feelody:fake .
docker run --rm -p 8080:8080 feelody:fake

curl -s localhost:8080/health
curl -s -H 'content-type: application/json' -d '{"diary":"동작 확인용 문장입니다. 첫 출근이라 긴장했다."}' localhost:8080/recommend
```

테스트(가짜 모델): `pip install -r service/requirements-dev.txt && cd service && python -m pytest -q`

같은 이미지가 Lambda에서는 [Lambda Web Adapter](https://github.com/awslabs/aws-lambda-web-adapter)(`/opt/extensions`)를 통해, Hugging Face Spaces에서는 그냥 8080 포트로 돕니다.
배포 방법: [docs/deploy-aws.md](docs/deploy-aws.md), [docs/deploy-hf-spaces.md](docs/deploy-hf-spaces.md).

## API

| 경로 | 설명 |
| --- | --- |
| `GET /` | 한국어 데모 페이지 ("입력한 일기는 저장하지 않습니다") |
| `GET /health` | 상태 (모델을 읽지 않으므로 빠름) |
| `POST /recommend` | `{"diary": "...", "year_from": 2010, "year_to": 2019}` (일기 10~2,000자, 연도는 선택) → 1위 곡, 함께 들어 볼 2곡, 일기 감정 카드, 검색 자체 점검 결과, 노드별 시간(ms) |
| `GET /songs` | `group`(감정 묶음), `year_from`, `year_to`, `artist`, `limit` 조건 검색 (SQLite, 모델을 읽지 않음) |
| `GET /emotion-groups` | 감정 묶음 11개와 묶음별 곡 수 |
| `GET /graph/stats` | 지식그래프 크기 (클래스별 노드 수, 관계별 간선 수, SPARQL 집계) |
| `GET /graph/related?card_id=...` | 감정 묶음을 많이 공유하는 곡 (곡 → 감정 단어 → 묶음 ← 감정 단어 ← 곡, SPARQL 2단계 경로) |
| `GET /graph/artist?name=...` | 가수의 감정 묶음 분포 (SPARQL) |
| `GET /report/trend?year_from=2000&year_to=2025` | 감정 트렌드 보고서: 사실 목록, 문장, 수치 검증 결과, 연도별 상위 묶음(창 함수), 밝기 3년 이동 평균. `style=llm`이면 LLM이 문장을 쓰고 검증을 통과해야만 내보냄 |

`/recommend`의 곡마다 `evidence`(근거 경로)가 붙습니다. 예: 일기 감정 "불안" → 묶음 "불안·긴장" ← 곡 감정 "긴장감".

개인정보: 일기는 저장하지 않고 로그에도 남기지 않습니다(로그에는 글자 수·노드별 시간·이벤트만). 입력 형식 오류 응답도 입력값을 돌려주지 않습니다. 테스트와 CI가 로그에 입력 문장이 없는지 확인합니다.

## 저장소 구조

```
service/                 FastAPI + LangGraph 서비스, Dockerfile, 테스트, 벤치 스크립트
  feelody_service/       graph.py(노드), llm.py, retrieval.py, embeddings.py, rerank.py, explain.py, app.py,
                         corrective.py(자체 점검 재검색), emotions.py(감정 묶음), songs_db.py(SQLite), prefetch.py,
                         kg.py(지식그래프·SPARQL), ontology/feelody.ttl(OWL·SKOS 스키마), report.py(정형 보고서)
  feelody_service/bench/ rag_eval.py(RAG 평가), latency.py, llm_compare.py
  scripts/               prepare_models.py(모델 받기·ONNX 변환·검증·FAISS), hf_fetch.py, rie_smoke.py, kg_neo4j.py(Neo4j 적재·Cypher 검사)
  bench_results/         model-bench 워크플로가 커밋한 측정 결과(JSON)
infra/                   template.yaml(SAM 앱), bootstrap-github-oidc.yaml(OIDC·ECR·예산)
.github/workflows/       ci, finance-kg, deploy(수동), deploy-hf-space(수동), model-bench(수동), rag-eval(수동)
eval/                    synthetic/(합성 평가 세트 44문장), 07_service_eval.ipynb(Colab 품질 측정), run_fake.py
mcp/                     feelody_mcp.py(MCP 서버, 도구 4개), smoke_client.py(CI 확인용 클라이언트)
finance_kg/              KRX KIND 상장기업 → 온톨로지 · 지식그래프 · Neo4j 대조 · 상장 트렌드 보고서
training/                distill_reranker.py(재순위 모델 증류 → ONNX)
data/song_cards/         가사 없는 곡 감정 카드 2,242개
hf-space/                Hugging Face Space 소개 파일
docs/                    배포 문서
```

## 모델과 데이터 라이선스

| 구성 요소 | 라이선스 | 비고 |
|---|---|---|
| Qwen3-1.7B (GGUF: unsloth/Qwen3-1.7B-GGUF) | Apache-2.0 | analyze LLM(로컬·Spaces). 모델 카드에서 빌드 때 읽어 `manifest.json`에 기록 |
| Gemma 3 1B it (GGUF Q4_K_M) | Gemma Terms of Use | analyze LLM(AWS Lambda) |
| nlpai-lab/KoE5 (base: intfloat/multilingual-e5-large) | MIT | 검색 임베딩, ONNX로 변환해 사용 |
| (비교만) Kanana 1.5 2.1B / Qwen3-4B-Instruct-2507 | Apache-2.0 / Apache-2.0 | 이미지에 넣지 않음 |
| (제외) LGAI-EXAONE/EXAONE-4.0-1.2B | EXAONE AI Model License(비상업) | 후보에서 뺌 |
| llama.cpp·llama-cpp-python, FAISS, ONNX Runtime, LangChain, LangGraph, FastAPI | MIT | |
| Lambda Web Adapter | Apache-2.0 | |
| 곡 감정 카드 (`data/song_cards/`) | – | 연구 저장소에서 Gemma 4 12B로 만든 카드. 곡 제목·가수·연도와 감정 요약만 있고 가사 원문은 없음 ([data/song_cards/README.md](data/song_cards/README.md)) |

일기 원문(국립국어원 NIKL)과 가사 원문은 이 저장소에 없습니다. 유료 LLM API(Gemini, OpenAI, Bedrock 등)는 쓰지 않습니다.

## 아직 측정하지 못한 것

- **실제 일기 기준 추천 품질.** 이 저장소의 수치는 모두 지연·크기·JSON 성공률이고, 입력은 직접 쓴 짧은 동작 확인용 문장 6개입니다(성능 평가가 아님). 실제 일기로 재는 방법은 `eval/07_service_eval.ipynb`(Colab, Drive의 일기·라벨 사용)에 준비했지만 아직 돌리지 않았습니다.
- **Lambda 지연의 반복 측정.** "AWS Lambda 실측"은 요청 한두 번의 값입니다(무료 사용량을 아끼려고 반복하지 않음).
- 재순위 모델의 효과 (증류 스크립트는 가짜 데이터로 실행만 확인).
