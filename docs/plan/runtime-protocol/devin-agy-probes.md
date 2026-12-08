# Devin·agy 호스트 실측: 사전 등록

2026-12-06. 대상은 Devin CLI 3000.15.14와 Antigravity CLI(agy) 1.5.24다.
이 문서는 실측을 돌리기 **전에** 질문, 볼 것, 결과별 설계 분기를 고정한다.
결과는 `deliverables/devin-agy-20261206/probes.json`과 이 문서 끝의 "결과" 절에 적는다.
분기를 결과를 본 뒤에 바꾸지 않는다. 바꿔야 하면 바꾼 이유와 날짜를 따로 적는다.

배경과 전체 계획은 [plan.md](plan.md)의 2026-12-06 추가 절을 따른다.
두 CLI 모두 인프로세스 확장 API가 없고 MCP stdio 서버와 명령 훅만 있다.
설계는 MCP 서버가 호스트 프로토콜 연결을 쥐고(브리지), 훅이 세션 수명과 자연 경계를
브리지에 알리는 구조다. 아래 실측이 그 구조의 미확인 전제를 정한다.

## 도구

- `scripts/probe-host-instrument.py hook --dir <dir>`: 훅 명령으로 등록한다. stdin, 환경변수
  이름 전체와 접두어가 맞는 값, `ps` 조상 사슬을 `<dir>/hook-<event>-<ns>.json`에 남긴다.
  `<dir>/script.json`에 이벤트별 `sleep`·`exit`·`stdout`을 적으면 그대로 따른다.
- `scripts/probe-host-instrument.py mcp --dir <dir>`: stdio MCP 서버다. 받은 모든 메시지,
  시작 시 환경과 조상 사슬을 `<dir>/mcp-<pid>.jsonl`에 남긴다. 도구는 `probe_echo`,
  `probe_slow`, `probe_elicit`이다.
- `scripts/probe-devin-host.py`, `scripts/probe-agy-host.py`: 일회용 프로필과 작업 폴더를
  만들고 설정을 쓰고 결과를 모은다. 대화형 조작은 tmux로 한다.
- 이름에 `TOKEN`·`KEY`·`SECRET`·`CSRF`·`PASSWORD`·`CREDENTIAL`·`AUTH`가 든 환경변수는 값을 남기지 않는다.

## 격리

- tmux는 전용 소켓(`tmux -L xsm-probe`)으로 띄우고, 서버 환경에서 `CLAUDE_CODE_*`·
  `CLAUDECODE`·`CODEX_*`를 지운다. 물려받는 경우는 P6 실측에서만 일부러 만든다.
- 기본은 일회용 프로필이다. Devin은 `HOME`과 `XDG_CONFIG_HOME`·`XDG_DATA_HOME`·
  `XDG_CACHE_HOME`, agy는 `HOME`을 일회용 경로로 둔다. `XSM_HOME`도 일회용이다.
- 일회용 작업 폴더에는 `.git`을 만든다(두 CLI가 저장소 루트까지 설정을 찾는다).
- 자격 증명 파일은 복사하지 않는다. 일회용 프로필 로그인은 CLI의 로그인 절차로 한다.
- Devin은 `--process-model`을 명시한다. 데몬 실측은 일회용 `XDG_*` 아래에서 별도 데몬이
  뜨는지 확인한 뒤에만 한다.
- 첫 모델 턴 전에 훅·MCP 덤프의 `XSM_HOME`·`HOME`이 일회용 경로인지 확인한다. 아니면 중단한다.
- 실제 프로필이 필요한 항목(P0-8의 가져온 서버와의 우선순위)만 실제 프로필에서 하고,
  그때도 `XSM_HOME`은 일회용으로 둔다.
- 모델을 쓰는 턴은 한 줄 프롬프트로 한다.

## 질문과 분기

### P0-1 (Devin)·P0-2 (agy) 프로세스 구조와 세션 구분자

