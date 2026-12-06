#!/usr/bin/env python3
"""Speaks the Agent Client Protocol to an agent CLI's `acp` mode and records what comes back.

Serves P0-13 of docs/plan/runtime-protocol/devin-agy-probes.md: can a frontend learn the native
session id before the first model turn, hand the session an MCP server, and cancel a turn?

  probe-host-acp.py --cwd DIR [--mcp NAME=COMMAND ARG...] [--prompt TEXT] [--cancel-after S] -- CLI acp ...

The environment is inherited as is, so run it from the disposable profile's shell. Stdlib only.
"""
import argparse
import json
import subprocess
import sys
import threading
import time


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cwd", required=True)
    parser.add_argument("--mcp", action="append", default=[], help="NAME=COMMAND,ARG,ARG")
    parser.add_argument("--prompt")
    parser.add_argument("--cancel-after", type=float)
    parser.add_argument("--wait", type=float, default=40)
    parser.add_argument("command", nargs="+")
    args = parser.parse_args()
    servers = []
    for item in args.mcp:
        name, _, rest = item.partition("=")
        parts = rest.split(",")
        servers.append({"name": name, "command": parts[0], "args": parts[1:], "env": []})
    child = subprocess.Popen(args.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, cwd=args.cwd)
    started, events, replies, lock = time.time(), [], {}, threading.Lock()

    def note(kind, value):
        with lock:
            events.append({"t": round(time.time() - started, 3), "kind": kind, "value": value})

    def send(message):
        note("out", message)
        child.stdin.write(json.dumps(message) + "\n")
        child.stdin.flush()

    def read():
        for line in child.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except ValueError:
                note("garbage", line[:300])
                continue
            note("in", message)
            if "method" in message and "id" in message:
                # A request to the client. Permission requests are cancelled; nothing else is offered.
                if message["method"] == "session/request_permission":
                    send({"jsonrpc": "2.0", "id": message["id"], "result": {"outcome": {"outcome": "cancelled"}}})
                else:
                    send({"jsonrpc": "2.0", "id": message["id"],
                          "error": {"code": -32601, "message": "not offered by this probe"}})
            elif "id" in message:
                with lock:
                    replies[message["id"]] = message

    def errors():
        for line in child.stderr:
            note("stderr", line.rstrip()[:300])

    threading.Thread(target=read, daemon=True).start()
    threading.Thread(target=errors, daemon=True).start()

    def call(ident, method, params, timeout):
        send({"jsonrpc": "2.0", "id": ident, "method": method, "params": params})
        deadline = time.time() + timeout
        while time.time() < deadline:
            with lock:
                if ident in replies:
                    return replies[ident]
            time.sleep(0.05)
        return None

    result = {"command": args.command}
    result["initialize"] = call(1, "initialize", {"protocolVersion": 1, "clientCapabilities": {
        "fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}}, 30)
    created = call(2, "session/new", {"cwd": args.cwd, "mcpServers": servers}, 60)
    result["session_new"] = created
    result["session_new_at"] = round(time.time() - started, 3)
    session = ((created or {}).get("result") or {}).get("sessionId")
    if session and args.prompt:
        send({"jsonrpc": "2.0", "id": 3, "method": "session/prompt",
              "params": {"sessionId": session, "prompt": [{"type": "text", "text": args.prompt}]}})
        if args.cancel_after is not None:
            time.sleep(args.cancel_after)
            send({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": session}})
        deadline = time.time() + args.wait
        while time.time() < deadline:
            with lock:
                if 3 in replies:
                    break
            time.sleep(0.1)
        result["prompt_reply"] = replies.get(3)
    child.stdin.close()
    try:
        result["exit"] = child.wait(timeout=15)
    except subprocess.TimeoutExpired:
        child.kill()
        result["exit"] = "killed after 15s"
    with lock:
        result["events"] = events
    json.dump(result, sys.stdout, ensure_ascii=False, indent=1)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
