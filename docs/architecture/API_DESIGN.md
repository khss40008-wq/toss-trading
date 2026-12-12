# 내부 관리자 API 설계

확인일: 2026-12-09. 이 문서의 `/api/v1`은 **우리 플랫폼의 내부 REST API**이며 토스증권 공식 경로가 아니다. MVP는 Mock/합성 데이터 전용이다. 브로커 주문·실계좌 인증·토스 API 프록시 경로는 정의하지 않는다.

## 공통 계약

- FastAPI의 `/api/v1` 아래에서 JSON을 교환한다. 응답의 모든 금액·가격·수량·비율은 **십진 문자열**로 전달하고 프론트엔드가 JavaScript `number`로 원장 계산하지 않게 한다. 시각은 ISO 8601 UTC, 시장/거래소 시간대는 별도 필드다.
- 읽기 응답은 `data_mode=synthetic|paper_from_synthetic|paper_from_live_readonly`, `source_id`, `dataset_version_id`, `as_of`, `collected_at`, `quality_status`, `rights_status` 중 해당 메타데이터를 포함한다. MVP에서는 앞의 두 모드만 허용한다. `paper`와 `backtest` 결과를 섞어 합산하지 않는다.
- 모든 목록은 유한한 `limit`·`cursor`와 안정 정렬을 사용한다. API 구현의 초기 최대값은 부하 시험에서 정한다. 무효 입력은 422, 미인증 401, 권한 부족 403, 존재하지 않음 404, 상태 충돌·중복 키 내용 불일치 409, 안전 게이트 차단 423, 처리 중 202로 구분한다.
- 인증 후 상태 변경 요청은 `Idempotency-Key`와 관리자 세션, `Origin`/CSRF 검사를 요구한다. **로그인 POST는 사전 관리자 세션의 예외**다. `GET /api/v1/session/csrf`에서 발급한 같은 출처의 사전 로그인 토큰을 로그인 요청 헤더·쿠키에서 대조하고, Origin·속도 제한도 검사한다. 로그인 후 토큰을 교체한다. 로그아웃과 다른 명령에는 인증 세션을 요구한다. 동일 키·동일 내용 재요청은 이전 결과를 반환하고 동일 키·다른 내용은 409다. 타임아웃 뒤에는 작업·주문 상태를 조회한다. 무조건 재시도하지 않는다.
- 공통 오류는 `code`, `message`, `request_id`, `details`의 안전한 구조를 사용한다. 스택, 비밀정보, DB 접속 문자열, 원본 공급자 응답은 내보내지 않는다. 모든 명령은 행위자·시각·대상·이전/새 상태를 감사 이벤트로 기록한다.

## 관리자 인증