- 볼 것: 훅 명령과 MCP 자식의 pid·ppid·comm·lstart, TUI 프로세스와의 관계. 한 프로필에서
  동시 세션 2개를 띄웠을 때 MCP 자식이 세션마다 따로 뜨는지. 훅과 MCP 자식의 환경변수,
  MCP `initialize`·`tools/call`의 `params`(`clientInfo`, `_meta`)에 세션을 가리는 값이 있는지.
  Devin은 `in-process`와 `daemon` 각각.
- 분기:
  - **D-A**: 호스트 프로세스 하나에 세션 하나, MCP 자식이 그 아래 → 조상 pid+lstart로 짝짓기.
  - **D-B**: 호스트를 여러 세션이 나눠 쓰지만 구분자가 있음 → (조상, 구분자)로 짝짓기.
  - **D-C**: 나눠 쓰고 구분자 없음 → 그 프로세스 모델은 지원하지 않는다. Devin 데몬이
    D-C면 Devin은 `in-process`에서만 지원이고, 부분 결과로 보고한다.

### P0-3 훅 입력과 순서

- 볼 것: 쓰려는 모든 이벤트의 stdin 전체 키. cwd를 주는 첫 이벤트. MCP `initialize`와
  SessionStart 훅의 시간 순서. agy PreInvocation·PostInvocation이 모델 호출마다 뜨는지.
- 분기: 참여를 여는 이벤트를 "세션 ID와 cwd를 함께 가진 첫 훅"으로 확정한다. 훅이 MCP
  자식보다 먼저 뜨면, 브리지가 없을 때 훅은 아무것도 하지 않고 다음 훅에서 다시 시도한다.

### P0-4 주입 효과와 증거

- 볼 것: `XSMPROBE-<uuid>` nonce를 주입하고 "이 nonce를 그대로 말하라"고 시켰을 때 모델이
  말하는지. Devin: UserPromptSubmit·PostToolUse `additionalContext`. agy: PreInvocation·
  PostInvocation의 `userMessage`와 `systemMessage` 각각. 턴 중간(PostToolUse/PostInvocation)
  주입이 같은 턴에 반영되는지. nonce가 저장소(agy `transcriptPath`, Devin `sessions.db`)에
  남는지와 그 시점. Devin `sessions.db`를 읽기 전용으로 열 때 파일(`-shm`·`-wal`)이
  바뀌는지. 1K·8K·32K 크기.
- 분기:
  - **E-A**: 주입이 보이고 저장소에 2초 안에 남음 → 저장소 nonce를 증거로 `admitted`.
  - **E-B**: 보이지만 증거를 얻을 수 없음(안 남음, 늦게 남음, 읽기가 파일을 바꿈) → `queued`
    보고. claim은 임대가 끝날 때까지 유지하고 재주입하지 않는다.
  - **E-C**: 어떤 이벤트에서도 주입이 모델에 닿지 않음 → pull-only. 자연 경계 전달 미지원으로 문서화.
- agy 역할 선택: `userMessage`가 닿으면 선례대로 그것을 쓴다. `systemMessage`만 닿으면
  `metadata.user_markdown`으로 사용자에게 보이게 한다.

### P0-5 Stop

- 볼 것: Devin `decision: block`과 agy `decision: continue`가 루프를 다시 여는지, `reason`이
  모델에 보이는지. `stop_hook_active`·`continuationActive`가 뒤집히는지. Devin에서 Esc와
  Ctrl-C로 턴을 끊었을 때 Stop 훅이 뜨는지, 입력으로 정상 종료와 구분되는지. agy에서
  취소 시 `terminationReason`이 `USER_CANCELED`인지.
- 분기: 취소를 구분할 수 있는 런타임만 Stop 수신을 쓴다. 구분할 수 없으면 그 런타임에서
  Stop 수신을 빼고 문서에 적는다.

### P0-6 유휴 깨우기

