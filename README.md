# Toss Trading

토스증권 공식 Open API를 활용하는 개인용 퀀트 주식 자동매매 플랫폼 프로젝트입니다.

기본 터미널은 토스증권을 연결하면 실제 보유종목, 현재가, 일봉을 표시합니다. 합성 데이터 기반 백테스트와 모의매매는 연구 메뉴에서 사용할 수 있습니다.

## 개인 운영 방식

Windows와 Debian에서 같은 비공개 GitHub `master` 브랜치로 개발합니다. Debian 홈 서버의 운영 Compose는 하나이며 테스트 DB는 분리합니다. 배포는 테스트를 통과한 커밋으로 수행합니다. 홈 서버 초기 설정과 자동 배포·복구 설계는 [Debian 배포 계획](docs/DEPLOYMENT.md)을 따릅니다.

## 로컬 실행

`infra/.env.example`을 `infra/.env`로 복사해 임의의 긴 PostgreSQL 비밀번호를 설정합니다. 기존 `infra/.env`가 있다면 값을 유지합니다. 로컬 기본 주소는 `http://127.0.0.1:8080`입니다. 포트를 바꾸면 `APP_PORT`와 `APP_ALLOWED_ORIGIN`을 함께 맞춥니다.

```powershell
docker compose --env-file infra/.env -p toss-mvp -f infra/app.compose.yaml up -d --build --wait
docker compose --env-file infra/.env -p toss-mvp -f infra/app.compose.yaml exec app /app/.venv/bin/python -m toss_trading.admin
```

두 번째 명령에서 관리자 이름과 비밀번호를 한 번 입력합니다. 이후 브라우저에서 로그인합니다. 합성 시뮬레이션은 **합성 연구** 메뉴에서 데이터를 생성한 뒤 사용할 수 있습니다. Paper를 실행하려면 가상 계좌와 위험 정책을 먼저 만듭니다. 백테스트와 Paper 작업은 별도 worker가 처리합니다.

관리자 비밀번호를 잊으면 로컬 Docker에 접근할 수 있는 터미널에서 `docker exec -it toss-mvp-app-1 /app/.venv/bin/python -m toss_trading.admin --reset-password`를 실행합니다. 기존 아이디와 새 비밀번호를 입력하면 비밀번호가 바뀌고 기존 관리자 로그인 세션이 취소됩니다.

복구 대기 상태에서는 기존 원장과 가상 미체결 주문을 확인합니다. 예약을 해제한 뒤 동일 계좌에 새 실행을 승인하면 마지막 평가·원장 사건 이후부터 이어집니다. 전체 비상 정지는 DB에 유지되며 현재 관리자 화면에서는 해제할 수 없습니다.

## 백업 및 복원 확인

다음 명령은 운영과 별도의 `toss-trading-test` Compose에서 복원 절차를 시험합니다. 먼저 별도 비밀번호를 담은 테스트 환경 파일로 `infra/compose.yaml`의 테스트 PostgreSQL을 기동합니다. 백업은 테스트 컨테이너 안에 만들고 새 시험 DB로 복원합니다. 운영 백업은 Git 밖에 암호화해 보관합니다.

```powershell
$testEnv = Join-Path $env:USERPROFILE '.config/toss-trading/test.env'
docker compose --env-file $testEnv -p toss-trading-test -f infra/compose.yaml exec -T postgres pg_dump -U toss_trading_test -Fc -f /tmp/toss-trading-test.dump toss_trading_test
docker compose --env-file $testEnv -p toss-trading-test -f infra/compose.yaml exec -T postgres createdb -U toss_trading_test toss_restore_drill
docker compose --env-file $testEnv -p toss-trading-test -f infra/compose.yaml exec -T postgres pg_restore -U toss_trading_test --exit-on-error -d toss_restore_drill /tmp/toss-trading-test.dump
```

## 토스증권 읽기 전용 연결 점검

