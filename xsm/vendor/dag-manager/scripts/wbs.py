#!/usr/bin/env python3
"""Unified harness-neutral DAG + WBS manager (dag-manager v2).

Pure Python 3.10+ standard library (tomllib used on 3.11+ for `import-toml`).
Zero external packages, zero external PM tools, zero connectors.

Six question-driven checks (each enabled automatically when its fields exist):
  Q1. Scope completeness       : hierarchical WBS tree (dot-codes / parent)
  Q2. Ready & unblocks         : typed DAG edges (requires-done, builds-on, merge-gate,
                                 design-needs), bundle_group, node + contracted artifact cycles
  Q3. Parallel safety          : code `area` (--clash) + `queue` + `exclusive_resources`
                                 & writable workspace lock (hard error on concurrent wip)
  Q4. Stalled waits            : `waits_on{kind, what, since}` direct + transitive star-wait (--warn)
  Q5. Completion trustworthiness: `evidence`, `kind=gate` (`approved_by`), `cross_verify` (`verifier != owner`)
  Q6. Liveness outside ledger  : `last_activity_at` + shell=False `probe_cmd` (`stale`)
"""

from __future__ import annotations

import argparse
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
from typing import Any

KST = timezone(timedelta(hours=9))

VALID_STATUSES = (
    "open",
    "wip",
    "waiting_gate",
    "blocked",
    "failed",
    "done",
    "cancelled",
)
FINISHED_STATUSES = frozenset({"done", "cancelled"})
STATUS_ALIASES = {
    "pending": "open",
    "in_progress": "wip",
    "dec": "waiting_gate",
    "hold": "blocked",
    "closed": "cancelled",
}

VALID_KINDS = ("group", "task", "merge", "verify", "gate")
VALID_EDGE_TYPES = ("requires-done", "builds-on", "merge-gate", "design-needs")
VALID_WAIT_KINDS = ("decision", "bundle", "code", "embargo", "schedule")
STAR_WAIT_KINDS = frozenset({"decision", "bundle"})
UNASSIGNED_OWNERS = frozenset({"", "-", "tbd", "미정", "none", "unassigned"})
WILDCARD_AREAS = frozenset({"전체", "all", "*"})

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
NUMERIC_WBS_RE = re.compile(r"^\d+(\.\d+)+$")
READONLY_WS_RE = re.compile(r"(read[- ]?only|읽기\s*전용)", re.IGNORECASE)
PAREN_RE = re.compile(r"\([^)]*\)")


def now_kst() -> datetime:
    return datetime.now(KST)


def now_iso() -> str:
    return now_kst().isoformat(timespec="seconds")


def parse_timestamp(raw: str) -> datetime:
    s = str(raw or "").strip()
    if not s:
        raise ValueError("빈 시각 문자열")
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.astimezone(KST) if dt.tzinfo else dt.replace(tzinfo=KST)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=KST)
        except ValueError:
            continue
    raise ValueError(f"지원하지 않는 시각 형식: {raw!r} (기대: ISO-8601 또는 'YYYY-MM-DD HH:MM')")


def normalize_status(raw: str | None) -> str:
    if raw is None:
        return ""
    s = str(raw).strip()
    if not s:
        return ""
    return STATUS_ALIASES.get(s, s)


def normalize_edges(node: dict[str, Any]) -> list[dict[str, str]]:
    """Return canonical edge list [{'id': target_id, 'type': edge_type}] from `after` or legacy `depends_on`."""
    raw = node.get("after")
    if raw is None:
        raw = node.get("depends_on")
    if not raw:
        return []
    out: list[dict[str, str]] = []
    for item in raw:
        if isinstance(item, str):
            s = item.strip()
            if ":" in s:
                dep_id, etype = s.split(":", 1)
                out.append({"id": dep_id.strip(), "type": etype.strip() or "requires-done"})
            else:
                out.append({"id": s, "type": "requires-done"})
        elif isinstance(item, dict):
            out.append({
                "id": str(item.get("id") or "").strip(),
                "type": str(item.get("type") or "requires-done").strip(),
            })
        else:
            out.append({"id": str(item), "type": "__invalid__"})
    return out


def parse_areas(raw: Any) -> set[str]:
    """Parse comma-separated area names, stripping parenthetical notes like '(시험만)'."""
    if not raw:
        return set()
    if isinstance(raw, list):
        items = [PAREN_RE.sub("", str(x)).strip() for x in raw]
    else:
        cleaned = PAREN_RE.sub("", str(raw))
        items = [tok.strip() for tok in cleaned.split(",")]
    return {tok for tok in items if tok}


def is_writable_workspace(node: dict[str, Any]) -> bool:
    ws = str(node.get("workspace") or "").strip()
    if not ws:
        return False
    mode = str(node.get("workspace_mode") or "").strip().lower()
    if mode in ("read-only", "readonly", "ro"):
        return False
    if mode in ("write", "rw"):
        return True
    if READONLY_WS_RE.search(ws):
        return False
    return True


def _upgrade_v1_in_memory(v1: dict[str, Any]) -> dict[str, Any]:
    """Upgrade legacy v1 JSON structure in memory (writing via CLI persists v2)."""
    meta = {
        "title": v1.get("title", ""),
        "goal": v1.get("goal", ""),
        "created_at": v1.get("created_at", ""),
        "updated_at": v1.get("updated_at", ""),
        "baseline": v1.get("baseline") or {},
        "exclusive_resources": v1.get("exclusive_resources") or {},
        "strict_evidence": bool(v1.get("strict_evidence", False)),
    }
    nodes = []
    for n in v1.get("nodes") or []:
        m = dict(n)
        m["status"] = normalize_status(m.get("status", "open"))
        if "after" not in m and "depends_on" in m:
            m["after"] = list(m["depends_on"])
            m.pop("depends_on", None)
        if isinstance(m.get("history"), list):
            m["history"] = [
                {**h, "status": normalize_status(h.get("status"))} if isinstance(h, dict) else h
                for h in m["history"]
            ]
        nodes.append(m)
    return {"version": 2, "meta": meta, "nodes": nodes}


def normalize_data(data: Any) -> Any:
    if isinstance(data, dict) and data.get("version") == 1:
        return _upgrade_v1_in_memory(data)
    return data


def load_wbs(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"파일을 읽을 수 없습니다: {path} ({exc})") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON 구문 오류({path}:{exc.lineno}:{exc.colno}): {exc.msg}") from exc
    return normalize_data(raw)


def save_wbs_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".wbs-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        os.replace(tmp_name, path)
    except BaseException:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def get_meta(data: dict[str, Any]) -> dict[str, Any]:
    meta = data.get("meta")
    return meta if isinstance(meta, dict) else {}


def compute_parent_map(nodes: list[dict[str, Any]]) -> dict[str, str | None]:
    """Infer parent ID from explicit `parent` or dot-code (`1.1.2` -> `1.1`)."""
    ids = {n["id"] for n in nodes if isinstance(n, dict) and n.get("id")}
    pmap: dict[str, str | None] = {}
    for n in nodes:
        if not isinstance(n, dict) or not n.get("id"):
            continue
        nid = n["id"]
        if n.get("parent"):
            pmap[nid] = str(n["parent"]).strip()
        elif "." in nid:
            prefix = nid.rsplit(".", 1)[0]
            if prefix in ids or NUMERIC_WBS_RE.match(nid):
                pmap[nid] = prefix
            else:
                pmap[nid] = None
        else:
            pmap[nid] = None
    return pmap


def tree_order(nodes: list[dict[str, Any]], pmap: dict[str, str | None] | None = None) -> list[dict[str, Any]]:
    """Return nodes in deterministic parent->children DFS order preserving sibling declaration order."""
    pm = pmap if pmap is not None else compute_parent_map(nodes)
    by_id = {n["id"]: n for n in nodes if isinstance(n, dict) and n.get("id")}
    children: dict[str | None, list[str]] = defaultdict(list)
    for n in nodes:
        nid = n["id"]
        parent = pm.get(nid)
        if parent is not None and parent not in by_id:
            parent = None
        children[parent].append(nid)

    ordered: list[dict[str, Any]] = []
    visited: set[str] = set()

    def dfs(parent_key: str | None) -> None:
        for cid in children.get(parent_key, []):
            if cid in visited:
                continue
            visited.add(cid)
            ordered.append(by_id[cid])
            dfs(cid)

    dfs(None)
    for n in nodes:
        if n["id"] not in visited:
            ordered.append(n)
    return ordered


def ordered_leaf_ids(nodes: list[dict[str, Any]]) -> list[str]:
    """Deterministic leaf IDs in tree DFS order."""
    pmap = compute_parent_map(nodes)
    parents = {p for p in pmap.values() if p is not None}
    return [
        n["id"]
        for n in tree_order(nodes, pmap)
        if n["id"] not in parents and n.get("kind") != "group"
    ]


def leaf_ids(nodes: list[dict[str, Any]]) -> set[str]:
    return set(ordered_leaf_ids(nodes))


def _find_cycle_in_adj(adj: dict[str, list[str]]) -> list[str] | None:
    """Deterministic DFS cycle finder returning exact cycle path [u, ..., u] or None."""
    state: dict[str, int] = {}
    for start in adj:
        if state.get(start):
            continue
        stack = [(start, iter(adj[start]))]
        path = [start]
        state[start] = 1
        while stack:
            node, rest = stack[-1]
            nxt = next(rest, None)
            if nxt is None:
                state[node] = 2
                stack.pop()
                path.pop()
            elif state.get(nxt) == 1:
                return path[path.index(nxt):] + [nxt]
            elif not state.get(nxt):
                state[nxt] = 1
                stack.append((nxt, iter(adj.get(nxt, []))))
                path.append(nxt)
    return None


