# Antigravity CLI (agy) 실험 연결

기본 지원: agy 대화가 XSM 도구·송수신·inbox/ACK·협업 도구를 쓰고, 소유 워커로 일을 맡을 수 있다.

0.7.0에서 도입한 실험 기능이다. macOS에서만 확인했다. 전체 agy 지원이나
다른 런타임과의 기능 동등성을 뜻하지 않는다.

CLI 플러그인은 MCP stdio 서버와 명령 훅을 함께 사용한다.

| 부품 | 파일 | 하는 일 |
|---|---|---|
| MCP 브리지 | [`integrations/agy/mcp_host.py`](../../integrations/agy/mcp_host.py), 공용 [`clients/python/xsm_mcp_host.py`](../../clients/python/xsm_mcp_host.py) | 공통 호스트 프로토콜 연결과 claim 토큰을 쥐고, 프로토콜 도구를 `xsm_xsm/<도구>`로 낸다 |
| 명령 훅 | [`integrations/agy/hook.py`](../../integrations/agy/hook.py), 런처 `hooks/xsm-host-hook` | 대화 시작·모델 호출·Stop을 브리지에 알리고, 브리지가 준 문맥을 `injectSteps`로 낸다 |

**브리지는 이 연결의 필수 부품이다.** 브리지가 없으면 참여도 도구도 없다. 단, 정본 원문은 xsm 쪽에 남는다.
훅은 사용자를 막지 않는다. 런처는 항상 종료 코드 0으로 끝나고, 어떤 실패도 출력 없이 지나간다
(agy는 훅이 어떻게 실패해도 턴을 계속 진행한다).

## 설치·점검·제거

```sh
xsm protocol install agy --home ~/.gemini/config --dry-run
xsm protocol install agy --home ~/.gemini/config
xsm protocol inspect agy --home ~/.gemini/config
xsm protocol uninstall agy --home ~/.gemini/config
```

`--home`은 agy의 설정 루트(`~/.gemini/config`)다. 설치기는 그 아래 `plugins/xsm/` 폴더 하나에 파일 넷
(`plugin.json`, `mcp_config.json`, `hooks.json`, `skills/xsm/SKILL.md`)만 쓴다. 사용자의 `hooks.json`·`mcp_config.json`·`config.json`과
다른 플러그인은 건드리지 않는다. 같은 이름의 남의 폴더, 고쳐진 파일, 폴더에 남이 둔 파일은 보존하고 알린다.
제거하면 파일 넷을 지우고, 비어 있으면 폴더도 지운다.

`inspect`는 `status`(`managed`·`partial`·`absent`)와, 같은 이름의 `xsm` MCP 서버를 가진 다른 플러그인을
`other_xsm_servers`로 알린다. Claude Code 설정을 가져온 `migrated-settings` 플러그인이 그렇다.
설치 뒤에는 agy를 새로 시작한다. 이미 떠 있는 대화는 시작할 때의 훅과 MCP 서버를 쓴다.

### 도구 승인

agy는 MCP 도구를 부를 때마다 승인을 묻고, 답이 올 때까지 기다린다(프로브에서 150초를 넘겼다). 그동안 ACK를
놓칠 수 있다. `xsm protocol install agy --home <폴더> --allow-tools`는 agy의 `settings.json`
(`~/.gemini/antigravity-cli/settings.json`)의 `permissions.allow`에 `mcp(xsm_xsm/<도구>)` 규칙을 도구마다 더하고,
제거할 때 더한 것만 되돌린다. 사용자가 이미 가진 규칙은 사용자의 것으로 남긴다.
옵션 없이 설치하면 `install`·`inspect` 출력이 승인 질문이 뜬다고 알린다.

### 명령

설치하면 agy에서 `/xsm:xsm`을 쓸 수 있다(`/xsm`까지 치면 목록에 나온다). 예: `/xsm:xsm list`,
`/xsm:xsm send <대상> <내용>`, `/xsm:xsm inbox`. 이 스킬([원본](../../integrations/host-skill/SKILL.md))은 셸 `xsm`이
아니라 브리지의 도구를 부른다. `/migrated-settings:xsm`이 함께 보이면 Claude Code에서 가져온 셸용 스킬이며
agy에서는 동작하지 않는다. 0.7.0에는 이 스킬이 없다. 0.7.0 설치본에는 `install`을 다시 실행해 넣는다.

## 동작

- **참여 열기**: agy는 대화의 첫 프롬프트에서 `SessionStart`를 보낸다. 대화 ID와 작업 폴더를 받은 훅이 알리면
  브리지가 호스트 프로토콜 세션을 연다. agy는 프로세스당 MCP 자식 하나를 대화보다 먼저 띄우므로, 대화 ID는 훅이 가져온다.
