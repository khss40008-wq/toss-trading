# 데이터베이스 설계

확인일: 2026-12-09. 대상은 합성 국내 일봉 MVP다. PostgreSQL은 단일 영속 저장소이며 SQLAlchemy 모델과 Alembic 마이그레이션으로 변경한다. 아래는 **논리 모델**이고 실제 DDL은 구현 B에서 테스트와 함께 확정한다. 실계좌 정보 테이블과 브로커 주문 테이블은 MVP에 없다.

## 공통 규칙

- 기본 키는 내부 UUID, 외부 종목 식별자는 `(market, symbol, valid_from)`으로 관리한다. 종목 코드를 전 세계에서 유일하다고 가정하지 않는다. 시장·통화·원본/조정 여부를 명시한다.
- 사건 시각과 수집·기록 시각은 UTC `TIMESTAMPTZ`로 저장하고 시장 달력·화면에서 거래소 시간대로 변환한다. 과거 시점의 정보 가용 시각(`available_at`)을 별도로 기록한다.
- 가격·금액·수수료·실현/평가 손익은 `NUMERIC(28,8)`, 수량은 `NUMERIC(28,8)`, 비율은 `NUMERIC(20,10)`을 설계 기본형으로 둔다. Python은 `Decimal`; 반올림·호가단위·최소 주문 단위는 시장/모델별 규칙으로 검증한다. pandas/NumPy 부동소수점 결과를 원장 금액으로 직접 저장하지 않는다.
- 불변 실행 입력·원장·체결·감사 사건은 수정 대신 새 행/버전으로 기록한다. 개인 정보·비밀정보는 DB 문서·로그·API 응답에 넣지 않는다. 관리자 비밀번호는 별도 해시·비밀 관리 설계에서 다룬다.
- 각 테이블은 필요한 경우 `created_at`, `updated_at`을 갖지만 원장·체결·실험 스냅샷은 `updated_at` 없이 불변으로 둔다. FK, `CHECK`, `UNIQUE`로 핵심 불변식을 DB에서도 강제한다.

## MVP 테이블

