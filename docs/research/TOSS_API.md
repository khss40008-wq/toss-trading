# 토스증권 Open API 공식 사양 조사

확인일: 2026-12-09 (Asia/Seoul)  
범위: 공식 공개 문서의 **읽기 전용** 확인. 인증, 계좌 조회, 시세 API, WebSocket 연결, 주문 API 호출은 하지 않았다.

## 근거와 버전

- 공식 [LLM 안내](https://developers.tossinvest.com/llms.txt)는 REST의 기준을 [OpenAPI JSON](https://openapi.tossinvest.com/openapi-docs/latest/openapi.json), 실시간 통신의 기준을 [AsyncAPI JSON](https://openapi.tossinvest.com/openapi-docs/latest/asyncapi.json)으로 지정한다.
- 직접 읽은 최신 문서의 `info.version`은 REST **1.2.32** (OpenAPI **3.1.0**), WebSocket **1.2.3** (AsyncAPI **3.0.0**)이다. 두 버전은 독립적으로 관리된다. `latest` 경로이므로 구현 및 배포 직전에 다시 확인해야 한다.
- [공식 개요](https://openapi.tossinvest.com/openapi-docs/overview.md)와 [FAQ](https://openapi.tossinvest.com/openapi-docs/faq.md)는 운영 설명에 사용했다. `developers.tossinvest.com/docs`의 화면은 JavaScript 렌더링이므로 JSON/Markdown 원문을 기준으로 삼았다.

## 인증, 접속, 계좌

| 항목 | 공식 확인 내용 | 근거 |
| --- | --- | --- |
| REST 서버 | `https://openapi.tossinvest.com` | [OpenAPI](https://openapi.tossinvest.com/openapi-docs/latest/openapi.json) |
| 토큰 | `POST /oauth2/token`, OAuth 2.0 Client Credentials, `application/x-www-form-urlencoded`; 다른 REST API는 `Authorization: Bearer` | [OpenAPI](https://openapi.tossinvest.com/openapi-docs/latest/openapi.json) |
| 토큰 수명·교체 | 응답의 `expires_in`을 사용한다. Refresh token은 없고, **클라이언트당 유효 토큰은 1개**다. 재발급하면 이전 토큰은 즉시 무효화된다. 여러 프로세스는 토큰을 공유해야 한다. | [Auth](https://developers.tossinvest.com/docs/auth), [FAQ](https://openapi.tossinvest.com/openapi-docs/faq.md) |
| 계좌 식별 | `GET /api/v1/accounts`로 계좌의 `accountSeq`를 확인한다. 계좌·자산·주문·조건주문 요청은 `X-Tossinvest-Account: {accountSeq}` 헤더가 추가로 필요하다. | [LLM 안내](https://developers.tossinvest.com/llms.txt), [OpenAPI](https://openapi.tossinvest.com/openapi-docs/latest/openapi.json) |
| 허용 IP | WTS 설정 > Open API > 허용 IP 관리에서 호출 IP를 등록한다. 미등록 IP는 403으로 거부되고 WebSocket에도 같은 목록이 적용된다. 변동 공인 IP 환경은 실제 송신 IP를 확인해야 한다. | [개요](https://openapi.tossinvest.com/openapi-docs/overview.md), [FAQ](https://openapi.tossinvest.com/openapi-docs/faq.md) |

N100 상시 운영에서는 토큰 발급을 한 곳에서 조정하고 만료 전 교체 시 모든 REST 사용자와 WebSocket 연결을 같은 새 토큰으로 전환해야 한다. 이는 위 공식 동작으로부터 도출한 **설계 요구**이며, 토큰 또는 키를 로그에 남겨서는 안 된다.

## REST 기능과 주요 요청 형식

전체 엔드포인트 목록은 [API_CAPABILITIES.md](API_CAPABILITIES.md)에 정리했다. 아래 필드는 [OpenAPI JSON](https://openapi.tossinvest.com/openapi-docs/latest/openapi.json)의 요청 스키마를 직접 확인했다.

- 시장 데이터: `GET /api/v1/orderbook?symbol=...`, `/api/v1/prices?symbols=...` (최대 200종목), `/api/v1/trades?symbol=...` (`count` 최대 50), `/api/v1/price-limits?symbol=...`, `/api/v1/candles?symbol=...&interval=1m|1d` (`count` 최대 200, 기본 100). 캔들은 최신순이며 `nextBefore`를 다음 페이지 `before`로 전달한다. 가격·수량·OHLCV 값은 응답에서 decimal **문자열**로 나타난다. [Market Data](https://developers.tossinvest.com/docs/market-data)
- 국내 캔들·체결은 KRX+NXT 통합이다. 거래소 선택 파라미터나 거래소 식별 응답 필드는 없다. 국내 1분봉은 거래가 없는 분을 거래량 0으로 채울 수 있고, 미국 1분봉은 거래가 없는 분을 생성하지 않는다. 1분봉 합계로 일봉 거래량을 복원할 수 없다. [FAQ](https://openapi.tossinvest.com/openapi-docs/faq.md)
- `POST /api/v1/orders`는 `OrderCreateRequest`의 두 형태를 지원한다. 수량 방식은 `symbol`, `side` (`BUY|SELL`), `orderType` (`LIMIT|MARKET`), `quantity`가 필수다. 금액 방식은 `symbol`, `side`, `orderType=MARKET`, `orderAmount`가 필수이고 **미국 주식 전용**이다. `quantity`와 `orderAmount` 중 정확히 하나를 사용한다. 지정가는 `price`가 필요하다. 기본 `timeInForce`는 `DAY`; `CLS`는 현재 미국 지정가, `OPG`는 현재 국내 주문에 한정된다. 미국 금액 주문과 소수점 수량 주문은 정규장 시작부터 종료 1시간 전까지만 접수된다. [OpenAPI](https://openapi.tossinvest.com/openapi-docs/latest/openapi.json)
- 주문 생성의 선택 필드 `clientOrderId`는 최대 36자 멱등성 키다. 생략하면 각 요청을 별개 주문으로 처리한다. 같은 키의 결과 재반환은 **10분** 동안만 유효하며, 이후 재사용은 새 주문이 될 수 있다. 불확실한 주문 결과를 무작정 재시도하지 않고 주문 상태를 먼저 대조해야 한다. [OpenAPI](https://openapi.tossinvest.com/openapi-docs/latest/openapi.json)
- `POST /api/v1/orders/{orderId}/modify`는 국내 주식의 경우 `quantity`가 필수이며 미국 주식은 수량 변경을 지원하지 않는다. 주문 취소는 `POST /api/v1/orders/{orderId}/cancel`이다. 조건주문은 `SINGLE|OCO|OTO`와 만료일·감시 조건을 쓰며, 생성·수정·취소 엔드포인트가 별도로 있다. 이 내용은 **사양 식별용**이며 프로젝트 정책상 실제 호출하지 않는다. [OpenAPI](https://openapi.tossinvest.com/openapi-docs/latest/openapi.json)
- 시장 운영 시간은 고정 시각으로 추정하지 말고 `GET /api/v1/market-calendar/KR` 및 `/US`로 해당 날짜를 조회한다. 국내 KRX/NXT와 미국 데이·프리·정규·애프터 세션을 다룬다. [OpenAPI](https://openapi.tossinvest.com/openapi-docs/latest/openapi.json)

## WebSocket과 상시 운영

[AsyncAPI JSON](https://openapi.tossinvest.com/openapi-docs/latest/asyncapi.json)과 [공식 개요의 WebSocket 연동](https://openapi.tossinvest.com/openapi-docs/overview.md)에 따르면 단일 주소는 `wss://openapi-ws.tossinvest.com/ws/v1`이다. handshake에서 REST와 같은 Bearer 토큰을 사용한다. 지원 구독 유형은 `trade:kr|us`, `orderbook:kr|us`, `personal:order`, `personal:conditional-order`다. 개인 이벤트의 `codes`에는 종목이 아니라 계좌 `accountSeq`를 문자열로 넣는다.

| 운영 제약 | 공식 확인 내용 |
| --- | --- |
| 구독 방식 | JSON 배열 하나가 전체 구독을 **대체**한다. `[]`는 전체 해제다. 선언 후 `subscriptions` ack의 수락·거부 목록을 확인한다. |
| 연결·구독 | 계정당 동시 연결 2개. 초과 시 가장 오래된 연결이 종료된다. 연결당 `codes` 합산 100건, 선언 5회/초. |
| 연결 유지 | 서버가 클라이언트로부터 180초간 받지 못하면 종료한다. 60초마다 텍스트 `PING` 전송을 권장하며 `pong`으로 응답한다. |
| 토큰 재검증 | 연결 중에도 토큰·IP·계좌 적격성을 재검증한다. `auth-revoked` 후 종료될 수 있으므로 만료 전 토큰 교체와 재연결이 필요하다. |
| 유실·재연결 | 체결·호가는 `LOSSY`이며 초기 스냅샷 및 유실 확인 sequence가 없다. 주문·조건주문은 연결 **세션 안에서만** `LOSSLESS`다. 끊긴 구간은 다시 전달되지 않으므로 재연결 후 REST 주문 목록으로 상태를 대조한다. `server-shutdown` 및 비정상 종료 시 지수 백오프와 jitter로 재연결해 전체 구독을 다시 선언한다. |

## REST 호출 제한과 오류

[공식 개요의 Rate Limits](https://openapi.tossinvest.com/openapi-docs/overview.md)는 **클라이언트 × API 그룹**별 초당 제한이다. 주요 그룹은 `AUTH` 5, `ACCOUNT` 1, `ASSET` 5, `STOCK` 5, `STOCK_ALL` 1, `MARKET_INFO` 3, `MARKET_DATA` 15, `MARKET_DATA_CHART` 20, `ORDER` 10, `ORDER_HISTORY` 5, `ORDER_INFO` 6(09:00~09:10 KST에는 3), `CONDITIONAL_ORDER` 5, `CONDITIONAL_ORDER_HISTORY` 10 TPS다. 그 밖의 그룹은 개요의 표를 확인한다. 한도는 변경될 수 있고 일부 IP 대역에는 초당 1회로 낮아질 수 있다.

성공·429 응답의 `X-RateLimit-Limit`, `X-RateLimit-Remaining`, `X-RateLimit-Reset`과 429의 `Retry-After`를 사용한다. 429 이후에는 안내 시간 대기와 지수 백오프·jitter를 적용한다. **주문 생성처럼 결과가 불확실한 요청은 일반적인 자동 재시도 대상에 넣지 않는다.** 개요에는 시스템 점검 시 `500 maintenance`가 기재되어 있으나, 정기 점검의 확정 일정·주기는 확인되지 않았다. [공식 개요](https://openapi.tossinvest.com/openapi-docs/overview.md)

## 공식 확인이 필요한 운영·계약 항목

아래는 **미확인**이다. 해당 기능이나 조건이 없다는 뜻이 아니라, 조사한 공식 `llms.txt`, 최신 OpenAPI/AsyncAPI, 개요, FAQ에서 확정 근거를 찾지 못했다는 뜻이다.

| 항목 | 현재 확인 상태 | 필요한 후속 확인 |
| --- | --- | --- |
| 별도 모의투자 API 서버·모의 계좌·샌드박스 | 공식 사양에 별도 모의 서버 URL이나 모의 주문 자격증명 발급 절차가 명시되지 않았다. **실제 서버를 모의 환경으로 취급할 수 없다.** | 토스증권 공식 지원 채널에 모의환경 제공 여부 확인. 그 전에는 Mock만 사용. |
| API 이용료·데이터 비용 | 공식 개요·FAQ·사양에서 확정 요금표를 확인하지 못했다. 매매 수수료 조회 API의 존재는 API 이용료가 무료임을 뜻하지 않는다. | 가입 전 현재 API·시세 이용 조건과 비용 확인. |
| API 이용약관·데이터 재배포 허용 범위 | 조사한 API 문서에 적용 약관 원문과 재배포 라이선스 링크를 확정하지 못했다. | WTS 가입 화면과 토스증권 공식 약관 원문 확인. |
| 정기 점검 시간표·SLA | `maintenance` 오류는 확인되나 고정 점검 시간·가용성 보장은 확인되지 않았다. | 운영 공지 및 공식 지원 채널 확인. |

프로젝트 [보안 정책](../SECURITY.md)에 따라 실제 주문 생성·정정·취소·조건주문은 에이전트가 호출하지 않는다. 공식 모의환경의 존재가 확인되기 전까지 거래 동작은 Mock으로만 검증한다.
