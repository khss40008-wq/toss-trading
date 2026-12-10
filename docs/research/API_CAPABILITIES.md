# 공식 API 기능 범위

확인일: 2026-12-09 (Asia/Seoul). 기준: 공식 [REST OpenAPI 3.1.0, v1.2.32](https://openapi.tossinvest.com/openapi-docs/latest/openapi.json) 및 [WebSocket AsyncAPI 3.0.0, v1.2.3](https://openapi.tossinvest.com/openapi-docs/latest/asyncapi.json). 아래는 **사양에 존재하는 경로**이며 실제 계좌에서의 이용 자격이나 성공 호출을 검증한 목록이 아니다.

| 기능 | 확인된 공식 경로·채널 | 구현 시 참고 |
| --- | --- | --- |
| 인증 | `POST /oauth2/token` | Client Credentials; 토큰 단일 유효성 |
| 시세 | `GET /api/v1/orderbook`, `/prices`, `/trades`, `/price-limits`, `/candles` | 호가·현재가·최근 체결·상하한가·1분/일봉 |
| 종목 | `GET /api/v1/stocks`, `/stocks/all`, `/stocks/{symbol}/warnings` | 심볼 기반 기본 정보·전체 거래 가능 종목·매수 유의. 이름 부분일치 검색 전용 경로는 확인되지 않음 |
| 국내 수급 | `GET /api/v1/stocks/{symbol}/investor-trading`, `/program-trades`, `/short-selling`, `/credit-trades`, `/securities-lending` | 국내 종목 중심. 각 데이터 반영 시점은 엔드포인트별로 다름 |
| 환율·장 일정 | `GET /api/v1/exchange-rate`, `/market-calendar/KR`, `/market-calendar/US` | 환율은 참고용 표시 환율; KRX/NXT와 미국 장 세션 |
| 랭킹 | `GET /api/v1/rankings`, `/rankings/investor-trading` | 지원 시장·기간·필터는 요청 스키마 확인 |
| 지표 | `GET /api/v1/market-indicators/prices`, `/market-indicators/{symbol}/candles`, `/market-indicators/{symbol}/investor-trading` | 지수 KOSPI/KOSDAQ 및 지정된 국채 심볼 카탈로그 |
| 섹터 | `GET /api/v1/sectors`, `/sectors/rankings`, `/sectors/{sectorId}`, `/sectors/{sectorId}/stocks`, `/sectors/{sectorId}/etfs` | 섹터·구성 주식·ETF 조회 |
| 계좌·자산 | `GET /api/v1/accounts`, `/holdings`, `/transactions` | 계좌·보유 주식·거래내역. 예수금 전용 조회 경로는 확인되지 않음 |
| 주문 정보 | `GET /api/v1/buying-power`, `/sellable-quantity`, `/commissions` | 매수 가능 금액·매도 가능 수량·매매 수수료. 매수 가능 금액을 예수금과 동일시하지 않음 |
| 주문 조회 | `GET /api/v1/orders`, `/orders/{orderId}` | 주문 목록·상세; 연결 단절 후 상태 대조에 사용. 부분 체결 상태·수량 필드는 구현 전 응답 스키마로 검증 필요 |
| 주문 변경 | `POST /api/v1/orders`, `/orders/{orderId}/modify`, `/orders/{orderId}/cancel` | **프로젝트 정책상 실제 호출 금지** |
| 조건주문 조회 | `GET /api/v1/conditional-orders`, `/conditional-orders/{conditionalOrderId}` | 조건주문 목록·상세 |
| 조건주문 변경 | `POST /api/v1/conditional-orders`, `/conditional-orders/{conditionalOrderId}/modify`; `DELETE /api/v1/conditional-orders/{conditionalOrderId}` | `SINGLE`, `OCO`, `OTO`; **프로젝트 정책상 실제 호출 금지** |
| 실시간 | `wss://openapi-ws.tossinvest.com/ws/v1`: `trade:kr|us`, `orderbook:kr|us`, `personal:order`, `personal:conditional-order` | 전체 대체 구독; 체결·호가·개인 주문/조건주문 이벤트 |

`/api/v1` 아래의 상대 경로 표기를 생략한 행은 앞 항목의 동일 접두사를 공유한다. 정확한 파라미터와 응답 스키마는 각 [OpenAPI 원문](https://openapi.tossinvest.com/openapi-docs/latest/openapi.json)에서 확인한다. 별도 모의투자 서버, API 요금, 적용 약관, 정기 점검 일정은 공식 문서 조사 범위에서 **미확인**이며 [상세 조사](TOSS_API.md)에 확인 상태를 기록했다.