1. PC의 [토스증권 WTS](https://www.tossinvest.com/)에 로그인합니다. **설정 → Open API**에서 Client ID와 Client Secret을 발급하거나 기존 키를 확인합니다.
2. **설정 → Open API → 허용 IP 관리**에서 점검을 실행할 PC 또는 서버의 인터넷 출구 공인 IP를 등록합니다. VPN이나 실행 서버가 바뀌면 그 환경의 출구 IP를 확인합니다.
3. 저장소 루트의 PowerShell에서 아래 명령을 실행합니다. 키가 환경변수에 없으면 두 값을 숨김 입력으로 받습니다. 환경변수를 사용한다면 해당 세션에 `TOSS_CLIENT_ID`와 `TOSS_CLIENT_SECRET`을 함께 설정합니다.

```powershell
uv run --project backend --locked python -m toss_trading.adapters.toss.probe --symbol 005930
```

계좌가 여러 개면 기본 동작은 중단입니다. 계좌 식별자 오름차순에서 확인하려는 계좌가 어느 위치인지 확실할 때만 `--account-index`에 1부터 시작하는 위치를 지정합니다. `401`은 키와 클라이언트 활성 상태, `403`은 허용 IP를 확인합니다. 결과에는 성공·실패 코드만 표시합니다. `KRW_BUYING_POWER_OK`는 원화 매수 가능 금액 조회 성공을 뜻합니다.

공개 약관은 시세 이용을 본인 매매 목적으로 제한합니다. 과거 일봉의 로컬·백업 보존 기간은 공개 자료에서 확인되지 않아 운영 저장을 활성화하지 않습니다. [인증 가이드](https://developers.tossinvest.com/docs/auth), [공식 약관](https://home.tossinvest.com/ko/terms/v2?id=752).

### 관리자 화면에서 실제 시세로 Paper 미리보기

읽기 점검을 통과한 PC의 PowerShell에서 기존 로컬 Compose 프로젝트에 토스증권 미리보기를 추가할 수 있습니다. 키는 숨김 입력으로 받아 이 실행에만 전달합니다. 같은 키로 별도의 점검 프로세스를 동시에 실행하지 않습니다.

```powershell
$env:TOSS_CLIENT_ID = [System.Net.NetworkCredential]::new('', (Read-Host 'Toss Client ID' -AsSecureString)).Password
$env:TOSS_CLIENT_SECRET = [System.Net.NetworkCredential]::new('', (Read-Host 'Toss Client Secret' -AsSecureString)).Password
try {
    docker compose --env-file infra/.env -p toss-mvp -f infra/app.compose.yaml -f infra/toss-paper.compose.yaml up -d --build --wait
} finally {
    Remove-Item Env:TOSS_CLIENT_ID, Env:TOSS_CLIENT_SECRET
}
```

관리자로 로그인해 **실제 시세** 메뉴에서 종목과 지정가를 입력합니다. 정규장 연속 거래 시간에 미리보기를 시작한 뒤 **후속 시세 확인**으로 조건을 판정합니다. 종가 단일가 시작 시각을 확인할 수 없는 날은 판정하지 않습니다. 이 미리보기는 시세와 판정을 표시하며 주문·원장에 기록하지 않습니다. 기본 Compose 파일로 앱을 다시 생성하면 이 연결이 해제됩니다.

같은 화면에서 실제 시세용 가상 계좌와 위험 정책을 만든 뒤 **가상 주문 접수**를 선택합니다. 주문을 접수하면 가상 현금 또는 수량을 예약합니다. **체결 조건 확인**은 주문 이후 관측된 시세가 지정가에 닿을 때만 가상 체결을 원장에 기록합니다. 다음 날 조회한 미체결 주문은 만료되어 예약이 해제되며, 언제든 잔량 취소를 요청할 수 있습니다. 수수료와 세금은 화면에 표시한 모의 비용을 사용합니다. 원장에는 가상 지정가와 체결액을 기록하고 증권사 원시 시세는 저장하지 않습니다.

이미 다른 프로그램이 8080을 사용 중이면 Compose 실행 전에 같은 PowerShell에서 `$env:APP_PORT = '8081'`과 `$env:APP_ALLOWED_ORIGIN = 'http://127.0.0.1:8081'`을 함께 지정합니다. 브라우저도 같은 주소로 접속합니다.

### 관리자 화면에서 첫 수동 실주문

수동 실주문은 기본 비활성입니다. 운영자가 켜려면 위의 토스증권 Compose 실행 블록에서 `docker compose` 실행 전에 `$env:APP_TOSS_LIVE_MANUAL = 'true'`를 지정하고, `finally`에서 키와 함께 `Env:APP_TOSS_LIVE_MANUAL`을 지웁니다. 기존 로컬 주소가 `http://127.0.0.1:45174`라면 `APP_PORT`와 `APP_ALLOWED_ORIGIN`을 그 주소에 맞춥니다. `up -d --build --wait` 단계가 끝난 뒤 브라우저를 새로고침합니다.

**실주문** 메뉴에서 최초 1건의 국내 지정가 주문과 한도를 입력합니다. **주문 내용 확인** 화면에서 마스킹된 위탁계좌, 종목, 수량, 지정가와 한도를 확인하고, `실주문 전송`을 직접 입력해야 토스증권에 제출합니다. 주문액에는 비용이 포함되지 않으므로 별도로 비용 여유액을 입력합니다. 이 첫 주문 모드는 정규장 연속 거래 시간에 작동하며, 연결된 위탁계좌가 하나이고 조회 가능한 미체결·당일 주문과 앱의 미결·접수 기록이 없어야 합니다. 이 경로의 위험 예산은 주문 단위입니다.

접수 결과가 불명확하면 자동 재전송을 차단합니다. 주문 접수 뒤 체결·정정·취소는 토스증권에서 확인합니다. **실주문 전송 정지**는 새 주문만 막습니다. 동일 계좌에서 토스증권으로 동시에 별도 주문을 접수하면 계좌 조회 이후 상태가 바뀔 수 있으므로 첫 주문 검증 동안 추가로 주문하지 않습니다.

## 시작 전 읽을 문서

| 문서 | 내용 |
| --- | --- |
| [AGENTS.md](AGENTS.md) | 모든 작업의 공통 지침과 안전 규칙 |
| [진행 상태](docs/PROJECT_STATUS.md) | 실제 완료 및 검증 상태 |
| [로드맵](docs/ROADMAP.md) | 다음 개발 단계와 완료 기준 |
| [주요 결정](docs/DECISIONS.md) | 결정의 근거와 변경 이력 |
| [알려진 문제](docs/KNOWN_ISSUES.md) | 미해결 사항 |
| [보안](docs/SECURITY.md) | 비밀정보, 외부 스킬, 주문 안전성 |

2단계 기술 조사: [토스 공식 API](docs/research/TOSS_API.md), [기능 범위](docs/research/API_CAPABILITIES.md), [오픈소스 비교](docs/research/OPEN_SOURCE_REVIEW.md), [Client 방식](docs/research/API_CLIENT_COMPARISON.md), [시장 데이터](docs/research/MARKET_DATA_SOURCES.md), [기술 제약](docs/research/TECHNICAL_LIMITATIONS.md).

3단계 서비스 기획: [PRD](docs/PRD.md), [기능 요구사항](docs/FUNCTIONAL_REQUIREMENTS.md), [비기능 요구사항](docs/NON_FUNCTIONAL_REQUIREMENTS.md), [사용자 스토리](docs/USER_STORIES.md), [MVP 범위](docs/MVP_SCOPE.md), [관리자 화면 계획](docs/UI_SCREEN_PLAN.md), [전략·백테스트 요구사항](docs/TRADING_STRATEGY_REQUIREMENTS.md). 이 문서의 MVP/V1/V2/V3는 제품 범위이고, 로드맵 0~6은 개발 작업 단계입니다.

CTO의 MVP 추천안은 **합성 데이터 → 참조 전략 1개 → 재현 백테스트·비교 → 가상 계좌·자체 Paper → 5개 최상위 관리자 화면**입니다. V1에서 토스 국내 시세를 읽는 Paper, V2에서 미국·환율·스크리닝·복수 전략, V3에서 AI 연구 보조를 고려합니다. 실제 주문 기능은 별도 사용자 승인과 기술 심사 대상이며 현재 범위에 없습니다.

## 현재 작업 방식

- 공식 API 문서와 최신 라이브러리 문서를 확인한 후 설계합니다.
- 작은 검증 가능한 단위로 테스트, 구현, 리뷰, 결과 기록을 진행합니다.
- 프로젝트 범위 역할 설정은 `.codex/agents/`에 보관합니다. 이 대화 환경에서 해당 설정을 지정해 호출하는 기능은 확인되지 않았으므로, 필요할 때 역할 지침을 작업 요청에 명시해 사용합니다.
- `tossinvest-skill`은 프로젝트 안전 규칙에 따라 실행이 금지됩니다.

## 공식 자료

- [토스증권 Open API 개발자 문서](https://developers.tossinvest.com/docs)
- [Codex Subagents 공식 문서](https://learn.chatgpt.com/docs/agent-configuration/subagents)
