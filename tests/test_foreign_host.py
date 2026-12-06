"""xsm's Claude Code and Codex entry points step aside inside another agent CLI, and only there."""
import contextlib
import io
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_xsm import TempState


def table(*rows):
    """(pid, parent, name) rows into what one `ps` call gives."""
    return {pid: (parent, name) for pid, parent, name in rows}


class NearerTest(unittest.TestCase):
    def setUp(self):
        # A fresh module: the suite's shared base replaces `processes` on the one it loaded.
        import importlib
        sys.modules.pop("xsm.foreign_host", None)
        self.guard = importlib.import_module("xsm.foreign_host")
        self.addCleanup(sys.modules.pop, "xsm.foreign_host", None)

    def nearer(self, rows, environ=None, **options):
        return self.guard.nearer(table=table(*rows), start=10, environ=environ or {}, **options)

    def test_the_catalog_names_both_hosts_and_the_engine_names_neither(self):
        self.assertEqual(sorted(self.guard.catalog()), ["agy", "devin"])
        with open(self.guard.__file__, encoding="utf-8") as stream:
            source = stream.read()
        for name in self.guard.catalog():
            self.assertNotIn(name, source.lower().replace("devin does by default", ""))

    def test_another_cli_started_inside_a_claude_session_is_the_nearer_host(self):
        rows = [(10, 20, "sh"), (20, 30, "devin"), (30, 40, "zsh"), (40, 50, "claude"), (50, 1, "zsh")]
        self.assertEqual(self.nearer(rows), "devin")
        self.assertEqual(self.nearer(rows, {"CLAUDE_CODE_MESSAGING_SOCKET": "/tmp/cc-socks/40.sock"}), "devin")
        self.assertEqual(self.nearer([(10, 20, "sh"), (20, 30, "agy"), (30, 40, "codex"), (40, 1, "zsh")]), "agy")
        # The daemon that outlived the terminal it was started from.
        self.assertEqual(self.nearer([(10, 20, "devin"), (20, 1, "launchd")]), "devin")

    def test_a_claude_or_codex_started_inside_another_cli_stays_itself(self):
        self.assertIsNone(self.nearer([(10, 20, "zsh"), (20, 30, "claude"), (30, 40, "devin"), (40, 1, "zsh")]))
        self.assertIsNone(self.nearer([(10, 20, "codex"), (20, 30, "zsh"), (30, 40, "agy"), (40, 1, "zsh")]))
        # A Claude Code that runs as `node`: the pid its inbox socket is named after says it is one.
        rows = [(10, 20, "zsh"), (20, 30, "node"), (30, 40, "devin"), (40, 1, "zsh")]
        self.assertIsNone(self.nearer(rows, {"CLAUDE_CODE_MESSAGING_SOCKET": "/tmp/cc-socks/20.sock"}))
        self.assertEqual(self.nearer(rows), "devin")

    def test_no_other_cli_above_means_nothing_changes(self):
        self.assertIsNone(self.nearer([(10, 20, "zsh"), (20, 30, "claude"), (30, 1, "zsh")]))
        self.assertIsNone(self.nearer([(10, 20, "zsh"), (20, 1, "login")]))
        self.assertIsNone(self.nearer([(10, 20, "zsh")]))
        self.assertIsNone(self.nearer([]))

    def test_a_process_table_that_cannot_be_read_or_a_missing_catalog_means_nothing_changes(self):
        with mock.patch.object(self.guard, "processes", return_value=None):
            self.assertIsNone(self.guard.nearer(environ={}))
        with mock.patch.object(self.guard, "processes", side_effect=RuntimeError("ps broke")):
            self.assertIsNone(self.guard.nearer(environ={}))
        rows = [(10, 20, "devin"), (20, 1, "zsh")]
        with mock.patch.object(self.guard, "catalog", return_value={}):
            self.assertIsNone(self.nearer(rows))
        with mock.patch.object(self.guard, "CATALOG", self.guard.CATALOG.with_name("absent.json")):
            self.assertIsNone(self.nearer(rows))

    def test_the_hook_path_reads_no_process_table_without_a_host_variable(self):
        rows = [(10, 20, "devin"), (20, 1, "zsh")]
        with mock.patch.object(self.guard, "processes", return_value=table(*rows)) as read:
            self.assertIsNone(self.guard.nearer(hook=True, environ={"CLAUDE_CODE_SESSION_ID": "s"}, start=10))
            read.assert_not_called()
            self.assertEqual(self.guard.nearer(hook=True, environ={"DEVIN_PROJECT_DIR": "/work"}, start=10),
                             "devin")
            read.assert_called_once()
        self.assertEqual(self.nearer(rows, {"DEVIN_PROJECT_DIR": "/work"}, hook=True), "devin")
        self.assertEqual(self.nearer([(10, 20, "agy"), (20, 1, "zsh")],
                                     {"ANTIGRAVITY_CONVERSATION_ID": "c"}, hook=True), "agy")
        # The variable was inherited by a Claude started from that CLI's shell: still Claude's own.
        self.assertIsNone(self.nearer([(10, 20, "claude"), (20, 30, "devin"), (30, 1, "zsh")],
                                      {"DEVIN_PROJECT_DIR": "/work"}, hook=True))

    def test_one_ps_call_gives_the_whole_table(self):
        calls = []

        def ps(argv, *args, **kwargs):
            calls.append(argv)
            return "  10    20 /bin/zsh\n  20     1 /Users/someone/.local/bin/devin\n  30     1 /Applications/Some App/Helper\n"
        with mock.patch.object(self.guard.probe, "command", ps):
            self.assertEqual(self.guard.processes(), {10: (20, "zsh"), 20: (1, "devin"), 30: (1, "Helper")})
            self.assertEqual(self.guard.nearer(environ={}, start=10), "devin")
        self.assertEqual(len(calls), 2)


