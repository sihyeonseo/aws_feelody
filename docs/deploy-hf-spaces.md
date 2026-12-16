# Hugging Face Spaces에 배포하기 (무료, 기간 제한 없음)

AWS 무료 플랜이 끝난 뒤에도 데모를 남기려고 준비한 방법입니다. **AWS와 같은 `service/Dockerfile`을 그대로** 씁니다.
Space(Docker SDK, 무료 CPU basic: 2 vCPU, 16GB 메모리)가 이미지를 직접 빌드하고 8080 포트로 엽니다.

- 비용: 무료 CPU Space는 요금이 없습니다. **하드웨어를 유료(업그레이드)로 바꾸지 마세요.** 결제 수단을 등록하지 않으면 유료 하드웨어를 고를 수 없습니다.
- 한동안(약 48시간) 요청이 없으면 Space가 잠들고, 다음 방문 때 다시 깨어납니다(몇 분 걸림).
- Space에서는 Lambda Web Adapter가 쓰이지 않고 uvicorn이 바로 요청을 받습니다. 코드는 같습니다.

```mermaid
flowchart LR
  G[GitHub Actions<br/>deploy-hf-space 수동 실행] -- git push --> S[HF Space 저장소<br/>Dockerfile + service + 곡 카드]
  S -- Space가 빌드 --> C[컨테이너<br/>uvicorn :8080]
  U[브라우저] --> C
```

## 할 일

### 1. Hugging Face 계정과 Space 만들기 (웹, 약 3분)

1. [huggingface.co](https://huggingface.co/)에 가입·로그인합니다.
2. 오른쪽 위 **+ New** → **Space**.
3. 설정: Space name `feelody`(원하는 이름), License는 비워 두거나 선택, **Space SDK: Docker** → **Blank**, **Hardware: CPU basic (Free)**, 공개(Public) → **Create Space**.
4. 주소창의 `huggingface.co/spaces/<사용자이름>/feelody`에서 `<사용자이름>/feelody`가 Space 이름입니다.

### 2. 쓰기 토큰 만들기

1. 오른쪽 위 프로필 → **Settings** → **Access Tokens** → **Create new token**.
2. Token type: **Fine-grained** → Repositories 권한에서 방금 만든 Space만 골라 **Write** 체크 (또는 간단히 **Write** 토큰).
3. 만들어진 `hf_...` 값을 복사합니다. 이 값은 비밀입니다.

### 3. GitHub 저장소에 넣기

GitHub 저장소 → **Settings** → **Secrets and variables** → **Actions**

| 탭 | 이름 | 값 |
| --- | --- | --- |
| Secrets | `HF_TOKEN` | 2에서 복사한 `hf_...` |
| Variables | `HF_SPACE` | `<사용자이름>/feelody` |

### 4. 올리기

1. 저장소 → **Actions** → **deploy-hf-space** → **Run workflow** (브랜치 `main`).
2. 워크플로가 Space 저장소에 `Dockerfile`(= `service/Dockerfile`), `service/`, `data/song_cards/`, Space 소개(`hf-space/README.md`)를 올립니다. **Space 저장소의 기존 내용은 덮어씁니다.**
3. Space 화면 위쪽 상태가 **Building** → **Running**이 되면 끝입니다. 첫 빌드는 모델을 받고 변환하느라 30분 이상 걸릴 수 있습니다. 진행 상황은 Space의 **Logs** 탭에서 봅니다.
4. 주소: `https://huggingface.co/spaces/<사용자이름>/feelody` (앱만 보려면 `https://<사용자이름>-feelody.hf.space`).

### 5. 설정 바꾸기 (선택)

Space → **Settings** → **Variables and secrets** → **New variable**로 환경 변수를 넣을 수 있습니다.

| 이름 | 기본 | 뜻 |
| --- | --- | --- |
| `FEELODY_RATE_PER_MINUTE` | 6 | IP당 1분 요청 수 |
| `FEELODY_DAILY_LIMIT` | 0(제한 없음) | 하루 총 요청 수 |
| `FEELODY_EXPLAIN` | template | `llm`이면 1위 곡 설명을 LLM이 씀(느려짐) |

## 끄기·지우기

- 잠시 끄기: Space → **Settings** → **Pause this Space**. 다시 켜려면 **Restart**.
- 완전히 지우기: Space → **Settings** → 맨 아래 **Delete this Space**. 그다음 GitHub의 `HF_TOKEN` 비밀과 HF의 토큰(Access Tokens)을 지웁니다.

## 로컬에서 Space와 똑같이 돌려 보기

Space는 uid 1000 사용자로 컨테이너를 실행합니다. 같은 조건으로:

```bash
docker build -f service/Dockerfile -t feelody .
docker run --rm -p 8080:8080 --user 1000 feelody
# 브라우저에서 http://localhost:8080
```
