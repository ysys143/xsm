"""Shared agy server, real protocol subprocesses, no model or live profiles."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "clients/python"))
from integrations.agy import mcp_host as agy
from xsm import resolve


class BridgeFixture(unittest.IsolatedAsyncioTestCase):
    command = [sys.executable, "-B", "-m", "xsm", "protocol", "serve", "--stdio"]

    async def asyncSetUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = home.name
        self.bridge = agy.SharedBridge(runtime="agy", profile=self.home, command=self.command,
            env=dict(PATH=os.environ["PATH"], HOME=self.home, XSM_HOME=self.home + "/state", PYTHONPATH=str(ROOT)))
        self.bridge.marker_path = self.home + "/pending"
        self.addAsyncCleanup(self.bridge.close)
        await asyncio.gather(self.start("alpha"), self.start("beta"))

    async def start(self, sid):
        await self.bridge.hook(dict(event="start", session=sid, cwd=self.home))
        return (await self.bridge.lanes[sid].settled())["host"].session["ref"]

    def call(self, sid, name, **args):
        return self.bridge.call_tool(dict(name=name, arguments=args, _meta={
            "antigravity.google/conversation_id": sid, "antigravity.google/root_conversation_id": sid}))


class SharedTest(BridgeFixture):
    async def test_both_addresses_and_acks_survive_switches(self):
        a, b = await self.start("alpha"), await self.start("beta")
        self.assertNotEqual(a, b)
        self.assertEqual(await self.start("beta"), b)
        self.assertEqual(await self.start("alpha"), a)
        await self.start("sender")
        for sid, target, text in (("sender", b, "for B"), ("sender", a, "for A")):
            sent = await self.call(sid, "xsm_send", target="ref:" + target, text=text, wait=0)
            self.assertEqual(sent["send"]["status"], "stored")
        for _ in range(100):
            if all(self.bridge.lanes[s].available for s in ("alpha", "beta")):
                break
            await asyncio.sleep(.05)
        for sid, wanted, excluded in (("alpha", "for A", "for B"), ("beta", "for B", "for A")):
            self.assertTrue(os.path.exists(self.bridge.marker_path))
            reply = await self.bridge.hook(dict(event="boundary", session=sid, cwd=self.home, turn=True))
            self.assertIn(wanted, reply["inject"])
            self.assertNotIn(excluded, reply["inject"])
            state = reply["_state"]
            self.assertIs(state["owner"], self.bridge.lanes[sid])
            await state["owner"]._watch(state)
            tokens = json.loads(reply["inject"].split("call xsm_ack with tokens: ")[1].split(".")[0])
            ack = await self.call(sid, "xsm_ack", tokens=tokens)
            self.assertEqual(len(ack["acked"]), 1)
        await self.bridge.hook(dict(event="end", session="alpha"))
        self.assertEqual(await self.start("beta"), b)
        self.assertEqual(await self.start("alpha"), a)

    async def test_unattributed_unknown_and_subagent_calls_fail_closed(self):
        for meta in ({}, {"antigravity.google/conversation_id": "unknown"},
                     {"antigravity.google/conversation_id": "alpha", "antigravity.google/root_conversation_id": "beta"}):
            with self.assertRaises(RuntimeError):
                await self.bridge.call_tool(dict(name="xsm_inbox", _meta=meta))


class BindingTest(unittest.TestCase):
    @patch.object(agy.subprocess, "run")
    def test_only_the_server_multiplexes(self, run):
        for command, shared in (("agy server run", True),
                                ("/Applications/agy --log-file=/tmp/a b/log server run", True),
                                ("agy --server", False), ("agy --conversation=abc", False)):
            run.return_value.stdout = command
            self.assertEqual(bool(agy.server_executable()), shared, command)
        run.side_effect = OSError()
        self.assertFalse(agy.server_executable())

    def test_native_id(self):
        text = resolve.resume_hint(dict(runtime="agy", native_conversation="native-id",
                                        session_id="hash", protocol_version="1", state="ended"))
        self.assertIn("agy --conversation=native-id", text)
        self.assertNotIn("claude", text)
        hint = resolve.resume_hint(dict(runtime="agy", native_conversation="native-id", agy_shared_wake=False))
        self.assertIn("agy --server --conversation=native-id", hint)


class StopTest(BridgeFixture):
    # No periodic notification can arrive during a test. Stop has to check the inbox.
    command = [sys.executable, "-B", "-c",
               "import xsm.protocol as p; p.POLL_INTERVAL=60; from xsm.cli import main; "
               "raise SystemExit(main(['protocol','serve','--stdio']))"]

    async def send(self, **options):
        target = await self.start("beta")
        return await self.call("alpha", "xsm_send", target="ref:" + target, text="unique receipt", wait=0, **options)

    async def stop(self, allowed=True):
        return await self.bridge.hook(dict(event="stop", session="beta", cwd=self.home, may_continue=allowed))

    async def receive_once(self):
        request = dict(event="boundary", session="beta", cwd=self.home, turn=True)
        reply = await self.bridge.hook(request)
        self.assertEqual(reply["inject"].count("unique receipt"), 1)
        await self.bridge.lanes["beta"]._watch(reply["_state"])
        tokens = json.loads(reply["inject"].split("call xsm_ack with tokens: ")[1].split(".")[0])
        self.assertEqual(len((await self.call("beta", "xsm_ack", tokens=tokens))["acked"]), 1)
        self.assertEqual(await self.bridge.hook(request), {})

    async def test_just_before_stop(self):
        await self.send()
        self.assertIn("continue", await self.stop())
        await self.receive_once()
        self.assertEqual(await self.stop(), {})

    async def test_after_stop_waits_for_next_prompt(self):
        self.assertEqual(await self.stop(), {})
        result = await self.send()
        self.assertEqual(result["send"]["status"], "stored")
        self.assertIn("next prompt", result["send"]["reason"])
        evidence = result["send"]["evidence"]
        self.assertTrue(evidence["stored"])
        self.assertFalse(evidence["queued"])
        self.assertFalse(evidence["wake"])
        self.assertIsNone(self.bridge.lanes["beta"].pending)
        await self.receive_once()

    async def test_cancel_does_not_continue(self):
        await self.send()
        self.assertEqual(await self.stop(False), {})
        await self.receive_once()

    async def test_passive_does_not_continue(self):
        await self.send(wake="never")
        self.assertEqual(await self.stop(), {})
        await self.receive_once()


class IdleWakeTest(BridgeFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.lane = self.bridge.lanes["beta"]
        self.confirmed = []
        self.failed = []
        self.bridge.record_wake = lambda mid, ok: (self.confirmed if ok else self.failed).append(mid)
        self.bridge.executable = str(Path(self.home, "agy"))
        self.log = Path(self.home, "calls")
        program = Path(self.bridge.executable)
        program.write_text("#!" + sys.executable + """
