# 시스템 아키텍처

확인일: 2026-12-09. 범위: 승인된 국내 일봉 우선 MVP. 이 문서는 설계이며 설치·실행·실 API 접속 승인이 아니다. 제품 범위는 [PRD](../PRD.md), 안전 규칙은 [AGENTS.md](../../AGENTS.md)를 따른다.

## 선택과 경계

| 대안 | 판단 |
| --- | --- |
| 모듈형 모놀리스, 단일 PostgreSQL, 프론트엔드 정적 빌드 | **채택.** 작은 운영 규모에서 원장 트랜잭션과 배포·복구 경계를 단순하게 유지한다. |
| 마이크로서비스와 메시지 브로커 | MVP에는 프로세스·네트워크 장애 지점과 운영 비용이 늘어난다. 도입하지 않는다. |
| 단일 거대 서비스 파일 | 초기 파일 수는 적지만 주문·전략·데이터 경계와 독립 테스트가 어려워진다. 도입하지 않는다. |

MVP는 `api` 프로세스, `worker` 프로세스, PostgreSQL, 정적 웹 자산으로 구성한다. `api`와 `worker`는 **같은 백엔드 패키지**를 사용한다. UI 요청과 장시간 백테스트·예약 실행을 별도 프로세스로 격리하되 마이크로서비스로 나누지 않는다. 백테스트 작업은 DB 작업 행의 상태와 작업자 소유권으로 조정한다. Redis·Kafka·Kubernetes는 없다. 단일 worker를 기본으로 하며 다중 worker의 경쟁 제어는 후속 검증 대상이다.

```mermaid
flowchart LR
  UI[React 관리자 UI] --> API[FastAPI REST]
  API --> APP[응용 서비스]
  WORKER[단일 Worker / Scheduler] --> APP
  APP --> DATA[Market Data Service]
  DATA --> SYN[Synthetic Provider - MVP]
  DATA -. V1 승인 후 .-> TOSS[Toss 시세 전용 Adapter]
  APP --> BACK[Backtest Engine]
  APP --> PAPER[Paper Trading Engine]
  BACK --> STRAT[Strategy Engine]
  PAPER --> STRAT
  BACK --> RISK[Risk Management]
  PAPER --> RISK
  PAPER --> ORDER[가상 Order Management]
  ORDER --> PORT[Portfolio / Ledger]
  APP --> DB[(PostgreSQL)]
  WORKER --> DB
  API --> DB
```

**금지 경계:** MVP 패키지·설정·Compose에는 브로커 주문 Client, 실계좌 주문 URL, 주문 전송 자격 증명, 실거래 전환 플래그가 없다. `TossMarketDataProvider`는 별도 V1 패키지/모듈 설계 자리만 예약하고 MVP 실행 그래프에서 import·인스턴스화하지 않는다. 구현 전 공식 약관·비용·데이터 권리·키 권한·IP를 확인해야 한다. AI 모델과 외부 스킬에는 주문/비밀정보 권한을 주지 않는다.

## 모듈 책임과 의존 방향

| 모듈 | 책임 | 의존·금지 |
| --- | --- | --- |
| Market Data Adapter | `Instrument`, `Candle`, `CalendarSession`, `DataProvenance`의 공급자 계약 | 도메인 타입만 참조. 주문·전략·DB 세션을 모름 |
| Synthetic Data Provider | 고정 시드의 합성 국내 일봉·달력·결측/오류 시험 자료 | Adapter 계약 구현. 외부 네트워크 없음 |
| Toss Market Data Provider | V1의 허용된 시세·종목·달력 읽기 경로, 호출 예산·토큰 단일 갱신·IP/429 안전 정지 | 공식 조건 확인과 별도 승인 후 추가. 실계좌 주문·잔고 조회와 주문 송신 금지 |
| Market Data Service | 공급자 선택, 권리 게이트, 시점/시간대 정규화, 품질·신선도 검증, 스냅샷 발행 | Adapter와 Persistence 포트 사용. 품질 불량은 명시적 거부 |
| Strategy Engine | 불변 버전·파라미터 검증, 시점 고정 입력에서 신호/판단 근거 생성 | Market Data 스냅샷·가상 계좌 조회 모델만 사용. 네트워크·DB 직접 접근 금지 |
| Backtest Engine | 과거 사건 시계, 주문 의도·체결 가정·비용·성과·재현 기록 | 동일 Strategy Interface 사용. 시간·체결 모델은 Paper와 별도 |
| Paper Trading Engine | 현재/합성 시계의 전략 평가, 가상 주문 생명주기·복구·정지 | Risk → 가상 Order Management → Portfolio 순서. 브로커 주문 포트 없음 |
| Order Management | 가상 주문 상태기계·중복 키·부분/미체결·취소/정정 | 가상 원장과 같은 DB 트랜잭션. 외부 주문 송신 없음 |
| Portfolio Management | 가상 현금 예약, 포지션·평균원가·실현/평가 손익의 원장 투영 | 원장을 기준으로 재구성; 파생 잔고는 캐시로 취급 |
| Risk Management | 주문 전 현금·보유·종목·금액·데이터 품질·비상정지 검증 | 미설정 정책은 차단. 결과와 사유를 이벤트로 기록 |
| Persistence | SQLAlchemy 저장소·Alembic 마이그레이션·단위 작업 트랜잭션 | 도메인에 ORM 모델을 노출하지 않음 |
| Scheduler | 거래일·시간대-aware 작업 발행, 단일 worker 소유권, 재시작 대조 | DB 작업 상태 사용. 재시작 뒤 자동 거래 재개 금지 |
| REST API | 로컬 관리자 인증, 명령/조회 분리, 페이지네이션·입력 검증·감사 | 응용 서비스 호출. ORM/Provider 직접 호출 금지 |
| Frontend | 5개 최상위 화면, Paper/합성 표시, 데이터 품질·중지 이유 | 내부 REST만 사용. 키 입력/실주문 UI 없음 |