def _edge_allows_new_start(edge_type: str, dep_status: str) -> bool:
    """Can an `open` downstream node START now given upstream status?"""
    if edge_type == "merge-gate":
        return True
    if edge_type == "builds-on":
        return dep_status in ("wip", "waiting_gate", "done", "cancelled")
    # requires-done, design-needs
    return dep_status in FINISHED_STATUSES


def _edge_allows_active_wip(edge_type: str, dep_status: str) -> bool:
    """Is an already-`wip` downstream node still structurally valid?
    For `builds-on`, once upstream left `open` (head exists), upstream moving to
    waiting_gate/blocked/failed must not deadlock ledger updates."""
    if edge_type == "merge-gate":
        return True
    if edge_type == "builds-on":
        return dep_status != "open"
    return dep_status in FINISHED_STATUSES


def _edge_allows_finish(edge_type: str, dep_status: str) -> bool:
    return dep_status in FINISHED_STATUSES


def validate_wbs(raw_data: dict[str, Any]) -> list[str]:
    """Validate structural, typed-DAG, contracted artifact cycle, resource lock, and Q5/Q6 invariants."""
    data = normalize_data(raw_data)
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["루트 JSON은 객체여야 합니다."]
    if data.get("version") != 2:
        errors.append(f"지원하지 않는 version: {data.get('version')!r} (기대값: 2)")

    meta = get_meta(data)
    if not str(meta.get("title") or "").strip():
        errors.append("meta.title이 비어 있습니다.")

    nodes = data.get("nodes")
    if not isinstance(nodes, list):
        errors.append("nodes는 배열이어야 합니다.")
        return errors

    strict_evidence = bool(meta.get("strict_evidence", False))
    seen_order: set[str] = set()
    by_id: dict[str, dict[str, Any]] = {}
    queues: set[str] = set()
    pmap = compute_parent_map(nodes)
    parents_set = {p for p in pmap.values() if p is not None}
    ref_errors = False

    for idx, n in enumerate(nodes):
        if not isinstance(n, dict):
            errors.append(f"nodes[{idx}]는 객체여야 합니다.")
            ref_errors = True
            continue
        nid = str(n.get("id") or "").strip()
        if not nid or not ID_RE.match(nid):
            errors.append(f"nodes[{idx}] 잘못된 id: {nid!r}")
            ref_errors = True
            continue
        if nid in by_id:
            errors.append(f"중복 노드 id: {nid}")
            ref_errors = True
            continue
        by_id[nid] = n

        if not str(n.get("title") or "").strip():
            errors.append(f"{nid}: title이 비어 있습니다.")

        parent = pmap.get(nid)
        if parent is not None and parent not in seen_order:
            errors.append(f"{nid}: 부모 코드 {parent!r}가 없거나 자식보다 뒤에 선언되었습니다.")
        seen_order.add(nid)

        is_group = (nid in parents_set) or (n.get("kind") == "group")
        kind = n.get("kind") or ("group" if is_group else "task")
        if kind not in VALID_KINDS:
            errors.append(f"{nid}: 잘못된 kind={kind!r} (허용: {', '.join(VALID_KINDS)})")

        raw_status = n.get("status")
        status = normalize_status(raw_status)
        if is_group:
            if status:
                errors.append(
                    f"{nid}: 그룹 노드에 status={raw_status!r}가 남아 있습니다(그룹은 자식 진척으로 자동 집계되므로 status를 비우세요)."
                )
        else:
            if not status:
                status = "open"
            if status not in VALID_STATUSES:
                errors.append(f"{nid}: 잘못된 status={raw_status!r} (허용: {', '.join(VALID_STATUSES)})")

        q = n.get("queue")
        if q is not None and str(q).strip():
            qs = str(q).strip()
            if qs in queues:
                errors.append(f"{nid}: 중복 병합 대기열 순번 queue={qs!r}")
            queues.add(qs)

        res_list = n.get("exclusive_resources") or []
        if not isinstance(res_list, list) or any(not isinstance(r, str) or not r.strip() for r in res_list):
            errors.append(f"{nid}: exclusive_resources는 비어 있지 않은 문자열 배열이어야 합니다.")

        w = n.get("waits_on")
        if w is not None:
            if not isinstance(w, dict) or w.get("kind") not in VALID_WAIT_KINDS:
                errors.append(f"{nid}: waits_on.kind는 {', '.join(VALID_WAIT_KINDS)} 중 하나여야 합니다.")
            else:
                if not str(w.get("what") or "").strip():
                    errors.append(f"{nid}: waits_on.what이 비어 있습니다.")
                try:
                    parse_timestamp(str(w.get("since") or ""))
                except ValueError as exc:
                    errors.append(f"{nid}: waits_on.since 오류 ({exc})")

        la = n.get("last_activity_at")
        if la is not None and str(la).strip():
            try:
                parse_timestamp(str(la))
            except ValueError as exc:
                errors.append(f"{nid}: last_activity_at 오류 ({exc})")

        probe = n.get("probe_cmd")
        if probe is not None and not isinstance(probe, (str, list)):
            errors.append(f"{nid}: probe_cmd는 문자열 또는 argv 배열이어야 합니다.")

        hist = n.get("history")
        if hist is not None:
            if not isinstance(hist, list):
                errors.append(f"{nid}: history는 배열이어야 합니다.")
            elif hist and not is_group:
                last_st = normalize_status(hist[-1].get("status")) if isinstance(hist[-1], dict) else None
                if last_st != status:
                    errors.append(f"{nid}: history 마지막 상태({last_st!r})가 현재 status({status!r})와 다릅니다.")

    ordered_lids = ordered_leaf_ids(list(by_id.values()))
    lids_set = set(ordered_lids)

    # Q2: Edge referential integrity, leaf-only enforcement, and edge kinds
    edges_by_id: dict[str, list[dict[str, str]]] = {}
    for nid, n in by_id.items():
        elist = normalize_edges(n)
        edges_by_id[nid] = elist
        if nid not in lids_set and elist:
            errors.append(f"{nid}: 그룹 노드는 after 선행 간선을 가질 수 없습니다(잎 노드에만 지정).")
            ref_errors = True
        seen_deps: set[str] = set()
        for e in elist:
            dep = e["id"]
            etype = e["type"]
            if dep == nid:
                errors.append(f"{nid}: 자기 자신에 의존할 수 없습니다.")
                ref_errors = True
            elif dep not in by_id:
                errors.append(f"{nid}: 존재하지 않는 선결조건 after={dep!r}")
                ref_errors = True
            elif dep not in lids_set:
                errors.append(f"{nid}: after 대상 {dep!r}은 그룹 노드입니다(잎 노드를 지정하세요).")
                ref_errors = True
            if dep in seen_deps:
                errors.append(f"{nid}: after에 중복 선결조건 {dep!r}")
            seen_deps.add(dep)
            if etype not in VALID_EDGE_TYPES:
                errors.append(
                    f"{nid}: 잘못된 간선 종류 type={etype!r} (허용: {', '.join(VALID_EDGE_TYPES)})"
                )

    # Q2: Cycle checks run whenever graph references are valid (never masked by minor warnings!)
    if not ref_errors:
        node_adj = {nid: [e["id"] for e in edges_by_id[nid]] for nid in ordered_lids}
        cyc = _find_cycle_in_adj(node_adj)
        if cyc:
            errors.append("DAG 순환(cycle) 감지: " + " -> ".join(cyc))

        # Q2b: Contracted artifact roll-up cycle check (preserves unlabeled intermediate nodes!)
        has_artifacts = any(str(by_id[nid].get("artifact") or "").strip() for nid in ordered_lids)
        if has_artifacts:
            def vertex_key(nid: str) -> str:
                art = str(by_id[nid].get("artifact") or "").strip()
                return f"art:{art}" if art else f"node:{nid}"

            contracted_adj: dict[str, list[str]] = {}
            for nid in ordered_lids:
                vk = vertex_key(nid)
                contracted_adj.setdefault(vk, [])
            for nid in ordered_lids:
                src_v = vertex_key(nid)
                src_allow = str(by_id[nid].get("allow_cycle_group") or "").strip()
                for e in edges_by_id[nid]:
                    dep = e["id"]
                    dst_v = vertex_key(dep)
                    if dst_v == src_v:
                        continue
                    dst_allow = str(by_id[dep].get("allow_cycle_group") or "").strip()
                    if src_allow and src_allow == dst_allow:
                        continue
                    if dst_v not in contracted_adj[src_v]:
                        contracted_adj[src_v].append(dst_v)
            art_cyc = _find_cycle_in_adj(contracted_adj)
            if art_cyc:
                pretty = [v[4:] if v.startswith("art:") else v[5:] for v in art_cyc]
                errors.append("산출물 단위(artifact) 순환 감지: " + " -> ".join(pretty))

    # Q2 + Q5: Typed-edge enforcement, evidence, gate approval, cross-verify
    for nid in ordered_lids:
        n = by_id[nid]
        status = normalize_status(n.get("status") or "open")
        kind = n.get("kind") or "task"
        elist = [e for e in edges_by_id.get(nid, []) if e["id"] in lids_set]

        if status == "wip":
            bad_start = []
            for e in elist:
                dep_st = normalize_status(by_id[e["id"]].get("status") or "open")
                if not _edge_allows_active_wip(e["type"], dep_st):
                    bad_start.append(f"{e['id']}({dep_st}, {e['type']})")
            if bad_start:
                errors.append(f"{nid}: status=wip 착수 조건 미충족 선결조건: {', '.join(bad_start)}")
        elif status in ("waiting_gate", "done"):
            bad_fin = []
            for e in elist:
                dep_st = normalize_status(by_id[e["id"]].get("status") or "open")
                if not _edge_allows_finish(e["type"], dep_st):
                    bad_fin.append(f"{e['id']}({dep_st}, {e['type']})")
            if bad_fin:
                errors.append(f"{nid}: status={status} 완료/게이트 조건 미충족 선결조건: {', '.join(bad_fin)}")

        if status == "done":
            ev = [str(x).strip() for x in (n.get("evidence") or []) if str(x).strip()]
            needs_evidence = strict_evidence or (kind in ("gate", "merge", "verify")) or bool(n.get("cross_verify"))
            if needs_evidence and not ev:
                errors.append(f"{nid}: status=done에는 완료 증거(evidence) 1건 이상이 필수입니다.")
            if kind == "gate" and not str(n.get("approved_by") or "").strip():
                errors.append(f"{nid}: gate 노드 완료에는 승인자(approved_by) 기록이 필수입니다.")
            if n.get("cross_verify"):
                verifier = str(n.get("verifier") or "").strip()
                owner = str(n.get("owner") or "").strip()
                if not verifier:
                    errors.append(f"{nid}: cross_verify=true 노드 완료에는 verifier 기록이 필수입니다.")
                elif owner and verifier.lower() == owner.lower():
                    errors.append(
                        f"{nid}: cross_verify=true의 verifier({verifier})가 owner({owner})와 동일합니다(독립 검증 위반)."
                    )

    # Q3: Exclusive shared resource & writable workspace hard locks among concurrent `wip` leaves
    res_holders: dict[str, list[str]] = defaultdict(list)
    ws_holders: dict[str, list[str]] = defaultdict(list)
    for nid in ordered_lids:
        n = by_id[nid]
        if normalize_status(n.get("status") or "open") != "wip":
            continue
        for r in n.get("exclusive_resources") or []:
            res_holders[r.strip()].append(nid)
        if is_writable_workspace(n):
            ws_holders[str(n["workspace"]).strip()].append(nid)
    for r, holders in sorted(res_holders.items()):
        if len(holders) > 1:
            errors.append(f"배타 공유 자원 충돌({r}): 동시 wip 금지 -> {', '.join(holders)}")
    for ws, holders in sorted(ws_holders.items()):
        if len(holders) > 1:
            errors.append(f"쓰기 워크스페이스 충돌({ws}): 동시 wip 금지 -> {', '.join(holders)}")

    return errors


