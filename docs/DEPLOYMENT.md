# Debian 홈 서버 배포 계획

개발 브랜치는 `master` 하나를 사용한다. Windows와 Debian에서 같은 GitHub 비공개 저장소를 사용하고, Debian `codex-dev`에서 운영 Compose 프로젝트 `toss-mvp` 하나를 실행한다. 테스트는 같은 서버에서 별도 PostgreSQL과 Docker 프로젝트를 사용한다. 자동 배포기는 아래 설계에 따라 후속 구현한다.

## 최초 설정

- Debian 13, N100 VM 4코어, RAM 6GB, 디스크 80GB 기준이다. `youngjin`의 개발 체크아웃은 `/home/youngjin/projects/toss-trading`을 사용한다. 배포 빌드는 별도 디렉터리에 추출한 커밋으로 수행한다. 이 디렉터리는 운영 환경을 하나 더 만들지 않고 개발 중인 파일이 배포에 섞이는 것을 막는다.
- 서버가 GitHub에서 가져오는 권한은 저장소 전용 읽기 전용 SSH deploy key로 제한한다. 개발자의 쓰기 인증과 구분하고 GitHub 호스트 키를 검증한다. 서비스 운영·테스트·백업 비밀은 Git과 작업 트리 밖에 둔다. [GitHub deploy key](https://docs.github.com/en/authentication/connecting-to-github-with-ssh/managing-deploy-keys)
- 운영 DB는 새로 생성한다. 기존 Windows DB와 관리자 세션은 가져오지 않는다. 별도 이전이 필요해지면 권리와 보존 범위를 확인한 뒤 암호화 백업과 복원 훈련을 거친다.

### 환경 파일

`~/.config/toss-trading/production.env`는 권한 `0600`, 상위 디렉터리는 `0700`으로 제한한다. 테스트 DB도 별도 비밀번호가 있는 `test.env`를 사용한다. 토스 키와 DB 비밀번호는 운영자만 입력하고 로그와 Compose 설정 출력에 포함하지 않는다. Docker 제어 권한은 운영 비밀에 접근할 수 있는 권한으로 취급한다.

| 변수 | 운영 기준 |
| --- | --- |
| `POSTGRES_PASSWORD` | Debian에서 생성한 운영 DB 전용 비밀번호. Compose가 앱의 `APP_DB_PASSWORD`로 전달한다. |
| `TOSS_CLIENT_ID`, `TOSS_CLIENT_SECRET` | 토스 조회 연결에 필요한 값. 서버의 실제 인터넷 출구 IP를 토스 Open API 허용 목록에 등록한다. Tailscale 주소는 웹 관리용이다. |
| `APP_PORT` | `45174`. 기존 Compose 설정이 `127.0.0.1`에만 게시한다. |
| `APP_ALLOWED_ORIGIN` | 실제로 접속할 Tailscale Serve HTTPS 주소를 끝 슬래시 없이 입력한다. |
| `APP_SECURE_COOKIES` | HTTPS 접속 시 `true`. |
| `APP_TOSS_LIVE_MANUAL` | 최초 배포 및 자동 배포 기본값 `false`. 실제 거래 활성화는 별도 승인과 동작 검증 이후에만 수행한다. |

Tailscale HTTPS를 사용할 수 있게 설정한 뒤 호스트에서 `tailscale serve --bg http://127.0.0.1:45174`로 프록시하고 `tailscale serve status`로 접속 주소를 확인한다. tailnet 접근 정책은 운영자만 해당 서버의 HTTPS에 접근할 수 있도록 제한한다. 공용 인터넷에 게시하는 Funnel은 사용하지 않는다. [Tailscale Serve](https://tailscale.com/docs/reference/tailscale-cli/serve)

### 첫 기동 명령

아래는 비공개 저장소 준비와 서버 접속 승인이 끝난 뒤 Debian에서 실행할 명령이다. `APP_ALLOWED_ORIGIN`을 Serve 주소에 맞춘 후 앱을 시작한다. 비밀번호는 관리자 CLI에서 숨김 입력한다.

```bash
cd /home/youngjin/projects/toss-trading
compose=(docker compose --env-file "$HOME/.config/toss-trading/production.env" -p toss-mvp \
  -f infra/app.compose.yaml -f infra/toss-paper.compose.yaml)
"${compose[@]}" up -d --build --wait --wait-timeout 120
"${compose[@]}" exec app /app/.venv/bin/python -m toss_trading.admin
curl --fail --silent --show-error http://127.0.0.1:45174/health/ready
```

Tailscale HTTPS로 로그인하고 실제 계좌·시세 읽기와 비로그인 API 거부를 확인한다. 호스트 재부팅 뒤 Docker·Tailscale·앱·DB·worker 상태를 확인한다. 기존 앱·DB·ingress는 `unless-stopped`이고 worker는 `on-failure`다. 운영 준비 변경에서 worker에 `unless-stopped`를 적용한 뒤, 재부팅으로 프로세스가 올라와도 거래가 정지 상태로 남는지를 검증한다. [Docker 재시작 정책](https://docs.docker.com/engine/containers/start-containers-automatically/)

## 단일 서버 자동 배포 설계

수동 배포와 `systemd` 타이머가 같은 배포 진입점을 사용한다. 타이머는 약 5분마다 비공개 GitHub `master`를 가져오며, 운영자가 개발하는 작업 트리를 수정하지 않는다. 배포 진입점이 구현되고 첫 배포·실패 복구를 시험한 후 타이머를 활성화한다. [systemd 타이머](https://www.freedesktop.org/software/systemd/man/latest/systemd.timer.html)

1. 배포 시작 전에 서버 로컬 `flock`을 획득한다. 원격에서 확인한 전체 커밋 SHA를 고정하고, 이미 배포했거나 동일 실패를 기록한 SHA면 건너뛴다. 마지막 성공 SHA의 후손인 후보만 자동 처리한다. 강제 갱신과 실패 SHA 재시도는 운영자가 명시적으로 실행한다.
2. 후보 SHA의 코드를 별도 경로에 추출한다. 운영 비밀 없이 격리된 테스트 PostgreSQL에서 전체 백엔드 회귀, 프론트엔드 빌드, 필요한 Chromium 스모크 테스트를 실행한다. 테스트 DB의 이름·볼륨·네트워크·비밀번호는 운영과 분리한다. 테스트가 끝나면 해당 배포 전용 자원만 정리한다. RAM 6GB 기준에서 빌드·테스트·백업을 겹쳐 돌리지 않고 디스크 여유를 점검한다.
3. 마지막 성공 커밋과 후보의 실제 변경을 비교한다. `frontend/`만 바뀌면 검증한 앱 이미지를 적용하고 `docker compose up -d --no-deps --no-build --wait app`으로 앱만 교체한다. 운영용 Compose override의 `app`, `worker`, `migrate`는 각각 이미지 SHA를 기록한다. 프론트 배포 이후 다른 명령으로 worker가 새 이미지로 바뀌지 않도록 기존 worker 이미지와 마이그레이션 이미지를 고정한다. 프론트 일부 경로만 비교해 백엔드 변경을 놓치는 경우를 막기 위해 분류가 모호하면 아래의 백엔드 절차를 따른다. [Docker Compose 기동 옵션](https://docs.docker.com/reference/cli/docker/compose/up/)
4. 주문·계좌 대조·위험·전략·worker 또는 스키마 코드가 바뀌면 새 주문 경로를 지속 가능한 정지 상태로 잠근다. 실제 운영 엔진이 연결된 이후에는 토스 미체결·체결과 내부 원장의 일치를 확인하고 결과 불명 주문이 남으면 배포를 중단한다. 배포 뒤에도 정지를 유지하며 운영자가 재검증 및 재가동을 승인한다. 현재의 수동 Live 토글을 자동으로 이어받아 켜지 않는다.
5. 스키마 변경 전에는 운영 쓰기를 멈추고 `pg_dump` 백업을 만든다. 권한이 확인된 데이터만 포함하고 암호화해 Git 밖에 저장한다. 운영 DB를 건드리기 전에 격리 DB에 `pg_restore --exit-on-error`로 복원한 뒤 후보 마이그레이션을 검증한다. 복원에 성공한 백업과 이전 이미지를 확인한 후 운영 마이그레이션을 적용한다. [PostgreSQL 백업·복원](https://www.postgresql.org/docs/current/backup-dump.html)
6. 기동 후 Compose 헬스체크, ingress를 통과한 `/health/ready`, 비로그인 API `401`, 배포한 정적 파일을 확인한다. 주문·전략 계층이 바뀐 경우 재기동 뒤 영속 정지와 계좌·주문 재대조도 확인한다. 검증을 통과한 경우에만 운영 성공 SHA를 기록한다.
7. 실패 시 자동으로 거래를 재개하지 않는다. 스키마 변경이 없으면 이전 검증 이미지를 복구한다. 스키마 변경 후에는 이전 코드 호환성을 검증한 경우에만 이미지 복귀를 사용한다. 그 외에는 새 DB로 보존 백업을 복원하고 주문·체결 상태를 재대조하는 운영자 복구 절차를 적용한다. 실패 단계와 SHA를 남기고 배포 오류를 운영자에게 알린다.

## 배포 전에 실제로 확인할 항목

- 타이머가 같은 SHA를 한 번만 적용하며, 빌드나 테스트 실패 시 운영 컨테이너가 유지된다.
- 프론트 배포 전후 worker 컨테이너 ID와 표시 중인 worker 이미지가 일치한다.
- 앱 교체 실패 시 이전 이미지와 헬스체크가 정상 복구된다. 스키마 변경 실패는 격리 복원에서 재현한다.
- 재부팅 후 데몬과 필요한 컨테이너가 올라오고, 이전 승인이나 캐시만으로 실제 거래가 시작되지 않는다.
