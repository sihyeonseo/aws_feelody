# AWS에 Feelody 배포하기

이 문서대로 하면 GitHub Actions가 서비스를 AWS Lambda(서울 리전)에 올립니다.
**AWS 액세스 키는 만들지 않습니다.** GitHub가 AWS에 "이 저장소의 main 브랜치 워크플로"라고 증명하면(OIDC), AWS가 배포 역할을 잠깐 빌려줍니다.

```mermaid
flowchart LR
  A[GitHub Actions<br/>main 브랜치] -- OIDC --> B[배포 역할<br/>feelody-bootstrap]
  A -- 이미지 푸시 --> C[(ECR<br/>feelody-recommender)]
  A -- CloudFormation --> D[Lambda 함수<br/>feelody-recommender]
  C --> D
  U[사용자 브라우저] -- Function URL --> D
  E[AWS Budgets<br/>월 $5] -. 이메일 .-> M[나]
```

## 할 일 요약

| 순서 | 어디서 | 한 번만? |
| --- | --- | --- |
| 1. 준비 스택 만들기 | AWS 콘솔 → CloudFormation | 한 번 |
| 2. 역할 ARN을 저장소 변수에 넣기 | GitHub 저장소 설정 | 한 번 |
| 3. 배포 실행 | GitHub Actions | main에 병합할 때마다 자동 |
| 4. 주소 확인 | Actions 실행 요약 | |
| 5. 비용 확인, 끄기 | AWS 콘솔 | 필요할 때 |

## 1. 준비 스택 만들기 (AWS 콘솔, 약 3분)