| 테이블 | 핵심 필드·키 | 목적·제약 |
| --- | --- | --- |
| `data_source` | `id`, `kind=SYNTHETIC/APPROVED_SAMPLE`, `name`, `rights_status`, `rights_version`, `valid_until`, `display_allowed` | 공급원·권리 게이트. 권리 미확인 실제 데이터 적재 불가 |
| `instrument` | `id`, `market`, `symbol`, `name`, `currency`, `listed_from`, `listed_to`, `source_id` | 국내 합성 종목. `(market,symbol,source_id)` 인덱스. V2 미국 확장 가능 |
| `exchange` | `id`, `market`, `name`, `time_zone`, `calendar_version` | 시장별 거래소·시간대 식별. 코드의 지역 의미를 명시하고 세션이 FK로 참조 |
| `market_session` | `id`, `exchange_id`, `session_date`, `opens_at`, `closes_at`, `status`, `source_id` | 거래일·휴장일·시간대. 거래소/일자/세션 유형 유일 |
| `dataset_version` | `id`, `source_id`, `generator_version`, `seed`, `content_hash`, `calendar_version`, `rights_snapshot`, `created_at` | 합성 데이터 재현·권리 스냅샷. 참조 중인 버전은 삭제 금지 |
| `candle` | `id`, `dataset_version_id`, `instrument_id`, `interval`, `bar_start_at`, `bar_end_at`, `available_at`, `open/high/low/close`, `volume`, `quality_status` | MVP는 `1d`만 허용. `(dataset_version_id,instrument_id,interval,bar_start_at)` 유일. `high ≥ max(open,close)`, `low ≤ min(open,close)`, 양수 가격·비음수 거래량, 시점 순서 검사 |
| `strategy_definition` | `id`, `slug`, `display_name`, `kind`, `status` | 지원된 전략 종류/레지스트리. 임의 사용자 코드 경로 없음 |
| `strategy_version` | `id`, `strategy_id`, `version`, `implementation_id`, `code_hash`, `parameters_json`, `schema_version`, `market`, `interval`, `created_at` | 불변 전략 버전. `(strategy_id,version)` 유일; 파라미터는 검증된 JSON 스냅샷. 별도 파라미터 행은 MVP에 불필요 |
| `backtest_run` | `id`, `strategy_version_id`, `dataset_version_id`, `config_json`, `config_hash`, `engine_version`, `seed`, `started_at`, `finished_at`, `status`, `failure_reason` | 데이터·전략·모델·비용·기간·통화·시계 가정 고정. 동일 입력 결과 재현 |
| `backtest_result` | `run_id` PK/FK, `summary_json`, `equity_curve_ref`, `warnings_json`, `calculation_version` | 기본 지표와 미정의 사유. 원본 실행 기록과 연결; 편집 금지 |
| `backtest_trade` | `id`, `run_id`, `sequence`, `instrument_id`, `signal_at`, `fill_at`, `side`, `quantity`, `price`, `fee`, `tax`, `slippage`, `reason` | 백테스트의 가상 체결 기록. Paper 원장과 물리적으로 분리 |
| `paper_account` | `id`, `strategy_id`, `currency`, `initial_cash`, `status`, `recovery_state`, `created_at` | 가상 계좌는 전략 **정의**에 귀속하고 실행은 `strategy_run.strategy_version_id`를 고정한다. 명시적 버전 전환에도 계좌 원장 보존. 중복 실행/복구 잠금 기준 |
| `paper_order` | `id`, `account_id`, `client_order_key`, `strategy_run_id`, `instrument_id`, `side`, `type`, `quantity`, `limit_price`, `filled_quantity`, `status`, `submitted_at`, `version` | `(account_id,client_order_key)` 유일. `0 ≤ filled_quantity ≤ quantity`; 상태 변경 낙관 버전/행 잠금. 외부 주문 ID 없음 |
| `paper_fill` | `id`, `order_id`, `fill_key`, `filled_at`, `quantity`, `price`, `fee`, `tax`, `slippage`, `data_snapshot_hash` | `(order_id,fill_key)` 유일. 누적 체결 수량은 주문 수량 이하. 불변 |
| `account_ledger` | `id`, `account_id`, `event_key`, `event_type`, `order_id`, `fill_id`, `instrument_id`, `cash_delta`, `reserved_cash_delta`, `quantity_delta`, `reserved_quantity_delta`, `currency`, `occurred_at` | `(account_id,event_key)` 유일. 가상 현금·예약액·수량의 근거; 불변. 가용 현금=`initial_cash+Σcash_delta-Σreserved_cash_delta`, 매도 가능 수량=`Σquantity_delta-Σreserved_quantity_delta` |
| `position` | `(account_id,instrument_id)` PK, `quantity`, `average_cost`, `realized_pnl`, `version` | 원장 투영 캐시. 재생 시 동일 결과여야 하며 원장이 우선 |
| `risk_policy` | `id`, `account_id`, `version`, `allowed_symbols_json`, `max_order_amount`, `max_position_amount`, `max_positions`, `stale_data_limit`, `enabled_at` | 한도 미설정 시 시작 차단. 정책 버전 불변; 실거래 수치 기본값 없음 |
| `risk_event` | `id`, `account_id`, `order_id`, `policy_id`, `code`, `decision`, `observed_json`, `occurred_at` | 거부·중지 근거 불변; 민감 원문 제외 |
| `strategy_run` | `id`, `strategy_version_id`, `account_id`, `dataset_version_id`, `state`, `started_at`, `stopped_at`, `last_evaluated_at`, `checkpoint_json` | 전략 판단·중지·재시작의 상태; 활성 run 1개/계좌 제약 |
| `system_event` | `id`, `kind`, `severity`, `subject_type`, `subject_id`, `message_code`, `context_json`, `occurred_at` | 작업·장애·감사 이벤트. 로그와 분리해 검색 가능 |
| `job` | `id`, `kind`, `idempotency_key`, `status`, `owner`, `lease_until`, `payload_json`, `attempts`, `created_at` | 백테스트/예약 작업의 DB 큐. 유일 키·단일 worker 소유권; 상태 불확실 시 조회 |
| `admin_user` | `id`, `username`, `password_hash`, `created_at`, `disabled_at` | 로컬 CLI 일회용 초기화로 1명 생성; 기본 비밀번호 없음. Argon2id 해시만 저장 |
| `admin_session` | `id`, `user_id`, `token_hash`, `created_at`, `expires_at`, `revoked_at` | 무작위 세션 토큰의 해시만 저장. 로그아웃·재시작 후 서버 측 폐기/만료 검증 |

