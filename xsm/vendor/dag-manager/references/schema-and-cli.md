# `dag-manager` 정본 스키마(v2)와 CLI 참조

정본은 저장소 안의 평문 JSON(`wbs.json`, `version: 2`) 하나다. `scripts/wbs.py`가 모든 쓰기를 임시 파일 → `os.replace`로 원자 처리하며, 검증 실패 시 기존 파일을 건드리지 않는다. (`version: 1` JSON도 읽기 호환되며, `pg_cuvs` 형식 `WBS.toml`은 `import-toml`로 바로 변환할 수 있다.)

---

## 1. JSON 스키마 (코어 + 질문별 선택 필드)

```json
{
  "version": 2,
  "meta": {
    "title": "프로젝트 WBS",
    "goal": "최종 달성 목표",
    "created_at": "2026-12-03T11:25:00+09:00",
    "updated_at": "2026-12-03T11:25:00+09:00",
    "strict_evidence": false,
    "baseline": {
      "branch": "exp/base",
      "commit": "60e3e50",
      "notes": "병렬 트랙 공통 기준선"
    },
    "exclusive_resources": {
      "prod-k3d": "운영 클러스터 (동시 배포 금지)",
      "local-pg16": "로컬 격리 PostgreSQL 16"
    },
    "probes": {
      "#202": "date -Iseconds"
    },
    "axis": ["핵심 진행 축 요약"],
    "unknowns": ["아직 확인하지 못한 전제"]
  },
  "nodes": [
    {
      "id": "1",
      "title": "Phase 1: 공통 기준선",
      "kind": "group"
    },
    {
      "id": "1.1",
      "title": "공통 도구 안정화 및 기준선 고정",
      "kind": "merge",
      "status": "done",
      "after": [],
      "owner": "codex:sol-high",
      "cross_verify": true,
      "verifier": "antigravity:neon-high",
      "workspace": "wt/base",
      "workspace_mode": "write",
      "commit": "60e3e50",
      "evidence": ["pytest 441/441 PASS", "SHA 60e3e50"]
    },
    {
      "id": "1.2",
      "title": "후속 PR (선행 head 위 겹침 착수)",
      "kind": "task",
      "status": "wip",
      "after": [
        { "id": "1.1", "type": "builds-on" }
      ],
      "owner": "#202",
      "area": "PF, DMN",
      "queue": "12b",
      "artifact": "PR-363",
      "exclusive_resources": ["local-pg16"],
      "last_activity_at": "2026-12-03T11:20:00+09:00",
      "waits_on": {
        "kind": "decision",
        "what": "출시 동작 변경 승인",
        "since": "2026-12-03 01:30"
      }
    }
  ]
}
```

### 상태(`status`)와 별칭

| 정식 상태 | 허용 별칭(자동 정규화) | 의미 |
| --- | --- | --- |
| `open` | `pending` | 미착수 (`ready`는 별도 상태가 아니라 조건 충족 시 자동 계산) |
| `wip` | `in_progress` | 진행 중 |
| `waiting_gate` | `dec` | HOTL 승인·설계 결정 대기 |
| `blocked` | `hold` | 외부/기술 요인으로 차단 또는 보류 |
| `failed` | — | 실패 (하위 영향 범위 자동 계산) |
| `done` | — | 완료 |
| `cancelled` | `closed` | 안 하기로 닫음 (진척률 분모에서 제외) |

### 간선 종류(`after[].type`)

`after` 항목은 문자열 `"1.1"`(기본 `requires-done`), 축약 `"1.1:builds-on"`, 또는 객체 `{"id": "1.1", "type": "builds-on"}` 모두 지원한다.

| 종류 | 착수 가능 조건 (`wip`) | 완료·게이트 가능 조건 (`done` / `waiting_gate`) |
| --- | --- | --- |
| `requires-done` *(기본)* | 선행이 `done` 또는 `cancelled` | 선행이 `done` 또는 `cancelled` |
| `builds-on` | 선행이 `wip`·`waiting_gate`·`done`·`cancelled` (head 존재 시 겹쳐 착수 가능; 이미 `wip`인 후행은 선행이 `blocked`/`failed`로 바뀌어도 정본 갱신이 막히지 않음) | 선행이 `done` 또는 `cancelled` (병합 후 rebase 완료) |
| `merge-gate` | 선행 상태 무관(언제든 착수 가능) | 선행이 `done` 또는 `cancelled` |
| `design-needs` | 선행이 `done` 또는 `cancelled` (`requires-done`과 게이팅 동일, 설계 결정 의존의 의미 구분용) | 선행이 `done` 또는 `cancelled` |

- **대칭 묶음(`bundle_group`):** "A와 B를 같이 병합"은 방향 간선이 아니라 공통 `bundle_group` 문자열로 표현한다(양방향 방향 간선 순환 오탐 방지).
- **산출물 단위 순환(`artifact`):** 같은 산출물을 `PR-251:impl`·`PR-251:merged`처럼 상태별로 나눈 경우 양쪽에 `"artifact": "PR-251"`을 달면 노드 순환 검사 외에 산출물 contracted 순환 검사가 자동 활성화된다(`artifact`가 없는 중간 노드도 보존해 우회 순환을 잡는다). 의도된 단일 병합 묶음은 같은 `allow_cycle_group`을 달아 명시 허용한다.
- **그룹 노드 제약:** 그룹 노드(`kind="group"` 또는 다른 노드의 부모)에는 `status`와 `after`를 둘 수 없으며, 다른 노드의 `after` 대상으로 지정할 수 없다.

---

## 2. 별 모양 대기(`warn`)와 활동 정체(`stale`) 규칙

