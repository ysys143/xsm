"""Issue 34. Exercise both frontends with isolated native records."""
import io
import json
import os
from contextlib import redirect_stdout
from unittest import mock

from tests.test_xsm import TempState


class LocalDM(TempState):
    def setUp(self):
        super().setUp()
        from xsm import adapters, registry, context
        self.folder = self.tmp + "/project B"
        os.mkdir(self.folder)
        self.me = registry.upsert("codex", self.tmp, "first", os.getpid(), self.tmp, name="Alice")
        self.peer = registry.upsert("codex", self.tmp, "second", os.getpid(), self.folder, name="검토")
        self.actor = self.me
        for patch in (mock.patch.object(registry, "me", side_effect=lambda: self.actor),
                      mock.patch.object(registry, "last_identity", side_effect=lambda:
                                        context.of_record(self.actor, context.BASIS_SESSION)),
                      mock.patch.object(adapters, "to_codex", return_value=None)):
            patch.start()
            self.addCleanup(patch.stop)
        self.queue = adapters.to_codex

    def cli(self, *args, code=0):
        from xsm import cli
        with redirect_stdout(io.StringIO()) as output:
            result = cli.main([*args, "--json", "--wait", "0"])
        self.assertEqual(result, code, output.getvalue())
        return json.loads(output.getvalue())

    def test_roundtrip(self):
        from xsm import config, handoff, receive, envelope, ledger
        self.assertFalse(config.scope_for(self.me, self.peer)[0])
        body = "한글\n'$() " * 200
        msg = self.cli("send", "검토", "--repo", "project B", "--text", body)
        self.assertTrue(msg["evidence"]["queued"])
        ident = msg["id"]
        original = handoff.status(self.peer, ident)["message"]
        self.assertEqual(original["body"], body)
        self.assertEqual(receive.check(envelope.parse(original["content"]), self.peer)[0], "pass")
        self.cli("send", "--retry", ident)
        self.assertEqual(self.queue.call_count, 1)
        ledger.receipt(ident, "delivered", self.peer)
        self.assertEqual(self.cli("send", "--retry", ident)["status"], "delivered")
        self.cli("send", "--last", "--text", "again")
        self.actor = self.peer
        reply = self.cli("reply", ident, "--text", "done")
        self.assertEqual(handoff.status(self.me, reply["id"])["message"]["reply_to"], ident)
        self.assertFalse(config.scope_for(self.me, self.peer)[0])

    def test_candidates(self):
        from xsm import registry, identity, handoff
        registry.upsert("codex", self.tmp, "third", os.getpid(), self.folder, name="검토")
        msg = self.cli("send", "검토", "--dir", self.folder, "--text", "saved", code=2)
        self.queue.assert_not_called()
        chosen = identity.address(self.peer)
        self.assertIn(chosen, msg["reason"])
        self.assertIn("[codex ·", msg["reason"])
        self.cli("send", "--retry", msg["id"], chosen)
        self.assertEqual(handoff.status(self.peer, msg["id"])["message"]["body"], "saved")

    def test_opt_out(self):
        from xsm import config, paths
        paths.write_json(paths.path(config.CONFIG), {"local_messaging": False})
        self.assertFalse(config.message_scope(self.me, self.peer)[0])
        self.cli("send", "검토", "--dir", self.folder, "--text", "blocked", "--wake", "never", code=2)
        self.queue.assert_not_called()

    def test_mcp(self):
        from xsm import mcp
        server = mcp.Server(io.StringIO(), io.StringIO())
        server.session = lambda: self.me
        text = server.call("xsm_send", {"dir": self.folder, "target": "검토", "text": "test", "wait": 0})
        self.assertTrue(text.startswith("queued:"), text)
        self.assertEqual(self.queue.call_count, 1)

    def test_queued_delivery_matrix(self):
        """Use real Unix sockets and a recording Codex queue, then the actual receiver gate."""
        import socket
        import tempfile
        from xsm import envelope, ledger, receive, registry
        with tempfile.TemporaryDirectory(dir="/tmp") as base:
            sessions = []
            for index, folder in enumerate((self.tmp, self.folder)):
                home = os.path.join(base, str(index))
                os.mkdir(home)
                path = os.path.join(home, "%s.sock" % os.getpid())
                sock = socket.socket(socket.AF_UNIX)
                self.addCleanup(sock.close)
                sock.bind(path)
                sock.listen(50)
                sock.settimeout(1)
                rec = registry.upsert("claude", home, "claude-%d" % index, os.getpid(),
                                      folder, name="Claude %d" % index, socket=path)
                sessions.append((rec, sock))
            for sender in (self.me, sessions[0][0]):
                for receiver, sock in ((self.peer, None), sessions[1]):
                    with self.subTest(sender=sender["runtime"], receiver=receiver["runtime"]):
                        self.actor = sender
                        msg = self.cli("send", receiver["name"], "--dir", self.folder, "--text", "안녕")
                        if sock:
                            wire = b""
                            while not wire:
                                conn, _ = sock.accept()
                                with conn:
                                    wire = conn.recv(65536)
                            content = json.loads(wire)["message"]["content"]
                        else:
                            content = self.queue.call_args.args[2]
                        self.assertEqual(ledger.status(msg["id"])["status"], "queued")
                        receive._gate({}, receiver["runtime"], receiver, envelope.parse(content))
                        self.assertEqual(ledger.status(msg["id"])["status"], "delivered")

    def test_recovery(self):
        from xsm import adapters, handoff
        self.queue.side_effect = adapters.DeliveryError("unavailable")
        msg = self.cli("send", "검토", "--dir", self.folder, "--text", "retry me", code=4)
        self.queue.side_effect = None
        self.cli("send", "--retry", msg["id"])
        self.assertEqual(self.queue.call_count, 2)
        self.assertEqual(handoff.status(self.peer, msg["id"])["message"]["body"], "retry me")
        self.cli("send", "--retry", msg["id"])
        self.assertEqual(self.queue.call_count, 2)

    def test_passive_recovery_and_changed_wake(self):
        msg = self.cli("send", "검토", "--text", "quiet", "--wake", "never")
        self.assertEqual(self.cli("send", "--retry", msg["id"])["status"], "stored")
        self.cli("send", "검토", "--text", "quiet", "--request-id", msg["id"], code=2)
        self.queue.assert_not_called()

    def test_repo_filters_before_probes(self):
        from xsm import registry
        with mock.patch.object(registry, "_enrich", wraps=registry._enrich) as enrich:
            self.cli("send", "검토", "--dir", self.folder, "--text", "one")
        self.assertNotIn(self.me["session_id"], [call.args[0]["session_id"] for call in enrich.call_args_list])

    def test_no_requeue_and_no_target_replacement(self):
        from xsm import registry
        msg = self.cli("send", "검토", "--text", "one", "--request-id", "fixed-id")
        self.cli("send", "검토", "--text", "one", "--request-id", msg["id"])
        self.cli("send", "검토", "--text", "changed", "--request-id", msg["id"], code=2)
        registry.mark_ended("codex", "second", "worker-stopped", home=self.tmp)
        registry.upsert("codex", self.tmp, "replacement", os.getpid(), self.folder, name="검토")
        self.cli("send", "--last", "--text", "second", code=2)
        self.assertEqual(self.queue.call_count, 1)

    def test_git_subdirectory_and_legacy_config(self):
        import subprocess
        from xsm import config, paths, registry
        subdir = os.path.join(self.folder, "code")
        os.mkdir(subdir)
        subprocess.run(["git", "init", "-q", self.folder], check=True)
        registry.upsert("codex", self.tmp, "second", os.getpid(), subdir, name="검토")
        paths.write_json(paths.path(config.CONFIG), {"same_repo_scope": False, "links": []})
        self.cli("send", "검토", "--repo", "project B", "--text", "review")
        self.assertFalse(config.links())
        with mock.patch.dict(os.environ, XSM_LOCAL_MESSAGING="0"):
            self.cli("send", "검토", "--repo", "project B", "--text", "no", "--wake", "never", code=2)
        self.assertEqual(self.queue.call_count, 1)

    def test_group_does_not_change_last(self):
        from xsm import registry
        registry.upsert("codex", self.tmp, "third", os.getpid(), self.folder, name="Other")
        self.cli("send", "검토", "--text", "first")
        self.cli("send", "검토", "Other", "--text", "broadcast")
        self.cli("send", "--last", "--text", "next")
        self.assertEqual(self.queue.call_args.args[1], "second")

    def test_concurrent_request(self):
        from concurrent.futures import ThreadPoolExecutor
        from xsm import send_service
        def submit(_):
            return send_service.execute(dict(target="codex:second", request_id="same-request",
                                             text="one", wait=0), caller=self.me)["result"].display_status
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(list(pool.map(submit, range(2))), ["queued", "queued"])
        self.assertEqual(self.queue.call_count, 1)

    def test_blocked_and_excluded_stay_unreachable(self):
        from xsm import config, paths
        for cfg in ({"deny": [self.peer["ref"]]}, {"directory_excluded_paths": [self.folder]}):
            paths.write_json(paths.path(config.CONFIG), cfg)
            self.cli("send", "codex:second", "--text", "no", code=2)
        self.queue.assert_not_called()

    def test_queued_is_not_a_receipt(self):
        from xsm import send
        result = send.SendResult("sent-unconfirmed", "queued", "m")
        self.assertEqual(result.display_status, "sent-unconfirmed")
        result.evidence = {"steps": {"queued": {"ok": True, "legacy": True}}}
        self.assertEqual(result.display_status, "sent-unconfirmed")
        result.evidence = {"steps": {"queued": {"ok": True}}}
        self.assertEqual(result.display_status, "queued")
        self.assertEqual(result.as_dict()["status"], "sent-unconfirmed")

    def test_local_model_context(self):
        from xsm import envelope, receive
        for runtime in ("codex", "claude"):
            msg = self.cli("send", "검토", "--repo", "project B", "--text", "hello")
            result = receive._gate({}, runtime, self.peer, envelope.parse(self.queue.call_args.args[2]))
            hint = result["hookSpecificOutput"]["additionalContext"]
            self.assertIn('xsm_send(reply_to="%s"' % msg["id"], hint)
            self.assertIn("xsm_ack(tokens=", hint)
            self.assertIn(envelope.PEER_LIMITS, hint)
            for extra in ("--wait 15", "Bash tool", "generation", "digest"):
                self.assertNotIn(extra, hint)

    def test_mcp_inbox_explicit_ack(self):
        from xsm import mcp, handoff
        ids = [self.cli("send", "검토", "--dir", self.folder, "--text", s)["id"]
               for s in ("first", "second")]
        self.actor = self.peer
        server = mcp.Server(io.StringIO(), io.StringIO())
        server.session = lambda: self.actor
        pack = json.loads(server.call("xsm_inbox", {}))
        self.assertEqual({c["id"] for c in pack["claims"]}, set(ids))
        self.assertIn("xsm_ack", pack["after_reading"])
        tokens = [c["token"] for c in pack["claims"]]
        for mid in ids:
            self.assertTrue(handoff.status(self.peer, mid)["recoverable"])
        ack = json.loads(server.call("xsm_ack", {"tokens": tokens}))
        self.assertEqual(set(ack["acked"]), set(ids))
        self.assertNotIn("after_reading", json.loads(server.call("xsm_inbox", {})))

    def test_wake_loading_thread_without_requeue(self):
        from xsm import adapters, codex_daemon, ledger, send
        self.queue.return_value = adapters.Queued("Queued message queue-id for thread second.")
        self.queue.return_value.wake = "not-loaded"
        with mock.patch.object(codex_daemon, "start_queued", return_value=("started", "ok")) as start:
            result = send.send("codex:second", "once", sender=self.me, wait=1)
        start.assert_called_once_with(os.path.realpath(self.tmp), "second", "queue-id", timeout=mock.ANY)
        self.assertEqual(self.queue.call_count, 1)
        self.assertTrue(ledger.evidence_of(result.msg_id)["steps"]["wake"]["ok"])
        self.assertEqual(result.display_status, "queued")

    def test_wake_retry_respects_state_and_budget(self):
        from xsm import adapters, codex_daemon, ledger, send
        for wake, wait, disabled, state in (
                ("busy", 1, False, {"status": "queued"}),
                ("not-loaded", 0, False, {"status": "queued"}),
                ("not-loaded", 1, True, {"status": "queued"}),
                ("not-loaded", 1, False, {"status": "delivered"}),
                ("not-loaded", 1, False, {"status": "queued", "delivery": {"acknowledged": True}})):
            self.queue.return_value = adapters.Queued("Queued message queue-id for thread second.")
            self.queue.return_value.wake = wake
            with mock.patch.object(codex_daemon, "start_queued") as start, \
                    mock.patch.object(adapters, "wake_off", return_value=disabled), \
                    mock.patch.object(ledger, "wait_for", return_value=state):
                send.send("codex:second", "once", sender=self.me, wait=wait)
                start.assert_not_called()

    def test_mcp_direct_send_instructions(self):
        from xsm import mcp
        out = io.StringIO()
        mcp.Server(io.StringIO(), out).dispatch({"id": 1, "method": "initialize", "params": {}})
        instructions = json.loads(out.getvalue())["result"]["instructions"]
        self.assertIn("xsm_send", instructions)
        self.assertIn("repo", instructions)
        self.assertIn("dir", instructions)