- **수신**: `PreInvocation`(모델 호출 직전)에서 `userMessage`로 `[XSM peer context <nonce>]` 문맥을 넣는다.
  사용자가 TUI에서 볼 수 있다. 훅은 턴의 첫 모델 호출에서는 항상, 이후 호출에서는 깨우는 메시지가 기다릴 때만
  파이썬을 시작한다. 공유 서버에서는 다른 대화에 대기 중인 알림도 훅을 실행할 수 있으나, 본문은 현재 대화에서만 찾는다.
  빈 수신함에서 이후 호출의 훅은 20ms대에 끝난다.
- **전달 증거**: 훅이 준 `transcriptPath`의 끝 4 MiB에서 nonce가 모델이 쓴 단계가 아닌 곳에 보이면 `admitted`를 보고한다.
  읽을 수 없으면 `queued`만 보고한다. 모델이 문맥을 되풀이한 것은 증거가 아니다.
- **ACK**: 모델이 `xsm_ack`를 부를 때만이다.
- **Stop**: 턴이 `NO_TOOL_CALL`로 스스로 끝났고 `fullyIdle`이며 `executionNum`이 0이고 이미 이어 달리는 중이 아닐 때만,
  깨우는 메시지가 기다리면 한 번 이어 달리게 한다. 사용자의 취소(`USER_CANCELED`)는 막지 않는다. FYI(`wake: never`)만
  있으면 이어 달리지 않고 다음 프롬프트에서 읽는다.
  정기 알림이 아직 없으면 Stop 응답 전에 수신함을 다시 확인한다. 이 확인은 최대 0.5초 기다린다.
  마지막 확인 뒤에 도착한 메시지는 아래 유휴 수신 규칙을 따른다.
- **독립형**은 프로세스마다 참여 하나를 유지한다. 종료하면 참여를 닫고, `/clear` 뒤 첫 프롬프트에서 새 참여로 교체한다.
- **공유형**은 `agy server start` 후 `agy --server`로 연결한다. 서버의 MCP 자식 하나가 대화 ID마다
  별도의 프로토콜 연결, 수신함과 전달 증거를 관리한다. 도구 호출은 MCP `_meta`의
  `antigravity.google/conversation_id`로 연결한다. ID가 없거나 등록되지 않았거나 루트와 다르면 거절한다.
  1.6.5에서는 부모 프로세스의 `agy server run` 명령으로 공유형을 판별한다. 명령을 읽을 수 없으면 독립형으로 동작한다.
  TUI를 닫거나 `/clear`해도 서버가 이전 대화의 종료를 알리지 않으므로 해당 참여와 프로토콜 프로세스가 서버 종료까지 남을 수 있다.
  목록에 보이는 것만으로 TUI가 연결됐는지는 알 수 없다.
- **재개**할 때는 같은 프로필에서 원래 agy 대화 ID를 쓴다. 독립형은 `agy --conversation=<ID>`,
  공유형은 `agy --server --conversation=<ID>`로 다시 열고 첫 프롬프트에서 기존 XSM 주소를 확인한다.
- **서브에이전트**: 자기 대화 ID를 갖지만 `rootConversationId`가 루트와 다르다. 참여자가 아니고 훅은 아무것도 하지 않는다.

## Claude Code 설정 가져오기와 공존

agy는 Claude Code의 MCP 서버를 `migrated-settings` 플러그인으로 가져온다. 거기 있는 xsm의 Claude용 MCP 서버가
agy 안에서 돌면 도구 목록 없이 안내만 답하고 비켜선다(`integrations/host-processes.json`). 실측에서 `xsm` 도구는
24개, 우리 한 벌뿐이었다. Claude 터미널에서 띄운 agy가 바깥 Claude로 등록되거나 서명되지 않는다.
그 안에서 셸 `xsm`을 부르면 종료 코드 2와 함께 "이 호스트의 도구를 쓰라"고 답한다.
`xsm install --refresh`와 `xsm uninstall`은 agy의 설정 루트를 건드리지 않는다.

## 소유 워커

`xsm owned`로 agy를 소유 워커로 쓸 수 있다. 공용 프런트엔드가 `agy acp`를 띄워 세션을 만들거나 불러오고,
세션 ID를 비공개 제어 채널로 결속한 **뒤에** 프롬프트를 보낸다.

- 실행 파일은 `PATH`의 `agy` 또는 절대 경로 `XSM_AGY`이고 1.5.24 이상이어야 한다.
- 프로필은 `<HOME>/.gemini/config`이고, 그 `HOME`이 agy를 가리키게 해서 실행한다. 다른 배치는 거부한다.
- ACP 모드에는 모델·추론 노력 옵션이 없어 이 두 값은 받지 않는다. 프로필의 설정이 정한다.
- 권한 요청에는 agy가 내놓은 거절 선택지로 답한다. `--dangerously-skip-permissions`를 쓰지 않고,
  제어 채널을 CLI에 물려주지 않는다.