- 볼 것: 유휴 상태의 agy 대화형 세션에 다른 셸에서 `agy agentapi send-message <id> <text>`를
  보냈을 때 턴이 시작되는지. 필요한 환경변수. 메시지가 user로 귀속되는지 agent/system으로
  귀속되는지. 바쁜 세션에서의 동작. 종료 코드와 출력. Devin은 `acp`·`daemon` 하위 명령의
  `--help`에서 세션에 입력을 넣는 문서화된 경로가 있는지만 본다.
- 분기:
  - **W-A**: 유휴·바쁨 모두 안정적으로 닿고 user 귀속이 아님 → opt-in 깨우기(기본 꺼짐).
  - **W-B**: 유휴에서만 닿음 → opt-in, 바쁠 때는 자연 경계로.
  - **W-C**: user로 귀속되거나 불안정하거나 세션 밖에서 부를 수 없음 → 미지원.
  - Devin: 문서화된 경로가 없으면 미지원. tmux `send-keys`는 네이티브 경로가 아니므로 쓰지 않는다.

### P0-7 사용자 질문과 도구 승인

- 볼 것: MCP `initialize`가 `elicitation`을 광고하는지. `elicitation/create`가 TUI에 그
  문구를 보이고 실제 accept/decline/cancel과 값을 돌려주는지. MCP 도구 호출에 승인
  프롬프트가 뜨는지, 답하지 않으면 얼마나 기다리는지.
- 분기:
  - **Q-A**: 왕복이 됨 → `present`를 연결하고 `user-decisions`를 광고한다.
  - **Q-B**: 광고하지만 표시되지 않거나 값이 비어 옴 / **Q-C**: 광고하지 않음 → 광고하지 않는다.
  - 승인 프롬프트가 120초(claim 임대)를 넘겨 기다릴 수 있으면 설치기에 `--allow-tools`를 둔다.

### P0-8 이름과 우선순위

- 볼 것: Devin에서 `mcp_config.json`의 `xsm`과 `~/.claude.json`에서 가져온 `xsm`이 함께 있을
  때 무엇이 뜨는지, 모델에 보이는 도구 이름. `~/.config/devin/hooks.v1.json`(사용자 수준)이
  읽히는지. agy에서 `<config>/plugins/<name>`을 손으로 둔 플러그인이 `agy plugin install`
  없이 읽히는지, `plugin.json`에 `name`만 있으면 되는지, 같은 이름의 MCP 서버가 다른
  플러그인에 있을 때.
- 분기: MCP 서버 키(`xsm` 또는 `xsm-host`), 플러그인 디렉터리 이름. Devin 사용자 수준
  `hooks.v1.json`이 읽히면 설치기는 그 파일을 소유하고, 아니면 `config.json`의 항목을 소유한다.

### P0-9 훅 실패와 지연

- 볼 것: 쓰려는 이벤트마다 exit 1, exit 127(명령 없음), 타임아웃, 빈 stdout, 깨진 stdout일 때
  턴이 진행되는지. agy가 빈 stdout을 받아들이는지 `{}`가 필요한지. 아무것도 하지 않는
  훅 하나의 왕복 시간.
- 분기: 실패 시 출력(없음 또는 `{}`), 훅 `timeout` 값. 턴을 멈추는 실패 형태가 있으면
  런처가 그 형태를 내지 않게 한다.

### P0-10 세션 수명

- 볼 것: `/clear`·`/resume`·`/fork`·정상 종료·`kill -9`·터미널 닫기에서 뜨는 훅과 ID 변화,
  MCP 자식이 죽는지. Devin 데몬에서 두 번째 클라이언트가 같은 세션에 붙을 때.
- 분기: 참여를 닫는 신호(SessionEnd 또는 MCP EOF)와 다시 여는 조건.

### P0-11 서브에이전트

- 볼 것: 서브에이전트 실행 중 훅이 뜨는지, 세션 ID가 따로인지, 부모를 알 수 있는지.
- 분기: 부모를 알 수 있으면 `native-lineage`로 자식을 연다. 알 수 없으면 자식은 참여자로 열지 않는다.

### P0-12 프로필 격리와 신뢰

