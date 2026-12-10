# Toss Trading

토스증권 공식 Open API를 활용하는 개인용 퀀트 주식 자동매매 플랫폼 프로젝트입니다.

현재는 **서비스 기획·요구사항 정의를 마치고 아키텍처 설계를 준비하는 단계**입니다. 애플리케이션 코드, 주문 엔진, 모의매매 엔진, 배포 환경은 아직 없습니다. 개발과 테스트는 Mock·자체 모의매매를 기본으로 하며, AI 에이전트의 실계좌 주문 실행을 금지합니다. 목표는 하나의 매매 봇이 아니라 전략을 연구·등록·검증·비교·독립 운영하는 개인용 플랫폼입니다. 운영 서버는 Codex/ChatGPT 세션 없이 동작하도록 설계합니다.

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
- 현재 `tossinvest-skill`은 설치되어 있으나 보안 검토와 격리가 끝나기 전까지 실행하지 않습니다.

## 공식 자료

- [토스증권 Open API 개발자 문서](https://developers.tossinvest.com/docs)
- [Codex Subagents 공식 문서](https://learn.chatgpt.com/docs/agent-configuration/subagents)