- 후속 턴은 같은 세션(UUID)을 불러온다. 취소는 `session/cancel`로 전하고 CLI가 확인했을 때만 중지로 기록한다.

## 완전 유휴 상태에서 자동 수신

공유 서버에서 기본으로 켜진다. 설치 또는 갱신 뒤에는 새 플러그인을 읽은 서버가 필요하다. 같은 프로필에서 서버를 한 번 시작한 뒤 각 작업 폴더에서 접속한다.

```sh
agy server start
agy --server
```

첫 프롬프트로 대화를 등록하고 정상적으로 턴이 끝나면 다음부터 XSM이 깨울 수 있다. 사용자가 취소한 경우에는 다음 정상 종료까지 기다린다. `wake=never`는 새 턴을 만들지 않는다. 나중에 다른 메시지가 턴을 열면 함께 전달될 수 있다.

1. 공유 브리지는 정상 종료를 확인한 대화에서 깨우기 대상 메시지가 생기면 150ms 동안 추가 도착을 모은다. 이 사이에 모델 호출이 시작되면 그 호출에서 읽는다.
2. 별도 가상 터미널에 `agy --server --conversation=<원래 ID> --prompt-interactive=<알림>`을 실행한다. 원래 작업 폴더와 프로필을 사용한다. 알림은 사용자 입력으로 화면에 나타나며 자동 생성임을 밝힌다. 무작위 식별자와 고정 문구만 포함한다. 발신자가 보낸 원문은 명령행에 넣지 않는다.
3. 같은 대화의 PreInvocation이 해당 식별자를 돌려줘야 원장의 `wake`가 참으로 바뀐다. 이어서 기존 훅이 수신함 본문을 주입한다. 임시 클라이언트는 호출 경계가 오거나 15초가 지나면 종료한다. 원래 대화에서 응답과 도구 실행이 이어진다. 도구 승인 규칙은 그대로 적용된다.
4. `stored`는 XSM 저장이다. `queued`만으로 본문 주입을 판정하지 않는다. transcript의 표식으로 본문 전달을 확인하고 ACK는 별도로 확인한다. 자동 접속에 실패하면 같은 알림을 반복하지 않고 다음 입력에서 대기 중인 원문을 읽는다.

서버가 참여를 유지하는 동안 TUI를 닫아도 새 턴이 실행될 수 있다. 공유형에서 자동 재개를 끄려면 서버를 시작할 때 `XSM_AGY_IDLE_WAKE=0 agy server start`를 사용한다. 이미 실행 중인 서버의 환경은 바뀌지 않는다.

## 지원하지 않는 것과 미검증

- **독립형의 완전 유휴 자동 수신**은 지원하지 않는다. agy 1.6.5에서 열린 대화와 같은 ID로 `--no-server --print`를 실행하자 이전 표식은 복원했으나 새 본문을 받지 못했고 기존 화면에도 응답이 나타나지 않았다. 기존 TUI에서 다음 입력이 필요하다. 공유형에서도 `--server --print` 조합은 CLI가 거부했다.
- [공식 훅 문서](https://antigravity.google/docs/hooks/?tab=cli)의 Stop은 종료 중인 실행을 연장한다. [사이드카 문서](https://antigravity.google/docs/sidecars/)에서 설명하는 사이드카는 CLI에서 실행되지 않는다. 위 공유형 경로는 CLI의 대화 재개와 초기 프롬프트 기능을 이용한다.
- 사용자 질문 UI: MCP 요청 형식 질문이 즉시 취소되어 광고하지 않는다.
- 서브에이전트 참여.
- Linux·Windows, 엔진 경유 실제 취소, 도구가 필요한 워커 턴: 미검증이다.

## 검증

agy 1.6.5와 1.6.6(macOS arm64)의 [공유형 수신과 유휴 판정](../../deliverables/issue35-benchmark/agy-receive.md)을 별도로 기록했다.
초기 수용 기준은 agy 1.5.25다. 프로브는 1.5.24에서 했다. 프로브는
[`devin-agy-probes.md`](../plan/runtime-protocol/devin-agy-probes.md), 대화형 수용 결과는
[`devin-agy-live.md`](../plan/runtime-protocol/devin-agy-live.md)에 있다.
이 결과는 열 가지 시나리오와 사슬 한 번이며, 모든 경우의 인증이 아니다.

```sh
python3 -m unittest tests.test_agy_hook tests.test_agy_shared tests.test_agy_install tests.test_agy_worker_cli tests.test_agy_worker_provider
python3 scripts/check-protocol.py
```