import json, os, sys, time
assert all(os.isatty(i) for i in (0, 1, 2))
with open("calls", "a") as log:
    print(json.dumps([os.getpid(), *sys.argv[1:]]), file=log)
time.sleep(20)
""")
        program.chmod(0o700)

    async def stop(self, natural=True):
        return await self.bridge.hook(dict(event="stop", session="beta", cwd=self.home,
                                           natural_idle=natural, may_continue=natural))

    async def test_notification_is_not_a_receipt_and_does_not_contain_mail(self):
        from integrations.agy import hook
        await self.stop()
        target = self.lane.current["host"].session["ref"]
        result = await self.call("alpha", "xsm_send", target="ref:" + target, text="private body", wait=0)
        mid = result["send"]["id"]
        for _ in range(100):
            if self.log.exists() and self.log.stat().st_size:
                break
            await asyncio.sleep(.05)
        pid, server, conversation, prompt = json.loads(self.log.read_text())
        self.assertEqual((server, conversation), ("--server", "--conversation=beta"))
        self.assertTrue(prompt.startswith("--prompt-interactive="))
        self.assertNotIn("private body", prompt)
        self.assertEqual(self.confirmed, [])
        self.assertIsNone(self.lane.pending)
        request = hook.request(dict(hookEventName="PreInvocation", conversationId="beta",
                                    cwd=self.home, lastUserInput=prompt.split("=", 1)[1], invocationNum=0))
        reply = await self.bridge.hook(request)
        self.assertEqual(self.confirmed, [mid])
        self.assertEqual(reply["inject"].count("private body"), 1)
        await self.lane._watch(reply["_state"])
        await asyncio.wait_for(self.lane.wake_task, 4)
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        self.assertEqual(len(self.log.read_text().splitlines()), 1)

    async def test_only_natural_idle_can_launch(self):
        self.lane._available({"ids": ["in-turn"]})
        self.assertIsNone(self.lane.wake_task)
        await self.stop(False)
        self.lane._available({"ids": ["cancelled"]})
        self.assertIsNone(self.lane.wake_task)

    async def test_user_boundary_wins_during_debounce(self):
        await self.stop()
        self.lane._available({"ids": ["mail"]})
        await self.bridge.hook(dict(event="boundary", session="beta", cwd=self.home, turn=True))
        await self.lane.wake_task
        self.assertFalse(self.log.exists())
        self.assertEqual(self.confirmed, [])

    async def test_failure_does_not_loop_or_report_wake(self):
        await self.stop()
        self.bridge.executable = "/usr/bin/false"
        self.lane._available({"ids": ["mail"]})
        task = self.lane.wake_task
        await asyncio.wait_for(task, 4)
        self.lane._available({"ids": ["mail"]})
        self.assertIs(self.lane.wake_task, task)
        self.assertEqual(self.confirmed, [])
        self.assertTrue(self.lane.available)
        self.assertEqual(self.failed, ["mail"])

    async def test_same_batch_is_one_launch_and_confirmed_only_for_its_marker(self):
        await self.stop()
        self.lane._available({"ids": ["first"]})
        self.lane._available({"ids": ["first", "second"]})
        for _ in range(100):
            if self.log.exists():
                break
            await asyncio.sleep(.03)
        await self.bridge.hook(dict(event="boundary", session="beta", cwd=self.home,
                                    turn=True, wake_id=self.lane.wake_id))
        await self.lane.wake_task
        self.assertEqual(len(self.log.read_text().splitlines()), 1)
        self.assertCountEqual(self.confirmed, ["first", "second"])

    async def test_unrelated_turn_does_not_confirm_a_wake(self):
        await self.stop()
        self.lane._available({"ids": ["pending"]})
        for _ in range(100):
            if self.log.exists():
                break
            await asyncio.sleep(.03)
        self.assertTrue(self.log.exists())
        await self.bridge.hook(dict(event="boundary", session="beta", cwd=self.home, turn=True,
                                    wake_id="not-the-launch-marker"))
        await self.lane.wake_task
        self.assertEqual(self.confirmed, [])

    async def test_fyi_does_not_start_a_client(self):
        await self.stop()
        target = self.lane.current["host"].session["ref"]
        await self.call("alpha", "xsm_send", target="ref:" + target, text="quiet", wake="never", wait=0)
        await asyncio.sleep(.6)
        self.assertIsNone(self.lane.wake_task)
        self.assertFalse(self.log.exists())
