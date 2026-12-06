# Devin·agy 실측 수용 결과

2026-12-06. Devin CLI 3000.15.14, Antigravity CLI(agy) 1.5.25(프로브는 1.5.24), macOS(arm64).
계획의 V 단계다. 모든 시험은 tmux(`-L xsm-probe`)의 대화형 세션에서 했고, 일회용 프로필과
격리된 `XSM_HOME`을 썼다. 설치기와 훅·브리지는 이 저장소의 main 커밋(미릴리스)이다.
Claude Code 쪽은 사용자의 실제 Claude Code(2.1.337)를 격리된 `XSM_HOME`으로 띄웠다.

원자료는 `deliverables/devin-agy-20261206/`의 `worker-live.json`, `hook-latency.json`과
각 프로브 요약이다. 화면에서 읽은 판정은 레지스트리·원장·전달 로그로 다시 확인했다
(`sessions/*.json`, `xsm ledger`, `protocol-delivery.jsonl`, `decisions.jsonl`).

## 결과표

| # | 시나리오 | Devin | agy |
|---|---|---|---|
| 1 | 설치 뒤 `inspect`가 managed (제거하면 원래 파일과 바이트 일치) | 통과 | 통과 |
| 2 | 세션이 참여자로 등록됨 | 통과 (`e85203`, 훅이 시작에 연다) | 통과 (`e951cb`, 첫 프롬프트에 연다) |
| 3 | 다른 참여자의 메시지를 다음 경계에서 수신 | 통과 (프롬프트·도구 경계) | 통과 (모델 호출 경계) |
| 4 | 모델의 `xsm_ack` 뒤 발송 측 원장이 `delivered` | 통과 | 통과 |
| 5 | 새 런타임에서 Claude로 송신 | 통과 (`devin-ok`) | 통과 (`chain-done`) |
| 6 | 협업 도구 한 번 (`xsm_discover`) | 통과 | 통과 |
| 7 | FYI만 미독일 때 턴 끝에 이어 달리기를 일으키지 않음 | 통과 | 통과 |
| 8 | 재개해도 주소 유지 | 통과 (`-r <세션>` → 같은 ref) | 통과 (`--conversation=<id>` → 같은 ref) |
| 9 | 종료하면 참여 종료 | 통과 (`/exit` → SessionEnd) | 통과 (`/exit` → 브리지 EOF) |
| 10 | Claude 변수를 물린 터미널에서 띄워도 바깥 Claude로 등록·서명되지 않음 | 통과 | 통과 |
| - | Claude → Devin → agy → Claude 사슬 | 4개 메시지 모두 `delivered` | |

"통과"는 이 표의 근거 줄에 적은 관측이 있다는 뜻이다. 인증된 모든 경우를 뜻하지 않는다.

## 근거

1. 설치·점검·제거는 `tests/test_devin_install.py`, `tests/test_agy_install.py`와 일회용 프로필의
   실제 명령 실행(`dry-run`, `install`, `inspect`, 재설치 `changed: false`, `--allow-tools`, `uninstall`)이다.
   제거 뒤 다른 도구의 훅이 들어 있던 `config.json`은 원래와 바이트가 같았다.
2. 레지스트리에 `devin e85203`, `agy e951cb`가 `ended_at: null`로 올라왔다.
3. Devin은 프롬프트에서, agy는 모델 호출 경계에서 `[XSM peer context …]` 문맥이 모델에 보였고
   `protocol-delivery.jsonl`에 `admitted`가 한 줄씩 남았다.
4. 두 세션 모두 `xsm_ack`를 호출했고 `xsm status`가 `delivered`를 보였다.
5. Devin의 회신 `5ef086217ed54f9b`, agy의 `d312422fe95b46b5`를 Claude가 받아 ACK했다.
7. Devin: 도구 실행 중에 FYI(`wake: never`)만 보냈을 때 턴은 `done2`로 끝났고 전달 로그는 늘지 않았다.
   다음 프롬프트에서 `admitted`가 생겼다. agy: 도구 없이 긴 답을 쓰는 중에 보냈을 때 같았다(`done4`).
   일반 메시지와 FYI가 함께 있으면 FYI는 편승해 같은 경계에서 전달된다(Devin 관측).
   agy에서 백그라운드 명령이 끝나 새 호출이 시작되면 그 시작 경계가 FYI를 읽는다(설계대로: 턴의 첫 호출은 항상 읽는다).
