"""The Devin binding as processes: the real launchers, bridge and hook, with a test standing in for the CLI."""
import glob
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import unittest
import unittest.mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from host_bridge import Host, ROOT


def load(name):
    spec = importlib.util.spec_from_file_location("devin_" + name, ROOT / "integrations/devin" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class DevinMappingTest(unittest.TestCase):
    def setUp(self):
        self.hook = load("hook")
        self.previous = os.environ.get("DEVIN_PROJECT_DIR")
        os.environ["DEVIN_PROJECT_DIR"] = "/work"

    def tearDown(self):
        if self.previous is None:
            os.environ.pop("DEVIN_PROJECT_DIR", None)
        else:
            os.environ["DEVIN_PROJECT_DIR"] = self.previous

    def test_each_event_becomes_one_bridge_request(self):
        ask = lambda event, **more: self.hook.request({"hook_event_name": event, "session_id": "s", **more})
        self.assertEqual(ask("SessionStart", source="startup"), {"event": "start", "session": "s", "cwd": "/work"})
        self.assertEqual(ask("UserPromptSubmit", prompt="p"),
                         {"event": "boundary", "turn": True, "session": "s", "cwd": "/work"})
        self.assertEqual(ask("PostToolUse", tool_name="exec"), {"event": "boundary", "session": "s", "cwd": "/work"})
        self.assertEqual(ask("SessionEnd", reason="clear"), {"event": "end", "session": "s"})
        self.assertIsNone(ask("PreToolUse"))
        self.assertIsNone(ask("PermissionRequest"))
        self.assertIsNone(self.hook.request({"hook_event_name": "SessionStart"}))

    def test_stop_may_continue_only_when_no_stop_hook_already_kept_the_turn(self):
        ask = lambda **more: self.hook.request({"hook_event_name": "Stop", "session_id": "s", **more})
        self.assertTrue(ask(stop_hook_active=False)["may_continue"])
        self.assertFalse(ask(stop_hook_active=True)["may_continue"])
        self.assertFalse(ask()["may_continue"])

    def test_output_is_devins_own_hook_shape_and_never_a_decision_outside_stop(self):
        out = self.hook.output
        self.assertEqual(out({"hook_event_name": "UserPromptSubmit"}, {"inject": "text"}),
                         {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "text"}})
        self.assertEqual(out({"hook_event_name": "PostToolUse"}, {"inject": "text"}),
                         {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": "text"}})
        self.assertEqual(out({"hook_event_name": "Stop"}, {"continue": "text"}), {"decision": "block", "reason": "text"})
        for event in ("SessionStart", "UserPromptSubmit", "PostToolUse", "SessionEnd"):
            self.assertIsNone(out({"hook_event_name": event}, {"continue": "text"}))
            self.assertIsNone(out({"hook_event_name": event}, {}))
        self.assertIsNone(out({"hook_event_name": "Stop"}, {"inject": "text"}))


class DevinBindingTest(unittest.TestCase):
    def setUp(self):
        self.host = Host("devin")
        self.data = os.path.join(self.host.temp, "data")
        self.host.env.update(XDG_DATA_HOME=self.data, DEVIN_PROJECT_DIR=str(ROOT))
        self.addCleanup(self.host.close)

    def store(self):
        folder = os.path.join(self.data, "devin/cli")
        os.makedirs(folder, exist_ok=True)
        database = sqlite3.connect(os.path.join(folder, "sessions.db"))
        database.execute("create table if not exists message_nodes (row_id integer primary key, session_id text, "
                         "node_id integer, parent_node_id integer, chat_message text, created_at text, metadata text)")
        database.commit()
        return database

    def record(self, session, text, role="system", source="hooks"):
        database = self.store()
        database.execute("insert into message_nodes (session_id, chat_message) values (?, ?)", (session, json.dumps(
            {"role": role, "content": text, "metadata": {"telemetry": {"source": source}}})))
        database.commit()
        database.close()

    def event(self, name, session="s1", **more):
        return {"hook_event_name": name, "session_id": session, **more}

    def test_a_session_registers_receives_at_its_prompt_and_acknowledges_through_the_tool(self):
        self.store().close()
        bridge = self.host.start()
        names = [tool["name"] for tool in self.host.rpc(bridge, "tools/list")["result"]["tools"]]
        self.assertIn("xsm_send", names)
        self.assertEqual(self.host.tool(bridge, "xsm_inbox")[0], "error")
        self.assertEqual(self.host.hook(self.event("SessionStart", source="startup")), (0, ""))
        record, = self.host.live(1)
        self.assertEqual((record["runtime"], os.path.realpath(record["cwd"])), ("devin", os.path.realpath(ROOT)))
        self.assertTrue(self.host.bound(bridge, "s1"))
        self.assertEqual(self.host.hook(self.event("UserPromptSubmit", prompt="hi")), (0, ""))
        self.host.send(record["ref"], "from a peer")
        status, out = self.host.hook(self.event("UserPromptSubmit", prompt="next"))
        answer = json.loads(out)["hookSpecificOutput"]
        self.assertEqual((status, answer["hookEventName"]), (0, "UserPromptSubmit"))
        text = answer["additionalContext"]
        self.assertTrue(text.startswith("[XSM peer context "))
        self.assertIn("from a peer", text)
        self.assertEqual(self.host.reports(seconds=0.5), [])
        # Only Devin's own record of hook-given text admits it; the assistant repeating it does not.
        self.record("s1", text, role="assistant", source="assistant")
        self.assertEqual(self.host.reports(seconds=0.5), [])
        self.record("s1", text)
        self.assertEqual(self.host.reports(), ["admitted"])
        token = json.loads(text.split("call xsm_ack with tokens: ")[1].split(".")[0])[0]
        status, acked = self.host.tool(bridge, "xsm_ack", {"tokens": [token]})
        self.assertEqual((status, len(acked["acked"])), ("ok", 1))

    def test_unseen_text_is_given_again_and_an_unreadable_store_is_only_queued(self):
        self.store().close()
        bridge = self.host.start()
        self.host.hook(self.event("SessionStart"))
        ref = self.host.live(1)[0]["ref"]
        self.host.send(ref, "never recorded")
        first = json.loads(self.host.hook(self.event("UserPromptSubmit"))[1])
        self.assertTrue(self.host.wait_marker(seconds=8))
        self.assertEqual(self.host.reports(seconds=0.2), [])
        second = json.loads(self.host.hook(self.event("UserPromptSubmit"))[1])
        self.assertIn("never recorded", second["hookSpecificOutput"]["additionalContext"])
        self.assertNotEqual(first, second)
        self.record("s1", second["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.host.reports(), ["admitted"])
        # With the store gone there is nothing to check a delivery against.
        os.unlink(os.path.join(self.data, "devin/cli/sessions.db"))
        self.host.send(ref, "store is gone")
        third = json.loads(self.host.hook(self.event("UserPromptSubmit"))[1])
        self.assertIn("store is gone", third["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.host.reports(count=2), ["admitted", "queued"])
        self.assertEqual(bridge.poll(), None)

    def test_a_tool_boundary_starts_no_python_until_mail_is_waiting(self):
        self.store().close()
        self.host.start()
        self.host.hook(self.event("SessionStart"))
        ref = self.host.live(1)[0]["ref"]
        seen = os.path.join(self.host.temp, "python-ran")
        wrapper = os.path.join(self.host.temp, "python")
        with open(wrapper, "w") as stream:
            stream.write("#!/bin/sh\ntouch '%s'\nexec '%s' \"$@\"\n" % (seen, sys.executable))
        os.chmod(wrapper, stat.S_IRWXU)
        counted = {"XSM_PYTHON_CANDIDATES": wrapper}
        post = self.event("PostToolUse", tool_name="exec", tool_response={"output": "x" * 100000})
        self.assertEqual(self.host.hook(post, gate="pending", env=counted), (0, ""))
        self.assertFalse(os.path.exists(seen))
        self.host.send(ref, "arrives during a tool")
        self.assertTrue(self.host.wait_marker())
        status, out = self.host.hook(post, gate="pending", env=counted)
        self.assertTrue(os.path.exists(seen))
        answer = json.loads(out)["hookSpecificOutput"]
        self.assertEqual((status, answer["hookEventName"]), (0, "PostToolUse"))
        self.assertIn("arrives during a tool", answer["additionalContext"])

    def test_stop_hands_over_waiting_mail_once_and_leaves_a_kept_turn_alone(self):
        self.store().close()
        self.host.start()
        self.host.hook(self.event("SessionStart"))
        ref = self.host.live(1)[0]["ref"]
        self.assertEqual(self.host.hook(self.event("Stop", stop_hook_active=False)), (0, ""))
        self.host.send(ref, "fyi", wake="never")
        self.assertFalse(self.host.wait_marker(seconds=0.8))
        self.assertEqual(self.host.hook(self.event("Stop", stop_hook_active=False)), (0, ""))
        self.host.send(ref, "must be read before idle")
        self.assertTrue(self.host.wait_marker())
        self.assertEqual(self.host.hook(self.event("Stop", stop_hook_active=True)), (0, ""))
        status, out = self.host.hook(self.event("Stop", stop_hook_active=False))
        answer = json.loads(out)
        self.assertEqual((status, answer["decision"]), (0, "block"))
        self.assertIn("must be read before idle", answer["reason"])
        # The FYI did not keep the turn going by itself; it rides along once something else does.
        self.assertIn("fyi", answer["reason"])
        self.record("s1", answer["reason"], role="user", source="system_note")
        self.assertEqual(self.host.reports(count=2), ["admitted", "admitted"])

    def test_session_end_closes_participation_and_a_new_session_takes_the_bridge(self):
        self.store().close()
        bridge = self.host.start()
        self.host.hook(self.event("SessionStart"))
        first = self.host.live(1)[0]["ref"]
        self.assertEqual(self.host.hook(self.event("SessionEnd", reason="prompt_input_exit")), (0, ""))
        self.assertEqual(self.host.live(0), [])
        self.assertTrue(self.host.bound(bridge, None))
        self.host.hook(self.event("SessionStart", session="s2"))
        record, = self.host.live(1)
        self.assertNotEqual(record["ref"], first)

    def test_two_sessions_of_one_daemon_each_reach_their_own_bridge(self):
        self.store().close()
        one = self.host.start(env={"DEVIN_TRACEPARENT": "00-aaaa-01"})
        two = self.host.start(env={"DEVIN_TRACEPARENT": "00-bbbb-01"})
        self.host.hook(self.event("SessionStart", session="s-two"), env={"DEVIN_TRACEPARENT": "00-bbbb-01"})
        self.assertTrue(self.host.bound(two, "s-two"))
        self.assertIsNone(self.host.beacon(one)["session"])
        self.host.hook(self.event("SessionStart", session="s-one"), env={"DEVIN_TRACEPARENT": "00-aaaa-01"})
        self.assertTrue(self.host.bound(one, "s-one"))
        # A trace no bridge carries, and a session with no trace beside two that have one: neither is guessed.
        self.host.hook(self.event("SessionStart", session="s-three"), env={"DEVIN_TRACEPARENT": "00-cccc-01"})
        self.host.hook(self.event("SessionStart", session="s-four"))
        self.assertEqual(len(self.host.live(3, seconds=1.5)), 2)
        self.assertEqual((self.host.beacon(one)["session"], self.host.beacon(two)["session"]), ("s-one", "s-two"))

    def test_a_bridge_the_host_replaced_mid_conversation_finds_its_conversation_from_the_hooks_note(self):
        """Measured 2026-12-06: after about half an hour idle Devin ended its MCP child and started a new one
        while the prompt's hook had just run, so the tool calls of that turn reached a bridge no hook had met."""
        self.store().close()
        trace = {"DEVIN_TRACEPARENT": "00-aaaa-01"}
        first = self.host.start(env=trace)
        self.host.hook(self.event("SessionStart"), env=trace)
        before, = self.host.live(1)
        first.stdin.close()
        first.wait(timeout=15)
        self.assertEqual(self.host.live(0, seconds=10), [])
        second = self.host.start(env=trace)
        # It binds on its own at start: no hook and no tool call has come.
        self.assertTrue(self.host.bound(second, "s1"))
        status, result = self.host.tool(second, "xsm_inbox")
        self.assertEqual(status, "ok", result)
        self.assertEqual([record["ref"] for record in self.host.live(1)], [before["ref"]])
        # A note that appears after the bridge started is found by the first tool call.
        later = {"DEVIN_TRACEPARENT": "00-dddd-01"}
        waiting = self.host.start(env=later)
        self.assertEqual(self.host.tool(waiting, "xsm_inbox")[0], "error")
        import xsm_hook_client
        with unittest.mock.patch.dict(os.environ, {"XSM_HOST_RENDEZVOUS": self.host.meeting}):
            xsm_hook_client.remember("devin", os.path.realpath(self.host.home), {"event": "boundary", "session": "s9", "cwd": str(ROOT)},
                                     {"trace": "00-dddd-01"})
        self.assertEqual(self.host.tool(waiting, "xsm_inbox")[0], "ok")
        self.assertTrue(self.host.bound(waiting, "s9"))
        # Another conversation's trace, and none, are not this one's.
        other = self.host.start(env={"DEVIN_TRACEPARENT": "00-bbbb-01"})
        self.assertEqual(self.host.tool(other, "xsm_inbox")[0], "error")
        bare = self.host.start()
        self.assertEqual(self.host.tool(bare, "xsm_inbox")[0], "error")
        # Once the conversation ends the note goes, and a later process of that trace is not connected.
        self.host.hook(self.event("SessionEnd", reason="prompt_input_exit"), env=trace)
        self.assertEqual([record["native_conversation"] for record in self.host.live(1)], ["s9"])
        self.assertEqual(len(glob.glob(os.path.join(self.host.meeting, "h-*"))), 1)
        late = self.host.start(env=trace)
        self.assertEqual(self.host.tool(late, "xsm_inbox")[0], "error")
        # A bridge that was killed leaves its files; the next one to start clears them away, and only them.
        self.assertTrue(os.path.exists(os.path.join(self.host.meeting, "b-%d.json" % second.pid)))
        second.kill()
        second.wait()
        survivor = self.host.start()
        self.assertFalse(os.path.exists(os.path.join(self.host.meeting, "b-%d.json" % second.pid)))
        self.assertFalse(os.path.exists(os.path.join(self.host.meeting, "b-%d.sock" % second.pid)))
        for running in (other, bare, waiting, survivor):
            self.assertTrue(os.path.exists(os.path.join(self.host.meeting, "b-%d.json" % running.pid)))
        # A host that sends no key leaves no note at all.
        self.host.hook(self.event("SessionStart", session="s2"))
        self.assertEqual(len(glob.glob(os.path.join(self.host.meeting, "h-*"))), 1)

    def test_the_hook_script_itself_never_ends_with_a_failing_status(self):
        for payload in (self.event("UserPromptSubmit"), "not json {", "", [1, 2]):
            self.assertEqual(self.host.bare(payload), (0, ""))
        # Not even when it was started wrongly.
        self.assertEqual(self.host.bare(self.event("UserPromptSubmit"), arguments=()), (0, ""))

    def test_nothing_a_hook_meets_fails_or_blocks_the_turn(self):
        payloads = [self.event(name) for name in ("SessionStart", "UserPromptSubmit", "PostToolUse", "SessionEnd")]
        payloads.append(self.event("Stop", stop_hook_active=False))
        # No bridge at all.
        for payload in payloads:
            self.assertEqual(self.host.hook(payload), (0, ""))
        self.assertEqual(self.host.hook("not json {"), (0, ""))
        self.assertEqual(self.host.hook(""), (0, ""))
        self.assertEqual(self.host.hook([1, 2]), (0, ""))
        # A launcher with nothing to run, no python, or a script that ends with the status a host reads as "block".
        self.assertEqual(self.host.hook(payloads[1], script="integrations/devin/absent.py"), (0, ""))
        self.assertEqual(self.host.hook(payloads[1], env={"XSM_PYTHON_CANDIDATES": "/nonexistent/python"}), (0, ""))
        blocker = os.path.join(self.host.temp, "blocker.py")
        with open(blocker, "w") as stream:
            stream.write("import sys\nsys.exit(2)\n")
        relative = os.path.relpath(blocker, ROOT)
        self.assertEqual(self.host.hook(payloads[1], script=relative), (0, ""))
        # A bridge that died after it was found.
        bridge = self.host.start()
        self.host.hook(self.event("SessionStart"))
        self.host.live(1)
        bridge.kill()
        bridge.wait()
        for payload in payloads:
            self.assertEqual(self.host.hook(payload), (0, ""))


if __name__ == "__main__":
    unittest.main()
