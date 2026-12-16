# AWS에 배포하기 (무료 범위)

이 문서대로 하면 GitHub Actions가 데모를 AWS Lambda(시드니 리전 ap-southeast-2)에 올립니다.

> **리전**: AWS 무료 플랜 계정은 프로젝트에 정해진 리전 하나만 쓸 수 있고(이 계정은 시드니), 서울 등 다른 리전은 플랜을 업그레이드해야 합니다. 그래서 시드니에 배포합니다. 업그레이드한 계정이라면 저장소 변수 `AWS_REGION`으로 바꿀 수 있습니다.

> **꼭 지킬 것**
> - AWS 계정을 **유료 플랜으로 업그레이드하지 마세요.** 무료 플랜은 크레딧이 끝나거나 기간(2027-06-07)이 지나면 계정이 닫힐 뿐 돈이 청구되지 않습니다. 업그레이드하면 그때부터 실제 청구가 됩니다.
> - **AWS 액세스 키는 만들지 않습니다.** GitHub가 AWS에 "sihyeonseo/aws_feelody 저장소 main 브랜치의 워크플로"라고 증명하면(OIDC) AWS가 배포 역할을 잠깐 빌려줍니다.
> - 배포는 **수동 실행할 때만** 일어납니다. main에 푸시해도 배포되지 않습니다.

```mermaid
flowchart LR
  A[GitHub Actions<br/>deploy 수동 실행] -- OIDC --> B[배포 역할<br/>aws-feelody-bootstrap]
  A -- 이미지 푸시 --> C[(ECR<br/>aws-feelody<br/>최신 1개만)]
  A -- CloudFormation --> D[Lambda 함수<br/>aws-feelody<br/>동시성 2]
  C --> D
  U[브라우저] -- Function URL --> D
  D -. 실행 시간 지표 .-> W[CloudWatch 경보<br/>시간당 900초 / 하루 3,600초]
  W -- SNS --> K[차단 함수<br/>동시성 → 0]
  K -. 끔 .-> D
  E[AWS Budgets<br/>월 $1] -. 이메일 .-> M[나]
```

## 무엇에 돈이 드나 (월 예상 비용)

| 항목 | 쉬는 동안 | 쓸 때 | 이 데모의 예상 |
| --- | --- | --- | --- |
| Lambda | 0 (요청이 없으면 과금 없음) | 메모리 GB × 실행 초 × $0.0000166667. **상시 무료: 월 40만 GB-초, 요청 100만 건** | 차단 장치가 하루 3,600초에서 끄므로 최대 3,600초 × 2.94GB × 31일 ≈ 32.8만 GB-초 → 무료 범위 안, **$0** |
| Function URL | 0 | 추가 요금 없음 | $0 |
| ECR 이미지 저장 | 이미지 크기(GB) × $0.10/월 | 같음 | **유일한 비용.** 최신 1개만 남기므로 이미지 크기 × $0.10. Lambda용 이미지 ECR 압축 크기 1.33GB(실측) 기준 **월 약 $0.13** |
| CloudWatch 로그 | 거의 0 (7일 보관) | 요청당 몇 줄(원문 없음) | 무료 범위(월 5GB) 안, $0 |
| CloudWatch 경보 2개, SNS, 차단 함수 | 0 | 경보 10개·SNS 100만 건 상시 무료 | $0 |
| AWS Budgets | 0 | 예산 알림은 무료 | $0 |
| 데이터 전송 | 0 | 월 100GB까지 상시 무료 | $0 |
| GitHub Actions | 0 | 공개 저장소라 무료 | $0 |

무료 플랜에서는 이 금액도 크레딧($100)에서 빠지므로 실제로 내는 돈은 없습니다. 크레딧이 끝난 뒤에는 [Hugging Face Spaces](deploy-hf-spaces.md)로 옮기세요.

**남용 방지**: 예약 동시성 2(동시에 최대 2개), 일기 2,000자 제한, IP당 1분 6회, 컨테이너당 하루 200회, 그리고 위의 실행 시간 차단 장치.