- 볼 것: 일회용 `XDG_*`·`HOME`에서 세션 뒤 실제 프로필에 새로 생긴 파일이 있는지. 프로젝트
  범위 훅·MCP가 신뢰 승인 전에 도는지, 신뢰가 어디에 기록되는지. MCP 자식이 같은
  `XDG_*`·`HOME`을 보는지.
- 분기: `--home`의 뜻(Devin: 설정 디렉터리, agy: 설정 루트)과 데이터 디렉터리를 얻는 법.

### P0-13 워커 실행 경로

- 볼 것: `-p` 실행에서 프롬프트를 stdin으로 받는지, 훅이 뜨는지, 훅이 환경변수를 물려받는지,
  SIGINT 뒤 종료 코드와 상태, 재개. `acp`에서 세션 생성이 ID를 돌려주는지, MCP 서버를
  세션에 줄 수 있는지, 취소가 있는지.
- 분기: 프런트엔드를 ACP로 만들지 `-p`+브로커로 만들지. 둘 다 모델 턴 전에 세션 ID를
  결속할 수 없으면 그 런타임의 워커 프로바이더는 미완이다.

### P0-14 스킬

- 볼 것: `<config>/skills/xsm` 심볼릭 링크가 읽히는지, 그 세션의 셸 `xsm`이 호출자를
  누구로 판정하는지.
- 분기: 링크가 읽히고 셸 호출자가 그 세션으로 판정될 때만 설치기가 스킬을 링크한다.

## 결과

2026-12-06, macOS. 원자료 요약은 `deliverables/devin-agy-20261206/`에 있다(`probes.json`이 항목별
결과, `*-summary.json`이 계측기 요약, `acp-summary.json`이 ACP 실측). 일회용 프로필은 agy가
Google OAuth, Devin이 `devin auth login`으로 로그인했다. 격리된 `XSM_HOME`에는 아무것도 쓰이지 않았다.

