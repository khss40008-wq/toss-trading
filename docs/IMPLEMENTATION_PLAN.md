# 국내 일봉 Mock MVP 구현 계획

이 문서는 합성 MVP 구현 이력을 보존한다. 후속 실계좌 운영 작업은 [실계좌 운영 우선순위](ROADMAP.md#실계좌-운영-우선순위)와 [이어받기 체크포인트](PROJECT_STATUS.md#이어받기-체크포인트)를 따른다.

홈 서버 준비의 선행 조건은 로컬 주문 조회 검증과 보안 정리다. 최초 배포는 신규 운영 DB와 관리자 계정으로 시작한다. 별도 테스트 DB에서 후보 커밋을 검증하고, 준비 상태·롤백·영속 정지 확인 이후 자동 배포를 활성화한다. 최초 명령과 자동 배포 작업 계약은 [Debian 배포 계획](DEPLOYMENT.md)에 있다.

작성일: 2026-12-09. 대상: 승인된 국내 일봉 우선 MVP. 설계: [시스템 아키텍처](architecture/SYSTEM_ARCHITECTURE.md), [DB](architecture/DATABASE_DESIGN.md), [내부 API](architecture/API_DESIGN.md), [가상 주문 상태기계](architecture/ORDER_STATE_MACHINE.md). 이 문서는 다음 개발 단계의 작업 계약이며 현재 제품 코드를 구현하지 않는다.

> 구현자는 각 작은 단위에서 **실패 테스트 → 최소 구현 → 통과 → 회귀 시험 → 리뷰·검증 기록**을 반복한다. 금융·보안 경계는 구현 담당자와 다른 리뷰어가 검토한다. 사용자는 독립 역할을 필요한 때만 쓰고 CTO가 통합한다.

## 공통 작업 규칙

- `tossinvest-skill`, 외부 저장소 코드, 실제 API 인증·시세·주문 호출을 실행하지 않는다. MVP에 브로커 주문 Client/URL/키/실거래 토글을 추가하지 않는다.
- 사용자 승인과 별개인 문서화·Mock 구현은 진행한다. 외부 가입·유료 서비스·인증정보·실거래·서버 배포는 각각 별도 결정이 필요하다. 기술 버전은 [시스템 설계의 기준 핀](architecture/SYSTEM_ARCHITECTURE.md)을 A 작업에서 설치·잠금·Windows/Linux 시험 후 확정한다.
- 합성 성과는 엔진 정확성 시험 결과로만 표시한다. 당시 사용 가능 시점, 데이터·전략·비용·코드 버전·시드를 결과에 묶고 동일 종가 체결을 금지한다. 원장 금액은 Decimal/NUMERIC으로 계산한다.
- 각 작업은 단일 소유자가 변경 파일을 맡는다. 동일 파일 병렬 수정 금지. 완료는 명시된 검증 명령의 실제 통과와 독립 리뷰·상태 기록을 뜻한다. 현재는 명령을 실행하지 않았다. 아래 경로는 저장소 루트 기준이다. Python 명령은 루트에서 backend를 편집 가능 설치한 환경으로, npm 명령은 `frontend/` 작업 디렉터리에서 실행한다.

## 작은 검증 단위와 선행 관계

| 작업 | 선행·예상 변경 파일 | 먼저 작성할 실패 테스트와 확인 방법 | 완료 기준 |
| --- | --- | --- | --- |
| **A1. 패키지·테스트 뼈대** | 설계 문서 승인. `backend/pyproject.toml`, `backend/src/toss_trading/__init__.py`, `backend/tests/`, `frontend/package.json`, `frontend/src/`, `infra/` | 백엔드 패키지 import 스모크와 프론트 빌드 스모크. 루트에서 `python -m pytest backend/tests`, `frontend/`에서 `npm run build` | 선택 버전 잠금 파일과 Windows/Linux 설치·빌드 호환성 기록. 비밀정보·주문 경로 없음 |
| **A2. 설정·관리자 인증 경계** | B1. `backend/src/toss_trading/api/auth.py`, `backend/src/toss_trading/api/main.py`, `backend/src/toss_trading/application/settings.py`, `backend/src/toss_trading/admin.py`, `backend/tests/unit/test_settings.py`, `backend/tests/integration/test_auth.py` | 기본 비밀번호 없음, 로컬 CLI 1회 초기화, 사전 세션 없는 로그인 CSRF/Origin·속도 제한, 비인증 변경 401, 세션 폐기, health 준비 응답, 무효 설정 기동 거부, 가짜 비밀정보 로그 0건. 루트에서 `python -m pytest backend/tests/unit backend/tests/integration` | Argon2id 관리자 해시·DB 세션·민감정보 제거, 실거래 설정 없음; 독립 보안 리뷰 |
| **B1. 스키마·원장 제약** | A1. `backend/src/toss_trading/adapters/persistence/models/`, `backend/migrations/`, `backend/tests/integration/test_schema.py` | 유일 키/금액 제약 위반, `admin_user`·`admin_session`, Alembic upgrade/복원 시험. 루트에서 `python -m pytest backend/tests/integration/test_schema.py` | MVP 테이블·FK·유일/검사 제약, Windows/Linux PostgreSQL 동일 마이그레이션 |
| **B2. 합성 공급자·품질 게이트** | B1. `backend/src/toss_trading/domain/market/`, `backend/src/toss_trading/adapters/synthetic/`, `backend/src/toss_trading/application/market_data.py`, `backend/tests/unit/test_synthetic_data.py` | 고정 시드·정규화 해시의 Windows/Linux 일치, 결측·중복·역순·권리 미확인 차단, 네트워크 차단. 루트에서 `python -m pytest backend/tests/unit/test_synthetic_data.py` | 국내 합성 일봉·달력·가용 시점·공급원/품질 버전 생성; 실제 데이터 적재 0건 |
| **C1. Strategy Interface·버전** | B2. `backend/src/toss_trading/domain/strategy/{interface,registry,version}.py`, `backend/tests/unit/test_strategy_contract.py` | 동일 입력 결정적 신호, 미래 스냅샷 거부, 버전 불변·무효 파라미터 거부 | `evaluate(StrategyContext) -> StrategyDecision` 계약, 네트워크/DB 직접 접근 없음 |
| **C2. 기준 전략** | C1. `backend/src/toss_trading/domain/strategy/moving_average.py`, `backend/tests/unit/test_reference_strategy.py` | 이동평균 교차의 경계·누락 봉·무신호·파라미터 버전별 결정적 사례. Buy and Hold는 테스트의 손계산 비교 사례로 검토 | 등록 가능한 참조 전략 1개의 스키마·근거·버전. 수익성 주장 없음; C1 계약 회귀 통과 |
| **D1. 백테스트 사건 시계·가상 체결** | C1~C2, B2. `backend/src/toss_trading/domain/backtest/{clock,execution}.py`, `backend/tests/unit/test_backtest_timing.py` | 종가 신호의 동일 종가 체결 0건, 다음 가용 봉 체결, 휴장·결측 중단 | 사건 순서와 체결 모델이 결정적이고 Paper 체결과 구분됨 |
| **D2. 비용·성과·비교** | D1. `backend/src/toss_trading/domain/backtest/{costs,metrics,comparison}.py`, `backend/src/toss_trading/application/backtests.py`, `backend/tests/unit/test_backtest_metrics.py` | 손계산 표본으로 비용·CAGR·MDD·승률, 0거래 미정의, 다른 조건 비교 거부, 정규화 입력 해시의 Windows/Linux 일치 | 실행 입력/해시·거래 이력·기본 지표/가정 저장, 두 실행 비교 재현 |
| **E1. 가상 원장·주문 상태** | B1, D1. `backend/src/toss_trading/domain/portfolio/`, `backend/src/toss_trading/domain/paper/order.py`, `backend/src/toss_trading/adapters/persistence/paper_repository.py`, `backend/tests/unit/test_order_state.py`, `backend/tests/integration/test_ledger.py` | 불법 전이, 같은 키 중복, 부분체결 후 취소, 예약 현금·예약 수량·원장 재생·중단 주입 | 가상 주문·체결·원장·포지션을 단일 트랜잭션으로 처리. **시작 명령은 아직 차단** |
| **F1. 위험 게이트·비상 정지** | E1, B2. `backend/src/toss_trading/domain/risk/`, `backend/src/toss_trading/application/paper_commands.py`, `backend/tests/unit/test_risk.py`, `backend/tests/integration/test_paper_safety.py` | 한도 미설정·현금 부족·오래된 데이터·권리 만료·정지 후 신규 주문 0건 | 주문 전/체결 전 위험 재검증과 사유 기록. E1 엔진의 시작 차단은 F1 통과 후에만 해제; 독립 금융 안전 리뷰 |
| **F2. 복구·스케줄러** | F1. `backend/src/toss_trading/worker/scheduler.py`, `backend/src/toss_trading/application/recovery.py`, `backend/tests/integration/test_recovery.py` | 강제 종료·중복 작업·원장 불일치·데이터 공백·DB 장애 중 stop-all 실패 뒤 자동 재개 0건, 허위 성공 응답 0건 | Codex 없이 단일 worker가 실행되고 DB 장애 시 메모리 정지, 재시작은 `PAUSED_RECOVERY`로 안전 정지 |
| **G1. 내부 REST 계약** | A2, D2, F2. `backend/src/toss_trading/api/routes/{market,strategies,backtests,paper,risk,system}.py`, `backend/src/toss_trading/api/schemas/`, `backend/tests/contract/` | 권한 401/403, 멱등 키 충돌 409, 위험 차단 423, Decimal 문자열/합성 배지, 목록 페이지네이션 | [API 설계](architecture/API_DESIGN.md)의 MVP 경로와 오류 계약 통과, 브로커 주문 경로 0개 |
| **H1. 5개 최상위 UI** | G1. `frontend/src/app/`, `frontend/src/features/{dashboard,strategy,backtest,paper,operations}/`, `frontend/src/shared/`, `frontend/tests/e2e/` | Playwright: 로그인→전략 버전→백테스트→비교→Paper→정지, 합성/Paper 문구·권한·키보드 탐색 | 기본 흐름 완주, 차트 출처·시각·품질 표시, 실거래 토글/키 입력 0개 |
| **I1. 통합·Compose·복구** | A~H. `infra/compose.yaml`, `infra/*.Dockerfile`, `backend/tests/integration/`, `frontend/tests/e2e/`, `docs/PROJECT_STATUS.md` | `docker compose -f infra/compose.yaml config`; Mock E2E, DB 백업/복원, 디스크 부족·프로세스 종료, 네트워크 주문 송신 0건 | Linux Docker와 Windows 개발 경로 검증, N100 자원 실측·백업 복구 기록, 독립 보안/퀀트 리뷰 |

각 행의 테스트는 구현 전 실패를 확인한 뒤 최소 구현으로 통과시키고, 해당 모듈 관련 단위·통합 회귀를 다시 실행한다. I1의 홈 서버 배포는 **별도 사용자 승인 후** 수행한다. 승인 전에는 개발 환경과 격리된 Docker 시험까지만 한다.

## 작업 순서와 게이트

```text
A1 → B1 ─┬→ A2 ──────────────────────────┐
         └→ B2 → C1 → C2 → D1 → D2 ─────┼→ G1 → H1 → I1
              └──────────→ E1 → F1 → F2 ┘
```

1. A와 B에서 패키지·DB·합성 데이터의 짧은 수직 실행 경로를 만든다. C/D는 전략·백테스트를 붙여 작동하는 결과를 유지한다.
2. E1은 원장과 상태기계만 검증하며 Paper 시작은 **안전상 금지**한다. F1 위험 게이트 통과 후 시작을 허용한다. F2에서 독립 worker·복구를 붙인다.
3. G/H는 검증된 내부 계약 위에 관리자 화면을 얹는다. I에서 네트워크 주문 차단, 장애·복구·N100 자원을 검증한다.
4. 모든 금융·보안 변경은 독립 리뷰 후 통합한다. UI 화면/차트는 Playwright로 검증한다. 기준 성능·복구 수치와 데이터 보관 기간은 실제 자원 측정·권리 확인에 따라 결정 기록에 남긴다.

## MVP 이후

V1은 공식 이용 조건·비용·데이터 권리·키 권한·등록 IP와 사용자 승인이 먼저다. 그 뒤에만 동일 `MarketDataProvider` 계약의 `TossMarketDataProvider`를 별도 구현하고 시세 전용 허용 목록·호출/구독 예산·단일 토큰 갱신·공백 표시를 Mock 계약으로 검증한다. 실계좌 주문·잔고 조회는 Paper 복구에 사용하지 않는다. V2는 미국·환율·스크리닝·분봉 및 복수 전략을 실제 데이터 권리와 N100 부하 검증 후 붙인다. 실제 주문 기능은 별도 심사이고 AI 에이전트가 직접 실주문하지 않는다.
