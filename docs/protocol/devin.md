# Devin CLI 3000.15.14 실험 연결

기본 지원: Devin CLI 세션이 XSM 도구·송수신·inbox/ACK·협업 도구를 쓰고, 소유 워커로 일을 맡을 수 있다.

상태: 0.7.0의 실험 기능이다. macOS에서만 확인했다. 전체 Devin 지원이나
다른 런타임과의 기능 동등성을 뜻하지 않는다.

Devin에는 확장 API가 없고 MCP stdio 서버와 명령 훅만 있다. 그래서 연결은 두 부품이다.

| 부품 | 파일 | 하는 일 |
|---|---|---|
| MCP 브리지 | [`integrations/devin/mcp_host.py`](../../integrations/devin/mcp_host.py), 공용 [`clients/python/xsm_mcp_host.py`](../../clients/python/xsm_mcp_host.py) | 공통 호스트 프로토콜 연결과 claim 토큰을 쥐고, 프로토콜 도구를 `mcp__xsm__<도구>`로 낸다 |
| 명령 훅 | [`integrations/devin/hook.py`](../../integrations/devin/hook.py), 런처 `hooks/xsm-host-hook` | 세션 시작·프롬프트·도구 경계·Stop·종료를 브리지에 알리고, 브리지가 준 문맥을 `additionalContext`로 낸다 |

**브리지는 이 연결의 필수 부품이다.** 브리지가 없으면 참여도 도구도 없다. 단, 정본 원문은 xsm 쪽에 남는다.
훅은 사용자를 막지 않는다. 런처는 항상 종료 코드 0으로 끝나고, 어떤 실패도 출력 없이 지나간다.

## 설치·점검·제거

```sh
xsm protocol install devin --home ~/.config/devin --dry-run
xsm protocol install devin --home ~/.config/devin
xsm protocol inspect devin --home ~/.config/devin
xsm protocol uninstall devin --home ~/.config/devin
```

`--home`은 Devin의 설정 폴더(`~/.config/devin`, 또는 `$XDG_CONFIG_HOME/devin`)다. 설치기가 쓰는 것은 다음뿐이다.

- `config.json`의 `hooks`에 `SessionStart`·`UserPromptSubmit`·`PostToolUse`·`Stop`·`SessionEnd` 항목 하나씩.
  각 명령은 `#xsm-devin-hook <설치 ID>`로 끝나, 그 설치가 쓴 항목만 알아본다.
- `mcp_config.json`의 `mcpServers.xsm` 항목 하나.
- `skills/xsm/SKILL.md` 파일 하나. 같은 자리에 남의 파일이 있으면 설치를 거부하고 보존한다.

`config.json`은 Devin과 다른 도구도 쓰는 파일이다. 그래서 파일이 아니라 항목을 소유한다. 다른 도구의 훅 그룹과
다른 키는 그대로 두고, 제거하면 소유한 항목만 지워 원래 파일과 바이트가 같아진다. 사용자가 고친 항목,
같은 이름의 남의 서버, 주석이 든 JSONC, symlink는 건드리지 않고 알린다. `read_config_from`, 작업 폴더 신뢰,
자격 증명은 바꾸지 않고 `devin plugins`는 부르지 않는다(계정에 동기화된다).

`inspect`는 `status`가 `managed`·`partial`·`lost`·`absent` 중 무엇인지, 훅과 서버가 각각 어떤지 알린다.
실행 중인 Devin이 자기 설정을 다시 쓰면 설치한 항목이 사라질 수 있다. 그 경우 `lost`로 나오고 다시 설치하면 된다.
설치 뒤에는 Devin을 새로 시작한다. 이미 떠 있는 세션은 시작할 때의 훅과 MCP 서버를 쓴다.

### 도구 승인

Devin은 MCP 도구를 부를 때마다 승인을 묻는다. 승인 대기가 claim 임대(120초)보다 길어지면 ACK를 놓칠 수 있다.
`xsm protocol install devin --home <폴더> --allow-tools`는 `permissions.allow`에 `mcp__xsm__*` 규칙 하나를
더하고, 제거할 때 그 규칙만 되돌린다. 사용자가 이미 가진 같은 규칙은 사용자의 것으로 남긴다.
옵션 없이 설치하면 `install`·`inspect` 출력이 승인 질문이 뜬다고 알린다.

### 명령

설치하면 Devin에서 `/xsm`을 쓸 수 있다. 예: `/xsm list`, `/xsm send <대상> <내용>`, `/xsm inbox`. 이 스킬
([원본](../../integrations/host-skill/SKILL.md))은 셸 `xsm`이 아니라 브리지의 도구를 부른다. Claude Code의 xsm 스킬이
함께 있으면 목록에 `/devin:xsm`과 `/claude:xsm`으로 갈라져 보인다. `/claude:xsm`은 셸용이라 Devin에서는 동작하지 않는다.
0.7.0에는 이 스킬이 없다. 0.7.0 설치본에는 `install`을 다시 실행해 넣는다.

## 동작

- **참여 열기**: `SessionStart` 훅이 세션 ID와 작업 폴더를 알리면 브리지가 호스트 프로토콜 세션을 연다.
  훅이 응답 시한 안에 못 끝나도 브리지는 뒤에서 계속 연다.
- **수신**: `UserPromptSubmit`과 `PostToolUse`에서 `additionalContext`로 `[XSM peer context <nonce>]` 문맥을 넣는다.
  턴의 첫 경계에서는 항상 읽고, 도구 경계에서는 깨우는 메시지가 기다릴 때만 읽는다.
  기다리는 메시지가 없는 도구 경계 훅은 파이썬을 시작하지 않는다.