1. 이 저장소의 [`infra/bootstrap-github-oidc.yaml`](../infra/bootstrap-github-oidc.yaml)을 내 컴퓨터에 내려받습니다 (GitHub 파일 화면의 다운로드 버튼).
2. [AWS 콘솔](https://console.aws.amazon.com/)에 로그인하고, 오른쪽 위 리전을 **아시아 태평양(서울) ap-northeast-2**로 바꿉니다.
3. **CloudFormation** → **스택 생성** → **새 리소스 사용(표준)**.
4. **템플릿 파일 업로드** → 1번 파일 선택 → 다음.
5. 스택 이름: `feelody-bootstrap`. 파라미터:
   - `AlertEmail`: 예산 알림을 받을 **내 이메일** (직접 입력)
   - `MonthlyBudgetUsd`: 기본 5
   - `CreateOIDCProvider`: 보통 `true`. 이 계정에 GitHub OIDC 공급자(IAM → 자격 증명 공급자 → `token.actions.githubusercontent.com`)가 이미 있으면 `false`
   - 나머지는 그대로
6. 다음 → 다음 → 맨 아래 **"AWS CloudFormation에서 IAM 리소스를 생성할 수 있음을 승인합니다"** 체크 → **제출**.
7. 상태가 `CREATE_COMPLETE`가 되면 **출력** 탭에서 `DeployRoleArn` 값(`arn:aws:iam::...:role/feelody-bootstrap-DeployRole-...`)을 복사합니다.

이 스택이 만드는 것: GitHub OIDC 공급자, 배포 역할(이 저장소 main 브랜치만 사용 가능, 이름이 `feelody-`로 시작하는 Lambda·로그·스택만 다룰 수 있음), 이미지 저장소 ECR(최근 이미지 2개만 보관), 월 예산 알림(크레딧을 빼기 전 사용액 기준, 80% 도달·100% 예상 시 이메일).

## 2. GitHub 저장소 변수 넣기

GitHub 저장소 → **Settings** → **Secrets and variables** → **Actions** → **Variables** 탭 → **New repository variable**

| 이름 | 값 | 필수 |
| --- | --- | --- |
| `AWS_DEPLOY_ROLE_ARN` | 1-7에서 복사한 ARN | 예 |
| `LAMBDA_MEMORY_MB` | 기본 3008. 계정이 허용하면 더 크게(아래 "메모리" 참고) | 아니오 |
| `RESERVED_CONCURRENCY` | 기본 2. 배포가 동시성 오류로 실패하면 `0` | 아니오 |

비밀 값(Secrets)은 넣을 것이 없습니다. 역할 ARN은 비밀이 아닙니다.

## 3. 배포 실행

- PR을 main에 병합하면 `deploy` 워크플로가 자동으로 돕니다.
- 직접 돌리려면 저장소 → **Actions** → **deploy** → **Run workflow** (브랜치 `main`).
- 하는 일: 이미지 빌드(모델 가중치를 받아 넣음, 처음 30~40분) → ECR 푸시 → CloudFormation 스택 `feelody-app` 배포 → `/health` 확인 → 동작 확인용 문장 하나로 `/recommend` 호출.
- 역할 변수가 없으면 경고만 남기고 건너뜁니다(실패가 아님).

## 4. 주소 확인

- Actions 실행 화면 아래 **Summary**에 `주소: https://xxxx.lambda-url.ap-northeast-2.on.aws/`가 나옵니다.
- 또는 CloudFormation → `feelody-app` → 출력 → `FunctionUrl`.
- 주소를 열면 한국어 데모 페이지가 나옵니다. 처음 요청은 컨테이너가 뜨고 모델을 읽느라 오래 걸립니다(콜드 스타트).

## 5. 비용 확인과 끄는 방법

**비용이 드는 곳**

| 항목 | 쓰지 않을 때 | 쓸 때 |
| --- | --- | --- |
| Lambda | 0원 (요청이 없으면 과금 없음) | 메모리(GB) × 실행 시간(초) × $0.0000166667 + 요청 100만 건당 $0.20 |
| Function URL | 0원 | 추가 요금 없음 |
| ECR 이미지 저장 | 이미지 크기 × $0.10/GB-월 (README의 측정 크기 참고) | 같음 |
| CloudWatch 로그 | 거의 0 (7일 보관) | 요청당 몇 줄 |
| GitHub Actions | 공개 저장소라 무료 | |

**확인하기**: 콘솔 → **Billing and Cost Management** → **Bills**(이번 달 청구) / **Cost Explorer**(서비스별) / **Budgets**(`feelody-monthly`).

**잠시 끄기 (주소는 유지)**: 콘솔 → Lambda → `feelody-recommender` → 구성 → 동시성 → 편집 → **예약 동시성 0**. 모든 요청이 거절되고 Lambda 비용은 0이 됩니다. 다시 켜려면 2로 바꾸거나 deploy를 다시 돌립니다.

**완전히 지우기**: CloudFormation에서 `feelody-app` 스택 삭제 → 끝나면 `feelody-bootstrap` 스택 삭제. ECR 이미지도 함께 지워져 남는 비용이 없습니다. (예산 알림도 같이 사라집니다.)

## 문제 해결

| 증상 | 원인 | 해결 |
| --- | --- | --- |
| 배포 중 `ReservedConcurrentExecutions ... below its minimum value` | 새 계정은 계정 전체 동시성 한도가 작아(예: 10) 예약 동시성을 걸 수 없음 | 저장소 변수 `RESERVED_CONCURRENCY=0`으로 다시 실행. 한도 상향은 Service Quotas → Lambda → Concurrent executions |
| `MemorySize` 값 오류 | 새 계정은 함수 메모리가 3,008MB로 제한될 수 있음 | `LAMBDA_MEMORY_MB`를 3008 이하로. 더 빠르게 하려면 Service Quotas에서 상향 요청 |
| `Not authorized to perform sts:AssumeRoleWithWebIdentity` | main이 아닌 브랜치에서 실행했거나 ARN 오타 | main에서 실행, 변수 값 확인 |
| 첫 요청이 시간 초과 | 콜드 스타트 + 낮은 메모리(vCPU) | 한 번 더 요청. 계속되면 메모리 상향 |

## 메모리를 정한 방법

Lambda는 메모리에 비례해 CPU를 줍니다(1,769MB = 1 vCPU, 최대 10,240MB = 6 vCPU). 이 서비스는 LLM 생성이 CPU를 많이 쓰므로 vCPU가 지연을 좌우합니다.
측정은 GitHub 러너에서 컨테이너에 CPU·메모리 제한을 걸어 했습니다(README "측정한 지연"). Lambda 자체에서는 아직 재지 못했습니다.