| # | 분기 | 본 것 |
|---|---|---|
| P0-1 | **D-B** | Devin `in-process`: TUI가 `devin acp` 자식을 띄우고 훅·MCP 자식이 그 아래다. `daemon`: `devin daemon run` 하나가 모든 세션의 훅·MCP 자식을 품는다. 두 모델 모두 MCP 자식은 세션마다 따로 뜬다. `DEVIN_TRACEPARENT`가 한 세션의 MCP 자식과 모든 훅에서 같고 세션끼리 다르다(동시 세션 2개, 4턴). `/clear`로 생긴 세션에는 이 변수가 훅과 MCP 자식 모두에 없다. MCP `tools/call`의 `_meta`에는 `progressToken`만 있다. |
| P0-2 | **D-A** | agy: 훅과 MCP 자식이 `agy` CLI 프로세스의 자식이다. MCP 자식은 프로세스당 하나이고 대화가 생기기 전에 뜬다. 훅에는 `ANTIGRAVITY_CONVERSATION_ID`가 있고 MCP 자식에는 없다. MCP 자식의 cwd는 플러그인 폴더다. |
| P0-3 | — | Devin SessionStart는 TUI 시작 때 뜨고 `session_id`·`source`만 준다. cwd는 환경변수 `DEVIN_PROJECT_DIR`에 있다. agy SessionStart는 대화의 첫 프롬프트 때 뜨고 `conversationId`·`rootConversationId`·`cwd`·`transcriptPath`를 준다(문서와 달리 cwd가 있다). 두 CLI 모두 MCP `initialize`가 SessionStart보다 먼저다. |
| P0-4 | **E-A** (둘 다) | Devin: UserPromptSubmit·PostToolUse의 `additionalContext`가 모델에 닿고(PostToolUse는 같은 턴 안에서), `sessions.db`의 `message_nodes`에 `role: system`, `telemetry.source: hooks`로 바로 남는다. Devin이 DB를 연 상태에서 `mode=ro` 조회는 `db`·`-shm`·`-wal`의 수정 시각을 바꾸지 않았다. TUI에는 보이지 않는다. agy: PreInvocation의 `userMessage`가 모델에 닿고 TUI에 보이며 transcript에 `SYSTEM_SDK`/`USER_INPUT`으로 남는다. 평문 `systemMessage`도 닿고 훅 뒤 6ms에 transcript에 남지만 TUI에 보이지 않는다. PostInvocation 주입은 남기만 하고 그 턴에서 답하지 않는다. 32KB 주입은 둘 다 닿았다. |
| P0-5 | 유지 (둘 다) | Devin: Stop `block`이 사유와 함께 루프를 다시 열고, 이어지는 Stop의 `stop_hook_active`가 참이다. agy: Stop `continue`가 사유를 시스템 메시지로 넣고 루프를 다시 연다. `continuationActive`는 문서와 달리 계속 거짓이고 `executionNum`이 올라간다. 두 CLI 모두 사용자가 Esc로 끊으면 Stop 훅이 뜨지 않는다. |
| P0-6 | **W-C** / 미지원 | agy: 다른 셸의 `agy agentapi send-message`는 `ANTIGRAVITY_LS_ADDRESS is not set`으로 실패한다. 이 변수는 훅과 MCP 자식에 주어지지 않는다. Devin: 세션에 입력을 넣는 명령이 없다. |
| P0-7 | **Q-B** (둘 다) | 둘 다 `elicitation`을 광고하지만 `elicitation/create`는 화면에 아무것도 보이지 않고 즉시 Devin `decline`, agy `cancel`을 돌려준다. 둘 다 MCP 도구 호출마다 승인을 묻는다. agy의 프롬프트는 150초 뒤에도 기다리고 있었다. 둘 다 영구 허용 선택지가 있다. |
| P0-8 | 서버 키 `xsm` | Devin: `<config>/mcp_config.json`의 `xsm`이 `~/.claude.json`에서 가져온 `xsm`을 대체한다(가져온 쪽은 뜨지 않는다). `~/.claude.json`의 훅은 Devin에서 실제로 돈다. 사용자 수준 `hooks.v1.json`은 읽히지 않는다. 도구 이름은 `mcp__<server>__<tool>`. agy: `<config>/plugins/` 아래 손으로 둔 폴더가 `plugin.json`의 `name`만으로 읽힌다. 도구 이름은 `<plugin>_<server>/<tool>`. |
| P0-9 | 출력 없이 exit 0 | Devin: exit 1과 타임아웃은 화면에 `Hook failed`를 보이고 턴을 진행한다(타임아웃은 그만큼 늦는다). 깨진 stdout은 무시된다. agy: exit 1·exit 2·깨진 stdout·빈 stdout·타임아웃 모두 턴을 진행한다. |
| P0-10 | 아래 | Devin: `/exit`은 두 모델 모두 SessionEnd를 낸다. `in-process`의 `/clear`는 SessionEnd(`clear`) 뒤 새 `devin acp`와 새 MCP 자식을 띄운다. 데몬에서는 클라이언트를 `kill -9` 해도 훅이 없고 세션이 남으며, 다시 연 세션의 훅과 도구 호출은 원래 MCP 자식으로 간다. 데몬의 `/clear`는 옛 세션의 SessionEnd를 내지 않는다. agy: `/clear`는 같은 프로세스·같은 MCP 자식에서 새 `conversationId`를 만들고 다음 프롬프트에 SessionStart가 뜬다. 종료 이벤트는 없고 종료 때 MCP 자식이 EOF를 받는다. |
| P0-11 | 자식 미참여 | Devin 서브에이전트는 자기 훅도 MCP 자식도 없다. agy 서브에이전트는 자기 `conversationId`로 훅이 뜨고 `rootConversationId`가 루트를 가리킨다. 직접 부모는 주어지지 않는다. |
| P0-12 | — | Devin의 자격 증명·세션 DB·잠금·신뢰 기록은 일회용 `XDG_DATA_HOME`에, agy의 상태는 일회용 `HOME`에 생겼다. 실제 Devin 설정·자격 증명·세션 DB는 바뀌지 않았다. 실제 `sessions.db-shm`의 수정 시각은 실측과 무관하게 1분쯤마다 바뀐다. |
| P0-13 | **ACP 프런트엔드** | 두 CLI의 `acp` 모드 모두 `session/new`가 프롬프트 전에 세션 ID를 돌려주고, 그때 준 MCP 서버를 띄우고, 훅이 같은 ID로 뜬다. `session/cancel`은 `stopReason: cancelled`로 끝난다. |
| P0-14 | 링크 안 함 | 셸 `xsm`의 호출자는 Claude·Codex 조상으로만 풀린다(`xsm/registry.py`). 둘째 조건이 성립할 수 없어 실측하지 않았다. 2026-12-08 추가: 이 때문에 두 CLI에 칠 명령이 없었다. 셸 스킬 링크 대신 도구를 쓰는 전용 스킬(`integrations/host-skill/SKILL.md`)을 설치한다. 격리 프로필의 대화형 세션에서 agy 1.5.26의 `/xsm:xsm list`와 Devin 3000.15.14의 `/xsm list`가 `xsm_discover`를 부른 것을 확인했다. |