호출 방향은 응용 서비스 → 백테스트/Paper → 전략 판단 및 위험 게이트 → 가상 주문/포트폴리오다. 도메인 타입·포트는 내부에 두고 공급자·DB 구현은 바깥에서 주입한다. 주문과 위험관리 사이의 순환을 피하도록 응용 서비스가 단계별 호출을 조정한다. 백테스트와 Paper는 공통 전략 판단 계약 및 비용 규칙을 재사용하지만 **동일 체결 엔진을 공유하지 않는다**. 백테스트는 역사 시계와 결정적 다음 가용 봉 체결, Paper는 도착 시각·품질·가상 유동성으로 처리한다.

전략 계약은 `evaluate(context: StrategyContext) -> StrategyDecision`인 순수 함수 형태다. `StrategyContext`에는 `decision_at`(UTC), 시장/종목·주기, `available_at <= decision_at`인 **확정 봉만** 담은 읽기 전용 스냅샷, 데이터셋/공급원·품질 버전, 불변 파라미터, 이전 전략 상태, 해당 가상 계좌의 현금·포지션 읽기 모델을 넣는다. MVP의 `StrategyDecision`은 `action=HOLD|TARGET_WEIGHT`, `instrument_id`, `target_weight`(0~1의 Decimal, HOLD면 없음), `reason_code`, 참조 봉 시각, 갱신할 전략 상태를 담는다. 응용 서비스가 목표 비중과 현재 포지션의 차이를 `OrderIntent(side, quantity, client_order_key)`로 변환하며 위험 게이트가 이를 검사한다. 주문 ID·외부 API 요청은 전략 판단에 담지 않는다. 누락·미확정 데이터면 `HOLD`와 사유 또는 명시적 오류를 반환한다. 같은 버전·입력·시드에서 같은 결정이 나와야 한다.

## 실행·복구와 운영

1. API는 관리자 입력을 검증하고 명령·감사 이벤트를 한 트랜잭션으로 기록한다. 응답이 불확실하면 클라이언트는 중복 키로 조회하고 무조건 재전송하지 않는다.
2. worker는 DB 작업을 소유하고 전략·데이터 버전을 고정한다. 모든 가상 주문은 위험 게이트를 통과해야 한다. 원장 이벤트와 주문 상태 변경은 한 트랜잭션으로 확정한다.
3. 재시작 시 미완료 작업·가상 주문·원장 투영을 대조하고 실행 상태를 `PAUSED_RECOVERY`로 둔다. 데이터 공백·원장 불일치가 있으면 관리자 확인 전 신규 주문은 0건이다. DB 접근 실패 중에는 worker가 메모리에서 즉시 신규 판단·체결을 차단하고, 재시작 후에도 DB 복구·대조·관리자 확인 전까지 정지를 유지한다. API는 DB 장애 중 비상정지 요청에 성공 응답을 허위 반환하지 않는다.
4. 공급자 권리 또는 데이터 신선도가 실패하면 신규 판단을 차단한다. V1 WebSocket 공백은 REST 재조회로 **과거 사건이 모두 복원됐다고 가정하지 않는다**.
5. 시간은 UTC로 저장하고 거래소별 달력·시간대로 판단한다. 관리자 UI는 시세 기준 시각, 수집 시각, 공급원, 합성 여부를 표시한다.

N100(설치 RAM 16GB·SSD 512GB·Proxmox·Docker·Tailscale)은 배치 목표다. 실제 VM/컨테이너 가용량, OS, 공인 IP, 백업·UPS는 미확인이다. worker 동시 백테스트 1건을 초기 운영 상한 **설계 기본값**으로 두고 실측 후 조정한다. PostgreSQL 볼륨과 백업은 분리하고 복구 드릴을 MVP 완료 조건으로 둔다. Tailscale은 접속 경로일 뿐 관리자 인증을 대체하지 않는다.

## 기준 버전과 검증 수준