8. Devin은 같은 세션을 재개하면서, 앞서 소비하지 못한 Claude의 메시지를 새 프롬프트에서 받아 회신하고 ACK했다.
10. Devin: 가져온 Claude 훅이 `step-aside`로 비켜섰고(`decisions.jsonl`: "this hook ran under devin, not under Claude Code or Codex"),
    Claude 레코드는 진짜 세션 하나였다. 그 안에서 셸 `xsm whoami`는 종료 코드 2와 안내를 냈다.
    agy: 가져온 Claude `xsm` 서버를 둔 프로필에서 `xsm` 도구는 24개(우리 한 벌)였고 유령 Claude 등록은 없었다.

## 실측이 드러낸 결함 (고쳤다)

| 발견 | 조치 | 커밋 |
|---|---|---|
| 전달된 메시지의 안내가 "xsm 셸 명령으로 답하라"여서, 그 셸 명령이 거부되는 두 호스트의 모델이 헤맸다 | 이 호스트에는 `xsm_send` 인자를 보여 주고 명령은 보이지 않는다 | aa490b4 |
| 오래 쉰 Devin 세션에서 Devin이 MCP 자식을 새로 띄우면(`Connecting to MCP server 'xsm'`, 약 36분 뒤) 그 턴의 도구 호출이 모두 "연결되지 않음"으로 실패했다 | 훅이 `DEVIN_TRACEPARENT`를 키로 세션 메모를 남기고, 새 브리지가 시작할 때와 도구 호출 때 그 메모로 스스로 결속한다. `kill -9`로 브리지를 죽인 뒤 `xsm_inbox`가 훅 없이 성공함을 확인했다 | 6f8cdd7 |
| `xsm doctor`가 Devin·agy 프로필의 `hooks.json`을 "훅이 빠진 Codex 홈"으로 보고했다. 같은 원인으로 `xsm install --refresh`와 `xsm uninstall`이 기록된 모든 홈(Pi 등 기존 호스트 프로필 포함)에 Codex용 `hooks.json`을 쓰려 했다. agy의 설정 루트에서 그 파일은 사용자 자신의 훅 파일이다 (실측 중 doctor 출력에서 발견) | 이 세 명령은 Claude와 Codex 홈만 대상으로 한다. 호스트 프로필은 `xsm protocol install`로만 들어간다 | f46df77 |
| `kill -9`된 브리지의 비콘·소켓이 남았다 | 다음 브리지가 시작할 때 프로세스가 사라진 것만 지운다 | 663699a |
| 워커 결과 파서가 첫 턴도 컨텍스트에 방금 결속한 ID가 있다는 사실을 몰라 `resumed` 불일치로 거부했다 (엔진 경유 시험에서 드러남) | 파서는 ID 일치만 보고, 새 세션과 재개의 구분은 엔진의 결속에 맡긴다 | 1aaf5b4 |

## 훅 지연 (빈 수신함, 실제 런처, 25회)

| 경계 | 중앙값 | 95 백분위 |
|---|---|---|
| Devin 도구 경계 (파이썬을 띄우지 않음) | 27 ms | 33 ms |
| Devin 프롬프트 (브리지 왕복) | 126 ms | 152 ms |
| Devin Stop | 107 ms | 116 ms |
| agy 이후 모델 호출 (파이썬을 띄우지 않음) | 20 ms | 23 ms |
| agy 턴의 첫 모델 호출 | 131 ms | 155 ms |
| agy Stop | 113 ms | 149 ms |

agy는 모델 호출마다 훅이 루프를 막는다. 첫 호출이 아닌 호출은 미독 표식이 없으면 파이썬을 시작하지 않아 20 ms대에 끝난다.

## 이 실측에서 하지 않은 것

- Devin 데몬 프로세스 모델의 대화형 실측: P0 프로브(`devin-agy-probes.md`)와 단위 시험으로만 다뤘다.
- Linux, Windows.
- 서브에이전트가 만든 대화: P0 프로브에서 훅이 뜨지 않거나(Devin) 루트와 다름(agy)을 확인했고 이 단계에서 다시 하지 않았다.
- 유휴 세션 깨우기: 두 런타임 모두 지원하지 않는다(프로브 결과). 유휴 세션은 다음 프롬프트에서 읽는다.
- 사용자 질문 UI(`user-decisions`): MCP 요청 형식 질문이 두 호스트에서 자동 거절·취소되어 광고하지 않는다.
- 워커의 엔진 경유 취소를 실제 CLI로: 프런트엔드의 취소는 시늉 에이전트로, 실제 CLI의 `session/cancel`은
  프로브(`acp-summary.json`)로만 확인했다.
- 워커가 도구를 써야 하는 턴: 권한 요청은 거절 선택지로 답하는 경로를 시늉 에이전트로만 확인했다.
- agy 승인 질문: `--allow-tools` 없이 설치하면 agy가 도구 호출마다 허용을 묻는다(처음 세션에서 `xsm_ack` 호출 때 관측).
  Devin은 규칙을 넣은 설치에서 묻지 않았다.