def _topo_order(nodes: list[dict[str, Any]], ordered_lids: list[str]) -> list[str]:
    lids_set = set(ordered_lids)
    by_id = {n["id"]: n for n in nodes}
    indeg = {nid: 0 for nid in ordered_lids}
    adj: dict[str, list[str]] = defaultdict(list)
    for nid in ordered_lids:
        for e in normalize_edges(by_id[nid]):
            dep = e["id"]
            if dep in lids_set:
                adj[dep].append(nid)
                indeg[nid] += 1
    q = deque(nid for nid in ordered_lids if indeg[nid] == 0)
    order: list[str] = []
    while q:
        u = q.popleft()
        order.append(u)
        for v in adj[u]:
            indeg[v] -= 1
            if indeg[v] == 0:
                q.append(v)
    return order


def _ancestors(edges_by_id: dict[str, list[dict[str, str]]], nid: str) -> set[str]:
    seen: set[str] = set()
    stack = [e["id"] for e in edges_by_id.get(nid, [])]
    while stack:
        u = stack.pop()
        if u not in seen:
            seen.add(u)
            stack.extend(e["id"] for e in edges_by_id.get(u, []))
    return seen


def compute_ready(
    data: dict[str, Any],
    override_status: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Compute ready tasks, ready gates, resource-blocked ready tasks, and mutual conflicts."""
    nodes = data.get("nodes") or []
    by_id = {n["id"]: n for n in nodes}
    ordered_lids = ordered_leaf_ids(nodes)
    lids_set = set(ordered_lids)
    order = _topo_order(nodes, ordered_lids)
    ov = override_status or {}

    def eff_status(nid: str) -> str:
        if nid in ov:
            return ov[nid]
        return normalize_status(by_id[nid].get("status") or "open")

    held_resources: dict[str, str] = {}
    held_workspaces: dict[str, str] = {}
    for nid in order:
        if eff_status(nid) == "wip":
            n = by_id[nid]
            for r in n.get("exclusive_resources") or []:
                held_resources[r.strip()] = nid
            if is_writable_workspace(n):
                held_workspaces[str(n["workspace"]).strip()] = nid

    ready_tasks: list[str] = []
    ready_gates: list[str] = []
    waiting_resource: list[dict[str, Any]] = []
    pipelined_ready: dict[str, list[str]] = {}

    for nid in order:
        if eff_status(nid) != "open":
            continue
        n = by_id[nid]
        elist = [e for e in normalize_edges(n) if e["id"] in lids_set]
        can_start = True
        piped: list[str] = []
        for e in elist:
            dst = eff_status(e["id"])
            if not _edge_allows_new_start(e["type"], dst):
                can_start = False
                break
            if dst not in FINISHED_STATUSES:
                piped.append(f"{e['id']}({e['type']})")
        if not can_start:
            continue

        conflicts = [
            f"{r.strip()}(점유:{held_resources[r.strip()]})"
            for r in (n.get("exclusive_resources") or [])
            if r.strip() in held_resources
        ]
        if is_writable_workspace(n):
            ws = str(n["workspace"]).strip()
            if ws in held_workspaces:
                conflicts.append(f"ws:{ws}(점유:{held_workspaces[ws]})")
        if conflicts:
            waiting_resource.append({"id": nid, "conflicts": conflicts})
        elif n.get("kind") == "gate":
            if all(_edge_allows_finish(e["type"], eff_status(e["id"])) for e in elist):
                ready_gates.append(nid)
        else:
            ready_tasks.append(nid)
            if piped:
                pipelined_ready[nid] = piped

    res_to_ready: dict[str, list[str]] = defaultdict(list)
    ws_to_ready: dict[str, list[str]] = defaultdict(list)
    for nid in ready_tasks:
        n = by_id[nid]
        for r in n.get("exclusive_resources") or []:
            res_to_ready[r.strip()].append(nid)
        if is_writable_workspace(n):
            ws_to_ready[str(n["workspace"]).strip()].append(nid)
    mutual_conflicts = [
        {"resource": r, "nodes": nids} for r, nids in sorted(res_to_ready.items()) if len(nids) > 1
    ] + [
        {"resource": f"ws:{ws}", "nodes": nids} for ws, nids in sorted(ws_to_ready.items()) if len(nids) > 1
    ]

    return {
        "ready_tasks": ready_tasks,
        "ready_gates": ready_gates,
        "pipelined_ready": pipelined_ready,
        "waiting_resource": waiting_resource,
        "mutual_conflicts": mutual_conflicts,
        "held_resources": held_resources,
        "held_workspaces": held_workspaces,
    }


def compute_unblocks(data: dict[str, Any], node_id: str) -> list[str]:
    """Return nodes unlocked by completing `node_id`.
    Works BOTH before marking `node_id` done (what WILL unlock) AND right after
    marking `node_id` done (what JUST unlocked)."""
    by_id = {n["id"]: n for n in data.get("nodes") or []}
    cur_st = normalize_status(by_id[node_id].get("status") or "open")
    if cur_st in FINISHED_STATUSES:
        before_info = compute_ready(data, override_status={node_id: "open"})
        after_info = compute_ready(data)
    else:
        before_info = compute_ready(data)
        after_info = compute_ready(data, override_status={node_id: "done"})
    before = set(before_info["ready_tasks"]) | set(before_info["ready_gates"])
    after = set(after_info["ready_tasks"]) | set(after_info["ready_gates"])
    return sorted(after - before - {node_id})


def compute_clashes(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Q3: Open/wip leaf pairs sharing code `area` without ordering between them and with different owners."""
    nodes = data.get("nodes") or []
    by_id = {n["id"]: n for n in nodes}
    ordered_lids = ordered_leaf_ids(nodes)
    edges_by_id = {nid: normalize_edges(by_id[nid]) for nid in ordered_lids}
    live = [
        by_id[nid]
        for nid in ordered_lids
        if normalize_status(by_id[nid].get("status") or "open") in ("open", "wip")
        and parse_areas(by_id[nid].get("area"))
    ]
    anc = {n["id"]: _ancestors(edges_by_id, n["id"]) for n in live}
    out: list[dict[str, Any]] = []
    for i, a in enumerate(live):
        a_areas = parse_areas(a.get("area"))
        a_owner = str(a.get("owner") or "").strip().lower()
        for b in live[i + 1:]:
            b_areas = parse_areas(b.get("area"))
            shared = a_areas & b_areas
            if not shared and (a_areas & WILDCARD_AREAS or b_areas & WILDCARD_AREAS):
                shared = sorted((a_areas | b_areas) & WILDCARD_AREAS)
            else:
                shared = sorted(shared)
            if not shared:
                continue
            b_owner = str(b.get("owner") or "").strip().lower()
            if a_owner not in UNASSIGNED_OWNERS and a_owner == b_owner:
                continue
            if b["id"] in anc[a["id"]] or a["id"] in anc[b["id"]]:
                continue
            out.append({"a": a["id"], "b": b["id"], "areas": list(shared)})
    return out


def compute_star_waits(
    data: dict[str, Any],
    now: datetime | None = None,
    transitive: bool = True,
) -> list[dict[str, Any]]:
    """Q4: Open nodes with >=2 open waiters waiting (directly or transitively across any live edge)
    on `decision` or `bundle` (excluding `code`, `embargo`, `schedule`). Picks oldest wait."""
    nodes = data.get("nodes") or []
    by_id = {n["id"]: n for n in nodes}
    ordered_lids = ordered_leaf_ids(nodes)
    lids_set = set(ordered_lids)
    ref_now = now or now_kst()

    def is_live(nid: str) -> bool:
        return nid in lids_set and normalize_status(by_id[nid].get("status") or "open") not in FINISHED_STATUSES

    edges_by_id = {nid: normalize_edges(by_id[nid]) for nid in ordered_lids}
    waiters_of: dict[str, list[str]] = defaultdict(list)
    for nid in ordered_lids:
        if not is_live(nid):
            continue
        for e in edges_by_id[nid]:
            if is_live(e["id"]):
                waiters_of[e["id"]].append(nid)

    def oldest_non_code_wait(nid: str) -> dict[str, Any] | None:
        candidates: list[tuple[float, dict[str, Any]]] = []
        w0 = by_id[nid].get("waits_on")
        if isinstance(w0, dict) and w0.get("kind") in STAR_WAIT_KINDS:
            age0 = (ref_now - parse_timestamp(w0["since"])).total_seconds() / 3600.0
            candidates.append((age0, {"kind": w0["kind"], "what": w0["what"], "since": w0["since"], "via": None}))
        if transitive:
            seen = {nid}
            q = deque(e["id"] for e in edges_by_id[nid] if is_live(e["id"]))
            while q:
                u = q.popleft()
                if u in seen:
                    continue
                seen.add(u)
                wu = by_id[u].get("waits_on")
                if isinstance(wu, dict) and wu.get("kind") in STAR_WAIT_KINDS:
                    age_u = (ref_now - parse_timestamp(wu["since"])).total_seconds() / 3600.0
                    candidates.append((age_u, {"kind": wu["kind"], "what": wu["what"], "since": wu["since"], "via": u}))
                for e in edges_by_id[u]:
                    if is_live(e["id"]):
                        q.append(e["id"])
        if not candidates:
            return None
        # Pick oldest wait (highest age_hours), tie-break deterministically by via/since
        candidates.sort(key=lambda item: (-item[0], item[1]["via"] or "", item[1]["since"]))
        best_age, best_info = candidates[0]
        return {**best_info, "age_hours": round(best_age, 2)}

    rows: list[dict[str, Any]] = []
    for nid in ordered_lids:
        if not is_live(nid):
            continue
        waiters = waiters_of.get(nid, [])
        if len(waiters) < 2:
            continue
        best = oldest_non_code_wait(nid)
        if not best:
            continue
        rows.append({
            "id": nid,
            "title": by_id[nid]["title"],
            "kind": best["kind"],
            "what": best["what"],
            "since": best["since"],
            "via": best["via"],
            "age_hours": best["age_hours"],
            "waiters": waiters,
        })
    return rows


def compute_stale_wip(
    data: dict[str, Any],
    hours: float,
    now: datetime | None = None,
    run_probes: bool = False,
) -> list[dict[str, Any]]:
    """Q6: Check wip leaves whose last_activity_at (or shell=False probe_cmd) is idle >= `hours`."""
    nodes = data.get("nodes") or []
    by_id = {n["id"]: n for n in nodes}
    meta = get_meta(data)
    probes = meta.get("probes") or {}
    ordered_lids = ordered_leaf_ids(nodes)
    ref_now = now or now_kst()
    stale: list[dict[str, Any]] = []

    for nid in ordered_lids:
        n = by_id[nid]
        if normalize_status(n.get("status") or "open") != "wip":
            continue
        ts_str = str(n.get("last_activity_at") or "").strip()
        probe_spec = n.get("probe_cmd") if n.get("probe_cmd") is not None else probes.get(n.get("owner") or "")
        probe_error = None

        if run_probes and probe_spec:
            try:
                argv = probe_spec if isinstance(probe_spec, list) else shlex.split(str(probe_spec))
                if not argv:
                    probe_error = "empty probe_cmd"
                else:
                    proc = subprocess.run(argv, shell=False, capture_output=True, text=True, timeout=15)
                    if proc.returncode == 0 and proc.stdout.strip():
                        ts_str = proc.stdout.strip().splitlines()[-1].strip()
                    elif proc.returncode == 0:
                        probe_error = "empty probe output"
                    else:
                        probe_error = f"rc={proc.returncode} {proc.stderr.strip()[:120]}"
            except Exception as exc:
                probe_error = str(exc)

        if not ts_str:
            hist = n.get("history") or []
            if hist and isinstance(hist[-1], dict) and hist[-1].get("at"):
                ts_str = str(hist[-1]["at"])
            else:
                stale.append({
                    "id": nid,
                    "owner": n.get("owner") or "-",
                    "age_hours": None,
                    "last_activity_at": None,
                    "probe_error": probe_error or "no_activity_timestamp",
                })
                continue
        try:
            dt = parse_timestamp(ts_str)
            age_h = round((ref_now - dt).total_seconds() / 3600.0, 2)
        except ValueError as exc:
            stale.append({
                "id": nid,
                "owner": n.get("owner") or "-",
                "age_hours": None,
                "last_activity_at": ts_str,
                "probe_error": str(exc),
            })
            continue
        if age_h >= hours or probe_error:
            stale.append({
                "id": nid,
                "owner": n.get("owner") or "-",
                "age_hours": age_h,
                "last_activity_at": ts_str,
                "probe_error": probe_error,
            })
    return stale


def analyze_wbs(
    data: dict[str, Any],
    now: datetime | None = None,
    warn_hours: float = 12.0,
    stale_hours: float | None = None,
) -> dict[str, Any]:
    """Deterministic analytical snapshot powering `status`, `WBS.md`, and `WBS.html`."""
    nodes = data.get("nodes") or []
    by_id = {n["id"]: n for n in nodes}
    pmap = compute_parent_map(nodes)
    t_nodes = tree_order(nodes, pmap)
    ordered_lids = ordered_leaf_ids(nodes)
    lids_set = set(ordered_lids)
    order = _topo_order(nodes, ordered_lids)

    adj: dict[str, list[str]] = defaultdict(list)
    for nid in order:
        for e in normalize_edges(by_id[nid]):
            if e["id"] in lids_set:
                adj[e["id"]].append(nid)

    wave_of: dict[str, int] = {}
    for nid in order:
        deps = [e["id"] for e in normalize_edges(by_id[nid]) if e["id"] in lids_set]
        wave_of[nid] = 0 if not deps else 1 + max(wave_of[d] for d in deps)

    counts: dict[str, int] = {s: 0 for s in VALID_STATUSES}
    for nid in order:
        st = normalize_status(by_id[nid].get("status") or "open")
        counts[st] = counts.get(st, 0) + 1
    active_total = len(order) - counts["cancelled"]
    pct = round((counts["done"] / active_total * 100.0), 1) if active_total else 0.0

    children_of: dict[str, list[str]] = defaultdict(list)
    for n in t_nodes:
        p = pmap.get(n["id"])
        if p is not None:
            children_of[p].append(n["id"])

    def desc_leaves(nid: str) -> list[str]:
        if nid in lids_set:
            return [nid]
        out: list[str] = []
        for ch in children_of.get(nid, []):
            out.extend(desc_leaves(ch))
        return out

    group_rollup: dict[str, dict[str, int]] = {}
    for n in t_nodes:
        nid = n["id"]
        if nid not in lids_set:
            dl = desc_leaves(nid)
            active_dl = [x for x in dl if normalize_status(by_id[x].get("status") or "open") != "cancelled"]
            done_dl = [x for x in active_dl if normalize_status(by_id[x].get("status") or "open") == "done"]
            wip_dl = [x for x in active_dl if normalize_status(by_id[x].get("status") or "open") == "wip"]
            group_rollup[nid] = {"done": len(done_dl), "total": len(active_dl), "wip": len(wip_dl)}

    ready_info = compute_ready(data)
    clashes = compute_clashes(data)
    all_stars = compute_star_waits(data, now=now, transitive=True)
    warn_stars = [s for s in all_stars if s["age_hours"] >= warn_hours]
    stale_wip = compute_stale_wip(data, hours=stale_hours, now=now) if stale_hours is not None else []

    # Deterministic remaining critical path
    rem_len: dict[str, int] = {}
    rem_next: dict[str, str | None] = {}
    for nid in reversed(order):
        st = normalize_status(by_id[nid].get("status") or "open")
        weight = 0 if st in FINISHED_STATUSES else 1
        best_child = None
        best_len = 0
        for ch in adj[nid]:
            if normalize_status(by_id[ch].get("status") or "open") == "cancelled":
                continue
            if rem_len.get(ch, 0) > best_len:
                best_len = rem_len[ch]
                best_child = ch
        rem_len[nid] = weight + best_len if (weight or best_len) else 0
        rem_next[nid] = best_child

    critical_path: list[str] = []
    if any(v > 0 for v in rem_len.values()):
        start = max(order, key=lambda x: (rem_len[x], -wave_of[x], -order.index(x)))
        cur: str | None = start
        while cur is not None:
            if normalize_status(by_id[cur].get("status") or "open") not in FINISHED_STATUSES:
                critical_path.append(cur)
            cur = rem_next[cur]

    def downstream(root_id: str) -> list[str]:
        seen: set[str] = set()
        q = deque(adj[root_id])
        out: list[str] = []
        while q:
            u = q.popleft()
            if u in seen or normalize_status(by_id[u].get("status") or "open") == "cancelled":
                continue
            seen.add(u)
            out.append(u)
            for v in adj[u]:
                q.append(v)
        return out

    troubled = [
        {"id": nid, "status": normalize_status(by_id[nid].get("status")), "downstream": downstream(nid)}
        for nid in order
        if normalize_status(by_id[nid].get("status") or "open") in ("blocked", "failed")
    ]

    bundles: dict[str, list[str]] = defaultdict(list)
    for nid in order:
        bg = str(by_id[nid].get("bundle_group") or "").strip()
        if bg:
            bundles[bg].append(nid)

    waves: dict[int, list[str]] = defaultdict(list)
    for nid in order:
        waves[wave_of[nid]].append(nid)

    meta = get_meta(data)
    q_active = {
        "Q1_hierarchy": bool(group_rollup),
        "Q2_dag": any(normalize_edges(by_id[nid]) for nid in order),
        "Q3_areas": any(parse_areas(by_id[nid].get("area")) for nid in order),
        "Q3_resources": bool(meta.get("exclusive_resources")) or any(
            by_id[nid].get("exclusive_resources") for nid in order
        ),
        "Q4_star_waits": any(by_id[nid].get("waits_on") for nid in order),
        "Q5_trust": bool(meta.get("strict_evidence")) or any(
            by_id[nid].get("evidence") or by_id[nid].get("kind") == "gate" or by_id[nid].get("cross_verify")
            for nid in order
        ),
        "Q6_liveness": bool(meta.get("probes")) or any(
            by_id[nid].get("last_activity_at") or by_id[nid].get("probe_cmd")
            for nid in order
        ),
    }

    return {
        "leaf_ids": ordered_lids,
        "order": order,
        "wave_of": wave_of,
        "waves": dict(sorted(waves.items())),
        "counts": counts,
        "active_total": active_total,
        "progress_pct": pct,
        "group_rollup": group_rollup,
        "wip": [nid for nid in order if normalize_status(by_id[nid].get("status") or "open") == "wip"],
        "waiting_gate": [nid for nid in order if normalize_status(by_id[nid].get("status") or "open") == "waiting_gate"],
        "ready_tasks": ready_info["ready_tasks"],
        "ready_gates": ready_info["ready_gates"],
        "pipelined_ready": ready_info["pipelined_ready"],
        "ready_waiting_resource": ready_info["waiting_resource"],
        "ready_mutual_conflicts": ready_info["mutual_conflicts"],
        "held_resources": ready_info["held_resources"],
        "held_workspaces": ready_info["held_workspaces"],
        "clashes": clashes,
        "star_waits": all_stars,
        "star_wait_warnings": warn_stars,
        "warn_hours": warn_hours,
        "stale_wip": stale_wip,
        "critical_path": critical_path,
        "troubled": troubled,
        "bundles": dict(sorted(bundles.items())),
        "active_questions": q_active,
    }


def format_status_text(data: dict[str, Any], info: dict[str, Any]) -> str:
    meta = get_meta(data)
    by_id = {n["id"]: n for n in data.get("nodes") or []}
    c = info["counts"]
    lines = [
        f"WBS: {meta.get('title')}",
        f"진척률(잎 기준): {c['done']}/{info['active_total']} ({info['progress_pct']}%) | "
        f"wip={c['wip']} open={c['open']}(ready={len(info['ready_tasks'])}) "
        f"waiting_gate={c['waiting_gate']} blocked={c['blocked']} failed={c['failed']} cancelled={c['cancelled']}",
    ]
    baseline = meta.get("baseline") or {}
    if baseline.get("branch") or baseline.get("commit"):
        lines.append(f"공통 기준선: branch={baseline.get('branch') or '-'} commit={baseline.get('commit') or '-'}")

    if info["waiting_gate"] or info["ready_gates"]:
        lines.append("\n[HOTL 승인/결정 게이트]")
        for nid in info["waiting_gate"]:
            lines.append(f"  - {nid} [waiting_gate]: {by_id[nid]['title']}")
        for nid in info["ready_gates"]:
            lines.append(f"  - {nid} [ready_gate]: {by_id[nid]['title']} (선행 충족, 상정 가능)")

    if info["star_wait_warnings"]:
        lines.append(f"\n[별 모양 대기 경보 (star-wait >= {info['warn_hours']:g}h)]")
        for s in info["star_wait_warnings"]:
            via = f" via {s['via']}" if s.get("via") else ""
            lines.append(
                f"  - {s['id']} ({s['age_hours']:.1f}h{via}): 대기자 {len(s['waiters'])}개({', '.join(s['waiters'])}) "
                f"| waits_on {s['kind']}: {s['what']}"
            )

    if info["wip"]:
        lines.append("\n[진행 중 (wip)]")
        for nid in info["wip"]:
            n = by_id[nid]
            extras = [
                f"owner={n['owner']}" if n.get("owner") else "",
                f"area={n['area']}" if n.get("area") else "",
                f"ws={n['workspace']}" if n.get("workspace") else "",
                f"res={','.join(n['exclusive_resources'])}" if n.get("exclusive_resources") else "",
            ]
            ext_str = " | ".join(x for x in extras if x)
            lines.append(f"  - {nid}: {n['title']}" + (f" | {ext_str}" if ext_str else ""))

    lines.append("\n[즉시 실행 가능 (ready)]")
    if info["ready_tasks"]:
        for nid in info["ready_tasks"]:
            n = by_id[nid]
            pipe = info["pipelined_ready"].get(nid)
            pipe_str = f" [겹침착수:{', '.join(pipe)}]" if pipe else ""
            extras = [
                f"area={n['area']}" if n.get("area") else "",
                f"res={','.join(n['exclusive_resources'])}" if n.get("exclusive_resources") else "",
            ]
            ext_str = " | ".join(x for x in extras if x)
            lines.append(f"  - {nid} ({n.get('kind', 'task')}): {n['title']}{pipe_str}" + (f" | {ext_str}" if ext_str else ""))
    else:
        lines.append("  - 없음")

    if info["ready_waiting_resource"]:
        lines.append("\n[배타 자원 점유 대기로 보류 중인 노드]")
        for item in info["ready_waiting_resource"]:
            lines.append(f"  - {item['id']}: {', '.join(item['conflicts'])}")

    if info["ready_mutual_conflicts"]:
        lines.append("  [배타 자원 동시 착수 주의]")
        for item in info["ready_mutual_conflicts"]:
            lines.append(f"    * {item['resource']}: {', '.join(item['nodes'])}")

    if info["clashes"]:
        lines.append(f"\n[코드 영역 겹침 경고 ({len(info['clashes'])}쌍)]")
        for cl in info["clashes"][:15]:
            lines.append(f"  - CLASH {cl['a']} <-> {cl['b']} area={','.join(cl['areas'])}")
        if len(info["clashes"]) > 15:
            lines.append(f"  ... 외 {len(info['clashes']) - 15}쌍 (`clash` 명령으로 전체 조회)")

    if info["troubled"]:
        lines.append("\n[차단/실패 노드 및 하위 영향 범위]")
        for item in info["troubled"]:
            ds = ", ".join(item["downstream"]) if item["downstream"] else "없음"
            lines.append(f"  - {item['id']} [{item['status']}]: 하위 영향 -> {ds}")

    if info["stale_wip"]:
        lines.append("\n[활동 정체 의심 (STALE-WIP)]")
        for st in info["stale_wip"]:
            lines.append(f"  - {st['id']} (owner={st['owner']}): age={st['age_hours']}h err={st['probe_error'] or '-'}")

    if info["critical_path"]:
        lines.append(f"\n[잔여 크리티컬 패스 ({len(info['critical_path'])}단계)]")
        lines.append("  " + " -> ".join(info["critical_path"]))

    return "\n".join(lines)


def import_pg_cuvs_toml(toml_path: Path) -> dict[str, Any]:
    """Import a `WBS.toml` (pg_cuvs / wbs-dag-hotl format) into canonical v2 wbs.json."""
    try:
        import tomllib
    except ImportError as exc:
        raise RuntimeError("TOML 임포트에는 Python 3.11+ (tomllib)가 필요합니다.") from exc

    raw = tomllib.loads(toml_path.read_text(encoding="utf-8"))
    raw_meta = raw.get("meta") or {}
    qmeta = raw.get("queue_meta") or {}
    meta: dict[str, Any] = {
        "title": raw_meta.get("title") or toml_path.stem,
        "as_of": raw_meta.get("as_of") or now_iso(),
        "created_at": now_iso(),
        "updated_at": now_iso(),
        "strict_evidence": False,
        "source_toml": str(toml_path),
    }
    for k in ("axis", "unknowns", "phases", "slots"):
        if raw_meta.get(k):
            meta[k] = raw_meta[k]
    if qmeta.get("areas"):
        meta["areas"] = qmeta["areas"]
    # Keep project records the generic schema does not model, so a migration loses nothing.
    queue_extra = {k: v for k, v in qmeta.items() if k != "areas"}
    if queue_extra:
        meta["queue_meta"] = queue_extra
    for src_k, dst_k in (("merge", "merges"), ("user_decision", "user_decisions")):
        if raw.get(src_k):
            meta[dst_k] = raw[src_k]
    for k, v in raw_meta.items():
        if k not in meta and k not in ("title", "as_of"):
            meta.setdefault("extra", {})[k] = v
    for k, v in raw.items():
        if k not in ("meta", "queue_meta", "item", "merge", "user_decision"):
            meta.setdefault("extra", {})[k] = v

    raw_items = raw.get("item") or []
    codes = [it["code"] for it in raw_items if it.get("code")]
    parent_codes = {c.rsplit(".", 1)[0] for c in codes if "." in c}

    nodes: list[dict[str, Any]] = []
    for it in raw_items:
        code = str(it.get("code") or "").strip()
        is_group = (code in parent_codes) or (not it.get("status"))
        node: dict[str, Any] = {"id": code, "title": str(it.get("title") or "").strip()}
        if is_group:
            node["kind"] = "group"
            if it.get("owner"):
                node["owner"] = str(it["owner"]).strip()
            if it.get("note"):
                node["notes"] = str(it["note"]).strip()
            if it.get("phase"):
                node["phase"] = list(it["phase"])
            _carry_unmapped(it, node)
            nodes.append(node)
            continue

        st = normalize_status(it.get("status")) or "open"
        node["kind"] = "gate" if st == "waiting_gate" else "task"
        node["status"] = st
        if it.get("after"):
            node["after"] = list(it["after"])
        for src_k, dst_k in (
            ("owner", "owner"), ("area", "area"), ("server", "server"), ("pr", "pr"),
            ("risk", "risk"), ("risk_level", "risk_level"), ("artifact", "artifact"),
        ):
            if it.get(src_k):
                node[dst_k] = str(it[src_k]).strip()
        if it.get("queue") is not None and str(it["queue"]).strip():
            node["queue"] = str(it["queue"]).strip()
        if it.get("phase"):
            node["phase"] = list(it["phase"])
        if it.get("slot"):
            node["slot"] = list(it["slot"])
        ev_raw = it.get("evidence")
        if isinstance(ev_raw, str) and ev_raw.strip():
            node["evidence"] = [ev_raw.strip()]
        elif isinstance(ev_raw, list) and ev_raw:
            node["evidence"] = [str(x).strip() for x in ev_raw if str(x).strip()]
        if it.get("note"):
            node["notes"] = str(it["note"]).strip()
        if it.get("waits_on"):
            node["waits_on"] = dict(it["waits_on"])
        if str(it.get("status") or "").strip().lower() == "hold":
            # "hold" is a deliberate user hold, not an external block; keep that intent.
            node["hold"] = True
        _carry_unmapped(it, node)
        nodes.append(node)
    return {"version": 2, "meta": meta, "nodes": nodes}


_TOML_MAPPED = {
    "code", "title", "status", "after", "owner", "area", "server", "pr", "risk", "risk_level",
    "artifact", "queue", "phase", "slot", "evidence", "note", "waits_on",
}


def _carry_unmapped(it: dict[str, Any], node: dict[str, Any]) -> None:
    """Keep item fields the v2 schema does not name (e.g. pg_cuvs `backlog` ids)."""
    if it.get("backlog"):
        b = it["backlog"]
        node["refs"] = [str(x) for x in (b if isinstance(b, list) else [b])]
    rest = {k: v for k, v in it.items() if k not in _TOML_MAPPED and k != "backlog"}
    if rest:
        node["extra"] = rest


def _render_outputs(src: Path, data: dict[str, Any], md_out: str | None, html_out: str | None, warn_hours: float = 12.0) -> None:
    if not md_out and not html_out:
        return
    script_dir = Path(__file__).resolve().parent
    if str(script_dir) not in sys.path:
        sys.path.insert(0, str(script_dir))
    import render_views

    info = analyze_wbs(data, warn_hours=warn_hours)
    if md_out:
        p = Path(md_out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(render_views.render_markdown(data, info), encoding="utf-8")
    if html_out:
        p = Path(html_out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(render_views.render_html(data, info, source_label=src.name), encoding="utf-8")


# --- CLI Subcommands ---

def cmd_init(args: argparse.Namespace) -> int:
    path = Path(args.file)
    if path.exists() and not args.force:
        print(f"오류: 이미 파일이 존재합니다: {path} (--force로 덮어쓰기)", file=sys.stderr)
        return 2
    ts = now_iso()
    meta: dict[str, Any] = {
        "title": args.title,
        "created_at": ts,
        "updated_at": ts,
    }
    if args.goal:
        meta["goal"] = args.goal
    if args.strict_evidence:
        meta["strict_evidence"] = True
    if args.baseline_branch or args.baseline_commit or args.baseline_notes:
        meta["baseline"] = {
            "branch": args.baseline_branch or "",
            "commit": args.baseline_commit or "",
            "notes": args.baseline_notes or "",
        }
    if args.resource:
        ex_res = {}
        for item in args.resource:
            k, v = item.split(":", 1) if ":" in item else (item, item)
            ex_res[k.strip()] = v.strip()
        meta["exclusive_resources"] = ex_res
    if args.probe:
        probes = {}
        for item in args.probe:
            if "=" in item:
                k, v = item.split("=", 1)
                probes[k.strip()] = v.strip()
        meta["probes"] = probes
    if args.axis:
        meta["axis"] = list(args.axis)
    if args.unknown:
        meta["unknowns"] = list(args.unknown)

    data: dict[str, Any] = {"version": 2, "meta": meta, "nodes": []}
    errs = validate_wbs(data)
    if errs:
        for e in errs:
            print(f"[검증 실패] {e}", file=sys.stderr)
        return 2
    save_wbs_atomic(path, data)
    _render_outputs(path, data, args.render, args.render_html)
    print(f"초기화 완료: {path}")
    return 0


def cmd_meta(args: argparse.Namespace) -> int:
    path = Path(args.file)
    data = load_wbs(path)
    meta = data.setdefault("meta", {})
    if args.title is not None:
        meta["title"] = args.title
    if args.goal is not None:
        meta["goal"] = args.goal
    if args.strict_evidence is not None:
        meta["strict_evidence"] = args.strict_evidence
    if args.baseline_branch is not None or args.baseline_commit is not None or args.baseline_notes is not None:
        bl = meta.setdefault("baseline", {})
        if args.baseline_branch is not None:
            bl["branch"] = args.baseline_branch
        if args.baseline_commit is not None:
            bl["commit"] = args.baseline_commit
        if args.baseline_notes is not None:
            bl["notes"] = args.baseline_notes
    for item in args.add_resource or []:
        k, v = item.split(":", 1) if ":" in item else (item, item)
        meta.setdefault("exclusive_resources", {})[k.strip()] = v.strip()
    for item in args.set_probe or []:
        if "=" in item:
            k, v = item.split("=", 1)
            meta.setdefault("probes", {})[k.strip()] = v.strip()
    if args.add_axis:
        meta.setdefault("axis", []).extend(args.add_axis)
    if args.add_unknown:
        meta.setdefault("unknowns", []).extend(args.add_unknown)
    meta["updated_at"] = now_iso()

    errs = validate_wbs(data)
    if errs:
        for e in errs:
            print(f"[검증 실패] {e}", file=sys.stderr)
        return 2
    save_wbs_atomic(path, data)
    _render_outputs(path, data, args.render, args.render_html)
    print(f"메타 갱신 완료: {path}")
    return 0


def cmd_import_toml(args: argparse.Namespace) -> int:
    src = Path(args.toml_file)
    dst = Path(args.out_json)
    data = import_pg_cuvs_toml(src)
    errs = validate_wbs(data)
    if errs:
        for e in errs:
            print(f"[검증 실패] {e}", file=sys.stderr)
        return 2
    save_wbs_atomic(dst, data)
    _render_outputs(dst, data, args.render, args.render_html)
    print(f"임포트 완료: {src} -> {dst} (노드 {len(data['nodes'])}개)")
    return 0


def cmd_add(args: argparse.Namespace) -> int:
    path = Path(args.file)
    data = load_wbs(path)
    ts = now_iso()

    is_group = args.kind == "group"
    node: dict[str, Any] = {"id": args.id, "title": args.title}
    if args.parent:
        node["parent"] = args.parent
    if is_group:
        node["kind"] = "group"
        if args.owner:
            node["owner"] = args.owner
        if args.note:
            node["notes"] = args.note
    else:
        if args.kind != "task":
            node["kind"] = args.kind
        node["status"] = normalize_status(args.status or "open")
        after_list: list[Any] = []
        for tok in [x.strip() for x in (args.after or "").split(",") if x.strip()]:
            if ":" in tok:
                did, et = tok.split(":", 1)
                after_list.append({"id": did.strip(), "type": et.strip()})
            else:
                after_list.append(tok)
        if after_list:
            node["after"] = after_list
        for field, val in (
            ("owner", args.owner),
            ("area", args.area),
            ("queue", args.queue),
            ("workspace", args.workspace),
            ("workspace_mode", args.workspace_mode),
            ("branch", args.branch),
            ("artifact", args.artifact),
            ("allow_cycle_group", args.allow_cycle_group),
            ("bundle_group", args.bundle_group),
            ("verifier", args.verifier),
            ("acceptance", args.acceptance),
            ("probe_cmd", args.probe_cmd),
            ("notes", args.note),
        ):
            if val:
                node[field] = val
        res = [x.strip() for x in (args.resources or "").split(",") if x.strip()]
        if res:
            node["exclusive_resources"] = res
        if args.cross_verify:
            node["cross_verify"] = True
        if args.dynamic:
            node["added_dynamically"] = True
        node["history"] = [{"at": ts, "status": node["status"], "by": args.by or "orchestrator", "note": args.note or "added"}]

    data.setdefault("nodes", []).append(node)
    data.setdefault("meta", {})["updated_at"] = ts
    errs = validate_wbs(data)
    if errs:
        for e in errs:
            print(f"[검증 실패] {e}", file=sys.stderr)
        return 2
    save_wbs_atomic(path, data)
    _render_outputs(path, data, args.render, args.render_html)
    print(f"노드 추가 완료: {args.id} ({args.title})")
    return 0


def cmd_update(args: argparse.Namespace) -> int:
    path = Path(args.file)
    data = load_wbs(path)
    nodes = data.get("nodes") or []
    target = next((n for n in nodes if n["id"] == args.id), None)
    if target is None:
        print(f"오류: 노드를 찾을 수 없습니다: {args.id}", file=sys.stderr)
        return 2

    if (args.wait_what or args.wait_since) and not args.wait_kind and not args.clear_wait:
        print("오류: --wait-what / --wait-since는 --wait-kind와 함께 지정해야 합니다.", file=sys.stderr)
        return 2

    ts = now_iso()
    if args.title is not None:
        target["title"] = args.title
    if args.kind is not None:
        target["kind"] = args.kind
        if args.kind == "group":
            target.pop("status", None)
            target.pop("history", None)
    if args.parent is not None:
        if args.parent:
            target["parent"] = args.parent
        else:
            target.pop("parent", None)
    if args.status is not None:
        new_st = normalize_status(args.status)
        if new_st:
            target["status"] = new_st
        else:
            target.pop("status", None)
        if new_st in FINISHED_STATUSES and not args.wait_kind:
            target.pop("waits_on", None)
    if args.owner is not None:
        target["owner"] = args.owner
    if args.verifier is not None:
        target["verifier"] = args.verifier
    if args.cross_verify is not None:
        target["cross_verify"] = args.cross_verify
    if args.area is not None:
        target["area"] = args.area
    if args.queue is not None:
        target["queue"] = args.queue
    if args.workspace is not None:
        target["workspace"] = args.workspace
    if args.workspace_mode is not None:
        target["workspace_mode"] = args.workspace_mode
    if args.branch is not None:
        target["branch"] = args.branch
    if args.commit is not None:
        target["commit"] = args.commit
    if args.approved_by is not None:
        target["approved_by"] = args.approved_by
    if args.artifact is not None:
        target["artifact"] = args.artifact
    if args.allow_cycle_group is not None:
        target["allow_cycle_group"] = args.allow_cycle_group
    if args.bundle_group is not None:
        target["bundle_group"] = args.bundle_group
    if args.acceptance is not None:
        target["acceptance"] = args.acceptance
    if args.probe_cmd is not None:
        if args.probe_cmd:
            target["probe_cmd"] = args.probe_cmd
        else:
            target.pop("probe_cmd", None)
    if args.resources is not None:
        target["exclusive_resources"] = [x.strip() for x in args.resources.split(",") if x.strip()]
    if args.after is not None:
        alist: list[Any] = []
        for tok in [x.strip() for x in args.after.split(",") if x.strip()]:
            if ":" in tok:
                did, et = tok.split(":", 1)
                alist.append({"id": did.strip(), "type": et.strip()})
            else:
                alist.append(tok)
        target["after"] = alist
    if args.clear_evidence:
        target["evidence"] = []
    if args.evidence:
        target.setdefault("evidence", []).extend(args.evidence)
    if args.note is not None:
        target["notes"] = args.note

    # Refresh last_activity_at whenever node is currently wip (even on note/evidence updates)
    if args.last_activity_at is not None:
        target["last_activity_at"] = ts if args.last_activity_at == "now" else args.last_activity_at
    elif normalize_status(target.get("status")) == "wip":
        target["last_activity_at"] = ts

    if args.clear_wait:
        target.pop("waits_on", None)
    elif args.wait_kind:
        target["waits_on"] = {
            "kind": args.wait_kind,
            "what": args.wait_what or "",
            "since": args.wait_since or now_kst().strftime("%Y-%m-%d %H:%M"),
        }

    meta = data.setdefault("meta", {})
    if target.get("kind") != "group" and target.get("status"):
        target.setdefault("history", []).append({
            "at": ts,
            "status": target["status"],
            "by": args.by or "orchestrator",
            "note": args.note or f"update->{target['status']}",
        })
    meta["updated_at"] = ts

    errs = validate_wbs(data)
    if errs:
        for e in errs:
            print(f"[검증 실패] {e}", file=sys.stderr)
        return 2
    save_wbs_atomic(path, data)
    _render_outputs(path, data, args.render, args.render_html)
    print(f"갱신 완료: {args.id} -> {target.get('status', 'group')}")
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    data = load_wbs(Path(args.file))
    errs = validate_wbs(data)
    if errs:
        for e in errs:
            print(f"[FAIL] {e}", file=sys.stderr)
        return 2
    info = analyze_wbs(data)
    print(
        f"검증 통과: 잎 {len(info['leaf_ids'])}개(전체 {len(data.get('nodes') or [])}개), "
        f"웨이브 {len(info['waves'])}개, 진척 {info['counts']['done']}/{info['active_total']} ({info['progress_pct']}%)"
    )
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    data = load_wbs(Path(args.file))
    errs = validate_wbs(data)
    if errs:
        for e in errs:
            print(f"[FAIL] {e}", file=sys.stderr)
        return 2
    ref_now = parse_timestamp(args.now) if args.now else None
    info = analyze_wbs(data, now=ref_now, warn_hours=args.warn_hours, stale_hours=args.stale_hours)
    if args.json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
    else:
        print(format_status_text(data, info))
    return 0


def cmd_ready(args: argparse.Namespace) -> int:
    data = load_wbs(Path(args.file))
    errs = validate_wbs(data)
    if errs:
        for e in errs:
            print(f"[FAIL] {e}", file=sys.stderr)
        return 2
    r = compute_ready(data)
    phases = {p.strip() for p in (args.phase or "").split(",") if p.strip()}
    if phases:
        by_id = {n["id"]: n for n in data.get("nodes") or []}

        def in_phase(nid: str) -> bool:
            ph = by_id[nid].get("phase") or []
            return bool(phases & {str(x) for x in (ph if isinstance(ph, list) else [ph])})

        r["ready_tasks"] = [x for x in r["ready_tasks"] if in_phase(x)]
        r["ready_gates"] = [x for x in r["ready_gates"] if in_phase(x)]
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
    else:
        for nid in r["ready_tasks"] + r["ready_gates"]:
            print(nid)
    return 0


def cmd_unblocks(args: argparse.Namespace) -> int:
    data = load_wbs(Path(args.file))
    errs = validate_wbs(data)
    if errs:
        for e in errs:
            print(f"[FAIL] {e}", file=sys.stderr)
        return 2
    if args.id not in {n["id"] for n in data.get("nodes") or []}:
        print(f"오류: 알 수 없는 노드 ID: {args.id}", file=sys.stderr)
        return 2
    res = compute_unblocks(data, args.id)
    if res:
        print("\n".join(res))
    return 0


def cmd_clash(args: argparse.Namespace) -> int:
    data = load_wbs(Path(args.file))
    errs = validate_wbs(data)
    if errs:
        for e in errs:
            print(f"[FAIL] {e}", file=sys.stderr)
        return 2
    cl = compute_clashes(data)
    if args.json:
        print(json.dumps(cl, ensure_ascii=False, indent=2))
    else:
        for item in cl:
            print(f"CLASH {item['a']} {item['b']} area={','.join(item['areas'])}")
    return 0


def cmd_warn(args: argparse.Namespace) -> int:
    data = load_wbs(Path(args.file))
    errs = validate_wbs(data)
    if errs:
        for e in errs:
            print(f"[FAIL] {e}", file=sys.stderr)
        return 2
    ref_now = parse_timestamp(args.now) if args.now else now_kst()
    rows = compute_star_waits(data, now=ref_now, transitive=not args.direct_only)
    hits = [r for r in rows if r["age_hours"] >= args.hours]
    if args.json:
        print(json.dumps(hits, ensure_ascii=False, indent=2))
    else:
        for r in hits:
            via = f" via {r['via']}" if r.get("via") else ""
            print(
                f"STAR-WAIT {r['id']} {r['age_hours']:.1f}h{via}: "
                f"{len(r['waiters'])} waiters ({', '.join(r['waiters'])}); "
                f"waits on {r['kind']}: {r['what']}"
            )
    return 3 if hits else 0


def cmd_stale(args: argparse.Namespace) -> int:
    data = load_wbs(Path(args.file))
    errs = validate_wbs(data)
    if errs:
        for e in errs:
            print(f"[FAIL] {e}", file=sys.stderr)
        return 2
    ref_now = parse_timestamp(args.now) if args.now else now_kst()
    rows = compute_stale_wip(data, hours=args.hours, now=ref_now, run_probes=args.run_probes)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        for r in rows:
            age_s = f"{r['age_hours']:.1f}h" if r["age_hours"] is not None else "unknown"
            err_s = f" err={r['probe_error']}" if r["probe_error"] else ""
            print(f"STALE-WIP {r['id']} owner={r['owner']} idle={age_s} last={r['last_activity_at'] or '-'}{err_s}")
    return 4 if rows else 0


def cmd_render(args: argparse.Namespace) -> int:
    src = Path(args.file)
    data = load_wbs(src)
    errs = validate_wbs(data)
    if errs:
        for e in errs:
            print(f"[FAIL] {e}", file=sys.stderr)
        return 2
    default_md = src.parent / "WBS.md" if src.name.lower() == "wbs.json" else src.with_suffix(".md")
    default_html = src.parent / "WBS.html" if src.name.lower() == "wbs.json" else src.with_suffix(".html")
    md_out = None if args.html_only else (args.md or str(default_md))
    html_out = None if args.md_only else (args.html or str(default_html))
    _render_outputs(src, data, md_out, html_out, warn_hours=args.warn_hours)
    written = [x for x in (md_out, html_out) if x]
    print("렌더 완료: " + ", ".join(written))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Unified harness-neutral DAG + WBS manager CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="새 wbs.json(v2) 초기화")
    p_init.add_argument("file")
    p_init.add_argument("--title", required=True)
    p_init.add_argument("--goal", default="")
    p_init.add_argument("--baseline-branch", default="")
    p_init.add_argument("--baseline-commit", default="")
    p_init.add_argument("--baseline-notes", default="")
    p_init.add_argument("--resource", action="append", help="배타자원ID:설명")
    p_init.add_argument("--probe", action="append", help="담당자=활동시각조회명령(shell=False)")
    p_init.add_argument("--axis", action="append")
    p_init.add_argument("--unknown", action="append")
    p_init.add_argument("--strict-evidence", action="store_true")
    p_init.add_argument("--render", default=None)
    p_init.add_argument("--render-html", default=None)
    p_init.add_argument("--force", action="store_true")
    p_init.set_defaults(func=cmd_init)

    p_meta = sub.add_parser("meta", help="최상위 meta(baseline·자원·probes·axis·unknowns) 갱신")
    p_meta.add_argument("file")
    p_meta.add_argument("--title", default=None)
    p_meta.add_argument("--goal", default=None)
    p_meta.add_argument("--strict-evidence", action=argparse.BooleanOptionalAction, default=None)
    p_meta.add_argument("--baseline-branch", default=None)
    p_meta.add_argument("--baseline-commit", default=None)
    p_meta.add_argument("--baseline-notes", default=None)
    p_meta.add_argument("--add-resource", action="append")
    p_meta.add_argument("--set-probe", action="append")
    p_meta.add_argument("--add-axis", action="append")
    p_meta.add_argument("--add-unknown", action="append")
    p_meta.add_argument("--render", default=None)
    p_meta.add_argument("--render-html", default=None)
    p_meta.set_defaults(func=cmd_meta)

    p_imp = sub.add_parser("import-toml", help="WBS.toml(pg_cuvs 형식)을 v2 wbs.json으로 변환")
    p_imp.add_argument("toml_file")
    p_imp.add_argument("out_json")
    p_imp.add_argument("--render", default=None)
    p_imp.add_argument("--render-html", default=None)
    p_imp.set_defaults(func=cmd_import_toml)

    p_add = sub.add_parser("add", help="그룹·작업·병합·검증·게이트 노드 추가")
    p_add.add_argument("file")
    p_add.add_argument("--id", required=True)
    p_add.add_argument("--title", required=True)
    p_add.add_argument("--parent", default="")
    p_add.add_argument("--kind", choices=VALID_KINDS, default="task")
    p_add.add_argument("--status", default="open")
    p_add.add_argument("--after", default="", help="쉼표 구분 선행 ID (종류: ID:builds-on)")
    p_add.add_argument("--owner", default="")
    p_add.add_argument("--area", default="")
    p_add.add_argument("--queue", default="")
    p_add.add_argument("--workspace", default="")
    p_add.add_argument("--workspace-mode", choices=["", "read-only", "write"], default="")
    p_add.add_argument("--branch", default="")
    p_add.add_argument("--resources", default="")
    p_add.add_argument("--artifact", default="")
    p_add.add_argument("--allow-cycle-group", default="")
    p_add.add_argument("--bundle-group", default="")
    p_add.add_argument("--cross-verify", action="store_true")
    p_add.add_argument("--verifier", default="")
    p_add.add_argument("--acceptance", default="")
    p_add.add_argument("--probe-cmd", default="")
    p_add.add_argument("--dynamic", action="store_true")
    p_add.add_argument("--by", default="orchestrator")
    p_add.add_argument("--note", default="")
    p_add.add_argument("--render", default=None)
    p_add.add_argument("--render-html", default=None)
    p_add.set_defaults(func=cmd_add)

    p_upd = sub.add_parser("update", help="노드 상태·대기·활동시각·증거·승인 원자 갱신")
    p_upd.add_argument("file")
    p_upd.add_argument("--id", required=True)
    p_upd.add_argument("--title", default=None)
    p_upd.add_argument("--kind", choices=VALID_KINDS, default=None)
    p_upd.add_argument("--parent", default=None)
    p_upd.add_argument("--status", default=None)
    p_upd.add_argument("--owner", default=None)
    p_upd.add_argument("--verifier", default=None)
    p_upd.add_argument("--cross-verify", action=argparse.BooleanOptionalAction, default=None)
    p_upd.add_argument("--area", default=None)
    p_upd.add_argument("--queue", default=None)
    p_upd.add_argument("--workspace", default=None)
    p_upd.add_argument("--workspace-mode", choices=["", "read-only", "write"], default=None)
    p_upd.add_argument("--branch", default=None)
    p_upd.add_argument("--commit", default=None)
    p_upd.add_argument("--approved-by", default=None)
    p_upd.add_argument("--artifact", default=None)
    p_upd.add_argument("--allow-cycle-group", default=None)
    p_upd.add_argument("--bundle-group", default=None)
    p_upd.add_argument("--acceptance", default=None)
    p_upd.add_argument("--probe-cmd", default=None)
    p_upd.add_argument("--resources", default=None)
    p_upd.add_argument("--after", default=None)
    p_upd.add_argument("--clear-evidence", action="store_true")
    p_upd.add_argument("--evidence", action="append")
    p_upd.add_argument("--wait-kind", choices=VALID_WAIT_KINDS, default=None)
    p_upd.add_argument("--wait-what", default=None)
    p_upd.add_argument("--wait-since", default=None)
    p_upd.add_argument("--clear-wait", action="store_true")
    p_upd.add_argument("--last-activity-at", default=None)
    p_upd.add_argument("--by", default="orchestrator")
    p_upd.add_argument("--note", default=None)
    p_upd.add_argument("--render", default=None)
    p_upd.add_argument("--render-html", default=None)
    p_upd.set_defaults(func=cmd_update)

    p_val = sub.add_parser("validate", help="전 불변식 검사 (오류 시 exit 2)")
    p_val.add_argument("file")
    p_val.set_defaults(func=cmd_validate)

    p_st = sub.add_parser("status", help="실시간 HOTL 대시보드 출력")
    p_st.add_argument("file")
    p_st.add_argument("--json", action="store_true")
    p_st.add_argument("--now", default=None)
    p_st.add_argument("--warn-hours", type=float, default=12.0)
    p_st.add_argument("--stale-hours", type=float, default=None)
    p_st.set_defaults(func=cmd_status)

    p_rd = sub.add_parser("ready", help="즉시 실행 가능한 잎 노드 출력")
    p_rd.add_argument("file")
    p_rd.add_argument("--json", action="store_true")
    p_rd.add_argument("--phase", help="쉼표로 구분한 단계(phase) 값. 해당 단계 노드만 출력 (예: S 또는 S,M1)")
    p_rd.set_defaults(func=cmd_ready)

    p_ub = sub.add_parser("unblocks", help="지정 노드 완료 시 풀리는(또는 방금 풀린) 노드 출력")
    p_ub.add_argument("file")
    p_ub.add_argument("--id", required=True)
    p_ub.set_defaults(func=cmd_unblocks)

    p_cl = sub.add_parser("clash", help="영역 겹침 열린 노드 쌍 출력")
    p_cl.add_argument("file")
    p_cl.add_argument("--json", action="store_true")
    p_cl.set_defaults(func=cmd_clash)

    p_wn = sub.add_parser("warn", help="별 모양 대기(star-wait) 경보 검사 (검출 시 exit 3)")
    p_wn.add_argument("file")
    p_wn.add_argument("--hours", type=float, default=12.0)
    p_wn.add_argument("--now", default=None)
    p_wn.add_argument("--direct-only", action="store_true")
    p_wn.add_argument("--json", action="store_true")
    p_wn.set_defaults(func=cmd_warn)

    p_sl = sub.add_parser("stale", help="활동 정체(STALE-WIP) 검사 (검출 시 exit 4)")
    p_sl.add_argument("file")
    p_sl.add_argument("--hours", type=float, default=2.0)
    p_sl.add_argument("--now", default=None)
    p_sl.add_argument("--run-probes", action="store_true")
    p_sl.add_argument("--json", action="store_true")
    p_sl.set_defaults(func=cmd_stale)

    p_ren = sub.add_parser("render", help="wbs.json에서 WBS.md + WBS.html 생성")
    p_ren.add_argument("file")
    p_ren.add_argument("--md", default=None)
    p_ren.add_argument("--html", default=None)
    p_ren.add_argument("--md-only", action="store_true")
    p_ren.add_argument("--html-only", action="store_true")
    p_ren.add_argument("--warn-hours", type=float, default=12.0)
    p_ren.set_defaults(func=cmd_render)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    # Rendering imports a sibling module from the checked plugin payload.
    sys.dont_write_bytecode = True
    raise SystemExit(main())
