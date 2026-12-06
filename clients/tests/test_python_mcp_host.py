"""The MCP bridge and its hook client against real protocol subprocesses: no native host, no model."""
import asyncio
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "clients/python"))
import xsm_hook_client
from xsm_client import XsmClient
from xsm_mcp_host import Bridge, NOT_CONNECTED, rendezvous_dir


class BridgeTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="xsm-python-mcp-host-")
        # A socket path has about a hundred bytes; the system temp folder can use most of them.
        self.meeting = tempfile.mkdtemp(prefix="xh", dir="/tmp")
        os.chmod(self.meeting, 0o700)
        self.previous = os.environ.get("XSM_HOST_RENDEZVOUS")
        os.environ["XSM_HOST_RENDEZVOUS"] = self.meeting
        self.env = {key: os.environ[key] for key in ("PATH", "LANG", "TMPDIR") if key in os.environ}
        self.env.update(HOME=self.temp.name, XSM_HOME=self.temp.name + "/state", PYTHONPATH=str(ROOT),
                        PYTHONDONTWRITEBYTECODE="1")
        self.command = [sys.executable, "-B", "-m", "xsm", "protocol", "serve", "--stdio"]
        self.bridges, self.clients, self.errors, self.found = [], [], [], True
        self.checked = []

    async def asyncTearDown(self):
        await asyncio.gather(*(bridge.close() for bridge in self.bridges))
        await asyncio.gather(*(client.close() for client in self.clients))
        if self.previous is None:
            os.environ.pop("XSM_HOST_RENDEZVOUS", None)
        else:
            os.environ["XSM_HOST_RENDEZVOUS"] = self.previous
        shutil.rmtree(self.meeting, ignore_errors=True)
        self.temp.cleanup()

    def bridge(self, **options):
        async def evidence(session, text, nonce, data):
            self.checked.append((session["sid"], text, nonce, data))
            return self.found
        options.setdefault("evidence", evidence)
        options.setdefault("evidence_seconds", 3.0)
        bridge = Bridge(runtime="bridge-test", profile="one", command=self.command, env=self.env,
                        on_error=self.errors.append, **options)
        self.bridges.append(bridge)
        return bridge

    async def send(self, bridge, text, **options):
        client = await XsmClient.connect(self.command, cwd=str(ROOT), env=self.env)
        self.clients.append(client)
        session = await client.session_open(runtime="sender", profile="one",
                                            conversation="sender-%d" % len(self.clients), cwd=str(ROOT))
        return await client.operation_call(session["session"], "xsm_send", {
            "target": "ref:" + bridge.current["host"].session["ref"], "text": text, "wait": 0, **options})

    async def reply(self, bridge, request):
        """What a hook would be told, with the staged delivery handled as after a written reply."""
        answer = await bridge.hook(request)
        await bridge.settled()
        state = answer.pop("_state", None)
        if state is not None:
            await bridge._watch(state)
        return answer

    def reports(self):
        path = Path(self.temp.name) / "state/protocol-delivery.jsonl"
        return [json.loads(line)["state"] for line in path.read_text().splitlines()] if path.exists() else []

    async def waiting(self, bridge):
        for _ in range(100):
            if bridge.available:
                return True
            await asyncio.sleep(0.05)
        return False

    async def test_a_boundary_hands_over_mail_and_admits_it_only_on_evidence(self):
        bridge = self.bridge()
        self.assertEqual(await self.reply(bridge, {"event": "start", "session": "c1", "cwd": str(ROOT)}), {})
        await self.send(bridge, "boundary original")
        answer = await self.reply(bridge, {"event": "boundary", "turn": True, "session": "c1", "cwd": str(ROOT),
                                           "data": {"where": "here"}})
        self.assertTrue(answer["inject"].startswith("[XSM peer context "))
        self.assertIn("boundary original", answer["inject"])
        self.assertIn("call xsm_ack with tokens", answer["inject"])
        sid, text, nonce, data = self.checked[0]
        self.assertEqual((sid, text, data), ("c1", answer["inject"], {"where": "here"}))
        self.assertIn(nonce, answer["inject"])
        self.assertEqual(self.reports(), ["admitted"])
        # The model's own call is the only acknowledgement.
        token = json.loads(answer["inject"].split("call xsm_ack with tokens: ")[1].split(".")[0])[0]
        self.assertEqual(len((await bridge.call("xsm_ack", {"tokens": [token]}))["acked"]), 1)
        self.assertEqual(self.errors, [])

    async def test_missing_evidence_releases_the_claim_and_the_next_boundary_tries_again(self):
        bridge = self.bridge()
        await self.reply(bridge, {"event": "start", "session": "c1", "cwd": str(ROOT)})
        await self.send(bridge, "seen twice")
        self.found = False
        first = await self.reply(bridge, {"event": "boundary", "turn": True, "session": "c1"})
        self.assertIn("seen twice", first["inject"])
        self.assertEqual(self.reports(), [])
        self.found = True
        second = await self.reply(bridge, {"event": "boundary", "turn": True, "session": "c1"})
        self.assertIn("seen twice", second["inject"])
        self.assertNotEqual(first["inject"], second["inject"])
        self.assertEqual(self.reports(), ["admitted"])

    async def test_a_store_that_cannot_be_checked_reports_queued_and_never_admitted(self):
        bridge = self.bridge()
        await self.reply(bridge, {"event": "start", "session": "c1", "cwd": str(ROOT)})
        await self.send(bridge, "no evidence source")
        self.found = None
        answer = await self.reply(bridge, {"event": "boundary", "turn": True, "session": "c1"})
        self.assertIn("no evidence source", answer["inject"])
        self.assertEqual(self.reports(), ["queued"])
        self.assertEqual(len(bridge.queued), 1)

    async def test_a_hook_that_never_took_the_text_gives_the_claim_back(self):
        bridge = self.bridge()
        await self.reply(bridge, {"event": "start", "session": "c1", "cwd": str(ROOT)})
        await self.send(bridge, "hook went away")
        answer = await bridge.hook({"event": "boundary", "turn": True, "session": "c1"})
        await bridge._drop(answer.pop("_state"))
        self.assertEqual((self.checked, self.reports()), ([], []))
        again = await self.reply(bridge, {"event": "boundary", "turn": True, "session": "c1"})
        self.assertIn("hook went away", again["inject"])
        self.assertEqual(self.reports(), ["admitted"])

    async def test_mid_turn_boundaries_read_nothing_until_mail_is_announced(self):
        bridge = self.bridge()
        await self.reply(bridge, {"event": "start", "session": "c1", "cwd": str(ROOT)})
        host, reads = bridge.current["host"], []
        read = host.natural_boundary

        async def counted():
            reads.append(1)
            return await read()
        host.natural_boundary = counted
        self.assertEqual(await self.reply(bridge, {"event": "boundary", "turn": True, "session": "c1"}), {})
        self.assertEqual(len(reads), 1)
        # A host may run this before every model call: with nothing announced it costs no request.
        self.assertEqual(await self.reply(bridge, {"event": "boundary", "session": "c1"}), {})
        self.assertEqual(len(reads), 1)
        marker = Path(self.meeting) / ("p-%d-%d" % (os.getppid(), os.getpid()))
        await bridge.listen()
        self.assertFalse(marker.exists())
        await self.send(bridge, "arrives mid turn")
        self.assertTrue(await self.waiting(bridge))
        self.assertTrue(marker.exists())
        answer = await self.reply(bridge, {"event": "boundary", "session": "c1"})
        self.assertIn("arrives mid turn", answer["inject"])
        self.assertFalse(marker.exists())

    async def test_stop_keeps_the_turn_going_only_for_mail_that_may_wake(self):
        bridge = self.bridge()
        await self.reply(bridge, {"event": "start", "session": "c1", "cwd": str(ROOT)})
        await self.send(bridge, "fyi only", wake="never")
        await asyncio.sleep(0.6)
        self.assertEqual(await self.reply(bridge, {"event": "stop", "may_continue": True, "session": "c1"}), {})
        await self.send(bridge, "wakes")
        self.assertTrue(await self.waiting(bridge))
        self.assertEqual(await self.reply(bridge, {"event": "stop", "may_continue": False, "session": "c1"}), {})
        answer = await self.reply(bridge, {"event": "stop", "may_continue": True, "session": "c1"})
        self.assertIn("is waiting", answer["continue"])
        self.assertNotIn("wakes", answer["continue"])
        self.assertEqual(self.reports(), [])
        following = await self.reply(bridge, {"event": "boundary", "session": "c1"})
        self.assertIn("wakes", following["inject"])
        self.assertIn("fyi only", following["inject"])

    async def test_a_host_whose_stop_carries_the_text_delivers_there(self):
        bridge = self.bridge(stop_delivers=True)
        await self.reply(bridge, {"event": "start", "session": "c1", "cwd": str(ROOT)})
        await self.send(bridge, "delivered at stop")
        self.assertTrue(await self.waiting(bridge))
        answer = await self.reply(bridge, {"event": "stop", "may_continue": True, "session": "c1"})
        self.assertIn("delivered at stop", answer["continue"])
        self.assertEqual(self.reports(), ["admitted"])

    async def test_another_conversation_replaces_the_open_one_and_end_closes_it(self):
        bridge = self.bridge()
        await self.reply(bridge, {"event": "start", "session": "c1", "cwd": str(ROOT)})
        first = bridge.current["host"]
        await self.reply(bridge, {"event": "start", "session": "c1", "cwd": str(ROOT)})
        self.assertIs(bridge.current["host"], first)
        await self.reply(bridge, {"event": "start", "session": "c2", "cwd": str(ROOT)})
        self.assertTrue(first.closed)
        self.assertNotEqual(bridge.current["host"].session["address"], first.session["address"])
        second = bridge.current["host"]
        await self.reply(bridge, {"event": "end", "session": "c1"})
        self.assertIs(bridge.current["host"], second)
        await self.reply(bridge, {"event": "end", "session": "c2"})
        self.assertIsNone(bridge.current)
        self.assertTrue(second.closed)
        # Reopening the same conversation keeps its address.
        await self.reply(bridge, {"event": "start", "session": "c2", "cwd": str(ROOT)})
        self.assertEqual(bridge.current["host"].session["address"], second.session["address"])
        # A request with no folder cannot open anything, and says nothing.
        await self.reply(bridge, {"event": "end", "session": "c2"})
        self.assertEqual(await self.reply(bridge, {"event": "boundary", "turn": True, "session": "c3"}), {})
        self.assertIsNone(bridge.current)

    async def test_mcp_lists_tools_at_once_and_refuses_calls_before_a_conversation_is_known(self):
        bridge = self.bridge()
        reader, written = asyncio.StreamReader(), []
        for message in (
                {"jsonrpc": "2.0", "id": 0, "method": "server/discover"},
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "xsm_inbox", "arguments": {}}}):
            reader.feed_data((json.dumps(message) + "\n").encode())
        serving = asyncio.create_task(bridge.serve(reader, written.append))
        for _ in range(200):
            if len(written) >= 4:
                break
            await asyncio.sleep(0.05)
        by_id = {message["id"]: message for message in written}
        self.assertEqual(by_id[0]["error"]["code"], -32601)
        self.assertEqual(by_id[1]["result"]["protocolVersion"], "2025-11-25")
        names = [tool["name"] for tool in by_id[2]["result"]["tools"]]
        self.assertIn("xsm_send", names)
        self.assertIn("xsm_ack", names)
        self.assertEqual((by_id[3]["result"]["isError"], by_id[3]["result"]["content"][0]["text"]),
                         (True, "xsm: " + NOT_CONNECTED))
        await bridge.bind("c1", str(ROOT))
        reader.feed_data((json.dumps({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                                      "params": {"name": "xsm_inbox", "arguments": {}}}) + "\n").encode())
        for _ in range(200):
            if len(written) >= 5:
                break
            await asyncio.sleep(0.05)
        result = written[4]["result"]
        self.assertNotIn("isError", result)
        self.assertEqual(json.loads(result["content"][0]["text"])["messages"], [])
        reader.feed_eof()
        await serving


class RendezvousTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.meeting = tempfile.mkdtemp(prefix="xh", dir="/tmp")
        os.chmod(self.meeting, 0o700)
        self.previous = os.environ.get("XSM_HOST_RENDEZVOUS")
        os.environ["XSM_HOST_RENDEZVOUS"] = self.meeting

    async def asyncTearDown(self):
        if self.previous is None:
            os.environ.pop("XSM_HOST_RENDEZVOUS", None)
        else:
            os.environ["XSM_HOST_RENDEZVOUS"] = self.previous
        shutil.rmtree(self.meeting, ignore_errors=True)

    def beacon(self, pid, parent, keys=None, session=None, runtime="bridge-test", profile="one"):
        value = {"pid": pid, "ppid": parent, "lstart": "start-%d" % pid, "parent_lstart": "start-%d" % parent,
                 "runtime": runtime, "profile": profile, "socket": "/sock/%d" % pid, "keys": keys or {},
                 "session": session}
        Path(self.meeting, "b-%d.json" % pid).write_text(json.dumps(value))

    def table(self, *pairs):
        table = {pid: (parent, "start-%d" % pid) for pid, parent in pairs}
        table[os.getppid()] = (900, "start-%d" % os.getppid())
        table[900] = (800, "start-900")
        table[800] = (1, "start-800")
        return table

    def test_the_bridge_under_the_nearest_ancestor_is_the_one(self):
        self.beacon(11, 900)
        self.beacon(12, 800)
        self.beacon(13, 777)
        table = self.table((11, 900), (12, 800), (13, 777))
        self.assertEqual(xsm_hook_client.find("bridge-test", "one", "s", table=table), "/sock/11")
        self.assertIsNone(xsm_hook_client.find("other", "one", "s", table=table))
        self.assertIsNone(xsm_hook_client.find("bridge-test", "two", "s", table=table))

    def test_a_dead_or_reused_process_is_not_a_bridge(self):
        self.beacon(11, 900)
        self.assertIsNone(xsm_hook_client.find("bridge-test", "one", "s", table=self.table()))
        reused = self.table((11, 900))
        reused[11] = (900, "another start")
        self.assertIsNone(xsm_hook_client.find("bridge-test", "one", "s", table=reused))

    def test_keys_pair_a_hook_with_its_own_bridge_under_a_shared_parent(self):
        self.beacon(11, 900, keys={"trace": "aaa"})
        self.beacon(12, 900, keys={"trace": "bbb"})
        table = self.table((11, 900), (12, 900))
        find = lambda keys, session="s": xsm_hook_client.find("bridge-test", "one", session, keys, table)
        self.assertEqual(find({"trace": "bbb"}), "/sock/12")
        self.assertIsNone(find({"trace": "ccc"}))
        # A hook with no key never takes a bridge that has one.
        self.assertIsNone(find({"trace": ""}))

    def test_without_keys_only_an_unambiguous_bridge_is_taken(self):
        self.beacon(11, 900, session="s1")
        self.beacon(12, 900)
        table = self.table((11, 900), (12, 900))
        find = lambda session: xsm_hook_client.find("bridge-test", "one", session, {"trace": ""}, table)
        self.assertEqual(find("s1"), "/sock/11")
        self.assertEqual(find("s2"), "/sock/12")
        self.beacon(13, 900)
        table[13] = (900, "start-13")
        self.assertEqual(find("s1"), "/sock/11")
        self.assertIsNone(find("s2"))

    async def test_a_listening_bridge_answers_a_hook_and_cleans_up(self):
        bridge = Bridge(runtime="bridge-test", profile="one", command=["false"], keys={"trace": "t"})
        await bridge.listen()
        folder = rendezvous_dir()
        beacon = json.loads(Path(folder, "b-%d.json" % os.getpid()).read_text())
        self.assertEqual((beacon["pid"], beacon["ppid"], beacon["keys"], beacon["session"]),
                         (os.getpid(), os.getppid(), {"trace": "t"}, None))
        self.assertEqual(os.stat(beacon["socket"]).st_mode & 0o777, 0o600)
        loop = asyncio.get_running_loop()
        import time
        answer = await loop.run_in_executor(None, lambda: xsm_hook_client.ask(
            beacon["socket"], {"event": "end", "session": "none"}, time.monotonic() + 2))
        self.assertEqual(answer, {})
        missing = await loop.run_in_executor(None, lambda: xsm_hook_client.ask(
            beacon["socket"] + ".gone", {"event": "end"}, time.monotonic() + 0.3))
        self.assertIsNone(missing)
        await bridge.close()
        self.assertEqual(os.listdir(folder), [])

    def test_a_folder_others_can_enter_is_refused(self):
        os.chmod(self.meeting, 0o755)
        with self.assertRaises(RuntimeError):
            rendezvous_dir()


if __name__ == "__main__":
    unittest.main()