`paper_account`의 현금·포지션 투영, `paper_order`, `paper_fill`, `account_ledger`, `risk_event`의 변경은 **하나의 DB 트랜잭션**으로 묶는다. 계좌 행 잠금 후 위험 재검증, 주문 상태 변경, 원장 이벤트 기록, 투영 갱신 순서다. `account_ledger`에서 같은 `event_key`는 한 번만 적용한다. `paper_fill`을 재생해 `filled_quantity`와 원장·포지션을 검산한다. `paper_order`와 `backtest_trade`에 브로커 주문 식별자를 두지 않는다.

재현 해시는 Decimal을 정규화된 십진 문자열로, 시각을 UTC ISO 8601로 직렬화하고 JSON 키 순서·구분자·문자 인코딩을 고정한 바이트열에서 만든다. 데이터 내용/순서, 합성 시드·생성기 버전, 전략·엔진·비용 모델 버전을 해시에 포함한다. B2/D2에서 Windows와 Linux가 동일 입력에 동일 해시를 만드는지 검증한다.

## 후속 확장 테이블/필드

| 단계 | 추가 모델 | 시작 조건 |
| --- | --- | --- |
| V1 | `candle.interval=1m`, 공급자별 수집 상태·요청 예산·권리 계약 버전, 시세 공백 기록, 읽기 전용 토큰 상태 메타데이터(토큰 값 제외) | 토스 공식 조건·권리·키/IP 승인. 시세 저장 권리 없으면 영속 캔들 적재를 하지 않는다 |
| V2 | 종목명 로컬 검색 인덱스, 과거 상장/상장폐지·기업행위, FX 시계열, 기준시점 유니버스, 스크리너 실행, 복수 전략 계좌별 총한도 | 공급자 권리와 N100 부하 측정 |
| V3 | 뉴스·공시 출처 메타데이터, AI 제안 초안·사람 리뷰 이력 | 콘텐츠·모델 비용·전송·실행 격리 승인 |

분봉은 `candle`의 `interval`과 시간·가용 시점 계약으로 확장한다. 대량 분봉의 파티셔닝·보관 기간은 N100 실측과 공급자 권리가 확인된 뒤 결정한다. 외부 서비스의 원시 데이터는 보유·가공·표시 권리가 확인되지 않으면 저장하지 않는다.

## 마이그레이션·백업 검증

MVP 마이그레이션은 스키마 생성 → 유일/검사 제약 → 재현 인덱스 순으로 작은 버전으로 나눈다. Alembic 자동 생성 결과를 사람이 검토하고 운영 DB 백업 후 적용한다. Windows 개발 DB와 Linux Docker DB에서 동일 마이그레이션을 시험한다. 백업은 DB 덤프와 전략/데이터 버전 메타데이터를 함께 보존하며, 다른 환경에서 복구해 원장 재생·백테스트 재현을 검증한다. 복구 목표 시간·보관 기간·용량은 장비 실측 후 정한다.

근거: [기능 요구사항](../FUNCTIONAL_REQUIREMENTS.md), [비기능 요구사항](../NON_FUNCTIONAL_REQUIREMENTS.md), [전략 요구사항](../TRADING_STRATEGY_REQUIREMENTS.md), [SQLAlchemy 타입/제약 문서](https://docs.sqlalchemy.org/en/20/orm/declarative_tables.html), [PostgreSQL Numeric](https://www.postgresql.org/docs/18/datatype-numeric.html). 공식 문서 확인일: 2026-12-09.
