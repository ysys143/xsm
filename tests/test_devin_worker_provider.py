"""Devin as an owned native worker, through the engine: a real binding install, the real frontend, a scripted `devin`."""
import json
import os
from pathlib import Path
import sys
from unittest import mock

from tests.acp_worker import AGENT, entries, methods
from tests.test_xsm import TempState

RUNTIME = "devin"
VERSION, OLD_VERSION = "devin 3000.15.14 (cfa79668e1a5)", "devin 3000.1.0 (0123456789ab)"
SESSIONS = ("melted-fahrenheit", "sideways-brake", "moored-limit")
REPORT = ["HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "DEVIN_TRACEPARENT",
          "DEVIN_PROJECT_DIR", "XSM_WORKER", "XSM_OWNED_CONTROL_FD", "ANTIGRAVITY_CONVERSATION_ID", "XSM_HOME"]
VARIABLE, PARENT_LEAK = "XSM_DEVIN", {"DEVIN_TRACEPARENT": "00-parent-trace", "DEVIN_PROJECT_DIR": "/parent"}


class WorkerProviderTest(TempState):
    def profile(self):
        """A profile laid out as <profile>/config/devin beside <profile>/data."""
        root = Path(self.tmp, "profile").resolve()
        (root / "data").mkdir(parents=True)
        return str(root / "config" / RUNTIME), {"XDG_CONFIG_HOME": str(root / "config"), "XDG_DATA_HOME": str(root / "data")}

    def setUp(self):
        super().setUp()
        from xsm import host_install, registry, workers
        self.owner = registry.upsert("codex", self.tmp + "/owner", "native-owner", os.getpid(), self.tmp)
        self.home, self.selected = self.profile()
        host_install.apply(RUNTIME, self.home)
        self.log = os.path.join(self.tmp, "agent.log")
        self.binary = Path(self.tmp, "native-" + RUNTIME)
        self.install_binary(VERSION)
        environment = {key: "" for _, keys in workers.FRAMEWORKS for key in keys}
        environment[VARIABLE] = str(self.binary)
        patcher = mock.patch.dict(os.environ, environment)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.worker = workers.create_owned(RUNTIME, caller=self.owner, name="native-" + RUNTIME, home=self.home)

    def install_binary(self, version):
        self.binary.write_text("#!%s -B\nimport sys\nif sys.argv[1:] == ['--version']:\n    print(%r)\n"
                               "    raise SystemExit(0)\n%s" % (sys.executable, version, AGENT))
        self.binary.chmod(0o700)

    def agent(self, session, **more):
        return mock.patch.dict(os.environ, {"FAKE_ACP": json.dumps(dict(more, session=session, log=self.log, report=REPORT))})

    def run_turn(self, prompt, session, request="one", work="work", **kwargs):
        from xsm import workers
        with self.agent(session):
            return workers.run_owned("native-" + RUNTIME, self.owner, prompt, work_context=work, request_id=request,
                                     reply_sender=lambda worker, row: workers.publish_owned(worker, row, wake=False), **kwargs)

    def test_a_turn_binds_its_own_session_reuses_it_for_the_followup_and_stores_the_reply(self):
        from xsm import registry, workers
        first = self.run_turn("first task", SESSIONS[0])
        self.assertEqual((first["status"], first["result"]["native_session_id"], first["result"]["body"]),
                         ("reply-stored", SESSIONS[0], "native answer"))
        self.assertEqual(methods(self.log), ["initialize", "session/new", "session/prompt"])
        # The same work context resumes it: the agent is asked to load that session, not to make one.
        second = self.run_turn("second task", SESSIONS[1], request="two")
        self.assertEqual(second["result"]["native_session_id"], SESSIONS[0])
        self.assertEqual(methods(self.log)[3:], ["initialize", "session/load", "session/prompt"])
        # Another work context is another conversation of the same service.
        separate = self.run_turn("other task", SESSIONS[2], request="three", work="separate")
        self.assertEqual(separate["result"]["native_session_id"], SESSIONS[2])
        repeated = self.run_turn("first task", SESSIONS[0])
        self.assertEqual(repeated["reply_id"], first["reply_id"])
        self.assertEqual(methods(self.log).count("session/prompt"), 3, "a replayed request must not run the model again")
        self.assertEqual(workers.owned_status("native-" + RUNTIME, self.owner, "one")["result"], first["result"])
        self.assertEqual(registry.by_session(RUNTIME, SESSIONS[0])["state"], "ended")

    def test_the_agent_runs_in_the_selected_profile_without_the_parents_identity_or_billing_keys(self):
        leak = dict(PARENT_LEAK, ANTHROPIC_API_KEY="fixture", OPENAI_API_KEY="fixture", XSM_WORKER="parent",
                    XDG_CONFIG_HOME="/somewhere/else", XDG_DATA_HOME="/somewhere/else")
        with mock.patch.dict(os.environ, leak):
            result = self.run_turn("task", SESSIONS[0])
        self.assertEqual(result["status"], "reply-stored")
        seen = [entry["start"] for entry in entries(self.log) if entry.get("start", {}).get("argv") == self.argv_tail()][0]
        report = seen["environment"]
        for name in ["ANTHROPIC_API_KEY", "OPENAI_API_KEY", "XSM_WORKER", "XSM_OWNED_CONTROL_FD"] + list(PARENT_LEAK):
            self.assertIsNone(report[name], name)
        self.assertEqual((seen["fd_variable"], seen["descriptor_open"]), (False, False))
        self.assertEqual(report["XSM_HOME"], str(Path(os.environ["XSM_HOME"])))
        self.check_profile(report)

    def argv_tail(self):
        return ["acp", "--process-model=in-process"]

    def check_profile(self, report):
        self.assertEqual((report["XDG_CONFIG_HOME"], report["XDG_DATA_HOME"]),
                         (self.selected["XDG_CONFIG_HOME"], self.selected["XDG_DATA_HOME"]))

    def test_an_executable_that_is_too_old_or_unverifiable_never_runs_a_model(self):
        for version in (OLD_VERSION, "something else"):
            self.install_binary(version)
            result = self.run_turn("must not execute", SESSIONS[0], request="r-" + str(len(version)))
            self.assertEqual((result["status"], result["result"]), ("error", None), version)
            self.assertEqual(entries(self.log), [])
            self.assertIsNone(result["context"].get("unknown_request"))

    def test_a_profile_must_carry_the_owned_binding_and_the_executable_must_come_from_the_operator(self):
        from xsm import workers
        other, _ = self.profile_elsewhere()
        with self.assertRaisesRegex(workers.WorkerError, "owned xsm binding"):
            workers.create_owned(RUNTIME, caller=self.owner, name="unmanaged", home=other)
        with mock.patch.dict(os.environ, {VARIABLE: "relative-" + RUNTIME}), \
                self.assertRaisesRegex(workers.WorkerError, "operator PATH"):
            workers.create_owned(RUNTIME, caller=self.owner, name="bad-executable", home=self.home)
        with self.assertRaisesRegex(workers.WorkerError, "profile"):
            workers.create_owned(RUNTIME, caller=self.owner, name="odd", home=self.tmp + "/not-a-profile")

    BAD_LAYOUT = "data folder"

    def badly_laid_out(self):
        """A profile whose config folder does not show where its sign-in and sessions are."""
        return str(Path(self.tmp, "no-data").resolve() / "config" / RUNTIME)

    def test_a_profile_laid_out_so_the_cli_could_not_be_pointed_at_it_is_refused(self):
        from xsm import host_install, workers
        home = self.badly_laid_out()
        host_install.apply(RUNTIME, home)
        with self.assertRaisesRegex(workers.WorkerError, self.BAD_LAYOUT):
            workers.create_owned(RUNTIME, caller=self.owner, name="badly-laid-out", home=home)

    def profile_elsewhere(self):
        root = Path(self.tmp, "unmanaged").resolve()
        (root / "data").mkdir(parents=True)
        return str(root / "config" / RUNTIME), {}

    def test_a_service_whose_binding_changed_after_admission_refuses_to_run(self):
        from xsm import workers
        record = workers.load("native-" + RUNTIME)
        record["native_provider"]["frontend_sha256"] = "0" * 64
        workers.save(record)
        result = self.run_turn("must not execute", SESSIONS[0])
        self.assertEqual((result["status"], result["result"], entries(self.log)), ("error", None, []))
        self.assertIn("binding changed", result.get("error") or str(result))

    def test_the_catalog_lists_the_runtime_for_the_owned_tool_and_the_command_line(self):
        from xsm import cli, native_workers, operation_schema
        self.assertIn(RUNTIME, native_workers.runtimes())
        owned = next(tool for tool in operation_schema.TOOLS if tool["name"] == "xsm_owned")
        self.assertIn(RUNTIME, owned["inputSchema"]["properties"]["runtime"]["enum"])
        self.assertEqual(cli.build_parser().parse_args(["owned", "create", "x", "--runtime", RUNTIME]).runtime, RUNTIME)
