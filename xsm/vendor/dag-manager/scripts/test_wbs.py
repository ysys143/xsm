#!/usr/bin/env python3
"""Comprehensive unit, mutation, determinism, and regression tests for dag-manager v2."""

from __future__ import annotations

import copy
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import wbs
import render_views


def make_base() -> dict:
    return {
        "version": 2,
        "meta": {
            "title": "통합 테스트 WBS",
            "goal": "모든 6대 질문 검사 검증",
            "created_at": "2026-12-03T10:00:00+09:00",
            "updated_at": "2026-12-03T10:00:00+09:00",
            "strict_evidence": False,
            "baseline": {"branch": "exp/base", "commit": "60e3e50", "notes": "기준선"},
            "exclusive_resources": {"local-pg": "로컬 PG16", "prod": "운영 클러스터"},
            "probes": {},
        },
        "nodes": [
            {"id": "1", "title": "단기 줄기", "kind": "group"},
            {
                "id": "1.1",
                "title": "공유 리팩터링",
                "kind": "task",
                "owner": "w1",
                "status": "wip",
                "area": "CORE",
                "workspace": "wt/1.1",
                "workspace_mode": "write",
                "last_activity_at": "2026-12-03T10:00:00+09:00",
                "history": [{"at": "2026-12-03T10:00:00+09:00", "status": "wip", "by": "o", "note": "start"}],
            },
            {
                "id": "1.2",
                "title": "기능 A",
                "kind": "task",
                "owner": "w2",
                "status": "open",
                "area": "A",
                "after": ["1.1"],
                "exclusive_resources": ["local-pg"],
                "history": [{"at": "2026-12-03T10:00:00+09:00", "status": "open", "by": "o", "note": "init"}],
            },
            {
                "id": "1.3",
                "title": "기능 B",
                "kind": "task",
                "owner": "w3",
                "status": "open",
                "area": "B",
                "after": ["1.1"],
                "exclusive_resources": ["local-pg"],
                "history": [{"at": "2026-12-03T10:00:00+09:00", "status": "open", "by": "o", "note": "init"}],
            },
            {
                "id": "1.4",
                "title": "문서 및 영역 A 보강",
                "kind": "task",
                "owner": "w4",
                "status": "open",
                "area": "A",
                "after": [],
                "history": [{"at": "2026-12-03T10:00:00+09:00", "status": "open", "by": "o", "note": "init"}],
            },
            {
                "id": "1.5",
                "title": "완료 항목",
                "kind": "verify",
                "owner": "w1",
                "cross_verify": True,
                "verifier": "w2",
                "status": "done",
                "evidence": ["pytest 10/10 PASS"],
                "history": [{"at": "2026-12-03T10:00:00+09:00", "status": "done", "by": "o", "note": "done"}],
            },
        ],
    }