## 할 일 요약

| 순서 | 어디서 | 한 번만? |
| --- | --- | --- |
| 1. 준비 스택 만들기 | AWS 콘솔 → CloudFormation | 한 번 |
| 2. 역할 ARN을 저장소 변수에 넣기 | GitHub 저장소 설정 | 한 번 |
| 3. 배포 실행 | GitHub Actions → deploy → Run workflow | 바꿀 때마다 |
| 4. 주소 확인 | Actions 실행 요약 | |
| 5. 비용 확인 | AWS 콘솔 → Billing | 가끔 |
| 6. 끄기·지우기 | AWS 콘솔 | 필요할 때 |

## 1. 준비 스택 만들기 (AWS 콘솔, 약 3분)

1. 이 저장소의 [`infra/bootstrap-github-oidc.yaml`](../infra/bootstrap-github-oidc.yaml)을 내 컴퓨터에 내려받습니다 (GitHub 파일 화면 오른쪽 위 다운로드 버튼).
2. [AWS 콘솔](https://console.aws.amazon.com/)에 로그인하고, 오른쪽 위 리전이 **아시아 태평양(시드니) ap-southeast-2**인지 확인합니다(무료 플랜은 이 리전만 쓸 수 있음).
3. **CloudFormation** → **스택 생성** → **새 리소스 사용(표준)**.
4. **기존 템플릿 선택** → **템플릿 파일 업로드** → 1번 파일 선택 → 다음.
5. 스택 이름: `aws-feelody-bootstrap`. 파라미터:
   - `AlertEmail`: 예산 알림을 받을 **내 이메일** (직접 입력)
   - `MonthlyBudgetUsd`: 기본 `1` (월 $1을 넘을 것 같으면 메일이 옵니다)
   - `CreateOIDCProvider`: 보통 `true`. 이 계정에 GitHub OIDC 공급자(IAM → 자격 증명 공급자 → `token.actions.githubusercontent.com`)가 이미 있으면 `false`
   - 나머지(`GitHubOwner=sihyeonseo`, `GitHubRepo=aws_feelody`, `FunctionName=aws-feelody`, `EcrRepositoryName=aws-feelody`, `AppStackName=aws-feelody-app`)는 그대로
6. 다음 → 다음 → 맨 아래 **"AWS CloudFormation에서 사용자 지정 이름으로 IAM 리소스를 생성할 수 있음을 승인합니다"** 체크 → **제출**.
7. 상태가 `CREATE_COMPLETE`가 되면 **출력** 탭에서 `DeployRoleArn` 값(`arn:aws:iam::123456789012:role/aws-feelody-bootstrap-DeployRole-...`)을 복사합니다.

이 스택이 만드는 것
- GitHub OIDC 공급자
- 배포 역할: `sihyeonseo/aws_feelody`의 main 브랜치 워크플로만 맡을 수 있고(OIDC 토큰을 받는 워크플로는 수동 실행 전용 `deploy.yml` 하나), 이름이 `aws-feelody`로 시작하는 Lambda·로그·경보·SNS와 `aws-feelody-app` 스택, ECR 저장소 `aws-feelody`만 다룰 수 있습니다.
- ECR 저장소 `aws-feelody`: **최신 이미지 1개만** 남기는 수명 주기 규칙.
- 차단 함수 역할 `aws-feelody-killswitch-role`: 데모 함수의 동시성을 바꾸는 것만 할 수 있습니다.
- 월 예산 `aws-feelody-monthly`: 크레딧을 빼기 전 사용액 기준, 80% 도달·100% 예상 시 이메일.

## 2. GitHub 저장소 변수 넣기

GitHub 저장소 → **Settings** → **Secrets and variables** → **Actions** → **Variables** 탭 → **New repository variable**

| 이름 | 값 | 필수 |
| --- | --- | --- |
| `AWS_DEPLOY_ROLE_ARN` | 1-7에서 복사한 ARN | 예 |
| `LAMBDA_MEMORY_MB` | 기본 3008. 늘리면 빨라지지만 무료 사용량이 빨리 닳습니다 | 아니오 |
| `RESERVED_CONCURRENCY` | 기본 2. 배포가 동시성 오류로 실패하면 `0`(아래 문제 해결) | 아니오 |
| `LLM_KEY` | 이미지에 넣을 LLM. 비우면 `gemma-3-1b` (Lambda 3,008MB에 들어가는 크기) | 아니오 |
| `KOE5_MAX_MB` | KoE5 임베딩 메모리 예산(MB). 비우면 650. 이 크기 이하 int8 방식 중 원본에 가장 가까운 것을 고름 | 아니오 |
| `AWS_REGION` | 기본 `ap-southeast-2`(시드니). 무료 플랜 계정은 바꾸지 마세요 | 아니오 |

비밀 값(Secrets)은 넣을 것이 없습니다. 역할 ARN은 비밀이 아닙니다.

## 3. 배포 실행

1. 저장소 → **Actions** → 왼쪽 **deploy** → 오른쪽 **Run workflow** → 브랜치 `main` → **Run workflow**.
2. 하는 일: 이미지 빌드(모델 가중치를 받아 넣음, 처음에는 30~40분) → ECR 푸시 → CloudFormation 스택 `aws-feelody-app` 배포 → `/health` 확인 → 동작 확인용 문장 두 개로 `/recommend` 호출.
3. 역할 변수가 없으면 경고만 남기고 건너뜁니다(빨간불 아님).

## 4. 주소 확인

- Actions 실행 화면 아래 **Summary**에 `주소: https://xxxx.lambda-url.ap-southeast-2.on.aws/`, ECR 이미지 크기와 월 저장 비용, 첫 요청 시간이 나옵니다.
- 또는 CloudFormation → `aws-feelody-app` → **출력** → `FunctionUrl`.
- 주소를 열면 한국어 데모 페이지가 나옵니다. 첫 요청은 컨테이너가 뜨고 모델을 읽느라 오래 걸립니다(콜드 스타트).

## 5. 비용 확인

콘솔 오른쪽 위 계정 이름 → **Billing and Cost Management**에서:

1. **홈**: 이번 달 예상 금액과 남은 크레딧.
2. **Free Tier**(프리 티어): 서비스별 무료 사용량을 얼마나 썼는지. Lambda GB-초가 40만에 가까워지면 끄세요.
3. **Bills**(청구서): 이번 달 서비스별 금액. ECR(Elastic Container Registry) 말고 다른 항목이 0보다 크면 이상한 것입니다.
4. **Cost Explorer**: 날짜별·서비스별 그래프 (처음 켜면 데이터가 쌓이는 데 하루 걸림).
5. **Budgets**: `aws-feelody-monthly`의 실제·예상 금액.

## 6. 끄기와 지우기

### 잠시 끄기 (주소는 유지)

Lambda → 함수 `aws-feelody` → **구성** → **동시성** → **편집** → **예약 동시성 0** → 저장.
모든 요청이 거절되고 Lambda 비용은 0이 됩니다. 차단 장치가 작동했을 때도 이렇게 0이 되어 있습니다.

**다시 켜기**: 같은 화면에서 예약 동시성을 `2`로 바꿉니다. (deploy를 다시 돌려도 동시성은 바뀌지 않으니 콘솔에서 바꾸세요.)

### 전부 지우기 (남는 비용 0)

1. **앱 스택 삭제**: CloudFormation → `aws-feelody-app` 선택 → **삭제**. Lambda 함수, Function URL, 로그 그룹, 경보, SNS, 차단 함수가 지워집니다. `DELETE_COMPLETE`까지 기다립니다.
2. **ECR 비우기**: ECR(Elastic Container Registry) → 리포지토리 `aws-feelody` → 이미지 전체 선택 → **삭제**. (준비 스택을 지우면 함께 지워지지만, 확실히 하려고 먼저 비웁니다.)
3. **준비 스택 삭제**: CloudFormation → `aws-feelody-bootstrap` → **삭제**. ECR 저장소, 배포 역할, 차단 함수 역할, 예산 알림, OIDC 공급자(`CreateOIDCProvider=true`로 만들었다면)가 지워집니다.
4. **남은 것 확인** (모두 시드니 리전에서):
   - Lambda 함수 목록에 `aws-feelody`로 시작하는 것이 없는지
   - ECR 리포지토리 목록에 `aws-feelody`가 없는지
   - CloudWatch → 로그 그룹에 `/aws/lambda/aws-feelody`로 시작하는 것이 없는지 (있으면 선택해 삭제)
   - IAM → 자격 증명 공급자에 `token.actions.githubusercontent.com`이 남았다면, 다른 곳에서 쓰지 않을 때 삭제
5. **GitHub 정리**: 저장소 Settings → Variables에서 `AWS_DEPLOY_ROLE_ARN` 삭제.
6. 다음 날 Billing → **Bills**에서 새 비용이 없는지 한 번 더 봅니다.

## 문제 해결

| 증상 | 원인 | 해결 |
| --- | --- | --- |
| 배포 중 `ReservedConcurrentExecutions ... below its minimum value` | 새 계정은 계정 전체 동시성 한도가 작아(예: 10) 예약 동시성을 걸 수 없음 | 저장소 변수 `RESERVED_CONCURRENCY=0`으로 다시 실행(동시성 상한 없이 배포, 대신 차단 장치·요청 제한만 남음). 한도 상향은 Service Quotas → Lambda → Concurrent executions |
| `MemorySize` 값 오류 | 새 계정은 함수 메모리가 3,008MB로 제한될 수 있음 | `LAMBDA_MEMORY_MB`를 3008 이하로 |
| `/recommend`가 수백 초 걸리거나 시간 초과 | 모델 파일 + 실행 메모리가 Lambda 메모리를 넘어 모델을 계속 다시 읽음 | 기본값(작은 모델)으로 다시 배포. `/health`의 `memory_mb`에서 `MemAvailable`이 넉넉한지 확인 |
| `Not authorized to perform sts:AssumeRoleWithWebIdentity` | main이 아닌 브랜치에서 실행했거나 ARN 오타, 또는 저장소 이름이 다름 | main에서 실행, 변수 값과 준비 스택의 `GitHubRepo` 확인 |
| 위 오류인데 브랜치·ARN이 맞음 | GitHub가 sub를 `repo:이름@계정번호/저장소@저장소번호:ref:...` 형식으로 보냄 (CloudTrail → 이벤트 기록 → `AssumeRoleWithWebIdentity`의 사용자 이름에서 확인) | 준비 스택 파라미터 `GitHubOwnerId`·`GitHubRepoId`가 그 번호와 같은지 확인 (템플릿은 두 형식을 모두 허용) |
| 데모가 갑자기 `429`·`503` 같은 오류로 거절 | 차단 장치가 동시성을 0으로 바꿈 (Lambda 동시성 화면에서 확인) | 원인(과다 요청)을 로그에서 확인한 뒤 "다시 켜기" |
| 첫 요청이 시간 초과 | 콜드 스타트 + 낮은 vCPU | 한 번 더 요청. 계속되면 메모리 상향(무료 사용량이 빨리 닳음) |
| 배포는 됐는데 이미지가 없다는 오류 | 수명 주기 규칙이 이전 이미지를 지움 (배포 도중 실패한 경우) | deploy를 다시 실행 |

## 메모리를 정한 방법

Lambda는 메모리에 비례해 CPU를 줍니다(1,769MB = 1 vCPU, 최대 10,240MB = 6 vCPU). 이 서비스는 LLM 생성이 CPU를 많이 쓰므로 vCPU가 지연을 좌우합니다.
3,008MB(약 1.7 vCPU)는 새 계정에서도 대개 허용되고, 하루 3,600초 차단선이 무료 사용량 안에 들어가는 값입니다.
지연은 GitHub 러너에서 컨테이너에 CPU 2개·메모리 3,008MB 제한을 걸어 쟀습니다(README "측정 결과"). **Lambda 자체에서는 아직 재지 못했습니다.**