MVP는 로컬 개인 운용자 1명의 인증된 세션을 사용한다. 초기 계정은 **로컬 CLI의 일회용 부트스트랩**으로만 생성한다. 기본 비밀번호·웹 초기화 엔드포인트는 없고 비밀번호는 인자·환경변수·로그에 남기지 않도록 대화식 입력으로 받는다. `admin_user`에는 Argon2id 해시만 저장하고, `admin_session`에는 충분한 난수의 세션 토큰 **해시**와 만료·폐기 시각만 저장한다. 로그인 실패 제한·세션 만료·로그아웃(서버 저장 세션 폐기)을 제공한다. Argon2id 라이브러리 기준은 `argon2-cffi 25.1.0`이며 N100에서 비용을 측정해 [OWASP 권고](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html) 이상으로 설정한다. [PyPI 배포 정보](https://pypi.org/project/argon2-cffi/) 확인일: 2026-12-09. 브라우저 세션은 `HttpOnly`·`Secure`(TLS 환경)·`SameSite` 쿠키, 변경 요청은 CSRF 방어와 Origin 검사를 사용한다. Tailscale 접속만으로 인증을 생략하지 않는다. 토스 키 입력·조회 UI와 API는 MVP에 없다.

## MVP 리소스와 작업 흐름

| 경로 | 의미·주요 응답 | 변경 시 안전 조건 |
| --- | --- | --- |
| `GET /health/live`, `GET /health/ready` | 프로세스 생존·DB 준비 상태. 민감한 상세 제외 | 공개 범위는 배포 시 제한 |
| `GET /api/v1/session/csrf`, `POST /api/v1/session`, `DELETE /api/v1/session`, `GET /api/v1/session` | 사전 로그인 CSRF 토큰·로컬 로그인·로그아웃·현재 세션 | 비밀번호·세션 토큰 출력/로그 금지. 로그인 뒤 CSRF 토큰 교체 |
| `GET /api/v1/market/instruments`, `GET /api/v1/market/candles` | 합성 종목·일봉·품질·출처 | 실제 공급자 호출 없음. `interval=1d`만 MVP 허용 |
| `GET /api/v1/datasets`, `POST /api/v1/datasets`, `GET /api/v1/datasets/{id}` | 합성 데이터 생성과 버전·시드·권리·해시 조회 | 허가 범위 밖 데이터는 반환 거부 |
| `GET /api/v1/strategies`, `POST /api/v1/strategies` | 지원 전략 종류·전략 정의 등록 | 임의 코드 업로드·실행 없음 |
| `GET /api/v1/strategies/{id}/versions`, `POST /api/v1/strategies/{id}/versions` | 불변 파라미터 버전 목록/생성 | 스키마 검증·새 버전만 생성 |
| `POST /api/v1/backtests`, `GET /api/v1/backtests/{id}`, `GET /api/v1/backtests/{id}/trades` | 재현 입력으로 작업 생성, 상태·기본 지표·거래 이력 | POST는 202와 작업 ID, 명시된 버전·비용·시드 필수. 미정의 지표는 사유 표시 |
| `POST /api/v1/backtests/compare` | 동일 조건의 두 실행 비교 또는 비교 불가 사유 | 기간·통화·데이터·비용 차이를 숨기지 않음 |
| `GET /api/v1/paper/accounts`, `POST /api/v1/paper/accounts`, `GET /api/v1/paper/accounts/{id}`, `GET /api/v1/paper/accounts/{id}/ledger`, `GET /api/v1/paper/accounts/{id}/positions` | 가상 계좌 생성과 현금·예약·포지션·원장 조회 | 합성 Paper 모드만 제공 |
| `POST /api/v1/paper/runs`, `POST /api/v1/paper/runs/{id}/pause`, `POST /api/v1/paper/runs/{id}/stop`, `POST /api/v1/paper/stop-all` | 가상 전략 시작·일시중지·정지·전체 비상 정지 | 위험 정책·데이터 품질·복구 상태 검사. 정지 명령은 우선 처리 |
| `GET /api/v1/paper/orders`, `GET /api/v1/paper/orders/{id}`, `POST /api/v1/paper/orders/{id}/cancel` | 가상 주문·체결·사유 조회와 **가상 주문만** 취소 | 외부 주문 호출 없음. 주문 생성은 엔진 내부 명령만 허용 |
| `GET /api/v1/risk/policies`, `POST /api/v1/risk/policies`, `GET /api/v1/risk/events` | 버전별 가상 위험 한도·차단 기록 | 한도 미설정 시작 거부. 완화 변경은 실행 중 즉시 적용 금지 |
| `GET /api/v1/system/events`, `GET /api/v1/system/jobs`, `GET /api/v1/system/status` | 장애·감사·작업·복구 상태 | 비밀정보/계좌 원문 제외, 페이지네이션 |

`POST /paper/runs`는 전략 버전·가상 계좌·데이터셋·종목·위험 정책의 ID를 받는다. MVP 일정은 합성 일봉의 이용 가능 시각을 사용한다. 데이터·권리·정책을 확인하지 못하면 423을 반환한다. 새 실행은 계좌의 마지막 평가와 원장 사건 이후부터 처리한다. 백테스트는 코드·전략·데이터·비용 모델 버전과 입력 해시를 기록한다. 비교 API는 조건이 다른 실행의 직접 비교를 거부한다.

`stop-all`을 포함한 상태 변경은 DB 확정 전 성공을 반환하지 않는다. DB 장애 때 API는 503과 불확실 상태를 표시하고 worker는 독립적으로 메모리 안전 정지를 건다. 프로세스가 재시작되면 기본 `PAUSED_RECOVERY`에서 원장 대조와 관리자 확인을 기다린다.

## 후속 확장과 경계

V1 토스 Adapter는 공식 명세에서 확인된 **시세·종목·달력 읽기 경로만** 호스트·method·경로 허용 목록에 추가한다. 공식 가입·요금·약관·데이터 권리·키 권한·IP가 미확정이므로 현재 내부 API에 토스 인증·토큰·계좌·주문 프록시 경로를 예약하지 않는다. 토큰은 단일 갱신자로 관리하고 401/403/429·구독 공백 시 Paper 신규 판단을 정지한다. 재연결은 시세 신선도와 내부 가상 원장만 대조하며 과거 시세가 모두 복원됐다고 주장하지 않는다. V2 미국·분봉은 `market`, `currency`, `interval`, `time_zone`, 공급자 권리 필드로 확장한다.

MVP UI는 내부 REST를 저빈도 폴링하며 운영 이벤트를 조회한다. 브라우저 WebSocket은 필수가 아니다. 실제 차트는 Lightweight Charts를 사용하되 합성·Paper 표시와 시각/출처 문구를 차트 옆에 둔다. 읽기·명령 API는 응답 계약과 허가 행렬을 테스트하고 실제 앱이 생긴 뒤 Playwright로 5개 화면의 핵심 흐름을 검증한다.

관련 문서: [시스템 구조](SYSTEM_ARCHITECTURE.md), [DB 설계](DATABASE_DESIGN.md), [주문 상태](ORDER_STATE_MACHINE.md), [UI 화면 계획](../UI_SCREEN_PLAN.md).