class UnifiedDagManagerTest(unittest.TestCase):
    # --- Q1 & Q2: Hierarchy, ready, unblocks (before & after done), clash ---
    def test_base_valid_ready_unblocks_before_and_after_done_and_clash(self) -> None:
        d = make_base()
        self.assertEqual(wbs.validate_wbs(d), [])
        r = wbs.compute_ready(d)
        self.assertEqual(r["ready_tasks"], ["1.4"])
        self.assertNotIn("1.2", r["ready_tasks"])

        # F1: unblocks works BOTH before marking 1.1 done AND right after marking 1.1 done
        self.assertEqual(wbs.compute_unblocks(d, "1.1"), ["1.2", "1.3"])
        d_after = copy.deepcopy(d)
        d_after["nodes"][1]["status"] = "done"
        d_after["nodes"][1]["history"].append({"at": "2026-12-03T10:30:00+09:00", "status": "done", "by": "o", "note": "done"})
        self.assertEqual(wbs.compute_unblocks(d_after, "1.1"), ["1.2", "1.3"])

        cl = wbs.compute_clashes(d)
        self.assertEqual(cl, [{"a": "1.2", "b": "1.4", "areas": ["A"]}])

        # Ordering 1.4 after 1.2 eliminates clash
        d2 = copy.deepcopy(d)
        n14 = next(x for x in d2["nodes"] if x["id"] == "1.4")
        n14["after"] = ["1.2"]
        self.assertEqual(wbs.compute_clashes(d2), [])

    def test_mutation_orphan_parent_dup_missing_bad_status_and_group_rules(self) -> None:
        d = make_base()
        d["nodes"].append({"id": "7.1", "title": "고아", "status": "open"})
        errs = wbs.validate_wbs(d)
        self.assertTrue(any("부모 코드 '7'" in e for e in errs), errs)

        d2 = make_base()
        d2["nodes"].append({"id": "1.4", "title": "중복", "status": "open"})
        self.assertTrue(any("중복 노드 id: 1.4" in e for e in wbs.validate_wbs(d2)))

        d3 = make_base()
        d3["nodes"][2]["after"] = ["9.9"]
        self.assertTrue(any("존재하지 않는 선결조건 after='9.9'" in e for e in wbs.validate_wbs(d3)))

        d4 = make_base()
        d4["nodes"][2]["status"] = "maybe"
        self.assertTrue(any("잘못된 status='maybe'" in e for e in wbs.validate_wbs(d4)))

        # F5: Group nodes cannot carry status, have after edges, or be after targets
        d5 = make_base()
        d5["nodes"][0]["status"] = "done"
        self.assertTrue(any("그룹 노드에 status=" in e for e in wbs.validate_wbs(d5)))

        d6 = make_base()
        d6["nodes"][0]["after"] = ["1.5"]
        self.assertTrue(any("그룹 노드는 after 선행 간선을 가질 수 없습니다" in e for e in wbs.validate_wbs(d6)))

        d7 = make_base()
        d7["nodes"][4]["after"] = ["1"]
        self.assertTrue(any("after 대상 '1'은 그룹 노드입니다" in e for e in wbs.validate_wbs(d7)))

    # --- Q2: Typed edges (builds-on upstream transitions, merge-gate, design-needs) ---
    def test_typed_edges_start_vs_finish_and_upstream_blocked(self) -> None:
        d = make_base()
        n12 = next(x for x in d["nodes"] if x["id"] == "1.2")
        n12["after"] = [{"id": "1.1", "type": "builds-on"}]
        r = wbs.compute_ready(d)
        self.assertIn("1.2", r["ready_tasks"])
        self.assertIn("1.2", r["pipelined_ready"])

        # Setting 1.2 to wip is VALID while 1.1 is wip
        n12["status"] = "wip"
        n12["history"].append({"at": "2026-12-03T10:05:00+09:00", "status": "wip", "by": "o", "note": "pipelined"})
        self.assertEqual(wbs.validate_wbs(d), [])

        # F2: If builds-on upstream 1.1 moves to waiting_gate / blocked / failed,
        # already-wip downstream 1.2 must NOT deadlock validate_wbs!
        for up_st in ("waiting_gate", "blocked", "failed"):
            d_up = copy.deepcopy(d)
            d_up["nodes"][1]["status"] = up_st
            d_up["nodes"][1]["history"].append({"at": "2026-12-03T10:06:00+09:00", "status": up_st, "by": "o", "note": up_st})
            self.assertEqual(wbs.validate_wbs(d_up), [], f"builds-on upstream {up_st} deadlocked wip child")

        # However, an OPEN builds-on child must NOT become ready while upstream is blocked/failed
        d_blk = make_base()
        d_blk["nodes"][1]["status"] = "blocked"
        d_blk["nodes"][1]["history"].append({"at": "2026-12-03T10:06:00+09:00", "status": "blocked", "by": "o", "note": "blk"})
        d_blk["nodes"][2]["after"] = [{"id": "1.1", "type": "builds-on"}]
        self.assertNotIn("1.2", wbs.compute_ready(d_blk)["ready_tasks"])

        # Setting 1.2 to done while 1.1 is still wip MUST FAIL
        d_bad = copy.deepcopy(d)
        b12 = next(x for x in d_bad["nodes"] if x["id"] == "1.2")
        b12["status"] = "done"
        b12["evidence"] = ["ok"]
        b12["history"].append({"at": "2026-12-03T10:06:00+09:00", "status": "done", "by": "o", "note": "early"})
        errs = wbs.validate_wbs(d_bad)
        self.assertTrue(any("완료/게이트 조건 미충족" in e for e in errs), errs)

        # merge-gate allows starting wip even when dependency is `open`, but blocks `done`
        d_mg = make_base()
        n13 = next(x for x in d_mg["nodes"] if x["id"] == "1.3")
        n13["after"] = [{"id": "1.4", "type": "merge-gate"}]
        n13["status"] = "wip"
        n13["history"].append({"at": "2026-12-03T10:05:00+09:00", "status": "wip", "by": "o", "note": "parallel"})
        self.assertEqual(wbs.validate_wbs(d_mg), [])

        n13["status"] = "done"
        n13["history"].append({"at": "2026-12-03T10:06:00+09:00", "status": "done", "by": "o", "note": "early"})
        self.assertTrue(any("완료/게이트 조건 미충족" in e for e in wbs.validate_wbs(d_mg)))

        # design-needs blocks wip while dependency is wip
        d_dn = make_base()
        dn12 = next(x for x in d_dn["nodes"] if x["id"] == "1.2")
        dn12["after"] = [{"id": "1.1", "type": "design-needs"}]
        dn12["status"] = "wip"
        dn12["history"].append({"at": "2026-12-03T10:05:00+09:00", "status": "wip", "by": "o", "note": "bad"})
        self.assertTrue(any("착수 조건 미충족" in e for e in wbs.validate_wbs(d_dn)))

    # --- Q2: Node cycle + Contracted artifact cycle (including unlabeled intermediate hop!) ---
    def test_node_cycle_and_contracted_artifact_cycle_across_unlabeled_hop(self) -> None:
        # F19: Cycle check still runs even when an unrelated minor error (empty meta.title) exists
        d = make_base()
        d["meta"]["title"] = ""
        d["nodes"][1]["after"] = ["1.3"]
        errs = wbs.validate_wbs(d)
        self.assertTrue(any("meta.title" in e for e in errs), errs)
        self.assertTrue(any("DAG 순환" in e for e in errs), errs)

        # F6: Contracted artifact cycle with an UNLABELED intermediate node (`MID`) MUST be caught!
        art_data = {
            "version": 2,
            "meta": {"title": "artifact cycle with unlabeled hop"},
            "nodes": [
                {"id": "204_skel", "title": "#204 skeleton", "status": "open", "artifact": "PR-204"},
                {"id": "MID", "title": "unlabeled bridge step", "status": "open", "after": ["204_skel:builds-on"]},
                {"id": "1A_plate", "title": "1A plate API", "status": "open", "artifact": "1A", "after": ["MID:builds-on"]},
                {"id": "204_merged", "title": "#204 merged", "status": "open", "artifact": "PR-204", "after": ["1A_plate:merge-gate"]},
            ],
        }
        errs = wbs.validate_wbs(art_data)
        self.assertTrue(any("산출물 단위(artifact) 순환 감지" in e for e in errs), errs)

        # Explicit allow_cycle_group acknowledges intentional co-merge unit -> allowed
        for n in art_data["nodes"]:
            n["allow_cycle_group"] = "unit-204-1A"
        self.assertEqual(wbs.validate_wbs(art_data), [])

    # --- Q3: Exclusive resources, writable workspace priority, area parsing & clash rules ---
    def test_q3_locks_area_parsing_and_clash_refinements(self) -> None:
        d = make_base()
        d["nodes"][1]["status"] = "done"
        d["nodes"][1]["history"].append({"at": "2026-12-03T10:01:00+09:00", "status": "done", "by": "o", "note": "d"})
        for idx in (2, 3):
            d["nodes"][idx]["status"] = "wip"
            d["nodes"][idx]["history"].append({"at": "2026-12-03T10:02:00+09:00", "status": "wip", "by": "o", "note": "w"})
        errs = wbs.validate_wbs(d)
        self.assertTrue(any("배타 공유 자원 충돌(local-pg)" in e for e in errs), errs)

        # F14: workspace_mode="write" overrides readonly regex in path name
        for idx in (2, 3):
            d["nodes"][idx]["exclusive_resources"] = []
            d["nodes"][idx]["workspace"] = "wt/readonly-cache-fix"
            d["nodes"][idx]["workspace_mode"] = "write"
        self.assertTrue(any("쓰기 워크스페이스 충돌(wt/readonly-cache-fix)" in e for e in wbs.validate_wbs(d)))

        for idx in (2, 3):
            d["nodes"][idx]["workspace_mode"] = "read-only"
        self.assertEqual(wbs.validate_wbs(d), [])

        # F14: parse_areas strips parenthetical notes and keeps multi-word names
        self.assertEqual(wbs.parse_areas("RLS(시험만), query planner"), {"RLS", "query planner"})
        self.assertEqual(wbs.parse_areas("전체"), {"전체"})

        # F14: clash ignores blocked/failed, treats TBD owners as clashing, supports wildcard '전체'
        dc = {
            "version": 2,
            "meta": {"title": "clash edge cases"},
            "nodes": [
                {"id": "A", "title": "A", "status": "open", "owner": "TBD", "area": "RLS(시험만)"},
                {"id": "B", "title": "B", "status": "open", "owner": "tbd", "area": "RLS"},
                {"id": "C", "title": "C", "status": "blocked", "owner": "w9", "area": "RLS"},
                {"id": "D", "title": "D", "status": "wip", "owner": "w8", "area": "전체"},
            ],
        }
        cl = wbs.compute_clashes(dc)
        pairs = {(x["a"], x["b"]) for x in cl}
        self.assertIn(("A", "B"), pairs)   # TBD owners still clash!
        self.assertIn(("A", "D"), pairs)   # '전체' clashes with RLS
        self.assertIn(("B", "D"), pairs)
        self.assertFalse(any("C" in p for p in pairs))  # blocked excluded

        # F14: waiting_resource appears in status text, WBS.md, and WBS.html
        d_wr = make_base()
        d_wr["nodes"][1]["status"] = "done"
        d_wr["nodes"][1]["history"].append({"at": "2026-12-03T10:01:00+09:00", "status": "done", "by": "o", "note": "d"})
        d_wr["nodes"][2]["status"] = "wip"
        d_wr["nodes"][2]["history"].append({"at": "2026-12-03T10:02:00+09:00", "status": "wip", "by": "o", "note": "w"})
        info = wbs.analyze_wbs(d_wr)
        self.assertEqual([x["id"] for x in info["ready_waiting_resource"]], ["1.3"])
        self.assertIn("배타 자원 점유 대기", wbs.format_status_text(d_wr, info))
        self.assertIn("배타 자원 점유 대기", render_views.render_markdown(d_wr, info))
        self.assertIn("배타 자원 점유 대기", render_views.render_html(d_wr, info))

    # --- Q4: Direct + Transitive star-wait (all edges, oldest wins, --warn-hours respected) ---
    def test_star_wait_transitive_all_edges_oldest_and_warn_hours(self) -> None:
        # F7: Transitive across requires-done AND picks oldest upstream wait over newer wait
        dt = {
            "version": 2,
            "meta": {"title": "transitive oldest star"},
            "nodes": [
                {"id": "OLD", "title": "오래된 결정", "status": "wip", "waits_on": {"kind": "decision", "what": "오래된 승인", "since": "2026-11-20 00:00"}},
                {"id": "NEW", "title": "최근 묶음", "status": "wip", "waits_on": {"kind": "bundle", "what": "최근 묶음", "since": "2026-11-22 18:00"}},
                {"id": "HUB", "title": "허브", "status": "open", "after": ["NEW:requires-done", "OLD:design-needs"]},
                {"id": "W1", "title": "대기자1", "status": "open", "after": ["HUB"]},
                {"id": "W2", "title": "대기자2", "status": "open", "after": ["HUB"]},
            ],
        }
        self.assertEqual(wbs.validate_wbs(dt), [])
        ref_now = wbs.parse_timestamp("2026-11-23 00:00")
        hits = wbs.compute_star_waits(dt, now=ref_now, transitive=True)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["id"], "HUB")
        self.assertEqual(hits[0]["via"], "OLD")  # 72h beats 6h!
        self.assertEqual(hits[0]["age_hours"], 72.0)

        # Direct-only misses transitive wait
        self.assertEqual(wbs.compute_star_waits(dt, now=ref_now, transitive=False), [])

        # Non-star wait kinds (code, embargo, schedule) -> 0 false alarms
        for kind in ("code", "embargo", "schedule"):
            dk = copy.deepcopy(dt)
            dk["nodes"][0]["waits_on"]["kind"] = kind
            dk["nodes"][1]["waits_on"]["kind"] = kind
            self.assertEqual(wbs.compute_star_waits(dk, now=ref_now), [], f"false alarm on {kind}")

        # F8: --warn-hours respected in status, WBS.md, and WBS.html
        d_wh = make_base()
        d_wh["nodes"][1]["waits_on"] = {"kind": "decision", "what": "6시간 대기", "since": "2026-12-03 06:00"}
        now_12 = wbs.parse_timestamp("2026-12-03 12:00")
        info_hi = wbs.analyze_wbs(d_wh, now=now_12, warn_hours=12.0)
        info_lo = wbs.analyze_wbs(d_wh, now=now_12, warn_hours=4.0)
        self.assertEqual(info_hi["star_wait_warnings"], [])
        self.assertEqual(len(info_lo["star_wait_warnings"]), 1)
        self.assertNotIn("별 모양 대기 경보", wbs.format_status_text(d_wh, info_hi))
        self.assertIn("별 모양 대기 경보", wbs.format_status_text(d_wh, info_lo))
        md_hi = render_views.render_markdown(d_wh, info_hi)
        md_lo = render_views.render_markdown(d_wh, info_lo)
        self.assertIn("| 별 모양 대기 경보 (`>= 12h`) | 없음 |", md_hi)
        self.assertIn("| 별 모양 대기 경보 (`>= 4h`) | `1.1`(6.0h, 대기자 2) |", md_lo)
        html_hi = render_views.render_html(d_wh, info_hi)
        html_lo = render_views.render_html(d_wh, info_lo)
        self.assertNotIn("<b>별 모양 대기:</b>", html_hi)
        self.assertIn("<b>별 모양 대기:</b>", html_lo)

    # --- Q5: Gate approval, cross-verify, progressive vs strict evidence, v1 compatibility ---
    def test_q5_trust_guards_and_v1_compat(self) -> None:
        core = {
            "version": 2,
            "meta": {"title": "경량 코어 테스트", "strict_evidence": False},
            "nodes": [{"id": "T1", "title": "간단 조사", "status": "done"}],
        }
        self.assertEqual(wbs.validate_wbs(core), [])
        core["meta"]["strict_evidence"] = True
        self.assertTrue(any("evidence" in e for e in wbs.validate_wbs(core)))

        d = make_base()
        d["nodes"][5]["verifier"] = "W1"
        self.assertTrue(any("독립 검증 위반" in e for e in wbs.validate_wbs(d)))

        d2 = make_base()
        d2["nodes"].append({
            "id": "1.6", "title": "승인 게이트", "kind": "gate", "status": "done",
            "evidence": ["결정 완료"], "approved_by": "",
        })
        self.assertTrue(any("approved_by" in e for e in wbs.validate_wbs(d2)))

        # F18: v1 JSON passes validate_wbs directly & defaults strict_evidence=False
        v1 = {
            "version": 1,
            "title": "레거시 v1 WBS",
            "nodes": [
                {"id": "W1", "title": "작업 1", "status": "done", "depends_on": []},
                {"id": "W2", "title": "작업 2", "status": "pending", "depends_on": ["W1"]},
            ],
        }
        self.assertEqual(wbs.validate_wbs(v1), [])

    # --- Q6: Stale WIP, no-timestamp reporting, shell=False probe security ---
    def test_q6_stale_wip_missing_ts_empty_probe_and_shell_false(self) -> None:
        d = make_base()
        stale = wbs.compute_stale_wip(d, hours=2.0, now=wbs.parse_timestamp("2026-12-03 13:00"))
        self.assertEqual(len(stale), 1)
        self.assertEqual(stale[0]["id"], "1.1")
        self.assertEqual(stale[0]["age_hours"], 3.0)

        # Valid argv list probe clears stale
        d["nodes"][1]["probe_cmd"] = [sys.executable, "-c", "print('2026-12-03T12:45:00+09:00')"]
        self.assertEqual(
            wbs.compute_stale_wip(d, hours=2.0, now=wbs.parse_timestamp("2026-12-03 13:00"), run_probes=True),
            [],
        )

        # F4: shell=False prevents shell metacharacter execution (no command injection!)
        with tempfile.TemporaryDirectory() as tmp:
            pwn = Path(tmp) / "pwned"
            d_inj = make_base()
            d_inj["nodes"][1]["probe_cmd"] = f"echo 2026-12-03T12:45:00+09:00; touch {pwn}"
            res_inj = wbs.compute_stale_wip(d_inj, hours=2.0, now=wbs.parse_timestamp("2026-12-03 13:00"), run_probes=True)
            self.assertFalse(pwn.exists(), "shell metacharacter executed!")
            self.assertEqual(len(res_inj), 1)  # literal `; touch ...` fails timestamp parse safely

        # F13: empty stdout with rc=0 produces clear 'empty probe output' error
        d_emp = make_base()
        d_emp["nodes"][1]["probe_cmd"] = [sys.executable, "-c", ""]
        res_emp = wbs.compute_stale_wip(d_emp, hours=2.0, now=wbs.parse_timestamp("2026-12-03 13:00"), run_probes=True)
        self.assertEqual(res_emp[0]["probe_error"], "empty probe output")

        # F13: wip node with neither last_activity_at nor history reports no_activity_timestamp
        d_nots = {
            "version": 2,
            "meta": {"title": "타임스탬프 없는 wip"},
            "nodes": [{"id": "X1", "title": "작업", "status": "wip"}],
        }
        res_nots = wbs.compute_stale_wip(d_nots, hours=2.0, now=wbs.parse_timestamp("2026-12-03 13:00"))
        self.assertEqual(len(res_nots), 1)
        self.assertEqual(res_nots[0]["probe_error"], "no_activity_timestamp")

    # --- Rendering: tree_order, core-only declutter, Mermaid safety, HTML gates & escaping ---
    def test_rendering_tree_order_core_only_mermaid_safety_and_html(self) -> None:
        # F3: dynamic child added at end renders under its true parent group in WBS.md & WBS.html
        d_tree = {
            "version": 2,
            "meta": {"title": "동적 트리 순서"},
            "nodes": [
                {"id": "1", "title": "그룹 1", "kind": "group"},
                {"id": "1.1", "title": "작업 1.1", "status": "open"},
                {"id": "2", "title": "그룹 2", "kind": "group"},
                {"id": "2.1", "title": "작업 2.1", "status": "open"},
                {"id": "1.2", "title": "동적 추가 1.2", "status": "open", "added_dynamically": True},
            ],
        }
        info_t = wbs.analyze_wbs(d_tree)
        md_t = render_views.render_markdown(d_tree, info_t)
        self.assertLess(md_t.index("`1.2`"), md_t.index("`2.1`"))
        html_t = render_views.render_html(d_tree, info_t)
        # Compact edgeless grid helper present (F16)
        self.assertIn("!hasVisibleEdges && visible.length > 6", html_t)

        # F10: Core-only non-code WBS omits unused columns, Q3/Q4 KPIs, and SG_ROOT wrapper
        d_core = {
            "version": 2,
            "meta": {"title": "비코드 코어 전용 WBS"},
            "nodes": [
                {"id": "1.2", "title": "시장 조사 {초안} 매우 긴 제목을 넣어도 상태 태그가 절대 잘리지 않아야 한다 1234567890", "status": "open"},
                {"id": "1-2", "title": "인터뷰 정리", "status": "open", "after": ["1.2"]},
                {"id": "1_2", "title": "최종 승인 {게이트}", "kind": "gate", "status": "failed", "after": ["1-2"]},
            ],
        }
        info_c = wbs.analyze_wbs(d_core)
        md_c = render_views.render_markdown(d_core, info_c)
        self.assertNotIn("SG_ROOT", md_c)
        self.assertNotIn("| 영역 / 자원 |", md_c)
        self.assertNotIn("| 담당 · 검증 |", md_c)
        # F11: no ready double-count
        self.assertIn("`open` 2[이 중 `ready` 1]", md_c)
        # F12: distinct Mermaid IDs for 1.2, 1-2, 1_2 + status tag preserved + braces escaped
        m_ids = {render_views._mermaid_id("N", x) for x in ("1.2", "1-2", "1_2")}
        self.assertEqual(len(m_ids), 3)
        self.assertIn("(READY)", md_c)
        self.assertNotIn("{{초안}}", md_c)

        # F16 & F19: HTML polygon gates, error-before-gate styling, empty-group hide, <!-- escape
        d_esc = copy.deepcopy(d_core)
        d_esc["nodes"][0]["notes"] = "<!-- </script> injection check -->"
        html_c = render_views.render_html(d_esc, wbs.analyze_wbs(d_esc))
        self.assertIn("<polygon", html_c)
        self.assertLess(html_c.index('if (n.status === "failed")'), html_c.index('n.kind === "gate"'))
        self.assertIn("visibleGroups", html_c)
        self.assertNotIn('class="lbl">영역 겹침', html_c)  # Q3 inactive -> KPI hidden
        self.assertNotIn('class="lbl">별 모양 대기', html_c)  # Q4 inactive -> KPI hidden
        self.assertNotIn("<!-- </script>", html_c)
        self.assertIn("\\u003c!-- \\u003c/script>", html_c)

    # --- F9: Byte-for-byte determinism across PYTHONHASHSEED ---
    def test_determinism_across_pythonhashseed(self) -> None:
        cli = str(SCRIPT_DIR / "wbs.py")
        with tempfile.TemporaryDirectory() as tmp:
            wjson = Path(tmp) / "wbs.json"
            wjson.write_text(json.dumps(make_base(), ensure_ascii=False, indent=2), encoding="utf-8")
            outputs: list[tuple[str, str, str]] = []
            for seed in ("1", "42", "999"):
                env = {**os.environ, "PYTHONHASHSEED": seed}
                md_p = Path(tmp) / f"WBS_{seed}.md"
                html_p = Path(tmp) / f"WBS_{seed}.html"
                r1 = subprocess.run([sys.executable, cli, "status", str(wjson), "--json"], capture_output=True, text=True, env=env)
                self.assertEqual(r1.returncode, 0, r1.stderr)
                r2 = subprocess.run(
                    [sys.executable, cli, "render", str(wjson), "--md", str(md_p), "--html", str(html_p)],
                    capture_output=True, text=True, env=env,
                )
                self.assertEqual(r2.returncode, 0, r2.stderr)
                outputs.append((r1.stdout, md_p.read_text(encoding="utf-8"), html_p.read_text(encoding="utf-8")))
            self.assertEqual(outputs[0], outputs[1])
            self.assertEqual(outputs[1], outputs[2])

    # --- End-to-End CLI: sparse JSON, meta, update flags, default WBS.md and WBS.html, clean exit 2 ---
    def test_cli_full_lifecycle_meta_sparse_and_error_handling(self) -> None:
        cli = str(SCRIPT_DIR / "wbs.py")
        with tempfile.TemporaryDirectory() as tmp:
            wjson = Path(tmp) / "wbs.json"

            def run(*argv: str) -> subprocess.CompletedProcess[str]:
                return subprocess.run([sys.executable, cli, *argv], capture_output=True, text=True)

            # F19: Missing file returns clean exit 2 with no traceback
            r_miss = run("validate", str(Path(tmp) / "nope.json"))
            self.assertEqual(r_miss.returncode, 2)
            self.assertNotIn("Traceback", r_miss.stderr)

            # F19: Broken JSON returns clean exit 2 with no traceback
            bad_json = Path(tmp) / "broken.json"
            bad_json.write_text("{not json", encoding="utf-8")
            r_brk = run("validate", str(bad_json))
            self.assertEqual(r_brk.returncode, 2)
            self.assertNotIn("Traceback", r_brk.stderr)

            # F10: init + core add emits sparse JSON (no 22 empty keys)
            self.assertEqual(run("init", str(wjson), "--title", "CLI E2E", "--goal", "통합 검증").returncode, 0)
            self.assertEqual(run("add", str(wjson), "--id", "1", "--title", "Phase 1", "--kind", "group").returncode, 0)
            self.assertEqual(run("add", str(wjson), "--id", "1.1", "--title", "기반 작업", "--area", "CORE", "--owner", "w1").returncode, 0)
            raw_after_add = json.loads(wjson.read_text(encoding="utf-8"))
            self.assertNotIn("status", raw_after_add["nodes"][0])
            self.assertNotIn("probe_cmd", raw_after_add["nodes"][1])
            self.assertNotIn("bundle_group", raw_after_add["nodes"][1])

            # F15: meta subcommand updates baseline & resources cleanly
            self.assertEqual(
                run("meta", str(wjson), "--baseline-branch", "exp/base", "--baseline-commit", "60e3e50", "--add-resource", "prod:운영").returncode,
                0,
            )
            raw_meta = json.loads(wjson.read_text(encoding="utf-8"))["meta"]
            self.assertEqual(raw_meta["baseline"]["commit"], "60e3e50")
            self.assertEqual(raw_meta["exclusive_resources"]["prod"], "운영")

            self.assertEqual(
                run("add", str(wjson), "--id", "1.2", "--title", "후속 작업", "--after", "1.1:builds-on", "--area", "PF", "--owner", "w2", "--dynamic").returncode,
                0,
            )
            self.assertEqual(
                run("add", str(wjson), "--id", "1.3", "--title", "승인 게이트", "--kind", "gate", "--after", "1.2").returncode,
                0,
            )

            # F15: --wait-what without --wait-kind returns exit 2
            self.assertEqual(run("update", str(wjson), "--id", "1.1", "--wait-what", "실수").returncode, 2)

            # Start 1.1 with wait -> 1.2 becomes pipelined ready via builds-on!
            self.assertEqual(
                run("update", str(wjson), "--id", "1.1", "--status", "wip", "--wait-kind", "decision", "--wait-what", "검토").returncode,
                0,
            )
            # F13: updating note while wip refreshes last_activity_at
            r_note = run("update", str(wjson), "--id", "1.1", "--note", "진행 업데이트", "--acceptance", "단위 테스트 통과")
            self.assertEqual(r_note.returncode, 0)
            n11_wip = next(x for x in json.loads(wjson.read_text(encoding="utf-8"))["nodes"] if x["id"] == "1.1")
            self.assertTrue(n11_wip.get("last_activity_at"))
            self.assertEqual(n11_wip.get("acceptance"), "단위 테스트 통과")

            r_ready = run("ready", str(wjson))
            self.assertEqual(r_ready.returncode, 0)
            self.assertIn("1.2", r_ready.stdout)

            # Reject premature done on 1.2 (1.1 not done) and preserve file atomically
            snap = wjson.read_bytes()
            r_bad = run("update", str(wjson), "--id", "1.2", "--status", "done")
            self.assertEqual(r_bad.returncode, 2)
            self.assertEqual(wjson.read_bytes(), snap)

            # Complete 1.1 -> waits_on auto-cleared (F15) AND unblocks still works right after done (F1)!
            self.assertEqual(run("update", str(wjson), "--id", "1.1", "--status", "done", "--evidence", "ok").returncode, 0)
            n11_done = next(x for x in json.loads(wjson.read_text(encoding="utf-8"))["nodes"] if x["id"] == "1.1")
            self.assertNotIn("waits_on", n11_done)
            self.assertEqual(run("update", str(wjson), "--id", "1.2", "--status", "done", "--evidence", "ok").returncode, 0)
            r_ub = run("unblocks", str(wjson), "--id", "1.2")
            self.assertEqual(r_ub.returncode, 0)
            self.assertIn("1.3", r_ub.stdout)

            self.assertEqual(
                run("update", str(wjson), "--id", "1.3", "--status", "done", "--approved-by", "user", "--evidence", "approved").returncode,
                0,
            )

            # F17: default `render wbs.json` writes uppercase WBS.md & WBS.html
            r_ren = run("render", str(wjson))
            self.assertEqual(r_ren.returncode, 0, r_ren.stderr)
            wmd = Path(tmp) / "WBS.md"
            whtml = Path(tmp) / "WBS.html"
            self.assertTrue(wmd.exists(), "default WBS.md not created")
            self.assertTrue(whtml.exists(), "default WBS.html not created")
            self.assertIn("flowchart TD", wmd.read_text(encoding="utf-8"))
            self.assertIn("builds-on", wmd.read_text(encoding="utf-8"))
            html_text = whtml.read_text(encoding="utf-8")
            self.assertIn("<!DOCTYPE html>", html_text)
            self.assertIn("CLI E2E", html_text)
            self.assertIn("renderDag()", html_text)


    def test_cli_render_preserves_installed_script_directory(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            project = Path(td)
            installed = project / "installed"
            installed.mkdir()
            for name in ("wbs.py", "render_views.py"):
                shutil.copyfile(SCRIPT_DIR / name, installed / name)
            (project / "wbs.json").write_text(json.dumps(make_base()), encoding="utf-8")
            run = subprocess.run(
                [sys.executable, "-E", str(installed / "wbs.py"), "render", "wbs.json"],
                cwd=project, capture_output=True, text=True,
            )
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertTrue((project / "WBS.md").is_file())
            self.assertTrue((project / "WBS.html").is_file())
            self.assertEqual(sorted(path.name for path in installed.iterdir()), ["render_views.py", "wbs.py"])

    def test_import_toml_keeps_project_records_and_ready_phase_filter(self) -> None:
        toml_text = """
[meta]
title = "t"
as_of = "2026-12-03"
custom_note = "kept"

[queue_meta]
intro = "queue intro"
rules = ["rule one"]

[[item]]
code = "1"
title = "short"

[[item]]
code = "1.1"
title = "a"
status = "open"
phase = ["S"]
backlog = ["Q-1", "D-2"]
weird = 7

[[item]]
code = "1.2"
title = "b"
status = "hold"
phase = ["L"]

[[merge]]
pr = "#1"
main = "abc"

[[user_decision]]
q = "ship?"
"""
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "WBS.toml"
            src.write_text(toml_text, encoding="utf-8")
            data = wbs.import_pg_cuvs_toml(src)
            self.assertEqual(wbs.validate_wbs(data), [])
            by = {n["id"]: n for n in data["nodes"]}
            self.assertEqual(by["1.1"]["refs"], ["Q-1", "D-2"])
            self.assertEqual(by["1.1"]["extra"], {"weird": 7})
            self.assertTrue(by["1.2"].get("hold"))
            self.assertEqual(by["1.2"]["status"], "blocked")
            meta = data["meta"]
            self.assertEqual(meta["merges"], [{"pr": "#1", "main": "abc"}])
            self.assertEqual(meta["user_decisions"], [{"q": "ship?"}])
            self.assertEqual(meta["queue_meta"]["rules"], ["rule one"])
            self.assertEqual(meta["extra"]["custom_note"], "kept")
            out = Path(td) / "wbs.json"
            out.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            r = subprocess.run([sys.executable, "-I", str(Path(wbs.__file__)), "ready", str(out), "--phase", "S"],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout.split(), ["1.1"])


if __name__ == "__main__":
    unittest.main()
