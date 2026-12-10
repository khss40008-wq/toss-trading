# 기술적 제약과 상시 운영 위험

확인일: 2026-12-09. **확인**은 직접 열람한 공식 문서의 명시 내용, **추정**은 설계상 영향, **미확인**은 공개 자료로 결론 내리지 못한 사항이다. 사용자가 N100, RAM 16GB, SSD 512GB, Proxmox, Docker, Tailscale 구성을 제공했다. 실제 게스트 OS·할당 가능한 RAM·스토리지 여유·네트워크 구성은 아직 확인되지 않았다.

## 토스 API 제약

최신 공식 REST·AsyncAPI 분석은 [TOSS_API.md](TOSS_API.md)와 [API_CAPABILITIES.md](API_CAPABILITIES.md)에 기록한다. 이 문서에서는 N100 장기 운영에 미치는 영향을 정리한다.

| 항목 | 확인 상태 | N100 상시 운영에서의 영향과 대응 방향 |
| --- | --- | --- |
| 인증 토큰 단일 유효성 | **확인**: 클라이언트당 유효 토큰 1개. [Auth](https://developers.tossinvest.com/docs/auth) | 여러 프로세스가 토큰을 재발급하면 기존 토큰이 무효화되므로 단일 발급자·재발급 동기화 필요 |
| REST 그룹별 호출 제한 | **확인**: 그룹별 TPS와 429 헤더. [개요](https://openapi.tossinvest.com/openapi-docs/overview.md) | 다종목 분봉 수집·폴링을 무제한으로 할 수 없으므로 그룹별 예산·백오프 필요 |
| WebSocket 연결·구독 제한 | **확인**: 동시 2연결, 연결당 100개 코드, 초당 5선언, 180초 무수신 종료. [AsyncAPI](https://openapi.tossinvest.com/openapi-docs/latest/asyncapi.json) | 공유 연결과 구독 상태 복구, 60초 keepalive 필요. 끊긴 기간 주문 이벤트는 REST로 대조 |
| 허용 IP와 가정용 회선 | **확인**: 등록되지 않은 IP는 403. [개요](https://openapi.tossinvest.com/openapi-docs/overview.md) | 공인 IP 변경 시 접근 실패 가능성 검토. 현재 IP/회선 종류는 미확인 |
| 장중·시간외 거래 규칙 | **확인**: 국내 KRX/NXT와 미국 세션별 제약. [OpenAPI](https://openapi.tossinvest.com/openapi-docs/latest/openapi.json) | 시장별 세션과 주문 유형을 상태기계로 분리, Mock 경계값 검증 |
| 모의투자 환경 | **미확인**: 조사한 공식 문서에 별도 서버·계좌 절차 없음. [공식 조사](TOSS_API.md) | 외부 인증 없이 자체 Mock만 사용 |
| 데이터 저장·자동매매 약관 | **미확인**: 적용 약관 원문·재배포 라이선스 미확정. [공식 조사](TOSS_API.md) | 공개 명세가 엔드포인트 존재를 증명해도 사용 권한까지 증명하지 않음. 활성화 전 약관 확인 |

## 백테스트 데이터와 운영 제약

- **확인:** 토스 [시세 문서](https://developers.tossinvest.com/docs/market-data)는 캔들 응답을 요청당 최대 200개로 제한하고 `before` 페이지네이션을 제공한다. **추정:** 많은 종목의 장기 분봉 초기 적재는 호출 제한·저장량 때문에 N100에서 비효율적일 수 있다. 최대 과거 보존 기간은 미확인이다. (2026-12-09)
- **확인:** [KRX OPEN API 목록](https://openapi.krx.co.kr/contents/OPP/INFO/service/OPPINFO004.cmd)은 2010년 이후 국내 일별 정보를 제공한다. [약관](https://openapi.krx.co.kr/contents/OPP/INFO/OPPINFO002.jsp)은 키당 하루 10,000회 이하, 비상업적 이용, 제3자 제공 금지, 계약 종료 후 정보 이용 금지, 화면 출처표시를 명시한다. **추정:** 일별 연구 데이터의 대안이지만 대량 수집 스케줄과 장기 보관·UI 표시 권리 검토가 필요하다. (2026-12-09)
- **확인:** [공공데이터포털 주식시세](https://www.data.go.kr/data/15094808/openapi.do)는 영업일 다음 날 갱신과 재배포 제한을 설명한다. **결론:** 장중 거래 신호용 데이터로 사용하지 않는다. (2026-12-09)
- **확인:** [Alpha Vantage 무료 키](https://www.alphavantage.co/support/)는 하루 25회 한도다. **추정:** 미국 전체 종목의 장기 초기 적재에는 부족하다. (2026-12-09)
- **미확인:** 집 회선의 고정 공인 IP, 정전 복구, 디스크 백업, UPS, 게스트 운영체제와 실제 가용 메모리·디스크 공간. N100의 실제 처리량과 유지비는 환경 확인 전 수치화하지 않는다.

## 안전·권한 제약

- 이 단계에서 `tossinvest-skill`은 실행 금지다. 자연어 실주문 위임, 임의 목적지로 자격 증명 전송, 토큰 출력, 중복 주문 방지 우회 등의 위험은 [보안 검토](../SECURITY.md)에 기록했다. 공식 [Codex Skills 문서](https://learn.chatgpt.com/docs/build-skills)는 `[[skills.config]]` 비활성화를 설명하나 프로젝트 범위 설정의 실제 적용은 새 세션에서 미검증이다. (2026-12-09)
- 공식 [Codex Subagents 문서](https://learn.chatgpt.com/docs/agent-configuration/subagents)는 `.codex/agents/*.toml`을 프로젝트 범위 역할 파일로 설명한다. 현재 대화의 `spawn_agent` 도구에는 `agent_type` 인자가 없어 파일 자동 선택은 **미지원/미검증**이다. 이번 조사는 역할별 지침을 위임 메시지에 명시했다. (2026-12-09)
- 어떤 조사 결과도 실주문 실행 승인을 대신하지 않는다. 사용자 정책상 AI 에이전트는 실계좌 주문을 직접 실행하지 않는다.

## 비용 상태

이번 조사에서 가입·결제·API 인증은 없었고 추가 외부 서비스 비용도 발생시키지 않았다. KRX·공공데이터포털·Alpha Vantage 무료 범위는 각 약관과 한도가 있다. 미국 생존 편향 없는 상용 데이터, 토스 API 이용 조건, 홈 서버 전력·회선·백업 비용은 요구 범위와 계약 확인 전 **미확정**이다. [시장 데이터 조사](MARKET_DATA_SOURCES.md) (2026-12-09).