아래는 2026-12-09 공식 배포 페이지에서 확인한 **설계 기준 핀**이다. 아직 설치·의존성 해결·Windows/Linux 빌드·통합 시험은 하지 않았다. 구현 A에서 잠금 파일을 만들고 실제 조합을 설치·시험하여 충돌이 있으면 결정 기록을 갱신한다. 프리릴리스는 사용하지 않는다.

| 영역 | 기준 버전 | 근거 |
| --- | --- | --- |
| Python | 3.14.11 | [공식 버전 목록](https://www.python.org/doc/versions/) |
| FastAPI / Uvicorn | 0.166.0 / 0.56.0 | [FastAPI PyPI](https://pypi.org/project/fastapi/), [Uvicorn PyPI](https://pypi.org/project/uvicorn/) |
| argon2-cffi | 25.1.0 | [PyPI](https://pypi.org/project/argon2-cffi/); 관리자 비밀번호 Argon2id 해시 |
| SQLAlchemy / Alembic / psycopg | 2.0.59 / 1.20.1 / 3.3.10 | [SQLAlchemy](https://pypi.org/project/SQLAlchemy/2.0.59/), [Alembic](https://pypi.org/project/alembic/), [psycopg](https://pypi.org/project/psycopg/) |
| PostgreSQL | 18.7 | [공식 릴리스](https://www.postgresql.org/docs/release/18.7/) |
| pandas / NumPy | 3.1.2 / 2.5.5 | [pandas](https://pypi.org/project/pandas/), [NumPy](https://pypi.org/project/numpy/) |
| HTTPX / pytest | 0.29.0 / 9.2.0 | [HTTPX](https://pypi.org/project/httpx/), [pytest](https://pypi.org/project/pytest/) |
| Node.js / React·React DOM | 26 LTS / 19.3.1 | [Node 릴리스](https://nodejs.org/en/about/previous-releases), [React](https://www.npmjs.com/package/react), [React DOM](https://www.npmjs.com/package/react-dom) |
| TypeScript / Vite | 7.0.2 / 8.4.2 | [TypeScript](https://www.npmjs.com/package/typescript), [Vite](https://www.npmjs.com/package/vite) |
| Lightweight Charts / Playwright Test | 5.3.0 / 1.65.2 | [차트](https://www.npmjs.com/package/lightweight-charts), [Playwright](https://www.npmjs.com/package/@playwright/test) |
| Docker Compose | Compose Specification; 호스트 CLI 버전은 A 단계에서 실측 | [공식 Compose 사양](https://docs.docker.com/reference/compose-file/). `version:` 필드는 쓰지 않는다 |

UI는 React·TypeScript와 소규모 CSS 토큰/접근 가능한 기본 컴포넌트로 시작한다. 금융 분석 화면에 맞춰 표의 숫자 정렬, 시각·통화·출처의 읽기 쉬운 표시, 합성/Paper 상태 배지, 차트와 거래 이력의 연결을 기본 디자인 규칙으로 둔다. 색상 토큰은 추후 다크 모드와 반응형 배치를 지원하도록 분리한다. shadcn/ui 생성 코드는 MVP 필수 의존성으로 두지 않는다. 필요하면 외부 코드 보안·라이선스 검토 후 도입한다. pandas/NumPy는 연구·집계 경계에서 사용하며 금액·수량·수수료·손익의 **원장 계산에는 Decimal/NUMERIC**을 사용한다. FastAPI의 요청 단위 세션과 수명주기, SQLAlchemy 2.0의 타입 매핑·제약 방식은 [Context7이 연결한 FastAPI 공식 문서](https://fastapi.tiangolo.com/tutorial/dependencies/dependencies-with-yield/)와 [SQLAlchemy 공식 문서](https://docs.sqlalchemy.org/en/20/orm/declarative_tables.html)를 기준으로 검토했다.

## 저장소 구조 제안

```text
backend/
  pyproject.toml
  src/toss_trading/
    domain/{market,strategy,backtest,paper,risk,portfolio}/
    application/{commands,queries,jobs}/
    adapters/{synthetic,persistence}/        # V1에서 toss_market_data 추가
    api/{routes,schemas,auth}/
    worker/
  migrations/                              # Alembic
  tests/{unit,integration,contract}/
frontend/
  package.json
  src/{app,features,shared}/
  tests/e2e/
infra/{compose.yaml,backend.Dockerfile,frontend.Dockerfile}/
docs/{architecture,research}/
```

경로와 파일명은 구현 계획의 소유 범위를 따른다. Windows 개발은 네이티브 Python/Node와 별도 PostgreSQL 또는 Docker Compose 중 하나를 선택해 같은 테스트를 실행하고, Linux 운영은 Compose로 검증한다. 코드·마이그레이션·테스트·문서는 한 Git 저장소에 보관한다. [DB 설계](DATABASE_DESIGN.md), [API 계약](API_DESIGN.md), [주문 상태기계](ORDER_STATE_MACHINE.md), [구현 계획](../IMPLEMENTATION_PLAN.md)을 함께 읽는다.
