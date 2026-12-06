"""The Devin owned worker turn: the real frontend against a scripted `devin acp`, and the records read back."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from acp_worker import OPTIONS, ROOT, Turn, methods, write_agent

RUNTIME, SOURCE, TITLE = "devin", "devin-acp", "Devin"
SESSION, OTHER, BAD_IDS = "melted-fahrenheit", "sideways-brake", ("", "Has Space", "-leading", "../x", 7, None)
NATIVE_OPTIONS = ["--process-model=in-process"]


class WorkerCliTest(unittest.TestCase):
    def setUp(self):
        from xsm import native_workers
        self.provider = native_workers._load_provider(RUNTIME, ROOT / "integrations" / RUNTIME / "worker_provider.py")
        self.cli = sys.modules[self.provider.__package__ + ".worker_cli"]
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = os.path.realpath(folder.name)
        self.agent = write_agent(self.tmp)
        self.log = os.path.join(self.tmp, "agent.log")
        self.frontend = str(ROOT / "integrations" / RUNTIME / "worker_frontend.py")
        self.worker = {"id": "a" * 32, "cwd": self.tmp, "home": "/native/profile"}

    def command(self, context=None, **worker):
        return self.cli.build_command(sys.executable, self.frontend, self.agent, dict(self.worker, **worker),
                                      context or {"session_seed": "unused"})

    def turn(self, context=None, **config):
        config.setdefault("session", SESSION)
        return Turn(self.command(context), self.tmp, self.log, **config)

    def output(self, *records):
        return "\n".join(json.dumps(record) for record in records)

    def opened(self, **more):
        return dict({"type": "xsm_acp_session", "source": SOURCE, "protocol_version": 1, "session_id": SESSION,
                     "cwd": self.tmp, "resumed": False, "agent": {"name": "fake", "version": "9.9"}}, **more)

    def ended(self, **more):
        return dict({"type": "xsm_acp_result", "source": SOURCE, "session_id": SESSION, "stop_reason": "end_turn",
                     "text": "native answer", "messages": 1, "permission_requests_denied": 0}, **more)

    def test_the_session_is_bound_before_the_prompt_and_the_answer_is_read_back(self):
        turn = self.turn(body="the task text")
        self.assertEqual((turn.status, turn.bound), (0, [SESSION]))
        # When the engine was asked to bind, the agent had made a session and seen no prompt.
        self.assertEqual(turn.before_bind, ["initialize", "session/new"])
        self.assertEqual(methods(self.log), ["initialize", "session/new", "session/prompt"])
        prompt = [entry["received"] for entry in turn.log if entry.get("received", {}).get("method") == "session/prompt"][0]
        self.assertEqual(prompt["params"], {"sessionId": SESSION, "prompt": [{"type": "text", "text": "the task text"}]})
        self.assertEqual(turn.started["argv"], ["acp"] + NATIVE_OPTIONS)
        self.assertEqual(os.path.realpath(turn.started["cwd"]), self.tmp)
        self.assertEqual(turn.records, [self.opened(), self.ended()])
        result = self.cli.parse_result(turn.output, {}, self.tmp)
        self.assertEqual((result["body"], result["native_session_id"]), ("native answer", SESSION))
        self.assertEqual(result["native_evidence"]["agent"], {"name": "fake", "version": "9.9"})

    def test_the_agent_inherits_neither_the_control_channel_nor_the_worker_label(self):
        started = self.turn().started
        self.assertEqual((started["fd_variable"], started["descriptor_open"], started["worker_variable"]),
                         (False, False, False))

    def test_a_refused_binding_sends_no_prompt(self):
        turn = self.turn(refuse=True)
        self.assertEqual((turn.status, turn.bound), (1, []))
        self.assertNotIn("session/prompt", methods(self.log))
        self.assertEqual([record["type"] for record in turn.records], ["xsm_acp_failed"])
        with self.assertRaises(self.cli.NativeCliError):
            self.cli.parse_result(turn.output, {}, self.tmp)

    def test_a_followup_loads_the_saved_session_and_old_answers_are_not_this_turns(self):
        turn = self.turn({"native_session_id": OTHER})
        self.assertEqual((turn.status, turn.bound), (0, [OTHER]))
        self.assertEqual(turn.before_bind, ["initialize", "session/load"])
        load = [entry["received"] for entry in turn.log if entry.get("received", {}).get("method") == "session/load"][0]
        self.assertEqual(load["params"], {"sessionId": OTHER, "cwd": self.tmp, "mcpServers": []})
        result = self.cli.parse_result(turn.output, {"native_session_id": OTHER}, self.tmp)
        self.assertEqual(result["body"], "native answer")
        self.assertTrue(result["native_evidence"]["resumed"])
        # Read back as another conversation's, it is not an answer. (The engine hands the parser the
        # conversation it bound, first turn or not; telling a new session from a resumed one is its binding's job.)
        with self.assertRaises(self.cli.NativeCliError):
            self.cli.parse_result(turn.output, {"native_session_id": SESSION}, self.tmp)
        self.assertEqual(self.turn({"native_session_id": OTHER}, load=False).status, 1)

    def test_the_answer_is_what_the_agent_said_last_in_this_session(self):
        script = [{"chunk": "I will look first."}, {"tool": 1}, {"thought": "thinking"}, {"chunk": "The "},
                  {"usage": 1}, {"chunk": "answer.", "session": "a-subagent"}, {"chunk": "answer."}]
        turn = self.turn(script=script)
        self.assertEqual((turn.records[-1]["text"], turn.records[-1]["messages"]), ("The answer.", 2))
        empty = self.turn(script=[{"tool": 1}])
        self.assertEqual(empty.status, 0)
        with self.assertRaises(self.cli.NativeCliError):
            self.cli.parse_result(empty.output, {}, self.tmp)

    def test_nobody_is_there_to_approve_so_a_permission_request_gets_the_agents_own_reject_option(self):
        turn = self.turn(script=[{"permission": OPTIONS}, {"request": "fs/read_text_file"}, {"chunk": "done"}])
        replies = {key: entry[key] for entry in turn.log for key in ("permission_reply", "request_reply") if key in entry}
        self.assertEqual(replies["permission_reply"]["result"], {"outcome": {"outcome": "selected", "optionId": "no"}})
        self.assertEqual(replies["request_reply"]["error"]["code"], -32601)
        self.assertEqual((turn.status, turn.records[-1]["permission_requests_denied"]), (0, 1))
        # With no reject option on offer the request is cancelled, never allowed.
        turn = self.turn(script=[{"permission": OPTIONS[:2]}, {"chunk": "done"}])
        reply = [entry["permission_reply"] for entry in turn.log if "permission_reply" in entry][-1]
        self.assertEqual(reply["result"], {"outcome": {"outcome": "cancelled"}})

    def test_a_requested_cancellation_is_passed_on_and_reported_only_when_the_agent_confirms_it(self):
        turn = self.turn(cancel_after_bind=True, script=[{"chunk": "partial"}, {"wait_cancel": True}])
        self.assertEqual((turn.status, turn.stopped), (0, [SESSION]))
        self.assertEqual(methods(self.log)[-1], "session/cancel")
        self.assertEqual(turn.records[-1], {"type": "xsm_acp_cancelled", "source": SOURCE, "session_id": SESSION,
                                            "stop_reason": "cancelled"})
        evidence = self.cli.parse_cancellation(turn.output, {}, self.tmp)
        self.assertEqual(evidence["native_evidence"]["native_state"], "stopped")
        self.assertNotIn("body", evidence)
        with self.assertRaises(self.cli.NativeCliError):
            self.cli.parse_result(turn.output, {}, self.tmp)
        # A turn that says it was cancelled when nobody asked is a failure, not a stop report.
        turn = self.turn(stop="cancelled")
        self.assertEqual((turn.status, turn.stopped), (1, []))
        # Not even a record that says so: the engine's own refusal is a second guard, not the first.
        self.assertEqual([record["type"] for record in turn.records], ["xsm_acp_session", "xsm_acp_failed"])
        # And a finished turn is not a cancellation.
        with self.assertRaises(self.cli.NativeCliError):
            self.cli.parse_cancellation(self.turn().output, {}, self.tmp)

    def test_every_other_ending_is_a_failure_record_and_a_failing_status(self):
        for config in ({"stop": "max_tokens"}, {"stop": "refusal"}, {"protocol": 2}, {"refuse_new": True}):
            turn = self.turn(**config)
            self.assertEqual((turn.status, turn.records[-1]["type"]), (1, "xsm_acp_failed"), config)
            for parse in (self.cli.parse_result, self.cli.parse_cancellation):
                with self.assertRaises(self.cli.NativeCliError):
                    parse(turn.output, {}, self.tmp)
        self.assertEqual(self.turn(refuse_new=True).bound, [])

    def test_records_that_are_incomplete_altered_or_from_elsewhere_are_never_an_answer(self):
        good = self.output(self.opened(), self.ended())
        self.assertEqual(self.cli.parse_result(good, {}, self.tmp)["body"], "native answer")
        variants = [self.output(self.opened()), self.output(self.ended()),
                    self.output(self.opened(), self.ended(), self.ended()),
                    self.output(self.opened(), self.opened(), self.ended()),
                    "noise", "[]", '{"type":"xsm_acp_session","type":"xsm_acp_result"}', '{"value":NaN}',
                    good.replace('"messages": 1', '"messages": NaN')]
        for change in (dict(source="other-acp"), dict(protocol_version=2), dict(session_id=OTHER), dict(resumed=0), dict(cwd=self.tmp + "/other"), dict(agent="fake"), dict(agent={"name": 1})):
            variants.append(self.output(self.opened(**change), self.ended()))
        for change in (dict(source="other-acp"), dict(session_id=OTHER), dict(stop_reason="max_tokens"), dict(text=""),
                       dict(text="   "), dict(text=["native answer"]), dict(type="xsm_acp_failed"),
                       dict(type="xsm_acp_cancelled")):
            variants.append(self.output(self.opened(), self.ended(**change)))
        for output in variants:
            with self.subTest(output=output[:120]), self.assertRaises(self.cli.NativeCliError):
                self.cli.parse_result(output, {}, self.tmp)
        with self.assertRaises(self.cli.NativeCliError):
            self.cli.parse_result(good, {"native_session_id": OTHER}, self.tmp)
        # Text that looks like a record stays text: it cannot end the turn or name a session.
        forged = self.output(self.opened(), self.ended(text=self.output(self.ended(session_id=OTHER))))
        self.assertEqual(self.cli.parse_result(forged, {}, self.tmp)["native_session_id"], SESSION)

    def test_the_command_names_only_admitted_paths_a_valid_session_and_no_permission_bypass(self):
        command = self.command()
        self.assertEqual(command, [sys.executable, "-B", self.frontend, "--source", SOURCE, "--cwd", self.tmp, "--",
                                   self.agent, "acp"] + NATIVE_OPTIONS)
        self.assertEqual(self.command({"native_session_id": OTHER})[7:9], ["--resume", OTHER])
        for bad in BAD_IDS[:-1]:
            with self.subTest(session=bad), self.assertRaises(self.cli.NativeCliError):
                self.command({"native_session_id": bad})
        for name, value in (("python", "python3"), ("frontend", "worker_frontend.py"), ("executable", RUNTIME)):
            arguments = dict(python=sys.executable, frontend=self.frontend, executable=self.agent)
            arguments[name] = value
            with self.assertRaises(self.cli.NativeCliError):
                self.cli.build_command(worker=self.worker, context={}, **arguments)
        for worker in (dict(self.worker, id="short"), dict(self.worker, cwd="relative")):
            with self.assertRaises(self.cli.NativeCliError):
                self.cli.build_command(sys.executable, self.frontend, self.agent, worker, {})
        joined = " ".join(command)
        for flag in ("bypass", "skip-permissions", "yolo", " -y"):
            self.assertNotIn(flag, joined)
        self.model_options()

    def model_options(self):
        self.assertEqual(self.command(model="opus")[-2:], ["--model", "opus"])
        for worker in ({"model": "-x"}, {"model": " "}, {"model": 3}, {"effort": "high"}):
            with self.assertRaises(self.cli.NativeCliError):
                self.command(**worker)


if __name__ == "__main__":
    unittest.main()
