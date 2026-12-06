# herdr-core 조사: 에이전트가 에이전트를 띄우는 터미널 런타임

- 조사일: 2026-11-04
- 질문: `https://herdr.dev/core/`가 소개하는 herdr-core(`hc`)의 주장은 소스와 일치하는가, 그리고 xsm이 설계에서 배울 점은 무엇인가?
- 대상: 페이지 [herdr.dev/core](https://herdr.dev/core/), 저장소 [herdrdev/herdr-core](https://github.com/herdrdev/herdr-core)
- 고정 커밋: `ec8adcdf0da38e539e8702f7c37801647da035f3` (2026-11-04). 릴리스는 0.1.17(2026-11-02)까지 나와 있고 최신 릴리스 태그는 없다(`latestRelease: null`).
- 방법: 페이지 본문(Jina Reader), 저장소를 얕게 복제해 README, `CHANGELOG.md`, `AGENTS.md`, `CONTRIBUTING.md`, `docs/`, `schema/README.md`, `crates/herdr-core/src/SKILL.md`, 소스 일부(`notes.rs`, `input.rs`, `status.rs`, `wait.rs`, `sweep.rs`, `kept.rs`)와 테스트 머리말을 읽었다. xsm 쪽은 해당 모듈을 grep과 부분 읽기로 대조했다. **빌드·테스트·실행은 하지 않았다.** 동작 설명은 문서와 코드에서 읽은 것이며 관측 결과가 아니다.
- xsm 비교 기준: `842e7a1`. 아래 `xsm/` 줄 번호는 이 커밋의 작업트리 기준이다(`xsm/`, `tests/`에 미커밋 변경 없음).
- 복제본 위치(임시): `/private/tmp/claude-501/-Users-jaesolshin-Documents-GitHub-cross-session-messaging/63ca2a0c-987a-4da9-8fdf-754b0fc786cf/scratchpad/refs/herdr-core`
- 효력: 이 노트는 레퍼런스 분석이며 ADR의 상태를 바꾸지 않는다. 아래 "배울 점"을 채택할지는 사용자 결정이다.
- 함께 볼 문서: 옛 herdr(터미널 멀티플렉서, 0.9.1)는 [herdr.md](herdr.md). herdr-core는 그 후속 제품이 아니라 별도 제품이다. 매뉴얼이 "`herdr`, the older terminal multiplexer가 아니다"라고 밝힌다(`SKILL.md:3-4`).

## 요약

herdr-core는 프로그램과 코딩 에이전트를 창이 아니라 core가 소유한 터미널에서 실행하고, 뷰어가 사라져도 계속 살려 두는 상주 런타임이다. 에이전트는 `hc run --bg`로 자식 에이전트를 띄우고, `hc send`로 일을 주고, `hc wait`로 기다리고, `hc read`로 결과를 읽는다. 상태는 프로그램이 OSC 7501로 직접 보고한 것만 쓰고 화면을 해석하지 않는다.

페이지의 주장은 모두 소스와 일치한다. 다만 페이지는 제품 소개이고, 신뢰 경계와 에이전트별 제약은 저장소 문서에만 있다.

xsm과의 관계는 세 가지다.
- 범주가 다르다. hc는 터미널을 소유하는 런타임이다. ADR-0003이 정한 "별도 진입점 런타임을 만들지 않는다"와 같은 범주의 구조다.
- 배울 설계는 있다. 알림 중복 억제, 스크래핑의 격리, 후손 프로세스 정리, 버전 일치 매뉴얼, 호환성 스냅샷 게이트, 복구 계약이다.
- xsm의 프레임워크 감지는 hc 터미널을 알아보지 못할 가능성이 높다(4절).

## 1. 정의와 실행 형태

- `hc`는 core 데몬과 holder 프로세스로 구성된다. holder가 터미널을 쥐고 있어서 core를 재시작하거나 업데이트해도 프로그램이 계속 돈다(`docs/security.md` "What runs").
- core는 아무것도 그리지 않는다. 창 배치가 필요한 기능은 `herdr-app`의 몫이다(`AGENTS.md:22-25`, `SKILL.md:8-9`).
- API는 JSON-RPC 2.0이다. Unix 소켓 또는 Windows named pipe 위에서 평문 모드(한 줄 한 메시지)와 프레임 모드(attach 스트림)가 있다. `hc connect`가 같은 프로토콜을 stdin/stdout으로 옮기므로 `ssh box hc connect`가 원격 core가 된다(`schema/README.md` "Connecting").
- 구현은 Rust, Apache-2.0. 저장소 생성 2026-10-16, 첫 공개 릴리스 0.1.10이 2026-10-23(`CHANGELOG.md`).

## 2. 페이지 주장 검증

| 페이지 주장 | 확인 근거 | 판정 |
|---|---|---|
| 프로그램이 창이 아니라 core의 터미널에서 돈다 | README "Run it and come back", `docs/security.md` | 일치 |
| 에이전트가 helper를 띄우고 일을 주고 기다리고 읽는다 | `SKILL.md` "Delegate a task", "Talk, wait, and collect results" | 일치 |
| 여러 머신이 한 목록에 | `docs/machines.md`, `--on box`, `box/t3` 주소 | 일치 |
| 상태는 OSC 7501에서 오고 스크래핑이 없다 | `AGENTS.md:34`, `CONTRIBUTING.md:5`, 테스트가 가짜 에이전트로 7501을 출력 | 일치 |
| 직접 클라이언트를 만들 수 있다 | `schema/hc.openrpc.json`, `schema/README.md` | 일치 |
| Apache 2.0 | `licenseInfo: apache-2.0` | 일치 |

## 3. 페이지에 없는 것

- **신뢰 경계.** core는 샌드박스나 권한 중개자가 아니다. API에는 별도 비밀번호나 클라이언트별 권한 검사가 없고, 같은 계정의 다른 프로세스도 신뢰 경계 안이다. `HC_SESSION`은 보안 경계가 아니다. `blocked` 상태는 일반 send를 막을 뿐 다른 클라이언트에 대한 접근 통제가 아니다(`docs/security.md:3-4`, `:16`, `:43`).
- **업데이트 검증.** 릴리스 검증은 매니페스트의 SHA-256 체크섬이다. 별도 서명 키로 검증하지 않는다. Windows 서명은 서명 프로필이 설정된 경우에만 적용된다(`docs/security.md:96-97`).
- **Codex 제약.** 매뉴얼은 Codex를 `--no-daemon`으로 실행하지 않으면 명령이 hc 밖에서 실행된다고 한다(`SKILL.md:275-276`). 페이지의 `hc run --bg --name review codex ...` 예시에는 이 옵션이 없다. 이 동작은 확인하지 못했다.
- **상태 보고 주체.** 상태는 프로그램이 OSC 7501을 직접 내보낼 때만 생긴다. 템플릿은 첫 보고를 기본 30초 기다린다(`docs/templates.md` "Readiness and input"). 페이지와 매뉴얼의 에이전트 예시는 `pi`와 `claude`/`codex` 직접 실행이 섞여 있고, Claude Code와 Codex가 OSC 7501을 내보내는지는 확인하지 못했다.

## 4. xsm과의 관계: 범주와 감지 공백

- **범주.** hc는 터미널 소유 런타임이고 메시지 전달은 PTY 타이핑이다. 부모에게 가는 알림도 `<hc>…</hc>` 태그로 입력창에 입력된다(`notes.rs:1-2`, `:259-304`). xsm은 Claude의 자체 수신함과 Codex의 queue를 쓰고 입력창에 메시지를 타이핑하지 않는다(`codex_daemon.py` 머리말).
- **권한 모델.** hc에는 프로젝트별 송신 범위가 없다. 확인한 범위에서 영속 메시지 정본(채널·스레드)도 없다. 재시작 뒤 보존 여부는 읽지 않았다.
- **프레임워크 감지 공백.** `xsm/workers.py:78-81`의 `FRAMEWORKS`는 `ORCA_TERMINAL_HANDLE`, `ORCA_PANE_KEY`, `HERDR_PANE_ID`, `HERDR_ENV`만 본다. hc 터미널은 `HC_TERMINAL_ID`(매뉴얼상 "your address", `SKILL.md:10`)와 `HC_TERMINAL_SOCKET`(`client.rs:258-260`)을 쓰고 `HERDR_*`를 주입하는 코드는 찾지 못했다. 그러면 `refuse_inside_framework`(`workers.py:117-125`)가 hc 터미널에서 작동하지 않을 가능성이 높다. 소스를 읽은 추정이며 실행해 확인하지 않았다. 항목을 추가할지는 ADR-0010 범위의 결정이다.

## 5. 배울 점

각 항목은 hc의 구현, xsm의 현재 대응, 확인 못 한 것의 순서로 적는다.

### 5.1 알림이 이미 봤는지를 관측으로 판정한다

- hc: 자식마다 `news`, `seen`, `noted` 카운터를 둔다. 알릴 대상은 `news > max(seen, noted)`이면서 막혔거나 끝난 자식이다(`notes.rs:165-175`). 부모가 그 자식을 `read`/`get`/`wait`로 보면 `seen`이 올라가 알림이 생기지 않는다(`saw()`, `:126-136`). 자식이 이미 `hc send`로 보고한 턴은 소식으로 치지 않는다(`told_parent`, `:112-117`). 이미 그 자식을 `wait` 중인 부모에게는 따로 알리지 않는다(`:172-175`의 `waiting` 필터). 알림 본문은 입력 직전에 다시 계산해 낡은 소식을 버린다(`type_note`의 `prepare` 클로저, `:259-304`).
- xsm: `bounce.py`는 보낸 쪽의 다음 훅에서 한 번 보여 주고 끝낸다(머리말). ADR-0018이 "중복 노출 억제"를 제안 상태로 갖고 있다.
- 확인 못 함: 알림 경로(bounce, attention, 워커 종료 통지) 사이에서 "이미 본 것"을 판정하는 공통 규칙이 있는지는 머리말만 읽어서 확인하지 못했다.

### 5.2 화면 스크래핑을 한 곳에 가두고 이름을 붙여 금지한다

- hc: 상태는 OSC 7501만 쓴다. `AGENTS.md:34`는 "화면 감지, 에이전트 목록, 벤더별 로직 없음. 이것이 가장 도움이 되어 보이며 추가되기 쉬운 것이니 넣지 말라"고 규칙에 이름을 붙인다. `CONTRIBUTING.md:5`는 에이전트별 상태 지원은 core가 아니라 프로그램이나 그 통합에 속한다고 한다.
- xsm: `workers.py:858` `_at_trust_prompt`가 런타임별 화면 문구(`TRUST_PROMPTS`, `:69`)로 신뢰 대화를 판정한다. `workers.py:812-816`의 주석은 `/rename`을 신뢰 화면에서 Enter가 기본값 "Yes"를 고르기 때문에 나중에 입력한다고 적고 있다. hc가 `blocked`일 때 send를 거부하는 이유(`input.rs:415`, `SKILL.md:219-220`의 "don't use it to bypass a permission decision")와 같은 종류의 위험이다.
- 확인 못 함: Claude Code와 Codex가 OSC 7501을 내보내는지. 내보낸다면 있을 때 쓰는 방식으로 읽을 수 있고, 내보내지 않으면 이 항목은 적용되지 않는다.

### 5.3 후손 프로세스를 상속 토큰으로 찾는다

- hc: 터미널마다 무작위 토큰(`HC_SCOPE`)을 환경변수로 넣고 후손이 상속한 토큰으로 전부 찾아 종료한다. 에이전트의 도구 셸은 세션을 떠나기 때문이다. 토큰에 생성 시각이 박혀 있어서 그보다 먼저 시작한 프로세스는 읽지 않는다. 환경을 지우고 세션도 떠나는 프로세스는 놓친다고 소스 주석이 한계를 적는다(`sweep.rs:1-4`, `:9`, `:16`). 시각은 macOS에서 `mach_absolute_time`을 쓴다(`:32-57`).
- xsm: `workers.py:1329` `_terminate`는 `identity.lstart`로 pid 재사용을 막은 뒤 `os.killpg`로 프로세스 그룹에 신호를 보낸다.
- 확인 못 함: 워커의 후손이 그룹을 떠나 남는 경우가 실제로 있는지. 실행해 보지 않았다.

### 5.4 매뉴얼은 바이너리가 출력하고 설치형 스킬은 포인터만 둔다

- hc: `hc --skill`이 그 바이너리 버전의 매뉴얼을 출력한다. 설치되는 스킬은 "언제 쓰는가 + `hc --skill`"만 담은 스텁이고, `tests/skill.rs:3`이 스텁의 유효성을 테스트한다(`AGENTS.md:17-19`).
- xsm: `instructions.py`의 `MESSAGING_GUIDE` 한 곳에서 `skills/xsm/references/messaging.md`와 MCP 도구 설명을 만들고 `tests/test_messaging_instructions.py:11-13`이 일치를 검사한다. `tests/test_version_mix.py:1-4`는 한 머신에 플러그인, 체크아웃, 업데이트 전 세션이 섞이는 문제를 다룬다. `CLAUDE.local.md`의 릴리스 절차는 Codex 플러그인 홈이 맥북 3개, 맥미니 2개이고 Claude 홈은 체크아웃을 직접 쓴다.
- 차이: 사본끼리는 일치하지만 설치된 사본은 갱신 시점에 따라 구버전일 수 있다.
- 확인 못 함: `xsm`에 현재 버전의 가이드 전문을 출력하는 명령이 있는지. `xsm help`(`cli.py:2792`)는 요약만 출력하는 것으로 읽었다.

### 5.5 호환성 게이트를 마지막 릴리스 스냅샷과의 비교로 만든다

- hc: `schema/released.openrpc.json`이 마지막 릴리스의 API다. 현재 스키마가 메서드·매개변수·결과 필드의 제거, 새 필수 입력, 입력 축소, 출력 타입 변경 중 하나라도 하면 테스트가 실패한다. 릴리스 때 현재 스키마를 스냅샷으로 복사하고, 진짜 깨짐은 프로토콜 세대를 올려서만 허용한다(`tests/compat.rs:1-3`, `schema/README.md`).
- xsm: 와이어 헤더는 `[xsm v1 ...]`이고 `envelope.py`에 `CANON_VERSION`이 있다. 두 머신이 서로 다른 버전으로 대화하는 경우가 실제로 있다.
- 확인 못 함: 이전 릴리스의 MCP 도구 스키마나 와이어 포맷을 스냅샷과 비교하는 자동 게이트가 있는지.

### 5.6 복구 계약을 한 문장으로 쓰고 대기 상태에 이름을 붙인다

- hc: `run --keep` 터미널은 프로그램을 잃으면 새 셸만 띄우고 작업은 재실행하지 않는다(README "Run it and come back"). 재시도는 1.5, 3, 6, 12, 30, 60초로 백오프하고, 10초 이상 살았던 프로그램이면 지연을 초기화한다(`kept.rs:9-20`). 복구 대기 중에는 `send`/`keys`/`interrupt`/`attach`가 `unavailable: lost, waiting for its new shell`을 돌려준다(`schema/README.md`).
- xsm: ADR-0018이 "재시도는 업무 부작용의 exactly-once를 약속하지 않는다"고 적어서 방향은 같다.
- 배울 점: 복구 대기 상태를 이름 붙은 오류로 돌려주는 것, 백오프 초기화 조건.

## 6. xsm이 이미 같은 결론에 도달한 것

| hc | xsm |
|---|---|
| send 실패 뒤 맹목적 재전송 금지, 먼저 읽는다(`SKILL.md:54`) | ADR-0018, 동일 ID 재전송과 본문 다이제스트 대조 |
| 자식이 스스로 말 못 하는 상태(blocked, error, exit)만 core가 대신 알린다(`notes.rs:68-71`) | 가장 가까운 대응: commit `0df2541`(명시적 종료 뒤 대기 질문 설명), `bounce.py`(보류 통지). 같은 규칙인지는 대조하지 않았다 |
| 답장 주소를 봉투에 싣는다: `reach="hc send t3 when done or stuck"`(`notes.rs:142-162`, `SKILL.md:130`) | `envelope.py`의 봉투와 헤더 |
| 안내문과 도구 설명을 한 소스에서 생성 | `tests/test_messaging_instructions.py` |
| 보안 문서에 비보장을 명시 | ADR-0009, ADR-0010 "보안 경계가 아니다", `docs/xsm/PROTOCOL.md:440` |
| 전달 증거를 실제 관측 기준으로 | `attention.py:1` "OS 호출 성공이 사람이 봤다는 뜻은 아니다" |
| 사람의 입력창 초안 보호(3분 보류, 자동 응답은 사람 입력으로 세지 않음, `input.rs:17-21`, `:306-313`) | 해당 구조 없음. xsm은 메시지를 입력창에 타이핑하지 않는다. 타이핑은 워커 시작 때 `/rename`과 신뢰 화면 키뿐이다(`workers.py:866-868`, `:965-968`) |

## 7. 범주가 다른 것

채택 여부 판단이 아니라 구조 차이의 기록이다.

- 터미널 소유 상주 런타임, `hc attach`, 부모-자식 수명 결합(`--outlive-parent`)은 ADR-0003이 다루는 범주다.
- 권한 모델이 없고 신뢰 경계가 같은 계정이다. xsm의 범위 제한(ADR-0004)과 수신 정책(ADR-0022)에 대응하는 기능은 없다.
- 문서 API `doc.get`/`doc.set`은 버전이 일치할 때만 쓰고 어긋나면 `conflict`를 돌려주는 불투명 JSON 저장소다. 값은 1MiB까지이고 삭제해도 버전이 유지된다. CLI 명령은 없고 API 전용이다(`schema/README.md:181-186`, `tests/docs.rs`). xsm이 ADR-0006에서 택한 append-only 기여 로그와 다른 모델이다.

## 8. 확인하지 않은 것

- 빌드, 테스트 실행, 실제 Claude Code와 Codex를 hc 안에서 돌린 시험.
- Claude Code와 Codex가 OSC 7501을 내보내는지, Codex `--no-daemon` 제약의 실제 영향.
- hc 터미널의 환경변수 전체 목록. `HC_TERMINAL_ID`, `HC_TERMINAL_SOCKET`과 `HC_SCOPE`, `HC_RUNTIME`만 소스에서 확인했다.
- 메시지와 알림의 재시작 뒤 보존.
- xsm 쪽 5.1, 5.4, 5.5의 "확인 못 함" 항목.
- hc 매뉴얼은 받은 보고를 사용자의 지시가 아니라 자식의 보고로 취급하라고 명시한다(`SKILL.md:125`). xsm 안내문(`instructions.py`)에 같은 취지의 문구가 있는지는 grep으로 찾지 못했다. ADR-0009, ADR-0022의 발신자 신뢰 모델은 이 대조를 위해 읽지 않았다.
- 이 노트는 `docs/references/README.md`의 인덱스에 추가하지 않았다. 그 파일에 이미 커밋되지 않은 변경(4줄 추가)이 있어서 건드리지 않았다.
