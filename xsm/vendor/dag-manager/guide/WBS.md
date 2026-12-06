# 샘플 WBS — 관리자 CSV 내보내기 추가

> 자동 생성 문서입니다. 손으로 고치지 말고 `wbs.json`을 `wbs.py`로 갱신한 뒤 다시 생성하세요.

- 갱신 시각: `2026-12-03T14:20:00+09:00`
- 목표: 관리자가 검색 결과를 승인된 열 구성으로 CSV로 내려받을 수 있게 한다.
- 전체 진척률(잎 기준): **1/6 (16.7%)** (`wip` 0 · `open` 5[이 중 `ready` 2] · `waiting_gate` 0 · `blocked` 0 · `failed` 0 · `cancelled` 0)
- 잔여 크리티컬 패스 (4단계): `2.1 -> 3.1 -> 3.2 -> 3.3`

## 1. 실시간 HOTL 대시보드

| 구분 | 현재 상태 |
| --- | --- |
| 진행 중 (`wip`) | 없음 |
| 즉시 착수 가능 (`ready`) | `2.1`, `2.2` |
| 승인/결정 대기 (`waiting_gate` / `ready_gate`) | 없음 |
| 코드 영역 겹침 (`area` clash) | 없음 |

## 2. 선결조건 DAG

```mermaid
flowchart TD
    classDef done fill:#e7f5ec,stroke:#257a52,color:#102638,stroke-width:2px;
    classDef active fill:#eaf1ff,stroke:#2454a3,color:#102638,stroke-width:2.5px;
    classDef gate fill:#fff6e6,stroke:#b86214,color:#102638,stroke-width:2px;
    classDef ready fill:#f0fdf4,stroke:#15803d,color:#102638,stroke-dasharray:5 3;
    classDef trouble fill:#fef2f2,stroke:#b91c1c,color:#102638,stroke-width:2px;
    classDef pending fill:#ffffff,stroke:#64748b,color:#102638;
    classDef cancelled fill:#f1f5f9,stroke:#94a3b8,color:#64748b,stroke-dasharray:4 4;
    subgraph SG_1["요구사항 확정"]
        N_1_2e_1{"1.1 CSV 열과 샘플 데이터 확정 (DONE)"}
    end
    subgraph SG_2["병렬 구현"]
        N_2_2e_1["2.1 CSV 생성 API 구현 (READY)"]
        N_2_2e_2["2.2 내려받기 버튼과 오류 상태 구현 (READY)"]
    end
    subgraph SG_3["검증과 배포"]
        N_3_2e_1["3.1 CSV 다운로드 통합 검증 (OPEN)"]
        N_3_2e_2{"3.2 배포 승인 (OPEN)"}
        N_3_2e_3["3.3 승인 범위에 배포 (OPEN)"]
    end
    N_1_2e_1 -->|design-needs| N_2_2e_1
    N_1_2e_1 -->|design-needs| N_2_2e_2
    N_2_2e_1 --> N_3_2e_1
    N_2_2e_2 --> N_3_2e_1
    N_3_2e_1 --> N_3_2e_2
    N_3_2e_2 --> N_3_2e_3
    class N_1_2e_1 done;
    class N_2_2e_1 ready;
    class N_2_2e_2 ready;
    class N_3_2e_1 pending;
    class N_3_2e_2 pending;
    class N_3_2e_3 pending;
```

## 3. WBS 계층 트리 및 상태

| 코드 | 작업명 | 상태 / 진척 | 선행 (`after`) | 담당 · 검증 | 영역 / 자원 | 상세 · 대기 · 증거 |
| --- | --- | --- | --- | --- | --- | --- |
| `1` | **요구사항 확정** | **1/1** (wip 0) | - | - | - | - |
| `1.1` | &nbsp;&nbsp;CSV 열과 샘플 데이터 확정 | `done` | - | 기획 | - | 승인:제품 담당 / 증거: 예시 승인 기록 — 열 구성은 ID, 제목, 상태 |
| `2` | **병렬 구현** | **0/2** (wip 0) | - | - | - | - |
| `2.1` | &nbsp;&nbsp;CSV 생성 API 구현 | `open` (`ready`) | `1.1`(design-needs) | 백엔드 | area:api | - |
| `2.2` | &nbsp;&nbsp;내려받기 버튼과 오류 상태 구현 | `open` (`ready`) | `1.1`(design-needs) | 프런트엔드 | area:ui | - |
| `3` | **검증과 배포** | **0/3** (wip 0) | - | - | - | - |
| `3.1` | &nbsp;&nbsp;CSV 다운로드 통합 검증 | `open` | `2.1`, `2.2` | 검증 담당 | - | - |
| `3.2` | &nbsp;&nbsp;배포 승인 | `open` | `3.1` | 제품 담당 | - | - |
| `3.3` | &nbsp;&nbsp;승인 범위에 배포 | `open` | `3.2` | 배포 담당 | - | - |
