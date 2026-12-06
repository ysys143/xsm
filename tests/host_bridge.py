"""Stands where a native CLI would: the parent of an MCP bridge and of every hook command.

Used by the Devin and agy binding tests. The bridge and the hooks are the real launchers
and scripts, run as processes; only the native CLI and its model are absent.
"""
import asyncio
import glob
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "clients/python"))


class Host:
    def __init__(self, runtime, extra=None, evidence_seconds="2"):
        self.runtime = runtime
        self.temp = tempfile.mkdtemp(prefix="xsm-%s-host-" % runtime)
        # A socket path has about a hundred bytes; keep the meeting folder short.
        self.meeting = tempfile.mkdtemp(prefix="xh", dir="/tmp")
        os.chmod(self.meeting, 0o700)
        self.home = os.path.join(self.temp, "profile")
        os.makedirs(self.home)
        self.env = {key: os.environ[key] for key in ("PATH", "LANG", "TMPDIR") if key in os.environ}
        self.env.update(HOME=self.temp, XSM_HOME=os.path.join(self.temp, "state"),
                        XSM_HOST_RENDEZVOUS=self.meeting, XSM_PYTHON=sys.executable,
                        XSM_HOST_EVIDENCE_SECONDS=evidence_seconds, PYTHONDONTWRITEBYTECODE="1")
        self.env.update(extra or {})
        self.bridges, self.clients = [], []
        self.loop = asyncio.new_event_loop()

    # -- the MCP bridge --------------------------------------------------------------
    def start(self, env=None):
        process = subprocess.Popen(
            [str(ROOT / "hooks/xsm-host-mcp"), "integrations/%s/mcp_host.py" % self.runtime, "--home", self.home],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=str(ROOT),
            env=dict(self.env, **(env or {})))
        process.errors = []
        threading.Thread(target=lambda: process.errors.extend(process.stderr), daemon=True).start()
        self.bridges.append(process)
        self.rpc(process, "initialize", {"protocolVersion": "2025-11-25", "capabilities": {}})
        deadline = time.time() + 10
        while time.time() < deadline and not os.path.exists(os.path.join(self.meeting, "b-%d.json" % process.pid)):
            time.sleep(0.02)
        return process

    def rpc(self, process, method, params=None):
        process.next = getattr(process, "next", 0) + 1
        process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": process.next, "method": method,
                                        "params": params or {}}) + "\n")
        process.stdin.flush()
        while True:
            line = process.stdout.readline()
            if not line:
                raise AssertionError("bridge ended: " + "".join(process.errors))
            message = json.loads(line)
            if message.get("id") == process.next:
                return message

    def tool(self, process, name, arguments=None):
        result = self.rpc(process, "tools/call", {"name": name, "arguments": arguments or {}})["result"]
        text = result["content"][0]["text"]
        return ("error", text) if result.get("isError") else ("ok", json.loads(text))

    def beacon(self, process):
        with open(os.path.join(self.meeting, "b-%d.json" % process.pid), encoding="utf-8") as stream:
            return json.load(stream)

    # -- hook commands ---------------------------------------------------------------
    def hook(self, payload, gate="always", pattern="-", env=None, script=None, home=None):
        command = [str(ROOT / "hooks/xsm-host-hook"), script or "integrations/%s/hook.py" % self.runtime,
                   gate, pattern, "--home", self.home if home is None else home]
        text = payload if isinstance(payload, str) else json.dumps(payload)
        done = subprocess.run(command, input=text, capture_output=True, text=True, cwd=str(ROOT),
                              env=dict(self.env, **(env or {})), timeout=30)
        return done.returncode, done.stdout

    def bare(self, payload, arguments=("--home", "profile")):
        """The hook script itself, with no launcher in front to mask its status."""
        text = payload if isinstance(payload, str) else json.dumps(payload)
        done = subprocess.run([sys.executable, "-B", str(ROOT / "integrations" / self.runtime / "hook.py"),
                               *arguments], input=text, capture_output=True, text=True, cwd=str(ROOT),
                              env=self.env, timeout=30)
        return done.returncode, done.stdout

    # -- the rest of xsm -------------------------------------------------------------
    def records(self):
        found = []
        for name in glob.glob(os.path.join(self.env["XSM_HOME"], "sessions", self.runtime + "-*.json")):
            with open(name, encoding="utf-8") as stream:
                found.append(json.load(stream))
        return found

    def live(self, count=None, seconds=10):
        """The open participations. With `count`, waits until there are that many:
        a session opens in the background of the hook that announced it."""
        deadline = time.time() + seconds
        while True:
            found = [record for record in self.records() if not record.get("ended_at")]
            if count is None or len(found) == count or time.time() >= deadline:
                return found
            time.sleep(0.05)

    def bound(self, process, session, seconds=10):
        deadline = time.time() + seconds
        while time.time() < deadline:
            if self.beacon(process)["session"] == session:
                return True
            time.sleep(0.05)
        return False

    def send(self, ref, text, **options):
        from xsm_client import XsmClient
        command = [sys.executable, "-B", "-m", "xsm", "protocol", "serve", "--stdio"]
        environment = dict(self.env, PYTHONPATH=str(ROOT))

        async def go():
            client = await XsmClient.connect(command, cwd=str(ROOT), env=environment)
            self.clients.append(client)
            session = await client.session_open(runtime="sender", profile="one",
                                                conversation="sender-%d" % len(self.clients), cwd=str(ROOT))
            return await client.operation_call(session["session"], "xsm_send",
                                               {"target": "ref:" + ref, "text": text, "wait": 0, **options})
        return self.loop.run_until_complete(go())

    def wait_marker(self, seconds=5):
        deadline = time.time() + seconds
        while time.time() < deadline:
            if glob.glob(os.path.join(self.meeting, "p-*")):
                return True
            time.sleep(0.05)
        return False

    def reports(self, seconds=5, count=1):
        path = os.path.join(self.env["XSM_HOME"], "protocol-delivery.jsonl")
        deadline = time.time() + seconds
        while True:
            states = []
            if os.path.exists(path):
                with open(path, encoding="utf-8") as stream:
                    states = [json.loads(line)["state"] for line in stream]
            if len(states) >= count or time.time() >= deadline:
                return states
            time.sleep(0.05)

    def close(self):
        async def stop():
            await asyncio.gather(*(client.close() for client in self.clients), return_exceptions=True)
        self.loop.run_until_complete(stop())
        self.loop.close()
        for process in self.bridges:
            if not process.stdin.closed:
                try:
                    process.stdin.close()
                except OSError:
                    pass
            if process.poll() is None:
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            process.stdout.close()
            process.stderr.close()
        shutil.rmtree(self.meeting, ignore_errors=True)
        shutil.rmtree(self.temp, ignore_errors=True)