### 설계에 주는 결론

- **Devin 짝짓기.** 훅과 브리지는 (부모 pid, `DEVIN_TRACEPARENT`)로 짝짓는다. 둘 다 이 변수가 없을
  때는 그 부모 아래 아직 짝이 없는 브리지 묶음이 정확히 하나일 때만 짝짓는다. 둘 이상이면 짝짓지
  않는다. 이 변수는 문서에 없는 원격 측정용 값이다. 문서에 적는다.
- **agy 짝짓기.** 부모 pid와 시작 시각으로 짝짓는다. 루트 대화(`conversationId ==
  rootConversationId`)만 참여자다. 다른 루트 ID의 SessionStart가 오면 앞의 참여를 닫고 새로 연다.
- **전달.** Devin은 UserPromptSubmit·PostToolUse의 `additionalContext`, agy는 PreInvocation의
  `userMessage`다. agy의 PostInvocation은 전달에 쓰지 않는다. 증거는 Devin `sessions.db`의
  `role: system`·`source: hooks` 행, agy `transcriptPath`의 nonce다.
- **Stop 수신.** 둘 다 쓴다. Devin은 `stop_hook_active`가 거짓일 때, agy는 `executionNum == 0`이고
  `terminationReason == "NO_TOOL_CALL"`이고 `fullyIdle`일 때만이다. agy는 Stop에서 짧은 사유만 주고
  이어지는 PreInvocation에서 원문을 전달한다.
- **미지원으로 적는 것.** 유휴 세션 깨우기(둘 다), 사용자 질문 표시(둘 다), 서브에이전트의 독립 참여.
- **도구 승인.** 승인 프롬프트가 claim 임대 120초를 넘겨 기다리므로 설치기에 `--allow-tools`를 둔다.
- **Devin 설치.** MCP 서버 키는 `xsm`, 훅은 `config.json`의 항목 단위 소유다.
- **워커.** 두 런타임 모두 ACP 프런트엔드로 만든다. Devin은 `--process-model=in-process`를 붙인다.
  `--process-model daemon`처럼 띄어 쓰면 `daemon` 하위 명령으로 읽히므로 `=`를 쓴다.

### 하지 않은 것

- exit 127(명령 없음) 훅은 돌리지 않았다. exit 1·2와 같은 경로로 보았다.
- 크기 사다리는 32KB 한 점만 쟀다.
- "2초 안" 기준은 agy `systemMessage`만 시간을 쟀다(6ms). agy `userMessage`와 Devin은 저장 시각이
  훅 시각과 같은 초라는 것만 확인했다.
- 빈 수신함일 때의 훅 지연은 재지 않았다. 구현한 런처로 잰다.
- Devin 데몬에 ACP 클라이언트로 붙어 세션에 프롬프트를 넣는 경로는 시도하지 않았다.
- P0-14는 실측하지 않았다.