class EntryPointTest(TempState):
    def hook(self, payload, host):
        from xsm import foreign_host, receive
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), \
                mock.patch.object(foreign_host, "nearer", return_value=host), \
                contextlib.redirect_stdout(out):
            status = receive.main()
        return status, out.getvalue()

    def decisions(self):
        from xsm import paths
        try:
            with open(paths.path("decisions.jsonl"), encoding="utf-8") as stream:
                return [json.loads(line) for line in stream]
        except FileNotFoundError:
            return []

    def test_the_claude_hook_registers_nothing_and_prints_nothing_under_another_cli(self):
        from xsm import registry
        # What Devin hands a hook it imported from Claude Code's settings, in a shell that
        # inherited an outer Claude session's inbox socket.
        os.environ["CLAUDE_CODE_MESSAGING_SOCKET"] = "/tmp/cc-socks/%d.sock" % os.getpid()
        os.environ["CLAUDE_PROJECT_DIR"] = self.user_home
        self.addCleanup(os.environ.pop, "CLAUDE_PROJECT_DIR", None)
        start = {"hook_event_name": "SessionStart", "session_id": "tremendous-direction", "source": "startup"}
        prompt = {"hook_event_name": "UserPromptSubmit", "session_id": "tremendous-direction",
                  "prompt_id": "p1", "prompt": "<cross-session-message>[xsm v1 id=x]</cross-session-message>"}
        self.assertEqual(self.hook(start, "devin"), (0, ""))
        self.assertEqual(self.hook(prompt, "devin"), (0, ""))
        self.assertEqual(registry.raw_records(), [])
        rows = self.decisions()
        self.assertEqual([(row["event"], row["decision"]) for row in rows], [("SessionStart", "step-aside")])
        self.assertIn("devin", rows[0]["reason"])
        # The same input with no other CLI above is the phantom this guards against: a
        # Claude record for Devin's session under the outer Claude's pid.
        self.hook(start, None)
        phantom, = registry.raw_records()
        self.assertEqual((phantom["runtime"], phantom["session_id"], phantom["pid"]),
                         ("claude", "tremendous-direction", os.getpid()))

    def test_a_command_run_in_another_clis_shell_does_not_sign_as_the_session_outside(self):
        from xsm import foreign_host, registry
        home = os.path.join(self.user_home, ".claude")
        registry.upsert("claude", home, "outer-session", os.getpid(), self.user_home,
                        socket="/tmp/cc-socks/%d.sock" % os.getpid())
        os.environ.update(CLAUDE_CODE_SESSION_ID="outer-session", CLAUDE_CONFIG_DIR=home,
                          CLAUDE_CODE_MESSAGING_SOCKET="/tmp/cc-socks/%d.sock" % os.getpid())
        me, how = registry._me(None, self.user_home)
        self.assertEqual((me["session_id"], how), ("outer-session", "session_id"))
        with mock.patch.object(foreign_host, "nearer", return_value="agy"):
            self.assertEqual(registry._me(None, self.user_home), (None, "none:foreign-host"))
            reason = registry.unregistered_reason()
        self.assertIn("agy", reason)
        self.assertIn("xsm protocol install agy", reason)
        # A shell that carries no id at all, standing in a folder with one live session.
        for key in ("CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_MESSAGING_SOCKET"):
            os.environ.pop(key)
        with mock.patch.object(foreign_host, "nearer", return_value="devin"):
            self.assertEqual(registry._me(None, self.user_home), (None, "none:foreign-host"))

    def test_a_message_delivered_to_such_a_host_says_to_answer_with_the_tool_not_the_command(self):
        from xsm import envelope
        for kind in ("note", "task", "reply"):
            wire = envelope.build("please look", msg_id="m1", kind=kind, reply_to="m0" if kind == "reply" else None,
                                  sender={"name": "x", "alias": "c", "ref": "ffffff"}, scope="p")
            parsed = envelope.parse(wire)
            for runtime in ("devin", "agy"):
                text = envelope.sender_context(parsed, runtime)
                self.assertIn(envelope.TOOL_REPLY, text, (kind, runtime))
                self.assertIn('"target": "ref:ffffff"', text)
                self.assertIn('"reply_to": "m1"', text)
                self.assertNotIn(" send ref:ffffff", text)
                self.assertNotIn("Bash", text)
                self.assertNotIn("--outcome", text)
            # A host with its own shell identity keeps the command it always had.
            for runtime in ("claude", "pi", "hermes"):
                text = envelope.sender_context(parsed, runtime)
                self.assertNotIn(envelope.TOOL_REPLY, text)
                self.assertIn(" send ref:ffffff", text)
            self.assertIn("Unrestricted-shell fallback", envelope.sender_context(parsed, "codex"))

    def test_the_claude_server_offers_no_tools_under_another_cli_and_leaves_no_trace(self):
        from xsm import foreign_host, mcp, paths
        asked = [{"jsonrpc": "2.0", "id": 0, "method": "server/discover"},
                 {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
                 {"jsonrpc": "2.0", "method": "notifications/initialized"},
                 {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                 {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "xsm_send", "arguments": {}}},
                 {"jsonrpc": "2.0", "id": 4, "method": "ping"}]
        out = io.StringIO()
        with mock.patch.object(foreign_host, "nearer", return_value="devin"), \
                mock.patch.object(sys, "stdin", io.StringIO("".join(json.dumps(m) + "\n" for m in asked))), \
                mock.patch.object(sys, "stdout", out), \
                mock.patch.object(mcp, "preload", side_effect=AssertionError("the real server started")), \
                mock.patch.object(mcp, "write_beacon", side_effect=AssertionError("a beacon was written")):
            self.assertEqual(mcp.main(), 0)
        answers = {message["id"]: message for message in map(json.loads, out.getvalue().splitlines())}
        self.assertEqual(sorted(answers), [0, 1, 2, 3, 4])
        self.assertEqual(answers[1]["result"]["protocolVersion"], "2025-11-25")
        self.assertIn("xsm protocol install devin", answers[1]["result"]["instructions"])
        self.assertEqual(answers[2]["result"], {"tools": []})
        self.assertEqual(answers[3]["error"]["code"], -32601)
        self.assertEqual(answers[4]["result"], {})
        self.assertFalse(os.path.exists(paths.path(paths.MCP, "%d.json" % os.getpid())))


if __name__ == "__main__":
    unittest.main()
