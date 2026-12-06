"""The agy binding as processes: the real launchers, bridge and hook, with a test standing in for the CLI."""
import importlib.util
import json
import os
from pathlib import Path
import stat
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from host_bridge import Host, ROOT

FIRST = '"invocationNum" *: *0[^0-9]'


def load(name):
    spec = importlib.util.spec_from_file_location("agy_" + name, ROOT / "integrations/agy" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class AgyMappingTest(unittest.TestCase):
    def setUp(self):
        self.hook = load("hook")

    def ask(self, event, **more):
        data = {"hookEventName": event, "conversationId": "c", "rootConversationId": "c", "cwd": "/work"}
        data.update(more)
        return self.hook.request(data)

    def test_each_event_becomes_one_bridge_request(self):
        self.assertEqual(self.ask("SessionStart"), {"event": "start", "session": "c", "cwd": "/work"})
        self.assertEqual(self.ask("PreInvocation", invocationNum=0, transcriptPath="/t"),
                         {"event": "boundary", "turn": True, "session": "c", "cwd": "/work",
                          "data": {"transcriptPath": "/t"}})
        self.assertFalse(self.ask("PreInvocation", invocationNum=2)["turn"])
        for event in ("PostInvocation", "PreToolUse", "PostToolUse"):
            self.assertIsNone(self.ask(event))
        self.assertIsNone(self.hook.request({"hookEventName": "SessionStart", "cwd": "/work"}))

    def test_a_subagent_conversation_is_not_a_participant(self):
        for event in ("SessionStart", "PreInvocation", "Stop"):
            self.assertIsNone(self.ask(event, conversationId="child", rootConversationId="c", invocationNum=0,
                                       terminationReason="NO_TOOL_CALL", fullyIdle=True, executionNum=0))

    def test_stop_may_continue_only_a_turn_that_ended_on_its_own_and_only_once(self):
        normal = dict(terminationReason="NO_TOOL_CALL", fullyIdle=True, executionNum=0, continuationActive=False)
        self.assertTrue(self.ask("Stop", **normal)["may_continue"])
        for change in ({"terminationReason": "USER_CANCELED"}, {"terminationReason": "ERROR"},
                       {"terminationReason": "MAX_INVOCATIONS"}, {"terminationReason": "MAX_FORCED_INVOCATIONS"},
                       {"fullyIdle": False}, {"executionNum": 1}, {"continuationActive": True}):
            self.assertFalse(self.ask("Stop", **dict(normal, **change))["may_continue"], change)
        self.assertFalse(self.ask("Stop")["may_continue"])

    def test_output_is_agys_own_hook_shape(self):
        out = self.hook.output
        self.assertEqual(out({"hookEventName": "PreInvocation"}, {"inject": "text"}),
                         {"injectSteps": [{"userMessage": "text"}]})
        self.assertEqual(out({"hookEventName": "Stop"}, {"continue": "text"}),
                         {"decision": "continue", "reason": "text"})
        self.assertIsNone(out({"hookEventName": "SessionStart"}, {"inject": "text"}))
        self.assertIsNone(out({"hookEventName": "PreInvocation"}, {"continue": "text"}))
        self.assertIsNone(out({"hookEventName": "Stop"}, {}))


class AgyBindingTest(unittest.TestCase):
    def setUp(self):
        self.host = Host("agy")
        self.addCleanup(self.host.close)
        self.transcript = os.path.join(self.host.temp, "transcript_full.jsonl")

    def event(self, name, conversation="c1", **more):
        data = {"hookEventName": name, "conversationId": conversation, "rootConversationId": conversation,
                "cwd": str(ROOT), "transcriptPath": self.transcript}
        data.update(more)
        return data

    def record(self, text, source="SYSTEM_SDK", kind="USER_INPUT"):
        with open(self.transcript, "a", encoding="utf-8") as stream:
            stream.write(json.dumps({"step_index": 1, "source": source, "type": kind,
                                     "content": "<USER_REQUEST>\n%s\n</USER_REQUEST>" % text}) + "\n")

    def test_a_conversation_registers_receives_before_a_model_call_and_acknowledges_through_the_tool(self):
        bridge = self.host.start()
        self.assertEqual(self.host.hook(self.event("SessionStart")), (0, ""))
        record, = self.host.live(1)
        self.assertEqual((record["runtime"], os.path.realpath(record["cwd"])), ("agy", os.path.realpath(ROOT)))
        self.assertEqual(self.host.hook(self.event("PreInvocation", invocationNum=0)), (0, ""))
        self.host.send(record["ref"], "from a peer")
        status, out = self.host.hook(self.event("PreInvocation", invocationNum=0))
        steps = json.loads(out)["injectSteps"]
        self.assertEqual((status, len(steps), list(steps[0])), (0, 1, ["userMessage"]))
        text = steps[0]["userMessage"]
        self.assertTrue(text.startswith("[XSM peer context "))
        self.assertIn("from a peer", text)
        # The model saying it back is not the conversation holding it.
        self.record(text, source="MODEL", kind="PLANNER_RESPONSE")
        self.assertEqual(self.host.reports(seconds=0.5), [])
        self.record(text)
        self.assertEqual(self.host.reports(), ["admitted"])
        token = json.loads(text.split("call xsm_ack with tokens: ")[1].split(".")[0])[0]
        status, acked = self.host.tool(bridge, "xsm_ack", {"tokens": [token]})
        self.assertEqual((status, len(acked["acked"])), ("ok", 1))

    def test_a_model_call_starts_no_python_unless_it_opens_a_turn_or_mail_is_waiting(self):
        self.host.start()
        self.host.hook(self.event("SessionStart"))
        ref = self.host.live(1)[0]["ref"]
        seen = os.path.join(self.host.temp, "python-ran")
        wrapper = os.path.join(self.host.temp, "python")
        with open(wrapper, "w") as stream:
            stream.write("#!/bin/sh\ntouch '%s'\nexec '%s' \"$@\"\n" % (seen, sys.executable))
        os.chmod(wrapper, stat.S_IRWXU)
        counted = {"XSM_PYTHON_CANDIDATES": wrapper}
        later = self.event("PreInvocation", invocationNum=3)
        self.assertEqual(self.host.hook(later, gate="pending", pattern=FIRST, env=counted), (0, ""))
        self.assertEqual(self.host.hook(self.event("PreInvocation", invocationNum=10), gate="pending", pattern=FIRST,
                                        env=counted), (0, ""))
        self.assertFalse(os.path.exists(seen))
        # The first call of a turn always runs: an FYI raises no marker and is read there.
        self.host.send(ref, "fyi", wake="never")
        self.assertFalse(self.host.wait_marker(seconds=0.8))
        compact = json.dumps(self.event("PreInvocation", invocationNum=0), separators=(",", ":"))
        status, out = self.host.hook(compact, gate="pending", pattern=FIRST, env=counted)
        self.assertTrue(os.path.exists(seen))
        self.assertIn("fyi", json.loads(out)["injectSteps"][0]["userMessage"])
        os.unlink(seen)
        self.host.send(ref, "arrives mid turn")
        self.assertTrue(self.host.wait_marker())
        status, out = self.host.hook(later, gate="pending", pattern=FIRST, env=counted)
        self.assertTrue(os.path.exists(seen))
        self.assertIn("arrives mid turn", json.loads(out)["injectSteps"][0]["userMessage"])

    def test_stop_keeps_an_ended_turn_going_once_and_the_next_model_call_carries_the_mail(self):
        self.host.start()
        self.host.hook(self.event("SessionStart"))
        ref = self.host.live(1)[0]["ref"]
        ended = dict(terminationReason="NO_TOOL_CALL", fullyIdle=True, executionNum=0, continuationActive=False)
        self.assertEqual(self.host.hook(self.event("Stop", **ended)), (0, ""))
        self.host.send(ref, "must be read before idle")
        self.assertTrue(self.host.wait_marker())
        for other in ({"terminationReason": "USER_CANCELED"}, {"executionNum": 1}, {"fullyIdle": False}):
            self.assertEqual(self.host.hook(self.event("Stop", **dict(ended, **other))), (0, ""), other)
        status, out = self.host.hook(self.event("Stop", **ended))
        answer = json.loads(out)
        self.assertEqual((status, answer["decision"]), (0, "continue"))
        self.assertNotIn("must be read before idle", answer["reason"])
        self.assertEqual(self.host.reports(seconds=0.3), [])
        status, out = self.host.hook(self.event("PreInvocation", invocationNum=1), gate="pending", pattern=FIRST)
        text = json.loads(out)["injectSteps"][0]["userMessage"]
        self.assertIn("must be read before idle", text)
        self.record(text)
        self.assertEqual(self.host.reports(), ["admitted"])

    def test_a_cleared_conversation_gives_way_to_the_next_and_subagents_never_open_one(self):
        bridge = self.host.start()
        self.host.hook(self.event("SessionStart"))
        first = self.host.live(1)[0]["ref"]
        child = self.event("SessionStart", conversation="child")
        child["rootConversationId"] = "c1"
        self.assertEqual(self.host.hook(child), (0, ""))
        child["hookEventName"], child["invocationNum"] = "PreInvocation", 0
        self.assertEqual(self.host.hook(child), (0, ""))
        self.assertEqual([record["ref"] for record in self.host.live(2, seconds=1)], [first])
        self.assertEqual(self.host.beacon(bridge)["session"], "c1")
        self.host.hook(self.event("SessionStart", conversation="c2"))
        self.assertTrue(self.host.bound(bridge, "c2"))
        record, = self.host.live(1)
        self.assertNotEqual(record["ref"], first)

    def test_a_transcript_that_cannot_be_read_is_only_queued(self):
        self.host.start()
        self.host.hook(self.event("SessionStart"))
        ref = self.host.live(1)[0]["ref"]
        self.host.send(ref, "no transcript")
        status, out = self.host.hook(self.event("PreInvocation", invocationNum=0, transcriptPath=None))
        self.assertIn("no transcript", json.loads(out)["injectSteps"][0]["userMessage"])
        self.assertEqual(self.host.reports(), ["queued"])

    def test_the_hook_script_itself_never_ends_with_a_failing_status(self):
        for payload in (self.event("PreInvocation", invocationNum=0), "not json {", "", [1, 2]):
            self.assertEqual(self.host.bare(payload), (0, ""))
        # Not even when it was started wrongly.
        self.assertEqual(self.host.bare(self.event("PreInvocation", invocationNum=0), arguments=()), (0, ""))

    def test_nothing_a_hook_meets_fails_or_blocks_the_turn(self):
        ended = dict(terminationReason="NO_TOOL_CALL", fullyIdle=True, executionNum=0, continuationActive=False)
        payloads = [self.event("SessionStart"), self.event("PreInvocation", invocationNum=0),
                    self.event("Stop", **ended)]
        for payload in payloads:
            self.assertEqual(self.host.hook(payload), (0, ""))
        for junk in ("not json {", "", [1, 2]):
            self.assertEqual(self.host.hook(junk), (0, ""))
            self.assertEqual(self.host.hook(junk, gate="pending", pattern=FIRST), (0, ""))
        self.assertEqual(self.host.hook(payloads[1], env={"XSM_PYTHON_CANDIDATES": "/nonexistent/python"}), (0, ""))
        bridge = self.host.start()
        self.host.hook(self.event("SessionStart"))
        self.host.live(1)
        bridge.kill()
        bridge.wait()
        for payload in payloads:
            self.assertEqual(self.host.hook(payload), (0, ""))


if __name__ == "__main__":
    unittest.main()
