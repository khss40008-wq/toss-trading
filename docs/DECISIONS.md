# 주요 결정 기록

## D-001: 모의매매 우선

- 날짜: 2026-12-09
- 결정: 모든 개발·테스트는 모의매매 또는 Mock으로 수행한다. AI 에이전트의 실계좌 주문 실행은 금지한다.
- 근거: 잘못된 주문은 금전 손실로 이어질 수 있고, 사용자 절대 안전 규칙이 이를 명시한다.

## D-002: 프로젝트 범위 역할 파일

- 날짜: 2026-12-09
- 결정: 공식 Codex 형식인 `.codex/agents/<role>.toml`에 역할별 `name`, `description`, `developer_instructions`를 둔다. 모델은 고정하지 않는다.
- 근거: [공식 Subagents 문서](https://learn.chatgpt.com/docs/agent-configuration/subagents)는 프로젝트 범위 사용자 정의 에이전트 파일을 설명한다. 모델 고정은 가용 모델 및 사용량에 불필요한 제약을 준다.
- 한계: 현재 대화의 `spawn_agent` 인터페이스에는 `agent_type` 인자가 없다. 이 대화에서 역할 파일 자동 적용은 확인되지 않았다. 역할 지침을 명시한 위임이 대체 방식이다.

## D-003: 외부 스킬 격리

- 날짜: 2026-12-09
- 결정: `tossinvest-skill`은 정적 문서 참고만 허용하고 스크립트 실행을 금지한다.
- 근거: 자연어 위임에 의한 실거래 안내, 라이브 주문 경로, 자격 증명 및 토큰 캐시 접근이 프로젝트 정책과 충돌한다. 상세 검토는 `SECURITY.md`에 있다.

## D-004: 공식 문서 우선

- 날짜: 2026-12-09
- 결정: 번들된 토스 API 사양은 과거 스냅샷으로 취급하고 실제 구현 전에 공식 최신 문서로 재검증한다. 라이브러리는 Context7과 공식 원문으로 확인한다.
- 근거: 설치된 스킬의 OpenAPI 스냅샷은 2026-09-08 기준이라고 표시되어 있다.

## D-005: 좁은 직접 구현 Client를 우선 후보로 선정

- 날짜: 2026-12-09
- 결정: 다음 설계 단계에서는 필요한 엔드포인트만 다루는 얇은 Python REST Client와 별도 WebSocket 계층을 기본안으로 삼는다. 공식 OpenAPI/AsyncAPI는 계약 검증 기준이다. 제품 코드나 의존성 설치는 아직 하지 않는다.
- 근거: [Client 비교](research/API_CLIENT_COMPARISON.md)는 생성기의 코드량·스키마 지원 검증 비용과 외부 라이브러리의 유지보수·보안 의존을 비교했다. [공식 생성기 문서](https://openapi-generator.tech/docs/generators/python/)와 [토스 명세](https://openapi.tossinvest.com/openapi-docs/latest/openapi.json)를 2026-12-09 확인했다.

## D-006: 백테스트 데이터와 실시간 거래 데이터를 분리

- 날짜: 2026-12-09
- 결정: 토스 캔들만으로 전체 시장의 생존 편향 없는 장기 백테스트가 충분하다고 가정하지 않는다. 국내 일봉은 KRX·공공데이터포털, 미국 일봉은 권리와 비용을 확인한 외부 공급자를 후보로 둔다. KRX 계약 종료 후 데이터 이용 금지·제3자 제공 금지·화면 출처표시 및 공공데이터포털의 변경금지·재배포 금지를 공급자별 설계 게이트로 둔다. 권리 확인 전 수집·가공·표시는 하지 않고 가입·결제도 하지 않는다.
- 근거: [시장 데이터 조사](research/MARKET_DATA_SOURCES.md). 토스의 200봉 한도와 데이터 범위의 미확인 사항, KRX의 2010년 이후 일별 자료를 2026-12-09 확인했다.

## D-007: 위험 스킬의 비활성화는 별도 설정 변경으로 분리

- 날짜: 2026-12-09
- 결정: `tossinvest-skill`은 계속 실행 금지다. 공식 `skills.config`로 비활성화하고 새 세션에서 실제 적용을 확인하는 방식을 우선 권고한다. 이번 조사 단계에서는 설정 변경·삭제를 하지 않는다.
- 근거: [보안 검토](SECURITY.md), [Codex Skills 문서](https://learn.chatgpt.com/docs/build-skills) (2026-12-09 확인).

## D-008: 인증정보 없는 수직 MVP를 추천

- 날짜: 2026-12-09
- 결정: 2026-12-09 사용자가 **국내 일봉 우선 MVP**를 승인했다. 소수 합성 종목, 참조 전략 1개, 재현 백테스트와 기본 비교, 전용 가상 계좌, 자체 Paper 엔진, 5개 최상위 관리자 화면은 CTO 구현 기본값이다. 분봉·미국 주식은 확장 가능 구조만 설계한다. 실제 데이터·위험 한도 수치·비용·실거래 결정은 남아 있다.
- 근거: [PRD의 대안 비교](PRD.md), [MVP 범위](MVP_SCOPE.md). 넓은 기능·UI 우선안보다 핵심 흐름과 안전 불변식을 인증정보 없이 검증할 수 있다. 분봉 전략 입력 계약은 준비하되 초기 참조 전략은 일봉으로 제한한다.

## D-009: 제품 출시 단계와 개발 작업 단계를 분리

- 날짜: 2026-12-09
- 결정: MVP/V1/V2/V3는 출시 기능 범위, 로드맵 0~6은 설계·구현·검증 작업 단계다. 3단계 대화의 산출물은 개발 로드맵 1A, 4단계 대화의 산출물은 1B 아키텍처 설계다.
- 근거: [로드맵](ROADMAP.md), [제품 요구사항](PRD.md). 같은 숫자의 단계가 다른 의미로 쓰이는 혼동을 막는다.

## D-010: 실제 시세를 읽는 Paper와 실계좌 조회를 분리

- 날짜: 2026-12-09
- 결정: V1 토스 연동은 승인된 읽기 전용 **시세·종목·달력 경로**로 제한한다. 가상 주문·잔고는 내부 원장으로 대조하고 실계좌 주문·잔고 조회는 V1 복구 경로에 포함하지 않는다. 키의 읽기 전용 권한 분리는 공식 확인 전 미확인이다.
- 근거: [기능 요구사항](FUNCTIONAL_REQUIREMENTS.md), [비기능 요구사항](NON_FUNCTIONAL_REQUIREMENTS.md), 독립 보안·기획 리뷰. 송신 허용 목록과 주문 API 호출 0건 시험을 V1 출시 조건으로 둔다.

## D-011: 기본 지표와 고급 지표를 단계별로 분리

- 날짜: 2026-12-09
- 결정: MVP는 누적/기간 수익률·CAGR·MDD·승률·거래 횟수/이력과 조건별 비교를 제공한다. Sharpe·Sortino·Profit Factor·손익비·회전율·벤치마크는 V2에서 데이터 권리·계산 가정을 확인해 제공한다.
- 근거: [퀀트 요구사항](TRADING_STRATEGY_REQUIREMENTS.md), [기능 요구사항](FUNCTIONAL_REQUIREMENTS.md), 독립 리뷰. 작은 합성 표본의 과도한 지표화를 줄인다.

## D-012: 기술 스택은 다음 설계에서 확정

- 날짜: 2026-12-09
- 결정: Python/FastAPI/React/TypeScript/PostgreSQL과 얇은 직접 구현 Client는 우선 후보이며 확정하지 않는다. N100의 실제 가용 자원·운영 복잡성·공식 명세·테스트 편의성을 아키텍처 설계에서 비교한다.
- 근거: [Client 비교](research/API_CLIENT_COMPARISON.md), [MVP 범위](MVP_SCOPE.md). 유료 데이터·LLM 서비스는 초기 범위에서 제외한다.

## D-013: 모듈형 모놀리스와 단일 DB

- 날짜: 2026-12-09
- 결정: 한 Git 저장소에서 FastAPI API·단일 worker가 백엔드 패키지를 공유하고 PostgreSQL에 원자적 가상 원장을 기록한다. React 정적 웹을 별도 빌드한다. Redis·Kafka·Kubernetes·마이크로서비스는 MVP에 도입하지 않는다.
- 근거: [시스템 아키텍처](architecture/SYSTEM_ARCHITECTURE.md). 개인 N100 운영 규모에서 주문/원장 트랜잭션과 복구를 단순하게 유지한다. 실제 가용 자원 측정 전 동시 백테스트는 1건 기본값이다.

## D-014: 전략 판단과 체결 모델 분리

- 날짜: 2026-12-09
- 결정: `StrategyContext → StrategyDecision`의 순수 판단 계약을 백테스트와 Paper가 공유한다. 백테스트는 역사 사건 시계·다음 가용 봉 체결, Paper는 도착 시각·품질·가상 유동성으로 따로 체결한다. MVP 등록 참조 전략은 이동평균 교차 1개, Buy and Hold는 손계산 시험 기준선으로 검토한다.
- 근거: [시스템 아키텍처](architecture/SYSTEM_ARCHITECTURE.md), [주문 상태기계](architecture/ORDER_STATE_MACHINE.md). 같은 봉 종가 체결·미래 정보 참조를 막는다.

## D-015: 가상 계좌 원장과 관리자 인증 저장

- 날짜: 2026-12-09
- 결정: Paper 계좌는 전략 정의에 귀속하고 실행은 불변 전략 버전을 참조한다. 주문·체결·예약·원장·투영은 한 DB 트랜잭션으로 기록한다. 관리자 1명은 기본 비밀번호 없이 로컬 CLI로 초기화하고 Argon2id 해시와 서버 측 세션 해시를 DB에 저장한다.
- 근거: [DB 설계](architecture/DATABASE_DESIGN.md), [내부 API](architecture/API_DESIGN.md), 독립 아키텍처 리뷰. 전략 버전 교체의 계좌 연속성·매도 예약 재생·로그인 부트스트랩을 명확히 했다.

## D-016: 버전 기준 핀과 검증 게이트

- 날짜: 2026-12-09
- 결정: [시스템 설계의 기준 버전 표](architecture/SYSTEM_ARCHITECTURE.md)를 A1 작업의 초기 핀으로 삼는다. 공식 PyPI/npm/프로젝트 문서로 배포 버전을 확인했지만 설치·의존성 해결·Windows/Linux 빌드 시험은 아직 하지 않았다. A1에서 잠금 파일과 시험 결과로 실제 조합을 확정하고 불일치 시 이 결정을 수정한다.
- 근거: Context7이 연결한 FastAPI·SQLAlchemy·React 공식 문서와 각 공식 배포 페이지(2026-12-09 확인). Compose는 버전 없는 Compose Specification을 사용한다.

## D-017: 위험 스킬 설정은 미적용 상태 유지

- 날짜: 2026-12-09
- 결정: 기존 [보안 검토](SECURITY.md)의 `[[skills.config]] name = "tossinvest-skill", enabled = false` 방식을 우선 권고하되 이번 문서 설계 단계에 설정을 변경하지 않는다. `.codex/config.toml`은 현재 없고 실제 비활성화 적용도 확인되지 않았다. 설정 변경은 사용자 승인 대상으로 남기며 스킬은 계속 실행 금지다.
- 근거: [보안 검토](SECURITY.md)와 현재 파일 존재 확인(2026-12-09). 설정 변경 뒤 새 세션 확인이 필요하다.

## D-018: A1 개발 환경과 잠금 조합

- 날짜: 2026-12-09
- 결정: Python 3.13.18은 uv 0.13.13으로 관리한다. 백엔드 의존성은 `backend/uv.lock`, 프론트엔드는 `frontend/package-lock.json`으로 고정한다. 개발 DB는 PostgreSQL 18.7 Docker Compose를 사용한다. Windows Node는 24.15.0을 사용하며 Linux는 Node 24 이미지로 빌드한다.
- 근거: Windows uv 설치·pytest와 Linux uv 이미지 설치·pytest, Windows `npm.cmd` 빌드와 Linux Node 이미지 빌드를 실제 통과했다. 잠금 결과의 주요 버전은 FastAPI 0.166.0, SQLAlchemy 2.1.10, Alembic 1.20.1, psycopg 3.3.10, React 19.3.1, TypeScript 5.9.3, Vite 7.3.8이다. 설계 기준 핀과 다른 버전은 실제 의존성 해결·빌드 결과를 우선한다.
