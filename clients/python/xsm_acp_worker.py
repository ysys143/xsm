"""One owned worker turn through an agent CLI's Agent Client Protocol mode.

A frontend for xsm's owned native workers (docs/protocol/native-workers.md), for a CLI
whose own non-interactive mode gives no session id before the model runs. Over ACP the
CLI creates or loads a session and returns its id first; the frontend binds that id on
the private worker control channel and only then sends the prompt.

    worker_frontend.py --source NAME --cwd DIR [--resume ID] -- CLI acp [options]

The prompt is read from stdin. Stdout carries this frontend's own JSON Lines records
and nothing the model wrote outside a JSON string, so text in an answer cannot pose as
a record:

    {"type": "xsm_acp_session", ...}     the session, once it is bound
    {"type": "xsm_acp_result", ...}      the turn's end and the answer text
    {"type": "xsm_acp_cancelled", ...}   a requested cancellation the CLI confirmed
    {"type": "xsm_acp_failed", ...}      anything else; never an answer

Nobody is at this session to approve a tool, so a permission request is answered with
the CLI's own reject option. The profile's permission rules decide what runs unasked;
no bypass flag is passed. The control descriptor is not inherited by the CLI.

`parse_result` and `parse_cancellation` read those records back in the engine.
Stdlib only.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import threading

PROTOCOL = 1
RECORDS = ("xsm_acp_session", "xsm_acp_result", "xsm_acp_cancelled", "xsm_acp_failed")
# Updates that end one stretch of the agent's message: what follows is a new message.
BREAKS = ("tool_call", "tool_call_update", "agent_thought_chunk", "user_message_chunk", "plan")
START_SECONDS = 120
POLL_SECONDS = 0.25


class OutputError(ValueError):
    pass


class Failure(Exception):
    def __init__(self, reason, detail=None):
        super().__init__(reason)
        self.reason, self.detail = reason, detail


class Agent:
    """The CLI as a child speaking line-delimited JSON-RPC on its stdio."""

    def __init__(self, command, cwd):
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=cwd,
                                        text=True, encoding="utf-8", errors="replace")
        self.lock = threading.Lock()
        self.changed = threading.Condition(self.lock)
        self.replies, self.serial, self.closed = {}, 0, False
        self.session = None
        self.collecting = False
        self.cancelling = False
        self.segments, self.open_segment = [], False
        self.denied = 0
        self.thread = threading.Thread(target=self._read, name="xsm-acp-reader", daemon=True)
        self.thread.start()

    def _write(self, message):
        with self.lock:
            try:
                self.process.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
                self.process.stdin.flush()
            except (OSError, ValueError):
                raise Failure("agent-closed") from None

    def _read(self):
        try:
            for line in self.process.stdout:
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(message, dict):
                    continue
                if "method" in message and "id" in message:
                    self._request(message)
                elif "method" in message:
                    self._notice(message)
                elif "id" in message:
                    with self.changed:
                        self.replies[message["id"]] = message
                        self.changed.notify_all()
        finally:
            with self.changed:
                self.closed = True
                self.changed.notify_all()

    def _request(self, message):
        """The CLI asks its client. Only a permission question has an answer here."""
        if message["method"] == "session/request_permission":
            options = (message.get("params") or {}).get("options")
            reject = next((option.get("optionId") for kind in ("reject_once", "reject_always")
                           for option in (options if isinstance(options, list) else ())
                           if isinstance(option, dict) and option.get("kind") == kind
                           and isinstance(option.get("optionId"), str)), None)
            self.denied += 1
            outcome = ({"outcome": "cancelled"} if self.cancelling or reject is None
                       else {"outcome": "selected", "optionId": reject})
            reply = {"jsonrpc": "2.0", "id": message["id"], "result": {"outcome": outcome}}
        else:
            reply = {"jsonrpc": "2.0", "id": message["id"],
                     "error": {"code": -32601, "message": "not offered to an owned worker"}}
        try:
            self._write(reply)
        except Failure:
            pass

    def _notice(self, message):
        params = message.get("params")
        if message["method"] != "session/update" or not isinstance(params, dict) or not self.collecting:
            return
        update = params.get("update")
        if params.get("sessionId") != self.session or not isinstance(update, dict):
            return
        kind = update.get("sessionUpdate")
        if kind == "agent_message_chunk":
            content = update.get("content")
            text = content.get("text") if isinstance(content, dict) and content.get("type") == "text" else None
            if isinstance(text, str) and text:
                if not self.open_segment:
                    self.segments.append([])
                    self.open_segment = True
                self.segments[-1].append(text)
        elif kind in BREAKS:
            self.open_segment = False

    def send(self, method, params):
        with self.lock:
            self.serial += 1
            ident = self.serial
        self._write({"jsonrpc": "2.0", "id": ident, "method": method, "params": params})
        return ident

    def notify(self, method, params):
        self._write({"jsonrpc": "2.0", "method": method, "params": params})

    def wait(self, ident, seconds=None):
        with self.changed:
            if not self.changed.wait_for(lambda: ident in self.replies or self.closed, seconds):
                raise Failure("agent-timeout")
            if ident not in self.replies:
                raise Failure("agent-closed")
            reply = self.replies.pop(ident)
        if "error" in reply:
            error = reply["error"] if isinstance(reply["error"], dict) else {}
            raise Failure("agent-error", {"code": error.get("code"), "message": str(error.get("message"))[:300]})
        return reply.get("result")

    def call(self, method, params, seconds=None):
        return self.wait(self.send(method, params), seconds)

    def answer(self):
        """The last message the agent wrote: what it said after its last tool call."""
        texts = ["".join(segment) for segment in self.segments]
        return next((text for text in reversed(texts) if text.strip()), "")

    def close(self):
        try:
            self.process.stdin.close()
        except OSError:
            pass
        try:
            return self.process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                return self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                return self.process.wait()


def emit(record):
    sys.stdout.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")
    sys.stdout.flush()


def run(source, cwd, resume, command, body, control):
    agent = Agent(command, cwd)
    done = threading.Event()

    def stop(*_):
        agent.process.terminate()
    signal.signal(signal.SIGTERM, stop)
    session = None
    try:
        hello = agent.call("initialize", {"protocolVersion": PROTOCOL, "clientCapabilities": {
            "fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}}, START_SECONDS)
        if not isinstance(hello, dict) or hello.get("protocolVersion") != PROTOCOL:
            raise Failure("agent-protocol")
        info = hello.get("agentInfo") if isinstance(hello.get("agentInfo"), dict) else {}
        described = {key: info[key] for key in ("name", "version") if isinstance(info.get(key), str)}
        if resume:
            if (hello.get("agentCapabilities") or {}).get("loadSession") is not True:
                raise Failure("agent-cannot-resume")
            agent.call("session/load", {"sessionId": resume, "cwd": cwd, "mcpServers": []}, START_SECONDS)
            session = resume
        else:
            created = agent.call("session/new", {"cwd": cwd, "mcpServers": []}, START_SECONDS)
            session = created.get("sessionId") if isinstance(created, dict) else None
            if not isinstance(session, str) or not session:
                raise Failure("agent-session")
        agent.session = session
        # The engine fixes this id to the owned request before any model call.
        control.bind(session)
        emit({"type": "xsm_acp_session", "source": source, "protocol_version": PROTOCOL, "session_id": session,
              "cwd": cwd, "resumed": bool(resume), "agent": described})

        def watch():
            while not done.wait(POLL_SECONDS):
                try:
                    if not agent.cancelling and control.cancellation_requested():
                        agent.cancelling = True
                        agent.notify("session/cancel", {"sessionId": session})
                except Exception:
                    return
        agent.collecting = True
        prompt = agent.send("session/prompt", {"sessionId": session, "prompt": [{"type": "text", "text": body}]})
        threading.Thread(target=watch, name="xsm-acp-cancellation", daemon=True).start()
        result = agent.wait(prompt)
        done.set()
        reason = result.get("stopReason") if isinstance(result, dict) else None
        if reason == "cancelled" and agent.cancelling:
            emit({"type": "xsm_acp_cancelled", "source": source, "session_id": session, "stop_reason": reason})
            control.report_stopped()
            return 0
        if reason != "end_turn":
            raise Failure("agent-stop", {"stop_reason": str(reason)[:80]})
        emit({"type": "xsm_acp_result", "source": source, "session_id": session, "stop_reason": reason,
              "text": agent.answer(), "messages": len(agent.segments), "permission_requests_denied": agent.denied})
        return 0
    except Failure as failure:
        emit({"type": "xsm_acp_failed", "source": source, "session_id": session, "reason": failure.reason,
              "detail": failure.detail})
        return 1
    except Exception as error:
        emit({"type": "xsm_acp_failed", "source": source, "session_id": session, "reason": type(error).__name__,
              "detail": None})
        return 1
    finally:
        done.set()
        agent.close()


def main(arguments=None):
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--source", required=True)
    parser.add_argument("--cwd", required=True)
    parser.add_argument("--resume")
    parser.add_argument("command", nargs="+")
    args = parser.parse_args(arguments)
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, os.pardir))
    from xsm.native_worker_control import WorkerControlClient
    # Taken out of the environment and made non-inheritable before any child exists.
    control = WorkerControlClient.from_environment()
    os.environ.pop("XSM_WORKER", None)
    try:
        return run(args.source, args.cwd, args.resume, args.command, sys.stdin.read(), control)
    finally:
        control.close()


# ---- reading the records back (engine side) ----

def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise OutputError("duplicate key in an ACP worker record")
        result[key] = value
    return result


def _constant(value):
    raise OutputError("non-JSON number in an ACP worker record")


def _records(output, source, context, cwd, terminal):
    if not isinstance(output, str):
        raise OutputError("ACP worker output must be text")
    try:
        records = [json.loads(line, object_pairs_hook=_unique, parse_constant=_constant)
                   for line in output.splitlines() if line.strip()]
    except (ValueError, RecursionError) as error:
        if isinstance(error, OutputError):
            raise
        raise OutputError("ACP worker output is not JSON Lines") from error
    if (len(records) != 2 or any(not isinstance(record, dict) or record.get("type") not in RECORDS
                                 or record.get("source") != source for record in records)):
        raise OutputError("ACP worker output is not one bound session and one end")
    opened, ended = records
    session = opened.get("session_id")
    if (opened["type"] != "xsm_acp_session" or opened.get("protocol_version") != PROTOCOL
            or not isinstance(session, str) or not session or type(opened.get("resumed")) is not bool):
        raise OutputError("ACP worker output has no bound session")
    if ended["type"] != terminal or ended.get("session_id") != session:
        raise OutputError("ACP worker turn did not end as %s" % terminal[len("xsm_acp_"):])
    expected = context.get("native_session_id")
    if expected is not None and session != expected:
        raise OutputError("ACP worker changed the owned conversation")
    if cwd is not None and (not isinstance(opened.get("cwd"), str)
                            or os.path.realpath(opened["cwd"]) != os.path.realpath(cwd)):
        raise OutputError("ACP worker ran in another workspace")
    agent = opened.get("agent")
    if not isinstance(agent, dict) or any(not isinstance(value, str) for value in agent.values()):
        raise OutputError("ACP worker session record is invalid")
    return opened, ended, session


def parse_result(output, source, context, cwd=None):
    opened, ended, session = _records(output, source, context, cwd, "xsm_acp_result")
    text = ended.get("text")
    if ended.get("stop_reason") != "end_turn" or not isinstance(text, str) or not text.strip():
        raise OutputError("ACP worker turn ended without an answer")
    denied = ended.get("permission_requests_denied")
    return {"body": text, "native_session_id": session,
            "native_evidence": {"event_count": 2, "terminal_event": "xsm_acp_result", "stop_reason": "end_turn",
                                "protocol_version": PROTOCOL, "resumed": opened["resumed"], "agent": opened["agent"],
                                "permission_requests_denied": denied if type(denied) is int else None}}


def parse_cancellation(output, source, context, cwd=None):
    opened, ended, session = _records(output, source, context, cwd, "xsm_acp_cancelled")
    if ended.get("stop_reason") != "cancelled":
        raise OutputError("ACP worker reported no confirmed cancellation")
    return {"native_session_id": session,
            "native_evidence": {"event_count": 2, "terminal_event": "xsm_acp_cancelled", "stop_reason": "cancelled",
                                "protocol_version": PROTOCOL, "native_state": "stopped"}}


if __name__ == "__main__":
    raise SystemExit(main())