### 별 모양 대기 (`wbs.py warn <wbs.json> --hours 12`)
열린 잎 노드 `X`가 아래를 모두 만족하면 경보(`exit 3`)한다.
1. 열린 잎 노드 **2개 이상**이 `after`로 `X`를 기다린다.
2. `X` 자신이 직접 `waits_on.kind ∈ {"decision", "bundle"}`를 갖거나, 열린 `after` 간선 사슬을 따라 도달한 열린 선행이 `decision`/`bundle` 대기 중이다(여러 후보가 있으면 가장 오래된 대기 기준, `--direct-only`로 직접 대기만 조회 가능).
3. `waits_on.since`로부터 경과 시간이 `--hours` 이상이다.
- `code`, `embargo`(보안 비공개 권고), `schedule`(서버·자원 큐)은 의도된 정상 대기이므로 별 모양 대기 경보에서 제외해 오경보를 막는다.
- `update`로 대기를 기록할 때 `--wait-what`/`--wait-since`는 `--wait-kind`와 함께 지정해야 하며, 노드가 `done`/`cancelled`로 전이되면 기존 `waits_on`은 자동으로 정리된다.

### 정본 밖 활동 대조 (`wbs.py stale <wbs.json> --hours 2 [--run-probes]`)
- `status=wip`인 잎의 `last_activity_at`(없으면 마지막 `history.at`)을 현재 시각과 비교해 `hours` 이상 경과 시 `STALE-WIP` 경보(`exit 4`)를 낸다. `last_activity_at`과 `history`가 모두 없는 `wip` 노드도 `no_activity_timestamp` 경보로 보고한다.
- `--run-probes`를 주면 노드의 `probe_cmd` 또는 `meta.probes[owner]` 명령을 **`shell=False`**(JSON argv 배열 또는 `shlex.split`으로 파싱한 단일 명령)로 실행해 stdout 마지막 줄(ISO-8601 또는 KST `YYYY-MM-DD HH:MM`)을 최신 활동 시각으로 사용한다. 스킬은 접점만 정의하고 프로젝트가 명령(예: `["date", "-Iseconds"]`, 서버 상태 조회 스크립트, git 커밋 시각)을 등록한다.
- **프로브 실행:** 명령과 실행 범위를 검토하고 실행이 승인된 경우에만 `--run-probes`를 사용한다. 등록된 명령은 현재 권한으로 실행된다.

---

## 3. CLI 빠른 참조

`CLI`에 [WBS CLI](../scripts/wbs.py)의 절대 경로를 지정한다.

```sh
# 1) 초기화 · 메타 갱신 · TOML 임포트
python3 "$CLI" init wbs.json --title "과제명" --goal "목표" --render WBS.md --render-html WBS.html
python3 "$CLI" meta wbs.json --baseline-branch exp/base --baseline-commit 60e3e50 --add-resource prod-k3d:운영클러스터
python3 "$CLI" import-toml WBS.toml wbs.json --render WBS.md --render-html WBS.html

# 2) 그룹·노드 추가 (간선 종류·배타 자원·동적 추가 지원)
python3 "$CLI" add wbs.json --id 1 --title "Phase 1" --kind group
python3 "$CLI" add wbs.json --id 1.1 --title "기준선 고정" --kind merge --cross-verify --workspace wt/base
python3 "$CLI" add wbs.json --id 1.2 --title "후속 구현" --after "1.1:builds-on" --area PF --resources local-pg16 --dynamic

# 3) 상태 조회 · 배정 · 해제 · 충돌 · 경보 · 정체
python3 "$CLI" status wbs.json
python3 "$CLI" ready wbs.json
python3 "$CLI" unblocks wbs.json --id 1.1
python3 "$CLI" clash wbs.json
python3 "$CLI" warn wbs.json --hours 12
python3 "$CLI" stale wbs.json --hours 2

# 4) 원자 갱신 + WBS.md · WBS.html 동시 재생성
python3 "$CLI" update wbs.json --id 1.1 --status done --commit 60e3e50 \
  --verifier antigravity --evidence "pytest 49/49 PASS" \
  --render WBS.md --render-html WBS.html

# 5) 수동 재렌더 (wbs.json 입력 시 기본 출력은 WBS.md + WBS.html, --md-only / --html-only 지원)
python3 "$CLI" render wbs.json
```

---

## 4. TOML 임포트가 보존하는 것 (2026-12-03 보완)

`import-toml`은 v2 스키마가 이름 붙이지 않은 기록도 버리지 않는다. 옮긴 뒤 원본을 지워도 정보가 남게 하려는 것이다.

| 원본 (`WBS.toml`) | 옮겨지는 곳 |
| --- | --- |
| `[[item]].backlog` | 노드 `refs` (문자열 목록) |
| `[[item]].note` | 노드 `notes` |
| `status = "hold"` | `status = "blocked"` + `hold = true` (사용자가 일부러 보류한 것과 외부 차단을 구분) |
| 그 밖의 항목 필드 | 노드 `extra` |
| `[queue_meta]`의 `areas` 밖 필드(`intro`, `rules`, `lane_notes`) | `meta.queue_meta` |
| `[[merge]]` | `meta.merges` |
| `[[user_decision]]` | `meta.user_decisions` |
| `[meta]`의 그 밖 필드, 모르는 최상위 절 | `meta.extra` |

## 5. 단계로 `ready` 좁히기

`phase`가 있는 정본에서는 지금 구간의 일만 볼 수 있다. 단계가 다른 노드는 선행 간선이 없어도 지금 시작할 일이 아닌 경우가 많다.

```sh
python3 "$CLI" ready wbs.json --phase S        # 단기만
python3 "$CLI" ready wbs.json --phase S,M1     # 단기와 중기 1
```
