"""Shared pieces for the ACP worker tests: a scripted agent CLI and the engine's side of the control channel."""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import threading

ROOT = Path(__file__).resolve().parents[1]

AGENT = r'''
import json, os, sys
config = json.loads(os.environ["FAKE_ACP"])
log = open(config["log"], "a", buffering=1)
note = lambda **value: log.write(json.dumps(value) + "\n")
def descriptor_open(number):
    try:
        os.fstat(number); return True
    except OSError:
        return False
note(start=dict(argv=sys.argv[1:], cwd=os.getcwd(), fd_variable="XSM_OWNED_CONTROL_FD" in os.environ,
                worker_variable="XSM_WORKER" in os.environ, descriptor_open=descriptor_open(config.get("fd", -1)),
                environment={key: os.environ.get(key) for key in config.get("report", [])}))
if "version" in config and sys.argv[1:] == ["--version"]:
    print(config["version"]); raise SystemExit(0)
def send(message):
    sys.stdout.write(json.dumps(message) + "\n"); sys.stdout.flush()
def update(session, kind, **more):
    send({"jsonrpc": "2.0", "method": "session/update",
          "params": {"sessionId": session, "update": dict(sessionUpdate=kind, **more)}})
chunk = lambda session, text: update(session, "agent_message_chunk", content={"type": "text", "text": text})
def receive():
    line = sys.stdin.readline()
    if not line:
        raise SystemExit(0)
    message = json.loads(line); note(received=message); return message
session = config.get("session", "s-1")
sys.stdout.write("a line that is not JSON\n"); sys.stdout.flush()
while True:
    message = receive()
    method, ident = message.get("method"), message.get("id")
    reply = lambda result: send({"jsonrpc": "2.0", "id": ident, "result": result})
    if method == "initialize":
        reply({"protocolVersion": config.get("protocol", 1), "agentInfo": {"name": "fake", "version": "9.9"},
               "agentCapabilities": {"loadSession": config.get("load", True)}})
    elif method == "session/new":
        if config.get("refuse_new"):
            send({"jsonrpc": "2.0", "id": ident, "error": {"code": -32000, "message": "Authentication required"}})
        else:
            reply({"sessionId": session})
    elif method == "session/load":
        session = message["params"]["sessionId"]
        chunk(session, "an answer from an earlier turn")
        reply(None)
    elif method == "session/prompt":
        stop = config.get("stop", "end_turn")
        for step in config.get("script", [{"chunk": "native answer"}]):
            if "chunk" in step:
                chunk(step.get("session", session), step["chunk"])
            elif "tool" in step:
                update(session, "tool_call", toolCallId=str(step["tool"]), title="a tool")
            elif "thought" in step:
                update(session, "agent_thought_chunk", content={"type": "text", "text": step["thought"]})
            elif "usage" in step:
                update(session, "usage_update", used=1)
            elif "permission" in step:
                send({"jsonrpc": "2.0", "id": 9000, "method": "session/request_permission",
                      "params": {"sessionId": session, "options": step["permission"]}})
                note(permission_reply=receive())
            elif "request" in step:
                send({"jsonrpc": "2.0", "id": 9001, "method": step["request"], "params": {}})
                note(request_reply=receive())
            elif "wait_cancel" in step:
                while receive().get("method") != "session/cancel":
                    pass
                stop = "cancelled"
        reply({"stopReason": stop})
'''

OPTIONS = [{"optionId": "yes", "kind": "allow_once", "name": "Allow"},
           {"optionId": "always", "kind": "allow_always", "name": "Always"},
           {"optionId": "no", "kind": "reject_once", "name": "Reject"}]


def write_agent(folder, name="agent"):
    path = os.path.join(folder, name)
    with open(path, "w") as stream:
        stream.write("#!%s -B\n%s" % (sys.executable, AGENT))
    os.chmod(path, stat.S_IRWXU)
    return path


def entries(log):
    try:
        with open(log) as stream:
            return [json.loads(line) for line in stream if line.strip()]
    except FileNotFoundError:
        return []


def methods(log):
    return [entry["received"].get("method") for entry in entries(log) if "received" in entry]


class Turn:
    """One frontend run: the engine's control channel on this side, the scripted agent on the other."""
    def __init__(self, command, cwd, log, *, body="do the task", refuse=False, cancel_after_bind=False,
                 environment=None, **config):
        sys.path.insert(0, str(ROOT))
        from xsm.native_worker_control import WorkerControl, ENV_FD
        self.bound, self.stopped, self.before_bind = [], [], None
        self.cancel = threading.Event()

        def bind(session):
            self.before_bind = methods(log)
            if refuse:
                raise ValueError("refused")
            self.bound.append(session)
            if cancel_after_bind:
                self.cancel.set()
        control = WorkerControl(bind, cancellation=self.cancel.is_set, stopped=self.stopped.append)
        descriptor = control.child.fileno()
        env = dict(os.environ, **(environment or {}))
        env.update({ENV_FD: str(descriptor), "XSM_WORKER": "owned-test", "PYTHONPATH": str(ROOT),
                    "FAKE_ACP": json.dumps(dict(config, log=log, fd=descriptor))})
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   cwd=cwd, env=env, text=True, pass_fds=(descriptor,))
        control.start()
        try:
            self.output, self.errors = process.communicate(body, timeout=60)
        finally:
            control.close()
        self.status = process.returncode
        self.records = [json.loads(line) for line in self.output.splitlines() if line.strip()]
        self.log = entries(log)
        self.started = next(entry["start"] for entry in self.log if "start" in entry and entry["start"]["argv"][:1] == ["acp"])
