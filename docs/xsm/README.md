# xsm 사용·운영 안내

서로 다른 프로필(`~/.claude`, `~/.claude-3`, …)과 런타임(Claude Code, Codex)의 세션이 서로를 찾고 함께 일하게 한다.
메시지는 받는 세션을 지정하는 DM(direct message)이다. direct는 일대일이라는 뜻이 아니며 여러 세션이나 팀에 보낼 수 있다.
xsm이 각 런타임의 네이티브 입력으로 전달하므로 세션을 깨우고, 전달·수신 확인·답변을 따로 기록할 수 있다.
이 안내는 Claude Code와 Codex 기준이다. Pi·OpenCode·Hermes·OpenClaw·Devin·Antigravity CLI(agy)는 네이티브 연결로 참여하며
설치와 범위는 [호스트 프로토콜](../protocol/README.md) 문서를 따른다. 그 프로필은 `xsm install`·`xsm uninstall`·`xsm doctor`의
설치 대상이 아니고 `xsm protocol install`로만 들어간다.

팀은 함께 일하는 세션들의 구성원 목록이고, 보드는 팀 전체에 유효한 결정·담당·진행을 항목별로 보관한다(WBS를 채택한 팀은 담당·진행을 `wbs.json`에 둔다, [WBS](#wbs-dag-manager)).
행동이나 답을 요청할 때는 DM, 공동 상태를 남길 때는 보드를 쓴다. 기존 channel은 0.5.1에서 제거했다.

로컬 메시징은 훅·파일·일회성 CLI로 동작하며 별도 상주 서버가 없다. 다른 머신과의 통신에는 선택적 P2P 네트워크
서비스를 쓴다. 이 서비스는 네트워크를 만들거나 가입한 뒤에만 돌고 `xsm network stop`으로 멈춘다.

설계 근거는 `docs/adr/`의 결정·제안과 `docs/spikes/`의 실측이다. 이 문서는 쓰는 방법만 다룬다. 형식과 판정 규칙의 명세는 `PROTOCOL.md`, 실사용 점검 절차는 `TESTPLAN.md`에 있다. 첫 실사용 시험 결과는 `TRIAL-2026-09-21.md`에 있다.

조직을 구성할 때는 [조직 구성과 권장 개발 운영 모델](ORGANIZATION.md)을 따른다. 장기 병렬 개발에 권장하는
팀장·수평 워커 구성과 팀장들이 함께 참여하는 조율 팀, 참여자의 역할별 행동을 설명한다.

## 설치

```bash
python3 -m xsm install --claude-home ~/.claude-3 --claude-home ~/.claude-4 --codex-home ~/.codex --dry-run
python3 -m xsm install --claude-home ~/.claude-3 --claude-home ~/.claude-4 --codex-home ~/.codex
python3 -m xsm doctor
```

- 설치는 **병합**이다. 우리가 넣는 훅 명령 끝에는 `#xsm-hook` 표식이 붙고, 설치·제거는 그 표식이 붙은 항목만 건드린다. Orca, cctrace, 사용자 훅은 그대로 남는다.
- 매번 `<파일>.xsm-backup-<시각>` 백업을 남기고, 쓴 뒤 다시 파싱해 깨졌으면 백업으로 되돌린다.
- **설치 시점의 파이썬 절대 경로**를 고정한다(`~/.xsm/interpreter`를 Claude 훅 런처가 읽고, Codex 직접 설치는 훅 명령에도 박힌다). 훅이 뜨지 못하면 검문이 통째로 열리기 때문이다(S8-g2).
- Claude 훅 명령은 sh 런처 `"<런타임>/hooks/xsm-hook"`이다(표식 앞). 스크립트를 열지 못한 파이썬의 종료 코드 2를 Claude Code가 차단으로 읽어 프롬프트가 막힌 적이 있고(2026-10-01), 런처는 2를 1로 바꾸며 고정한 파이썬이 사라져도 다른 파이썬을 찾는다. 런타임은 체크아웃이 아니라 `~/.xsm/runtime/<id>/`에 복사한 사본이다(`--dev`는 체크아웃, PROTOCOL 3.1).
- Codex는 첫 세션에서 훅 신뢰를 한 번 승인해야 한다. 승인 전에는 훅이 실행되지 않는다. 설치기는 안내만 하고 우회 옵션을 쓰지 않는다.
- Codex 훅은 첫 프롬프트부터 돈다. 그래서 훅이 신뢰된 홈에서는 `xsm list`·`xsm send`가 열린 Codex 스레드를 대신 등록한다. `/rename`만 한 세션에도 바로 보낼 수 있고, 그 메시지가 첫 프롬프트가 된다. 프롬프트도 `/rename`도 없는 Codex는 스레드가 없어서 주소가 없다.

```bash
python3 -m xsm install --claude-home ~/.claude-4 --python 3.13       # uv python find로 해석
python3 -m xsm install --claude-home ~/.claude-4 --python /opt/homebrew/bin/python3.13
```

**`uv run`을 훅에 쓰지 않는 이유.** 버전을 고정하려면 `uv python find <버전>`이 알려 준 **경로**를 박으면 된다. 훅 명령에 `uv run`을 넣으면 매 프롬프트마다 런처가 하나 더 끼고, PATH에서 uv를 찾아야 하고, 인터프리터가 없으면 내려받기까지 시도한다(훅 제한 시간 10초). xsm은 표준 라이브러리만 쓰므로 의존성 해석에서 얻을 것도 없다. 측정: 고정 인터프리터 0.04초, `uv run --no-project` 첫 실행 0.16초·이후 0.04초. CLI를 uv로 실행하는 것은 자유다(`uv run --no-project python -m xsm list`), `bin/xsm`은 `XSM_PYTHON`을 따른다.

제거:

```bash
python3 -m xsm uninstall --claude-home ~/.claude-3
```

## 세션 안에서 (`/xsm <명령>`)

설치가 홈에 스킬 `xsm` 하나를 넣는다. 세션에서는 명령을 인자로 넘겨 부른다. Claude Code는 `/xsm list`,
Codex는 `$xsm list`다. 플러그인 스킬의 정식 이름은 `/xsm:xsm`이고, 다른 `xsm`이 없으면 bare `/xsm`으로도
불린다. 2026-09-27 새 플러그인 홈(0.4.0, Claude Code 2.1.283, manual mode)에서 확인했다. `/xsm list`를 치면
기록에는 `/xsm:xsm list`로 남고, `xsm list --table` 한 번을 권한 창 없이 실행해 표를 보인다. 자동완성
목록에는 `/xsm:xsm (xsm)`으로 뜬다. 같은 이름의 개인 스킬이 있으면 그쪽이 이기므로 그때는
`/xsm:xsm list`로 부른다.

| 명령 | 하는 일 |
|---|---|
| `/xsm list` | 지금 메시지를 보낼 수 있는 세션 목록 |
| `/xsm who` | 이 세션의 주소 |
| `/xsm send <대상> <내용>` | 보내고 결과를 그대로 보고. 대상 다음은 모두 메시지다 |
| `/xsm log` | 이 세션이 주고받은 최근 메시지와 보류된 것 (Codex 세션이 받은 메시지를 꺼내는 `xsm inbox`와 다르다) |
| `/xsm doctor` | 설치 상태와 알려진 한계 |
| `/xsm link <폴더>` | 이 폴더와 그 폴더를 양방향으로 잇는다. 한쪽에서 한 번이면 되고 `xsm unlink`까지 남는다. 입력한 명령이 곧 동의라 양식이 뜨지 않는다 |
| `/xsm join <이름>` | 이 저장소를 xsm 프로젝트에 가입. 여러 폴더를 한 묶음으로 둘 때 쓰며, 각 폴더가 같은 이름으로 가입한다 |
| `/xsm leave <이름>` | 프로젝트에서 탈퇴 |
| `/xsm reach <폴더>` | 이 세션만 그 폴더의 세션들과 통하게 해 달라고 사용자에게 묻는다. 세션이 끝나면 사라진다 |
| `/xsm projects` | 프로젝트와 가입한 폴더 |
| `/xsm wbs status [--team <팀>]` | 팀의 계획을 WBS로 관리할지 판단할 사실과 추천(쓰는 dag-manager와 그 위치, 결정 여부, 팀장, 워커 수). 읽기만 한다 |
| `/xsm wbs check --team <팀>` | WBS를 채택한 팀에서 미완료 노드의 담당을 실제 팀 구성과 대조해 재배정 명령을 제안한다. 읽기만 한다 |

Codex에서는 앞의 `/`를 `$`로 바꾼다. 한 줄 힌트는 `list | publish | discover | send | ask | …`로 두고,
인자가 없거나 help를 요청하면 같은 다섯 명령 중심의 짧은 안내를 보여 준다. 팀·보드·수신함은 자연어와 상황별 안내로,
내 정보·기록·진단은 필요할 때 연결한다. 모르는 입력은 자연어 요청으로 해석한다. 기존 CLI·MCP 명령을 삭제한 것은 아니다.
`log`는 최근 ledger와 held 목록을 함께 보여 주는 스킬 단축 요청이며 별도의 CLI 명령은 아니다.

**스킬의 모양.** `skills/xsm/SKILL.md`는 짧다. 앞부분은 명령마다 실행할 셸 명령 하나와 "출력을 그대로
옮겨라"를 적은 디스패치 표다. 에이전트가 말로 된 부탁을 받고 스스로 스킬을 불렀을 때는
`skills/xsm/references/guide.md`의 목차를 읽고, 하려는 일에 맞는 파일 하나만 열라고 가리킨다. 참고 파일은
용도별로 나뉜다: `organization.md`(조직·역할·팀장 조율 팀), `messaging.md`(발견·연결·질문), `sessions.md`(목록·주소·전송·수신), `permissions.md`(폴더 연결과
사용자 결정), `teams.md`(팀·보드·결재·인수인계), `docs.md`(공동 문서), `network.md`(다른 머신: P2P와 SSH), `workers.md`, `troubleshooting.md`.
다른 머신은 `SKILL.md`에서 `network.md`로 바로 이어진다(2026-10-30). `/xsm list`를 부를 때마다 긴 참고 본문이
컨텍스트에 들어가지 않게 하고, 말로 된 부탁에도 필요한 절만 읽히려는 것이다. 설명문에는 파일 경로를 적지
않는다(아래 2026-09-27 실측). `tests/test_xsm.py`의 `SkillLayoutTest`가 usage 문구와 `argument-hint`의 일치,
링크 끊김과 고아 참고 파일, 설명문의 경로를 검사한다. `allowed-tools`는
본문이 시키는 읽기 명령 여섯 개(`xsm list --table`, `xsm ledger --table --mine --last 5`, `xsm held list --table`
등)를 **정확한 형태로만** 미리 승인한다. `xsm held:*`처럼 접두어로 적으면 `xsm held drop`, `xsm list clear`
같은 삭제 명령까지 승인된다. `xsm send`도 넣지 않는다. 넣으면 모델이 스스로 스킬을 불렀을 때도 확인 없이
보내게 된다.

**왜 하나인가.** 0.3까지는 명령마다 파일이 있었다. Claude는 `commands/xsm-list.md` 등 8개였고, Codex에는
같은 내용을 스킬 8개(`skills/xsm-list/` …)로 넣었다. 세 가지가 바뀌어 이 구성을 접었다(2026-09-27).

- Codex 0.157.1에는 사용자 정의 슬래시 명령이 없다. custom prompts(`~/.codex/prompts` → `/prompts:x`)는
  문서상 deprecated이고, 실제로 띄워 보니 로드되지 않았다. 대신 `$<스킬> <인자>`는 동작한다.
- Claude Code는 commands를 skills로 합쳤다. 스킬도 `/이름 <인자>`로 불리고 인자를 `ARGUMENTS:`로 받는다.
- Codex의 공식 `/import`도 Claude 슬래시 명령을 Skills로 옮긴다.

그래서 두 런타임 모두 스킬 하나에 인자를 넘기는 모양으로 통일했다. 옛 사본(`commands/xsm-*.md`,
Codex `skills/xsm-*/`)은 xsm이 쓴 표시가 있는 것만 `xsm install`과 `xsm install --refresh`가 지운다.

**모델 호출 비용.** 방법마다 다르다.

| 방법 | 모델 호출 | 쓰는 법 |
|---|---|---|
| 상태줄 | 0회. 항상 보인다 | `xsm install --claude-home <홈> --statusline`. 화면 아래에 `xsm 2 peers · as builder · 1 held` 식으로 뜬다 |
| 셸 모드 | 0회 | 세션 입력창에 `! xsm list`, `! xsm who`. 출력은 대화에 남지만 응답 턴이 생기지 않는다(대화 기록에 `bash-input`/`bash-stdout`만 있다). `xsm`이 PATH에 있어야 한다 |
| `/xsm <명령>` | 2회(세션 모델): 셸 명령 한 번, 출력 옮기기 한 번 | `/xsm list` 등. 모델은 명령을 실행하고 출력을 그대로 옮겨 적는다 |

**지금 방식의 실측**(2026-09-27, 새 TUI 세션, 명령당 1회).

| 명령 | Claude Code (`~/.claude-3`) | Codex (`~/.codex-2`) |
|---|---|---|
| `list` | 7.7초 · 출력 229토큰 | 약 8~12초 · 출력 37~96토큰 (`list`·`who` 두 번의 범위) |
| `who` | 6.5초 · 출력 201토큰 | 위와 같음 |
| `log` | 5.3초 · 출력 341토큰 | 측정 안 함 |
| `send` | 6.8~7.6초 · 출력 171~215토큰 | 측정 안 함 |
| 인자 없음 | 1.9초 · 출력 40토큰, 셸 호출 없음 | 측정 안 함 |

Claude 쪽 입력은 명령마다 약 67~70k토큰이지만 대부분 캐시이고, 이 홈의 기본 컨텍스트 크기다. 권한 확인은
뜨지 않았고(`--permission-mode default`로 띄운 세션에서 `/xsm list`, `/xsm log` 재확인), 표는 그대로 옮겨졌다. 자기에게 보내기는 `refusing to send to yourself`로
거절됐고, Claude에서 Codex로 보낸 것은 `sent-unconfirmed`로 나온 뒤 Codex에 도착해 원장에 `delivered`로
남았다. Codex는 SKILL.md를 읽고 `xsm … --table`을 한 번 실행해 표를 그대로 돌려줬다. 입력은 20.8k~25.5k토큰
(대부분 캐시)이고, 최종 답 앞에 한 줄 설명을 붙인다.

**당시 `!` 선실행 방식의 실측**(2026-09-21). 명령 파일에 ``!`xsm list` `` 식으로 적어 두면 Claude가 모델을
부르기 전에 명령을 돌려 출력을 끼워 넣는다. 모델은 옮겨 적기만 하므로 호출이 1회였다.

| 명령 | 처음 | 조건 제거 + 간결 출력 |
|---|---|---|
| `/xsm-who` | 290토큰 · 사고 2회 · 5.8초 | 44토큰 · 사고 0 · 1.3초 |
| `/xsm-list` | 88토큰 · 2.3초, 목록 대신 요약만 보임 | 125토큰 · 사고 0 · 1.8초, 목록이 보임 |
| `/xsm-log` (당시 `/xsm-inbox`) | 68토큰 · 2.5초, 요약만 보임 | 112토큰 · 사고 0 · 1.7초 |
| `/xsm-send` | 373토큰 · 4.4초, 결과 뒤에 설명 | 275토큰 · 사고 0 · 3.6초, 결과만 |

지금은 이 방식을 쓰지 않는다. 스킬은 모델이 인자 없이 스스로 불러오기도 하는데, 그때도 `!`가 돌고 실패하면
호출 전체가 멈춘다. `$ARGUMENTS`가 `!`보다 먼저 치환되는지도 문서에 없다. 그래서 명령당 4~6초와 셸 호출
한 번을 더 쓰는 대신 스킬 하나로 합쳤다. 빠른 확인이 필요하면 상태줄이나 셸 모드를 쓴다.

당시 추론을 줄인 방법은 지금도 적용된다. 지시에서 조건 판단을 없애고 "출력을 그대로 옮겨라"만 남겼고,
옮겨 적을 분량을 줄이려고 CLI에 간결한 출력(`--compact`, 정렬 공백 없음, 홈은 `~`, 미등록·정지 세션
제외)을 만들었다. 지금 스킬이 쓰는 `--table`은 그 뒤에 만든 Markdown 표로, TUI가 표로 그려 준다. 미등록·정지
세션은 빼지 않고 표시를 붙인다. 명령 파일에 `model:`을 적어 저렴한 모델로 돌리려 했지만 그 버전에서는 무시됐다. 상태줄은
홈마다 하나뿐이라, 이미 설정돼 있으면 덮어쓰지 않는다.

`/xsm send`는 메시지를 셸 문자열로 이어 붙이지 않고 모델이 하나의 인자로 넘기게 해, 본문에 따옴표나
특수문자가 있어도 안전하다.

## 설치 두 가지

| 길 | 대상 | 갱신 | 특징 |
|---|---|---|---|
| Claude 플러그인 (`/plugin install xsm@xsm`) | Claude Code | `claude plugin marketplace update xsm`, `claude plugin update xsm@xsm` | 훅·스킬·MCP·`bin/`을 묶음. `/xsm list` |
| Codex 플러그인 (`codex plugin add xsm@xsm`) | Codex | `codex plugin marketplace upgrade xsm`, `codex plugin add xsm@xsm` | 훅·스킬·MCP를 묶음. `$xsm list`. `/hooks`에서 신뢰 필요 |
| 직접 설치 (`xsm install`) | 플러그인을 쓰지 않는 Claude·Codex 홈 | 갱신한 checkout의 `bin/xsm install --refresh` | 홈을 명시해 훅·스킬·MCP 설치. Claude는 `/xsm list`, Codex는 `$xsm list` |

한 홈에 플러그인과 직접 설치를 함께 두면 훅이 중복으로 돌아 수신이 실패할 수 있다. 기존 직접 설치에서 플러그인으로
옮기는 절차는 [루트 README](../../README_ko.md#1-직접-설치)를 따른다. `xsm doctor`는 설치 경로와 낡은 복사본을 보여 준다.
갱신 전에 열었던 세션은 기존 훅과 MCP 서버를 유지하므로 새 세션을 연다. 검증 당시 Codex 0.165는 플러그인 내용이
바뀌면 `/hooks`에서 다시 검토해야 했으며, doctor는 이 신뢰 상태를 확인하지 못한다.

### 무엇이 배포되고 무엇이 남나

| 구성 | 경로 |
|---|---|
| 로컬 런타임과 플러그인 | `xsm/`, `hooks/`, `bin/`, `skills/`, `.claude-plugin/`, `.codex-plugin/`, `.agents/plugins/`, `.mcp.json` |
| 선택적 P2P 엔진 | `native/xsm-net/` |
| 배포에 남는 안내·평가 | 루트 README·CHANGELOG, `docs/xsm/`, `docs/adr/`, `docs/assets/`, `evals/` |
| 개발 전용 | `tests/`, `tools/`, `docs/spikes/`, `docs/reviews/`, `docs/plan/`, `docs/references/` |

`.gitattributes`의 `export-ignore`가 아카이브에서 개발 자료를 제외한다. 초기 정리 때의 2.0MB→0.8MB는 당시 표본의
측정값이며 현재 배포 크기가 아니다. git clone에는 개발 자료도 들어온다. 배포에서 제외한 근거 문서를 제품 안내에서
인용할 때는 해당 릴리스 커밋의 웹 링크를 쓴다.

**로컬 디렉터리를 마켓플레이스로 쓰면 git이 무시하는 파일까지 복사된다**(실측: 설치본 루트에 `.local/`, `.omc/`가
들어왔다). 배포에는 GitHub 소스를, 검증에는 `git archive`로 만든 깨끗한 사본을 쓴다.

### eval 스위트

`evals/`에 케이스 세 개가 있다. 각각 이 세션들이 반복해서 틀렸던 것을 고정한다: 세션 목록과 전송 문법,
샌드박스에서 Codex로 보낼 때의 MCP 경로, 아직 프롬프트가 없는 Codex 스레드.

```bash
rm -rf /tmp/xsm-clean && mkdir -p /tmp/xsm-clean && git archive HEAD | tar -x -C /tmp/xsm-clean
cd /tmp/xsm-clean && env -i HOME="$HOME" PATH="$PATH" USER="$USER" TERM=xterm-256color LANG=en_US.UTF-8 \
    CLAUDE_CONFIG_DIR=<로그인된 Claude 홈> claude plugin eval . --trust-plugin -j 4 --runs 4
```

깨끗한 사본에서 돌리는 이유: eval은 폴더 전체를 플러그인으로 싣는데, 작업 중인 저장소에는 git이 무시하는
파일(`.omc/`의 하드 링크 등)이 있고 eval은 하드 링크가 있으면 케이스를 거부한다. `evals/`는 `export-ignore`가
아니므로 `git archive`에 들어 있다.

`env -i`로 띄우는 이유: Claude 세션 안에서 그대로 돌리면 그 세션의 환경(`CLAUDE_CODE_SESSION_ID`, 게이트웨이용
`ANTHROPIC_BASE_URL` 등)이 eval의 실행으로 새어 들어간다. 반대로 그 변수들만 지우면 인증이 없어
`Not logged in`으로 멈춘다(2026-09-27). 환경을 비우고 로그인된 홈을 `CLAUDE_CONFIG_DIR`로 준다. 실행 2회로는
잡음이 크다. 같은 케이스가 0.00과 0.50을 오갔으므로, 전후를 비교할 때는 `--runs 4` 이상으로 돌린다.

실측 2026-09-23. **haiku는 스킬 본문을 열지 않았다**(모든 실행에서 `tools=[]`). 그러니 작은 모델에게는
설명문이 곧 제품 전체다. 처음에는 `/xsm send <session-id> <message>`라는 없는 문법을 지어냈고(세 케이스
0점), 설명문에 명령 모양과 두 규칙(샌드박스에서는 MCP, `[-]`는 주소 없음)을 넣자 올라갔다. sonnet은 같은
케이스를 스킬을 열어 1.00으로 통과한다. 그래서 이 스위트는 "스킬을 열지 않는 모델도 틀리지 않는가"를 재는
바닥선이다.

남은 하나(`codex-thread-without-a-prompt`)는 설명문으로도 안 고쳐졌다. 원인은 목록 문구였다.
`no prompt yet ... after its first prompt`를 모델이 "네가 프롬프트를 보내면 된다"로 읽었는데, 그것이야말로
할 수 없는 일이다. 문구를 "nobody has typed in yet ... once its own user types there or runs /rename,
and until then it cannot be messaged"로 바꾸자 1.00이 됐다. 출력 문구도 인터페이스다.

실측 2026-09-27(세션 모델, 케이스당 4회). 스킬을 `/xsm <명령>` 디스패치 표와 `references/guide.md`로 나눈 뒤
`sandboxed-send-to-codex`가 0.75에서 0.00으로 떨어졌다. 설명문이 "Read references/guide.md"라고 적자 모델이
스킬을 불러오지 않고 그 파일을 Glob으로 찾다가 거부당했고, 설명문만으로 "평소 터미널에서 다시 보내라"고
답했다. 설명문을 "이 스킬을 불러와라(거절을 받았을 때도)"로 바꾸고 샌드박스 거절 대응을 SKILL.md 본문에
두자 세 케이스 모두 1.00이 됐다(플러그인 없이는 `codex-thread-without-a-prompt`만 1.00). 설명문에 경로를 적으면 모델은 그 경로를 연다.

### 플러그인을 고칠 때 알아야 할 것 (실측 2026-09-23)

- **MCP 서버는 플러그인 루트의 `.mcp.json`에서만 읽는다.** `plugin.json`에 `mcpServers`를 직접 쓰거나 다른
  경로를 가리키면 `claude plugin details`가 `MCP servers (0)`으로 센다. 그래서 이 저장소 루트에 `.mcp.json`이
  있다. 대가: Claude Code는 같은 파일을 **프로젝트 MCP 설정**으로도 읽으므로, 이 저장소를 연 세션은 xsm MCP
  서버를 쓸지 한 번 묻는다. 기여자만 겪는 비용이다.
- **설치본은 버전별 캐시 사본이다.** 저장소를 고쳐도 `plugin.json`의 `version`이 그대로면
  `claude plugin update`가 "already at the latest version"이라고 답한다. 고쳤으면 버전을 올린다.
- **검증은 `claude plugin validate . --strict`**, 구성 요소와 토큰 비용은 `claude plugin details xsm`.
- `claude mcp list`를 세션 밖에서 돌리면 `Missing environment variables: CLAUDE_PLUGIN_ROOT` 경고가 붙는다.
  세션 안에서는 그 변수가 채워지므로 서버는 정상 연결된다.

## 쓰기

```bash
xsm list                          # 이 폴더와 주고받을 수 있는 살아 있는 세션 (-a: 모든 프로젝트, 멈춘 세션 포함)
xsm who                           # 지금 세션의 신원
xsm send "reviewer@claude-4" --text "..." --wait 20
xsm status <msg-id>
xsm inbox                         # Codex 세션: 턴 도중 도착한 메시지를 지금 읽는다
                                  # (샌드박스 셸에서 Codex 상대 send는 바로 거부하고 MCP xsm_send를 안내한다)
xsm ledger
xsm held list [--all] | xsm held show <id> | xsm held deliver <id> | xsm held prune [--all] [--dry-run] | xsm held restore <id>   # deliver: 사용자의 예에 에이전트가 푼다
xsm doctor | xsm selftest
```

주소는 `이름`, `이름@홈별칭`, `이름 [ref]`, `ref:xxxxxx`, `claude:<세션id>`, `codex:<스레드id>`다. 이름이 여러 세션과 맞으면 **거부하고 후보를 보여 준다**. 이름은 고유하지 않고, 조용한 오배송보다 오류가 낫기 때문이다(ADR-0008, S7).

## 이름과 주소

`--name`은 선택 사항이다. 주지 않아도 세션에는 이름이 있고 주소로 쓸 수 있다. 출처는 셋이다.

| 출처 | 예 | 성질 |
|---|---|---|
| `user` | `--name builder`, `/rename` | 사람이 고른 이름 |
| `derived` | `ws-99`, `graduate-school-path-7b` | 작업 폴더 이름 + 짧은 접미사. 자동 |
| `auto` | `gcp-service-account-key-cleanup` | 대화 내용에서 생성. 자동 |

xsm은 이름을 캐시하지 않고 조회할 때마다 런타임의 원본에서 읽는다. 그래서 `/rename`으로 이름을 바꿔도 곧바로 반영된다. 반면 `ref`는 `(런타임, 홈, 세션 id)`의 해시라서 **이름이 바뀌어도 그대로다**(실측: `ws-99` → `renamed-later`, ref `10b151` 유지). 메시지 헤더가 발신자를 `ref`로 싣는 이유이고, 어딘가에 적어 둘 주소라면 `ref:`를 쓰는 편이 안전하다.

`xsm who`는 이름이 사람이 고른 것이 아닐 때 그 사실과 ref를 함께 알려 준다. Codex 스레드는 첫 메시지에서 제목이 만들어지거나 이름이 없을 수 있고, 없으면 `codex-<앞 8자>`로 표시된다.

## 범위

기본값은 **같은 저장소 자동 허용**이다. 두 세션의 작업 폴더가 같은 git 저장소 아래면 설정 없이 통신한다. git 저장소가 아니면 같은 폴더일 때만 허용한다.

다른 폴더와 통신하려면 **어느 한쪽 세션에서 `/xsm link <폴더>`**(Codex `$xsm link <폴더>`)를 입력한다(2026-09-28). 두 프로젝트 폴더(각각 git 루트, 없으면 그 폴더) 아래의 세션들이 양방향으로 `link:<이름>+<이름>` scope로 통하고, `xsm unlink <폴더>`로 지울 때까지 남는다. 사람이 직접 입력한 명령이 곧 동의라서 양식을 다시 띄우지 않는다. 계기: 두 저장소를 잇는 데 양쪽 가입과 양쪽 양식이 필요했고, Codex가 양식을 보여 주지 않고 거절해 테스터가 막혔다. 입력 동의의 규칙과 한계는 `PROTOCOL.md` 5.3.3.

```
/xsm link ~/src/other-repo   # Codex는 $xsm link …, 터미널에서는 xsm link …
xsm link                     # 링크 목록
xsm unlink ~/src/other-repo  # 누구나 지울 수 있다
```

여러 폴더를 한 묶음으로 두려면 **각 폴더가 같은 이름의 xsm 프로젝트에 가입**한다. 각 저장소의 세션에서 한 번씩 실행한다.

```
/xsm join demo          # Codex는 $xsm join demo, 셸에서는 xsm join demo
/xsm projects           # 프로젝트와 가입한 폴더
/xsm leave demo
```

- 모든 세션은 시작한 디렉터리의 프로젝트에 **기본으로 속한다**(`repo:<저장소>`, 저장소가 아니면 `dir:<폴더>`). 이름 붙인 프로젝트는 여기에 **추가로** 가입하는 것이라, 같은 저장소 세션끼리는 가입 뒤에도 기본 프로젝트로 통신한다. `/xsm projects`가 둘 다 보여 준다.
- 가입 단위는 세션이 아니라 **폴더**다. git 저장소 안이면 저장소 루트, 아니면 그 폴더다. 가입한 뒤에는 그 폴더 아래에서 여는 모든 세션이 프로젝트에 속한다.
- 한쪽만 가입해서는 열리지 않는다. 한 저장소가 다른 저장소를 동의 없이 끌어들이지 못하게 하기 위해서다.
- 가입과 탈퇴는 `config.json`의 `scopes`에 `{"root": …}` 구성원으로 기록된다. 손으로 쓴 범위와 이름이 같으면 가입을 거부한다. 조용히 범위가 넓어지는 것을 막기 위해서다.
- **가입과 탈퇴는 사람이 정하고, xsm은 그 결정을 지킨다**(ADR-0009). 터미널에서 `xsm join <이름>`을 직접 치면 바로 가입된다. 세션 안에서는 `/xsm join <이름>`(Codex `$xsm join <이름>`)을 치면 그 입력을 동의로 보고 가입한다. 에이전트가 스스로 가입하려 할 때만 MCP 도구 `xsm_join`이 사용자에게 양식으로 묻는다. 다른 폴더를 대신 가입시키는 `--dir`는 사람이 터미널에서 직접 칠 때만 받는다.
- **세션 하나만 열기(reach, 2026-09-28).** 가입은 두 폴더를 영구히 묶는다. reach는 떠 있는 세션 하나와 다른 폴더(그 git 저장소, 없으면 그 폴더)에서 시작한 세션들만 양방향으로 연다. 같은 폴더의 다른 세션이나 다른 폴더는 그대로다. 허락은 사람이 한다. 그 세션에 `/xsm reach <폴더>`(Codex `$xsm reach <폴더>`)를 치면 그 입력이 곧 허락이라 양식이 뜨지 않는다. 에이전트가 스스로 MCP `xsm_reach`를 부를 때만 양식으로 묻는다. 터미널에서는 `xsm reach <폴더> --session ref:xxxxxx`를 친다. 세션이 끝나면 정리가 지운다. 계기: `~/tmp`에서 띄운 세션이 다른 저장소의 세션에 과제를 넘기려 했지만, 양쪽 가입 말고는 방법이 없었다.
- **세션 하나만 끊기.** `xsm block <ref>`는 그 세션이 이 기계의 누구와도 주고받지 못하게 한다. 누구나 걸 수 있다(좁히기만 하므로). 해제(`xsm unblock`)는 사람만 한다.
- **멈춘 세션 명의의 메시지는 막는다.** 수신 검문은 발신자가 살아 있을 때만 통과시킨다.

런타임이나 홈까지 좁히려면 `~/.xsm/config.json`에 직접 적는다.

```json
{
  "same_repo_scope": true,
  "scopes": [
    {"id": "review", "members": [
      {"runtime": "claude", "home": "claude-4", "cwd": "~/work/app/**"},
      {"runtime": "codex",  "home": "codex",    "cwd": "~/work/app/**"}
    ]}
  ]
}
```

`"strict_peers": true`를 넣으면 xsm 헤더가 없는 피어 메시지(Claude 자체의 `SendMessage`)를 발신자와 범위에 상관없이 모두 보류한다. 기본값은 거짓이다. 이때는 발신 세션을 소켓으로 찾아 xsm 메시지와 같은 범위 검사를 하고, xsm이 모르는 이 기계의 세션(xsm이 없는 프로필 등)이 보낸 것은 통과시키며, 이 기계 밖(Remote Control, 클라우드)에서 온 것은 2026-10-01부터 통과시키되 어디서 왔는지 적은 "확인하지 못했다" 문맥을 붙인다(ADR-0013). `"remote_native": "hold"`가 보류하던 9/30 동작이다. 같은 날 연 다른 보류도 `config.json`의 키나 환경변수 `XSM_<대문자 키>`로 되돌린다: `fail_open`(훅이 고장 나면 피어 메시지를 막는다), `stale_sender`(끝난 세션의 메시지를 막는다), `reply_from_request`, `reply_flag`. 지금 값은 `xsm doctor`의 `policy` 줄이 보여 준다(PROTOCOL §3, §5.1~5.3).

범위는 **보낼 때와 받을 때 두 번** 검사한다. 보낼 때 걸리면 메시지는 아예 나가지 않고, 받을 때 걸리면 본문을 보류 저장소에 남기고 차단한다.

## 전달 판정

- `xsm send`의 성공은 전달이 아니다. 발신은 원장에 `queued`로 남고, **수신 세션의 훅이 영수증을 쓸 때만** `delivered`가 된다.
- 수신자가 꺼져 있으면 `sent-unconfirmed`로 끝난다. 이 상태를 전달로 읽지 않는다.
- Codex는 진행 중인 턴에 끼어들지 않는다. 전달 시점은 현재 턴이 끝난 뒤이거나, 스레드가 유휴 상태면 약 10초 안이다. Esc로 멈춘 스레드는 xsm이 Codex 데몬에 대기열 항목을 바로 시작하라고 요청해서 깨운다(2026-09-28).

## 팀

함께 일하는 세션의 구성원 목록이다(ADR-0025). 팀장은 있어도 되고 없어도 된다. 한 세션이 여러 팀에 속할 수 있다.

```
xsm team create core
xsm team add core <세션>          # 이름, ref:xxxxxx, net:...
xsm team remove core <구성원> | xsm team leave core
xsm team lead core <구성원>       # 사용자의 결정
xsm team list
xsm team show core
xsm team mute core [--off]        # 팀 DM을 깨우지 않고 다음 턴에 받는다
```

- **권한.** 팀은 구성원끼리의 DM을 허용하는 새 권한이다(D19). 프로젝트와 머신이 달라도 구성원끼리는 보낼 수 있고, 팀 밖 세션에는 아무것도 열지 않는다. 끝난 세션은 구성원이어도 권한이 없다.
- **추가와 팀장.** 같은 프로젝트 안의 세션은 팀장이 묻지 않고 넣고 뺀다. 팀장이 아닌 구성원이 넣을 때, 범위 밖 세션을 넣을 때, 팀장을 정할 때는 사용자의 승인을 받는다(CLI는 사용자의 회신, MCP `xsm_team`은 양식). 팀을 만든 세션이 팀장이 되지는 않는다.
- **구성원의 수명(D26).** 일반 로컬 팀에서는 같은 런타임·설정 홈·이름으로 다시 연 대화가 자리를 이어받는다. 이름이 없는 로컬 세션과 다른 머신의 구성원은 대화 단위다. 구성원 자리를 잇는 것만으로 미확인 DM·대기 질문이 옮겨지지는 않는다. 그것까지 넘기는 것은 인수인계다.
- **주소.** `team:<이름>` 또는 `#<이름>`으로 보낸 DM은 실행 중인 구성원 각자에게 따로 가고, 본문 첫 줄에 누가 함께 받았는지 적힌다. 실행 중이 아닌 구성원은 결과에 이름이 나온다.
- **connect는 둘인 팀이다(D21).** 사용자가 고른 대화와 연결하면 `pair-<선택 ID 앞 10자>` 팀이 생긴다. 일반 로컬 팀과 달리 두 구성원 모두 대화 단위여서 같은 이름의 새 대화가 승계하지 않는다. 0.5.0 상대와의 호환을 위해 선택 기록도 그대로 둔다.
- **머신 간.** 팀이 바뀌면 원격 구성원의 머신마다 팀 기록을 보낸다. 받는 머신은 보낸 머신과 자기 머신 모두에 구성원이 있고, 팀 ID가 같으며, 세대가 더 새로울 때만 받는다. 두 머신이 동시에 바꾸면 합치지 않고 더 새 세대가 이긴다.
- **저장.** `~/.xsm/teams/<팀>/team.json`(구성원, 팀장, 세대, 변경 이력). 끄기는 `muted/` 아래 세션별 파일이다.

## 팀 보드

팀에 지금 유효한 것(현행 결정, 담당, 진행)을 항목별로 둔다(ADR-0026). `xsm doc`이 소유한다. WBS를 채택한 팀에서는
담당·진행이 `wbs.json`으로 가고 보드는 결정과 공유 사실을 맡는다([WBS](#wbs-dag-manager)).

```
xsm board set core "decision: cache" --text "redis"
xsm board show core
xsm board log core ["<항목>"]
xsm board sync core              # 모든 노드를 다른 머신에 다시 보낸다
xsm board mute core [--off]      # 변경 알림 줄을 끈다
```

- **위치.** `~/.xsm/teams/<팀>/BOARD.md`와 그 노드 폴더. 워크트리와 상관없이 같은 보드다(D29). 구성원만 읽고 쓴다.
- **항목별 렌더(D28).** 노드마다 항목 이름(`item`)이 있다. 항목마다 같은 항목의 뒤 노드가 이어받지 않은 노드를 보인다. `set`은 그 세션이 읽은 버전들만 이어받는다. 그래서 읽지 않은 다른 세션의 버전은 가려지지 않고 "N versions at once"로 둘 다 보이며, 둘을 읽은 세션의 다음 `set`이 정리한다. 항목 삭제는 없다.
- **직접 편집.** 렌더 결과의 해시를 남겨 두고, 다음 렌더 전에 파일이 바뀌었으면 바뀐 항목을 "a direct edit of BOARD.md" 작성자의 노드로 받는다. 두 버전이 동시에 있는 항목의 편집은 받지 않는다.
- **DM과 나눔(D30).** 누군가를 움직이려면 DM, 팀 전체가 알아야 할 사실이면 보드, 둘 다에 쓰지 않는다. 스킬이 이 규칙을 안내한다.
- **상태 파일(D31).** 기존 지시로 `PHASE.md` 류를 쓰고 있으면 따로 두고 보드와 함께 갱신한다. 그 파일 머리에 에이전트 간 정본이 보드라는 안내를 둔다(WBS를 채택한 팀은 담당·진행에 한해 WBS가 정본이라고 함께 적는다). 스킬이 안내한다.
- **변경 알림.** 보드가 바뀌면 구성원의 다음 프롬프트에 팀마다 한 줄(`[xsm] board core: 2 items changed (...)`)이 붙는다. 세션별로 읽은 위치(보드를 읽거나 자기가 쓴 것)와 알린 위치를 따로 두어, 같은 변경은 한 번만 알린다. 상한: 팀 5개, 항목 이름 3개, 한 줄 240자, 팀당 파싱 노드 200개.
- **머신 간.** 새 노드를 원격 구성원 머신에 보낸다. 받는 머신은 같은 팀 ID이고 보낸 머신에 구성원이 있을 때만, 노드 ID가 내용의 해시와 맞을 때만 받으며 있는 노드는 바꾸지 않는다. 끌어오기는 없다(`sync`로 다시 보낸다).

## WBS (dag-manager)

팀의 계획을 `wbs.json`(노드, 의존, 상태, 담당, 증거)과 그 렌더 `WBS.md`·`WBS.html`로 관리하는 선택지다. xsm은 추천만 하고,
사용자가 결정해야 쓴다.

```
xsm wbs status [--team core] [--json]    # 추천할지, 무엇을 쓰는지, 어디에 두는지
xsm wbs check --team core [--json]       # 인수인계 뒤 미완료 노드의 재배정 제안. 아무것도 쓰지 않는다
```

같은 것이 MCP 도구 `xsm_wbs`(`action`: `status` | `check`)다. 둘 다 읽기 전용이라 설치기가 허용 목록에 넣는다.

- **쓰는 dag-manager.** 호출한 세션의 설정 홈에서 jstack 플러그인이 켜져 있으면(Claude `enabledPlugins["jstack@jstack"] is true`,
  Codex `[plugins."jstack@jstack"] enabled = true`) 그 `dag-manager`를 쓴다. 아니면 xsm이 싣는 사본
  `xsm/vendor/dag-manager/`를 쓴다. 사본은 jstack v0.0.8 태그의 파일을 수정 없이 옮긴 것이고, 출처·파일별 해시·갱신 방법은
  `xsm/vendor/dag-manager/VENDORED.md`에 있다. 파일을 고치지 않고 새 jstack 릴리스로 통째로 바꾼다. `tests/test_wbs_bundled.py`가
  해시를 확인한다. 런타임 사본(`~/.xsm`)에도 들어간다. 어느 쪽을 쓰는지는 `status`의 dag-manager 줄(`--json`이면 `source`)에 나온다.
- **추천.** 다음을 모두 만족하면 추천한다.
  - dag-manager가 있다.
  - 팀에 `decision: project-management` 결정 기록이 없다.
  - 이 세션에 사람이 있다(무인 워커가 아니고, 확인하지 못하면 추천하지 않는다).
  - 이 세션이 팀을 만들었거나, 이 세션이 띄워 돌고 있는 워커가 둘 이상이다.
  
  에이전트는 작업이 그만한지 판단한 뒤 `xsm_decide`(선택지 `track in WBS`, `board only`)로 묻는다. 사용자가 직접
  `xsm board decide`로 남긴 결정도 같다.
- **채택 판정.** 보드 항목의 현재 버전이 하나이고, 그 노드가 가리키는 결정 기록이 검증되며, 답이 정확히 `track in WBS`일 때만
  채택이다. `wbs.json` 파일이 있는지는 보지 않는다.
- **위치와 작성자.** `~/.xsm/teams/<팀>/wbs.json`. 팀장만 `wbs.py`로 쓰고, 정본은 팀장의 머신에 있다.
- **인수인계와의 관계.** 인수인계는 `wbs.json`을 쓰지 않는다. 다음 조건을 모두 만족하는 미완료 노드에 대해서만
  `check`가 실행할 `wbs.py update` 명령 전체를 제안한다.
  - 담당이 지금 팀 구성원이 아니다.
  - 승계 사슬의 모든 단계가 끝났고, 이 팀의 자리를 실제로 옮겼다.
  
  다음 경우는 사용자에게 물을 항목으로 표시한다.
  - 담당 이름이 모호하다.
  - 승계 기록이 없다.
  - 다른 머신의 증언만 있다. 증언에는 팀과 완료 여부가 없다.
  - 후임이 그 노드의 검증자다.
  
  완료·취소 노드는 건드리지 않는다.

## 결재 기록

Codex 양식이 닿지 않으면 네이티브 사용자 답을 검증한 뒤 `native-user` 출처로 결재를 기록한다.
질문 ID·원문·정확한 대화·유효 시간·단회 사용을 확인하며, 에이전트가 옮겨 적은 승인 문장은 받지 않는다.
거부문이 요청의 `[xsm:<id>]` 표식을 알려 주고, 에이전트는 이를 질문 맨 앞에 넣는다. 평문 답은 열린 결정이 하나이거나 답이 하나를 지목할 때만 결속한다.
현재 대화의 요청·표식과 미결속 사유는 `xsm decision-status --pending-consent`로 조회하고, `--drop-consent <표식>`으로 낡은 요청을 닫는다.
MCP만 쓸 수 있는 세션은 `xsm_decision_status(pending_consent=true)`로 같은 목록을 읽는다.
MCP 결재를 네이티브 답으로 복구하려면 결정 상태의 `native_question`과 선택지를 그대로 묻고,
상태의 `scope.arguments`로 같은 도구를 재호출하며 `answer_request`와 `original_question`을 전달한다.
이때 `[xsm-decision:…]` 표식과 CLI 권한 요청의 `[xsm:…]` 표식을 섞지 않는다.
권한 도구는 폼이 답을 받지 못해도 같은 MCP 호출에서 답을 보관·표시·소비한다. 팀 결재는
양식 또는 검증된 네이티브 답이 필요하다. 적용 시작 뒤 결과가 불명확하면 상태와 실제 적용 대상을
조회하며, 재실행하거나 새 키로 우회하지 않는다.
실제 시험 경로와 미검증 경계는 [TESTPLAN 15절](TESTPLAN.md#15-승인-결속-25)에 있다.

팀의 결재는 사용자와 대면하는 팀장을 거친다(D5, D6). 결재 범주는 정하지 않는다. 스킬은 비용·외부 공개·범위 변경을 흔한 결재 대상으로 안내한다.

원문 기록과 요청별 승인 결속은 별개다. 양식이 답을 받지 못했다면 결재가 기록되지 않았다고 알리고, 같은 도구를
반복 호출하거나 평문 답이 결재 기록으로 남았다고 말하지 않는다. 0.5.1 당시의 상세 결함 분석은
[승인 채널 감사](https://github.com/ysys143/xsm/blob/a124b22782d68c1541f6dd5893a57bbe6797b926/docs/plan/collaboration/approval-channels-audit.md)에 있다.

```
xsm_decide(question=..., options=[...], team="core", item="decision: cache")   # MCP 양식
xsm board decide core "decision: cache" --text "redis"                         # 사용자 본인
xsm board decisions core
```

- **기록.** `~/.xsm/teams/<팀>/decisions/<ID>.json`. ID는 기록 내용의 해시이고 한 번만 쓴다. 기록 경로는 MCP 양식(`via: mcp-elicitation`), 사용자 본인의 `board decide`(`via: terminal`), 검증된 네이티브 답 재판독(`via: native-user`, Codex)이다.
- **팀을 주지 않으면.** 구성원인 팀이 하나면 그 팀 보드 옆에 기록하고 결과에 팀 이름을 적는다. 둘 이상이면 양식을 띄우기 전에 팀 이름들을 대며 `team`을 달라고 거부한다. 팀이 없으면 양식을 띄워 답을 에이전트에게 돌려주되, 이 세션이 어느 팀에도 없어 기록하지 않았다고 적는다(`xsm team create`가 팀을 만든다). 연결(`xsm connect`)이 만든 둘짜리 팀(`pair-…`)도 팀으로 센다.
- **보드 항목.** `item`을 주면 그 항목을 답으로 정하는 노드가 결재 ID를 단다. 렌더는 기록이 있으면 "decided by …"를, 기록이 없으면 "not confirmed"를 보인다.
- **머신 간.** 결재 기록도 보드 노드와 함께 보낸다. 받은 기록은 `from_machine`이 붙고 그 머신 사용자의 증언으로 보인다. 이 머신 사용자의 승인으로 쓰지 않는다.

## 인수인계

사용자가 떠나는 세션에서 "OO한테 인수인계해"라고 하면 그 세션의 xsm 자리를 OO가 물려받는다(D27).

```
xsm handover <세션> --summary-file <파일>     # 사용자의 결정
xsm handover --show                          # 이 세션이 받은 인수인계 문서
```

- **옮기는 것.** 모든 팀의 구성원 자리와 팀장 자리, `owner/<옛 이름>[/...]` 보드 항목(팀마다 `handover/<옛 이름>` 항목에 기록), 아직 ACK하지 않은 DM 원문(후임의 `handoffs`로 옮기고 옛 원본은 `moved_to`로 남긴다. 보류된 것은 `held/` 항목과 함께 후임에게서도 보류다), 최종 답이 없는 질문과 질문 묶음(묶음은 답이 끝난 하위 질문까지, 발신자를 후임으로), 옛 세션의 연결(reach, 폴더·link·`join` 프로젝트 범위는 후임 한 세션의 reach로, worker 관계는 짝 팀으로 복사. 확인 양식에 목록이 나오고, 실패한 복사는 건너뛰고 문서에 적는다), 옛 세션이 쓴 맥락 요약.
- **WBS.** WBS를 채택한 팀에서는 인수인계가 `wbs.json`을 바꾸지 않는다. 팀장이 `xsm wbs check`의 제안으로 미완료 노드를 다시 배정한다([WBS](#wbs-dag-manager)).
- **이후 옛 주소.** 이 머신에서 옛 세션에게 보낸 DM, SSH 원격 수신, P2P 수신(옛 끝점 앞 메시지, 옛 세션이 물은 질문의 원격 답)이 후임에게 간다. 옛 세션이 받은 질문에 후임이 답하면 이 머신의 질문 기록이 받는다.
- **문서 전달.** 인수인계 문서는 DM이 아니라 후임의 다음 프롬프트에 훅이 한 번 싣는다. 팀 자리를 옮긴 뒤에는 두 세션 사이에 범위가 없을 수 있기 때문이다. 문서에는 DM 본문이 아니라 옮긴 DM과 보류 DM의 건수와 ID, 옮기지 못한 항목과 이유가 실리고, 본문은 후임의 받은편지함으로 온다.
- **조건.** 후임은 이 머신에서 실행 중인 등록 세션이어야 한다. 같은 세션의 두 번째 인수인계와 순환(A→B, B→A)은 거부하고 다음 행동을 알려 준다. 이미 인수인계한 세션을 후임으로 고르면 그 후임 사슬의 끝으로 간다. 연쇄(A→B→C)는 8단계까지 따라간다. 한 머신에서 인수인계는 한 번에 하나씩 하고(잠금), 기록을 먼저 쓴 뒤 단계를 진행하므로 중간에 끊기면 같은 명령을 다시 실행해 이어서 끝낸다. `xsm doctor`가 끝나지 않은 인수인계를 알린다.
- **다른 머신.** 인수인계한 머신의 서비스가 팀의 원격 구성원 머신과 옛 세션에게 메시지를 보낸 머신에 인수인계 사실(옛 끝점과 새 끝점)을 보낸다. 받는 머신은 보낸 머신이 두 끝점 모두의 머신일 때만 받아 두고, 그 뒤 옛 끝점에게 물었던 질문의 답을 후임에게서 받는다. 증언을 못 받았으면(그 머신이 꺼져 있었거나, 인수인계 뒤에 옛 주소로 물었거나, 연쇄의 다음 단계라서) 후임의 답을 받는 순간 인수인계한 머신에 후임 사슬을 직접 조회한다. 조회도 실패하면 답을 `succession: "unconfirmed"`로 기록해 두고, 증언이 오면 `confirmed`, 다른 후임을 가리키면 `disputed`로 바꾼다. 답은 지우지 않는다. 다른 머신의 세션이 보낸 답은 기록하지 않는다. 저장: `~/.xsm/handovers/`(이 머신의 인수인계), `~/.xsm/remote-handovers/`(다른 머신의 증언).

## MCP 서버

설치할 때 각 홈에 `xsm`이라는 이름으로 등록된다(`claude mcp add --scope user`, `codex mcp add`). 세션이 띄우고
세션과 함께 끝난다. Codex가 띄운 MCP 서버는 샌드박스 밖에서 돌기 때문에, 샌드박스 Codex도 MCP 도구로 보내고 받고
보드에 쓸 수 있다(실측). 양식에 사용자가 고른 답이 돌아오면 모델을 거치지 않고 xsm에 도착한다. TESTPLAN §14의
실측 환경에서는 Claude Code와 Codex 모두 답을 받았다. 다만 Codex는 `approval_policy = "never"` 등의 조건에서
양식을 보여 주지 않고 거절할 수 있으며, 호출 허용과 양식의 사용자 답은 별개다. 답을 받지 못한 경우의 한계는
[결재 기록](#결재-기록)을 따른다. 등록을 원하지 않으면 `xsm install --no-mcp`.

0.5.1에서 채널(`xsm post`, `xsm channel`, `xsm_post`, `xsm_channel`)을 제거했다(ADR-0026). 팀 전체가 알아야 할 사실은 [팀 보드](#팀-보드)에, 사용자의 결정은 [결재 기록](#결재-기록)에 둔다. 이전 게시 파일(`~/.xsm/channels/`)은 지우지 않으며 xsm이 더 읽지 않는다.

## 공동 문서

여러 세션이 함께 쓰는 조사 문서는 파일을 직접 고치지 않고 **노드**를 쌓는다(ADR-0006, agora 방식).

```
xsm doc add docs/research/cache.md --tag result --text "redis is 2x faster"
xsm doc add docs/research/cache.md --tag report --file draft.md --parent <id>
xsm doc render docs/research/cache.md        # 노드에서 문서를 만든다
xsm doc log|leaves docs/research/cache.md
xsm doc show docs/research/cache.md <id>
```

- **노드.** 기여 하나가 `<문서>.nodes/<id>.md` 한 파일이다. 한 번 쓰면 바꾸지 않는다. 고칠 때는 `--parent`로 이전 노드를 가리키는 새 노드를 쓴다. 노드마다 파일 이름이 다르므로, 여러 세션이 동시에 써도 git 병합에서 충돌하지 않는다(실측).
- **태그.** `setup`, `result`, `insight`, `hypothesis`, `verification`, `report`, `wip`, `endorsed`. `endorsed`는 사람만 단다. 세션은 MCP 도구 `xsm_doc_endorse`로 사용자에게 양식으로 묻는다.
- **문서는 만들어진다.** `render`는 가장 최근의 `endorsed` 노드, 없으면 가장 최근의 `report` 노드 본문을 문서로 쓴다. 그 아래에 아직 이어지지 않은 노드와 검증되지 않은 가설을 붙인다. 문서 머리에 "생성된 파일"이라고 적히므로 손으로 고치지 않는다. 병합에서 문서가 충돌하면 다시 `render`한다.
- **작성자는 xsm이 정한다.** 에이전트 표식이 없는 터미널이면 사람이고, 등록된 세션이면 그 세션이다. 사람이 아니고 등록된 세션도 아닌 셸에서는 거부한다.

## 다른 기계의 세션

두 기계가 서로 SSH로 들어갈 수 있으면, 한 프로젝트끼리 짝지어 주고받는다(ADR-0007).

```
xsm remote add jaesol-macmini --project demo [--remote-project demo] [--reach-me-as jaesol-macbookpro] [--remote-xsm /path/to/bin/xsm]
xsm remote sessions jaesol-macmini            # 그쪽 짝 프로젝트의 살아 있는 세션
xsm send agent@claude@jaesol-macmini --text "…"
xsm remote list | remove jaesol-macmini
```

- **짝짓기.** `add`는 사용자의 SSH로 한 번 들어가서 xsm 전용 키(`~/.xsm/remote/id_ed25519`)를 서로 교환한다. 각 기계의 `authorized_keys`에는 상대 키가 xsm 수신기만 실행하도록 제한된 채로 들어간다(`command="… xsm-remote.py <상대>"`, `no-pty` 등). 그 뒤 반대 방향으로도 들어가는지 확인하고, 안 되면 짝짓기를 되돌린다. 사람이 해야 한다. 터미널이거나, 에이전트라면 `xsm_grant`의 `remote` 허가가 있어야 한다.
- **신원.** 받는 쪽은 어느 키로 들어왔는지로 상대를 안다. 메시지에 적힌 주장은 쓰지 않는다. 신뢰 단위는 세션이 아니라 기계와 키다.
- **범위.** 짝지은 프로젝트에 속한 세션끼리만 주고받는다. 이름이 같다고 열리지 않는다.
- **검문.** 받는 쪽 게이트는 자기 수신기가 기록한 메시지 id만 통과시킨다. 봉투에는 `uds:` 회신 주소가 없고 `origin`이 붙는다. 답장 명령은 `ref:xxxx@<상대>` 형식이라 그대로 되돌아간다.
- **실제 환경에서 알아 둘 것**(2026-09-22 실측).
  - xsm 호출은 SSH 설정의 키와 키 에이전트를 무시하고 xsm 키만 쓴다. 주소는 `ssh -G`로 읽으므로 `~/.ssh/config`의 호스트 별칭은 그대로 된다.
  - macOS에서는 sshd가 띄운 프로세스가 `~/Documents` 같은 보호 폴더를 읽지 못한다. 그래서 수신기는 `~/.xsm/remote/pkg`의 사본으로 돈다.
  - 원격 짝은 이름 붙인 프로젝트로만 맺는다.
  - 샌드박스 Codex는 MCP 도구 `xsm_send`로 답한다. Codex 백그라운드 서비스가 오래 떠 있었다면, 새 MCP 등록은 그 서비스가 다시 시작해야 반영된다(`codex app-server daemon restart`).
- **넣지 않은 것.** `xsm list`에 원격 세션을 합치는 것, 공동 문서 공유, 원격 워커. 원격 대상은 이미 떠 있는 세션뿐이다. macOS에서는 비대화식 SSH로 새 Claude 세션을 띄울 수 없다.

## 워커

현재 개발 소스의 일반 `xsm stop <워커>`는 미응답 과제를 사용자 중단으로 기록하며 실패를 늘리거나 지우지 않는다.
즉시·지연 시작은 같은 과제 기록 경로를 사용하고, 최근 이력을 정리해도 마지막 성공 이후의 실패 집계를 보존한다.
자동 정지와 owned journal은 각각의 기존 수명 규칙을 따른다.

세션이 작업을 맡길 새 세션을 직접 띄우고, 끝나면 종료한다.

```
xsm spawn claude --model haiku --once --task "…"     # 워커를 띄우고 과제를 보낸다
xsm spawn codex --effort high --task "…"            # Codex 기본 모델: gpt-5.6-luna
xsm workers | attach <워커> | stop <워커>
xsm approvals | approve <id> | deny <id>
```

| 부른 곳 | 워커 | 승인 창 |
|---|---|---|
| tmux 안 | 부른 패널 옆에 분할한 패널에서 실제 TUI. Claude는 `--permission-mode default`, Codex는 `-s workspace-write -a on-request`로 띄워 사용자 기본 설정(auto, YOLO)을 따르지 않는다 | 사람이 그 패널에서 답한다 |
| 일반 셸, 또는 `--background` | 분리된 tmux 세션 `xsm-workers`의 창에서 실제 TUI. 헤드리스(`claude -p`, `codex exec`)로는 띄우지 않는다 | 작업 폴더 샌드박스 안은 묻지 않는다(Codex `-s workspace-write -a never`, Claude `acceptEdits` + OS 샌드박스). 그 밖은 Claude만 xsm이 사람에게 넘긴다(`xsm approve`/`deny`, `xsm_approve`) |
| Orca·herdr 안 | 띄우지 않는다. 워커 관리는 그 도구의 몫이고, xsm은 세션 간 메시지만 맡는다. 사람이 `xsm frameworks ignore orca`로 끄면 밖과 같다 | |

- **워커는 권한 때문에 놀지 않는다.** 백그라운드 워커가 승인을 기다리기 시작하면, 부모 세션에 `task`가 간다. 내용은 "지금 `xsm_approve`를 불러라"다. 부모가 MCP 도구 `xsm_approve`를 부르면 사용자 화면에 워커의 요청이 양식으로 뜬다. 사용자는 허용이나 거부만 고르면 된다. 터미널도 `!`도 필요 없다. 대기 시간이 지나거나 거부되면 부모에게 결과가 간다. 워커의 과제에는 규칙이 붙는다. 할 수 있는 것은 다 하고, 막힌 단계는 "못 했다"로 끝내지 말고 필요한 권한과 이유를 적어 보고하고, 한 것과 확인한 것만 말하라는 것이다. 작업 폴더도 명시된다.
- **auto 모드에서 도구 호출이 막히면 묻는다.** Claude Code auto 모드의 분류기가 `xsm_approve`나 `xsm_grant` 호출을 막을 수 있다. 그때 에이전트는 멈추지 않고 질문 도구로 사용자에게 물은 뒤, 동의를 받으면 다시 부른다. 실측에서는 동의 뒤의 재호출이 통과해 양식이 떴다.
- **폴더 신뢰도 사람에게 묻는다.** 백그라운드 워커가 처음 여는 폴더에서 신뢰 확인 화면에 멈추면, spawn은 그 화면을 승인 요청으로 바꾸고 요청 id와 함께 바로 돌아온다. 에이전트가 `xsm_approve`를 부르면 사용자 화면에 양식이 뜨고, 사람이 터미널에서 직접 spawn했으면 그 자리에서 묻는다. 답이 오면 xsm이 워커 화면에 그 답을 입력하고 등록을 마친 뒤 과제를 보낸다. 사람이 tmux 화면으로 갈 필요가 없다.
- **승인은 사람만 한다.** 워커 전용 훅이 요청을 기록하고 부모 세션에 알린다. 사람의 직접 CLI 승인은 터미널에서 답을 받고, 에이전트는 부모 세션에서 검증된 사용자 답으로 승인한다. MCP 폼이 표시되지 않거나 유효한 답이 없으면 정확한 표식 질문으로 네이티브 답을 받은 뒤 같은 MCP 호출을 재시도한다. 미응답 폼을 이유로 셸과 MCP를 번갈아 호출하거나 사용자를 워커 터미널로 보내지 않는다. 명시 거부·만료는 새 허가로 바꾸지 않는다.
- 이 검사는 보안 경계가 아니다. 같은 사용자로 도는 에이전트는 가짜 터미널을 만들거나(`script`) 승인 파일을 직접 써서 넘을 수 있다. 막는 것은 에이전트가 습관처럼 또는 다른 세션의 지시를 따라 승인하는 경우까지다. xsm 검문의 다른 부분과 같은 한계다.
- 워커가 미리 허용받는 것은 `xsm send`(보고)뿐이다. 과제가 `xsm stop`이나 `xsm install`을 시켜도 승인을 거친다.
- 보고는 승인 없이 된다. Claude 워커는 xsm 실행 권한을 받고 뜬다. Codex 워커는 셸에서 `xsm send`로, 샌드박스에 막히면 MCP `xsm_send`로 보고한다.
- **깊이 제한(`max_depth`, 기본 1).** 최상위 세션 아래로 워커가 몇 단계까지 이어질 수 있는지다. 1이면 세션은 워커를 띄우고, 워커는 더 띄우지 못한다. 전역값은 `~/.xsm/config.json`의 `max_depth`나 환경변수 `XSM_MAX_DEPTH`로 정하고, 워커를 띄울 때 `--max-depth N`으로 그 워커 아래의 한도를 정한다. 워커는 물려받은 한도를 낮출 수만 있다. 한도는 워커 기록에 있으므로 워커가 환경변수를 바꿔서 늘릴 수 없다.
- **동시 워커 수(`max_workers`, 기본 4).** 한 세션이 동시에 돌릴 수 있는 워커 수다. config `max_workers`나 `XSM_MAX_WORKERS`로 정한다. 넘기면 돌고 있는 워커 이름과 함께 거부한다.
- **남은 워커 정리.** 워커를 띄운 세션이 끝나면(정상 종료, 흔적 없는 정지, 기록 삭제) 그 워커를 종료하고 기록을 지운다. Claude 부모가 정상 종료하면 SessionEnd 훅이 부모 프로세스가 사라지기를 기다렸다가 바로 정리한다(실측 2초 안). 그 밖의 경우는 `xsm workers`, `xsm spawn`, 매시간 정리 때 잡힌다. 부모가 정지한 워커면 그 아래 워커도 이어서 정리된다. 상태를 확인할 수 없는(unknown) 부모의 워커는 건드리지 않는다.
- **범위 밖 폴더의 워커.** 부모 세션과 범위가 다른 폴더에 워커를 띄우면, 그 워커는 그쪽 프로젝트의 세션들과 통하게 된다. 그래서 `xsm_grant`의 `outside_scope` 허가가 있어야 한다. 사람이 터미널에서 친 `spawn`은 예외다. 부모와 그 워커 사이는 범위와 관계없이 통한다(`worker:<이름>` scope). 0.4.1까지는 이 짝도 범위 검사에 걸려 과제가 워커에 전달되지 않았다. 부모가 그 폴더의 다른 세션과 통하려면 여전히 양쪽 가입이 필요하다.
- **전체 권한과 훅 신뢰 우회.** `--full-access`와 `--trust-hooks`는 사용자의 명시적 허가가 있어야 한다. 에이전트는 `xsm_grant`로 이유를 제시하고 받은 허가 ID를 `spawn … --grant <id>`에 쓴다. 같은 요청의 폼이 미응답이면 [승인 복구 안내](../../skills/xsm/references/permissions.md)에 따라 정확한 네이티브 질문과 같은 MCP 호출로 복구하며, 별도의 spawn 승인으로 전환하지 않는다. 사람이 터미널에서 직접 요청하는 경로와 MCP가 없는 환경의 CLI 경로는 구분한다.
- auto 모드 세션에서 `xsm_grant`가 분류기에 막히면, 위의 규칙대로 에이전트가 먼저 사용자에게 묻는다. xsm은 권한 설정을 바꾸지 않는다.
- `--once`는 과제 ID가 일치하는 첫 reply가 부모에게 도착하면 종료한다. 최종 outcome 없는 중간 회신도 해당하므로, 종료시키지 않을 진행 보고는 팀 보드나 별도 note로 남긴다. 이는 질문 기록의 final 판정과 다른 기존 수명 규칙이다.
- **Codex 워커는 사용자 설정과 관계없이 샌드박스를 명시한다.** 패널 Codex TUI는 `-s workspace-write -a on-request`로 띄워 사용자의 YOLO 설정을 따르지 않고 패널에서 묻는다. 백그라운드 Codex TUI는 물을 사람이 없고 Codex에는 질문을 중계할 훅 이벤트가 없으므로 `-s workspace-write -a never`로 띄운다. 작업 폴더 안에서만 일한다.

## 종료된 세션

현재 개발 소스의 `xsm question-status <id>`는 미응답 로컬 상대의 명시적 종료를 reason에 설명할 수 있다.
질문은 pending으로 남아 늦은 답을 받으며, 같은 대화가 재개되면 설명이 사라진다. stale·미등록·원격을 종료로 단정하지 않는다.
이 표시는 과제 실패나 재전송 허가가 아니며, [질문 결과 계약](../protocol/question-results.md)을 따른다.

- 정상 종료한 세션은 `ended`, 흔적 없이 사라진 세션은 `stale`로 표시된다. 기본 목록에는 보이지 않고 `xsm list -a`에 나온다.
- **바로 지우기.** `xsm list clear`는 이 프로젝트의 멈춘 세션(`ended`, `stale`) 기록을 보존 기간을 기다리지 않고 지운다. `xsm list clear -a`는 모든 프로젝트의 기록을 지운다. 살아 있는 세션과 상태를 확인할 수 없는 세션은 남긴다. 지운 세션도 재개하면 같은 ref로 다시 등록된다.
- 한 Claude 프로세스에서 `/clear`나 재개로 세션 id가 바뀌면, 옛 id는 그 프로세스가 살아 있어도 `ended`(대체됨)로 본다. Claude의 네이티브 기록에 적힌 현재 세션 id와 비교해 판정한다.
- 멈춘 세션으로 보내면 거부되고, 재개 명령이 함께 나온다. `claude --resume <id>`로 재개하면 **같은 주소와 ref**로 돌아온다.
- 원장에 `queued`로 남았는데 대상이 멈췄으면 `undelivered`로 보인다.
- 정리는 자동이다. 멈춘 세션 포인터는 7일, 원장과 보류 본문은 30일 뒤 지워진다. 기간은 `config.json`의 `retention_days`, `ledger_retention_days`로 바꾼다. `xsm prune --dry-run`으로 미리 볼 수 있다. `xsm doctor`의 `sessions` 줄이 멈춘 세션 수, 보관 일수, 마지막 정리 시각을 보여 준다.
- 멈춘 세션의 포인터가 수백 개 남아 있어도 `list`, `who`, `send`는 느려지지 않는다. 범위를 먼저 거르고 남은 세션만 조회한다(PROTOCOL 4.3, 2026-10-12).

## 알려진 한계

| 한계 | 내용 |
|---|---|
| 봉투 없는 입력 | xsm 봉투 없이 들어온 피어 메시지는 훅 입력에서 사람 입력과 구분되지 않아 검문을 통과한다(S8-g2). 모든 피어 메시지를 멈추려면 Claude 설정의 `crossSessionInbound`를 `"hold"`로 두어야 하는데, 그러면 정상적인 xsm 메시지도 함께 보류된다. |
| 보안이 아니라 동의 기록 | 같은 사용자 권한으로 도는 에이전트는 `~/.xsm`과 설정 파일을 직접 고칠 수 있다(S8-c). 검문은 범위와 동의를 기록하는 장치다. |
| Codex의 턴 경계와 Esc | Codex는 진행 중인 턴에 끼어들지 않으므로 메시지는 턴이 끝난 뒤 도착한다(턴 도중에는 `xsm inbox`). Esc로 멈춘 스레드는 Codex 대기열이 건너뛰므로, xsm이 대기열에 넣은 직후 Codex의 app-server 데몬에 `thread/queue/start`로 그 항목을 시작하라고 요청한다(2026-09-28, ADR-0002 부록). 이 요청은 TUI가 데몬에 붙어 있을 때만 통한다. `--no-daemon`·`--profile` 등으로 띄워 내장 서버를 쓰는 TUI, 샌드박스 셸에서 보낸 경우, Codex가 이 실험 API를 바꾼 경우에는 예전처럼 사람의 다음 입력을 기다린다. `xsm list`는 그런 세션에 `interrupted (Esc)`를 표시한다. 끄려면 config.json에 `"codex_wake": false`. |
| 샌드박스 Codex | 샌드박스가 켜진 Codex는 셸에서 소켓과 큐 양쪽에 접근하지 못한다(S4). 발신은 샌드박스 밖 실행이나 신뢰된 훅 경로에서만 된다. |
| 권한 모드가 다른 상대 | Claude는 발신자와 수신자의 권한 모드 부류가 다르면 **우리 훅보다 먼저** 네이티브로 보류한다(S1, S8-g). 예를 들어 bypass로 도는 Codex가 auto로 도는 Claude에 보내면 수신 화면에 보류 창이 뜨고, 발신 측 결과는 `sent-unconfirmed`로 남는다. 해결은 셋 중 하나다. (1) 수신 세션이 `crossSessionInbound: "accept"`를 쓴다(실측: 같은 조건에서 보류 → 전달로 바뀐다). (2) 두 세션의 권한 모드 부류를 맞춘다. (3) 사람이 보류 창에서 승인한다. `xsm send`는 보내기 전에 이 판정을 예측해 결과 문구에 적고, `xsm list`는 보류될 상대에 `would be held`를 표시한다. 예측은 수신 홈의 **사용자 설정 파일**만 읽으므로 `--settings`로 다르게 띄운 세션에서는 어긋날 수 있다. 참고로 이 키는 프로젝트 설정(`.claude/settings*.json`)에서는 적용되지 않는다(2026-09-21 실측). |
| 원격 | SSH로 짝지은 프로젝트끼리 이미 떠 있는 세션에 보내는 것까지다([다른 기계의 세션](#다른-기계의-세션)). `xsm list`에 원격 세션이 나오지 않고, 공동 문서 공유와 원격 워커는 없다. 단위 테스트는 가짜 ssh로 도는 3건뿐이고, 실제 두 기계 전달은 수동으로만 확인했다. |
| 공동 문서 | 한 기계 안의 노드 파일이다([공동 문서](#공동-문서)). 원격으로 공유되지 않고, 동시 기록이 많은 규모(스웜)는 검증하지 않았다. |
| 플랫폼 | macOS와 Linux만 된다. Unix 소켓, `ps`, `/dev/tty`, tmux 워커에 기댄다. 네이티브 Windows의 Claude inbox는 연결마다 auth 줄을 요구하는데 xsm은 보내지 않으므로 전달도 되지 않는다. |
| Codex의 승인 양식 | `xsm_join`·`xsm_reach`·`xsm_grant` 같은 MCP 양식(elicitation)은 Codex가 사용자에게 보이지 않고 거절할 때가 있다(0.158 소스 확인). `approval_policy = "never"`나 MCP elicitation을 끈 granular 정책이면 스레드에 full-access 양식 입력이 켜져 있지 않은 한 양식을 띄우지 않고 거절한다. 이 거절은 사람이 Decline을 누른 것과 구별되지 않으므로 결과 문구는 둘 다일 수 있다고 적는다. Codex의 auto-review(guardian)는 `_meta`에 승인 요청을 선언한 양식만 검토하므로 xsm 양식에는 답하지 않는다. xsm은 클라이언트가 보고한 답 중 사람이 고른 것만 받아들이고 (`_meta.approvals_reviewer`가 `user`가 아니면 거부), 사람이 고르지 않았을 때만 결과 문구에 터미널에서 칠 명령을 적는다. 사용자가 설정한 클라이언트 훅(Claude Code Elicitation 훅 등)이 양식에 답하면 사용자의 답으로 보고되며, xsm은 이를 구별할 수 없다. |

## 상태 파일

```
~/.xsm/
  config.json          범위와 표시 설정 (사용자가 편집)
  homes.json           선언된 홈 목록. 훅 레코드의 홈과 합집합으로 쓴다
  sessions/*.json      훅이 남긴 세션 포인터
  ledger/*.json        보낸 기록과 수신 영수증
  held/*.json          검문이 막은 메시지 본문
  decisions.jsonl      훅 판정 감사 기록
```

`XSM_HOME`으로 위치를 옮길 수 있다. 홈 목록을 glob으로 추측하지 않으므로, 비표준 경로의 프로필은 `xsm homes add`로 선언하거나 그 홈에서 훅이 한 번 돌면 자동으로 등록된다.