- **전달 증거**: 문맥이 Devin의 `sessions.db`(읽기 전용으로 연다)에 hooks 또는 system_note 출처로 남은 것을 확인한 뒤
  `admitted`를 보고한다. 저장소를 못 읽거나 구조가 다르면 `queued`만 보고한다.
- **ACK**: 모델이 `xsm_ack`를 부를 때만이다. 훅 출력이나 기록은 소비로 치지 않는다.
- **Stop**: 깨우는 메시지가 기다리고 `stop_hook_active`가 아닐 때만 한 번 이어 달리게 한다. FYI(`wake: never`)만
  있으면 이어 달리지 않고 다음 프롬프트에서 읽는다.
- **종료**: `SessionEnd`나 브리지 종료로 참여가 끝난다. 같은 세션을 재개하면 같은 주소(`ref`)로 돌아온다.
- **바뀐 MCP 자식**: Devin이 한참 쉰 세션에서 MCP 자식을 새로 띄우면, 훅이 남긴 세션 메모를 새 브리지가
  `DEVIN_TRACEPARENT`로 찾아 스스로 이어받는다. 죽은 브리지가 남긴 파일은 다음 브리지가 지운다.

## 프로세스 모델

`--process-model in-process`는 세션마다 `devin acp`가 따로 뜨고 훅과 MCP 자식이 그 아래에 있다.
`daemon`(백그라운드 데몬 하나가 모든 세션을 맡음)에서는 세션마다 MCP 자식이 따로 있다.
어느 쪽이든 같은 세션의 MCP 자식과 훅은 같은 `DEVIN_TRACEPARENT`를 갖고, 세션끼리는 다르다. xsm은 그 값으로
짝을 짓고 추측하지 않는다. `/clear` 뒤에는 값이 없어, 추적값 없는 미결속 브리지가 하나일 때만 짝지운다.
`--process-model`은 `--process-model=daemon`처럼 `=`로 쓴다(공백으로 쓰면 하위 명령으로 읽힌다).
데몬 모드의 대화형 실측은 프로브(`devin-agy-probes.md`)와 단위 시험뿐이다.

## Claude Code 훅·MCP 가져오기와 공존

Devin은 기본으로 Claude Code의 훅과 MCP 서버를 가져온다. 이미 xsm의 Claude용 훅이 Devin 안에서 돌 수 있다.
Claude의 훅은 자기 호스트가 Claude나 Codex가 아니라 등록된 다른 호스트임을 알면 출력 없이 비켜선다
(`integrations/host-processes.json`). 그 안에서 셸 `xsm`을 부르면 종료 코드 2와 함께 "이 호스트의 도구를 쓰라"고
답한다. Claude 터미널에서 띄운 Devin이 바깥 Claude로 등록되거나 서명되지 않는다. 설정 폴더의 `xsm` 서버는 가져온
같은 이름의 서버를 대체한다.

## 소유 워커

`xsm owned`로 Devin을 소유 워커로 쓸 수 있다. 공용 프런트엔드가 `devin acp --process-model=in-process`를 띄워
세션을 만들거나 불러오고, 세션 ID를 비공개 제어 채널로 결속한 **뒤에** 프롬프트를 보낸다.

- 실행 파일은 `PATH`의 `devin` 또는 절대 경로 `XSM_DEVIN`이고 3000.15.14 이상이어야 한다.
- 프로필은 세 가지 중 하나여야 한다: 환경이 이미 가리키는 프로필(`XDG_CONFIG_HOME`이 그 설정 폴더의 부모), 기본 위치
  (`~/.config/devin`), 또는 `<프로필>/config/devin`과 `<프로필>/data`가 나란히 있는 배치. 자격 증명과 세션이
  설정 폴더가 아니라 데이터 폴더에 있어서, 데이터 폴더를 알 수 없는 배치는 거부한다.
- 모델은 `--model`로 넘긴다. 추론 노력(effort) 옵션은 없다.
- 권한 요청에는 Devin이 내놓은 거절 선택지로 답한다. 우회 플래그를 쓰지 않고, 제어 채널을 CLI에 물려주지 않는다.
- 후속 턴은 같은 세션을 불러온다. 취소는 `session/cancel`로 전하고 CLI가 확인했을 때만 중지로 기록한다.

## 지원하지 않는 것과 미검증

- 유휴 세션 깨우기: 없다. 유휴 세션은 다음 프롬프트에서 읽는다.
- 사용자 질문 UI: MCP 요청 형식 질문이 자동 거절되어 광고하지 않는다.
- 서브에이전트: 자체 훅이 없고 참여자가 아니다.
- Linux·Windows, 데몬 모드의 대화형 실측, 엔진 경유 실제 취소, 도구가 필요한 워커 턴: 미검증이다.

## 검증

기준 버전은 Devin 3000.15.14(macOS arm64)다. 프로브는 [`devin-agy-probes.md`](../plan/runtime-protocol/devin-agy-probes.md),
대화형 수용 결과는 [`devin-agy-live.md`](../plan/runtime-protocol/devin-agy-live.md)에 있다.
이 결과는 열 가지 시나리오와 사슬 한 번이며, 모든 경우의 인증이 아니다.

```sh
python3 -m unittest tests.test_devin_hook tests.test_devin_install tests.test_devin_worker_cli tests.test_devin_worker_provider
python3 scripts/check-protocol.py
```
