#!/usr/bin/env python3
"""Records what a hook command or an MCP stdio child of an agent CLI really gets.

Used by the Devin and agy host probes (docs/plan/runtime-protocol/devin-agy-probes.md).
Stdlib only. It makes no claim about xsm: it only writes what it saw into --dir.

  probe-host-instrument.py hook --dir DIR    registered as a hook command
  probe-host-instrument.py mcp  --dir DIR    registered as an MCP stdio server
  probe-host-instrument.py summary --dir DIR  prints what the two modes recorded, as JSON

Hook mode follows DIR/script.json when it names the event:
  {"UserPromptSubmit": {"sleep": 0, "exit": 0, "stdout": "{...}"}}
"""
import argparse
import json
import os
import subprocess
import sys
import threading
import time

SHOWN = ("DEVIN", "ANTIGRAVITY", "XSM", "CLAUDE", "CODEX", "XDG", "PLUGIN", "PROBE", "AGY", "GEMINI",
         "ORCA", "TMUX", "MCP")
PLAIN = ("HOME", "PWD", "PATH", "SHELL", "TERM", "USER", "TMPDIR", "LANG")
HIDDEN = ("TOKEN", "KEY", "SECRET", "CSRF", "PASSWORD", "CREDENTIAL", "AUTH")


def environment():
    """Every name, and the values of the ones that say which host and session this is."""
    shown = {}
    for name, value in os.environ.items():
        if any(word in name.upper() for word in HIDDEN):
            continue
        if name in PLAIN or name.upper().startswith(SHOWN):
            shown[name] = value
    return {"names": sorted(os.environ), "values": shown}


def ancestry(limit=12):
    """This process and its ancestors: pid, ppid, start time, comm and the head of args."""
    chain, pid = [], os.getpid()
    for _ in range(limit):
        try:
            out = subprocess.run(["ps", "-o", "ppid=,lstart=,comm=", "-p", str(pid)], capture_output=True,
                                 text=True, timeout=5).stdout.strip()
            args = subprocess.run(["ps", "-o", "args=", "-p", str(pid)], capture_output=True,
                                  text=True, timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            break
        if not out:
            break
        fields = out.split(None, 6)
        if len(fields) < 7:
            break
        ppid = int(fields[0])
        chain.append({"pid": pid, "ppid": ppid, "lstart": " ".join(fields[1:6]), "comm": fields[6],
                      "args": args[:400]})
        if ppid <= 1:
            break
        pid = ppid
    return chain


def open_fds():
    """Which descriptors above stderr this process was given (a control fd would show here)."""
    found = []
    for fd in range(3, 64):
        try:
            os.fstat(fd)
        except OSError:
            continue
        found.append(fd)
    return found


def write(directory, name, value):
    os.makedirs(directory, exist_ok=True)
    temporary = os.path.join(directory, ".%s.%d" % (name, os.getpid()))
    with open(temporary, "w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(temporary, os.path.join(directory, name))


def hook(directory):
    started = time.time()
    raw = sys.stdin.read()
    try:
        data = json.loads(raw) if raw.strip() else None
    except ValueError:
        data = None
    event = "unknown"
    if isinstance(data, dict):
        event = str(data.get("hook_event_name") or data.get("hookEventName") or "unknown")
    record = {"mode": "hook", "event": event, "time": started, "argv": sys.argv, "cwd": os.getcwd(),
              "stdin": data if data is not None else raw, "env": environment(), "ancestry": ancestry(),
              "fds": open_fds(), "stdin_tty": sys.stdin.isatty(), "stdout_tty": sys.stdout.isatty()}
    step = {}
    try:
        with open(os.path.join(directory, "script.json"), encoding="utf-8") as stream:
            step = json.load(stream).get(event) or {}
    except (OSError, ValueError):
        step = {}
    record["script"] = step
    write(directory, "hook-%s-%d.json" % (event, time.time_ns()), record)
    if step.get("sleep"):
        time.sleep(float(step["sleep"]))
    if step.get("stdout") is not None:
        text = step["stdout"]
        sys.stdout.write(text if isinstance(text, str) else json.dumps(text))
        sys.stdout.flush()
    return int(step.get("exit", 0))


class Server:
    """A newline-delimited JSON-RPC MCP server that logs everything it is sent."""

    def __init__(self, directory):
        self.directory = directory
        self.log = os.path.join(directory, "mcp-%d.jsonl" % os.getpid())
        self.lock = threading.Lock()
        self.pending = {}
        self.next_id = 1000
        self.client = {}

    def note(self, kind, value):
        os.makedirs(self.directory, exist_ok=True)
        with self.lock, open(self.log, "a", encoding="utf-8") as stream:
            stream.write(json.dumps({"t": time.time(), "kind": kind, "value": value}, ensure_ascii=False) + "\n")

    def send(self, message):
        self.note("out", message)
        with self.lock:
            sys.stdout.write(json.dumps(message) + "\n")
            sys.stdout.flush()

    def request(self, method, params, timeout):
        with self.lock:
            self.next_id += 1
            ident = self.next_id
            done = threading.Event()
            self.pending[ident] = [done, None]
        self.send({"jsonrpc": "2.0", "id": ident, "method": method, "params": params})
        answered = done.wait(timeout)
        with self.lock:
            reply = self.pending.pop(ident)[1]
        return reply if answered else {"timeout": timeout}

    def tools(self):
        text = {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}
        return [
            {"name": "probe_echo", "description": "Returns the text it was given.", "inputSchema": text},
            {"name": "probe_slow", "description": "Waits the given seconds, then returns.",
             "inputSchema": {"type": "object", "properties": {"seconds": {"type": "number"}},
                             "required": ["seconds"]}},
            {"name": "probe_elicit", "description": "Asks the person a question through the client.",
             "inputSchema": text},
        ]

    def call(self, ident, params):
        name, arguments = params.get("name"), params.get("arguments") or {}
        if name == "probe_echo":
            result = "echo: %s" % arguments.get("text")
        elif name == "probe_slow":
            time.sleep(float(arguments.get("seconds", 1)))
            result = "slept"
        elif name == "probe_elicit":
            if "elicitation" not in (self.client.get("capabilities") or {}):
                result = "client did not advertise elicitation"
            else:
                reply = self.request("elicitation/create", {
                    "message": str(arguments.get("text")),
                    "requestedSchema": {"type": "object", "properties": {
                        "choice": {"type": "string", "enum": ["yes", "no"]}}, "required": ["choice"]}}, 120)
                result = "elicitation reply: %s" % json.dumps(reply)
        else:
            self.send({"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": "unknown tool"}})
            return
        self.send({"jsonrpc": "2.0", "id": ident, "result": {"content": [{"type": "text", "text": result}]}})

    def handle(self, message):
        ident, method = message.get("id"), message.get("method")
        if method is None:
            with self.lock:
                slot = self.pending.get(ident)
                if slot:
                    slot[1] = message.get("result", message.get("error"))
                    slot[0].set()
            return
        params = message.get("params") or {}
        if method == "initialize":
            self.client = params
            self.send({"jsonrpc": "2.0", "id": ident, "result": {
                "protocolVersion": params.get("protocolVersion", "2025-03-26"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "xsm-probe", "version": "0"}}})
        elif method == "tools/list":
            self.send({"jsonrpc": "2.0", "id": ident, "result": {"tools": self.tools()}})
        elif method == "tools/call":
            threading.Thread(target=self.call, args=(ident, params), daemon=True).start()
        elif method == "ping":
            self.send({"jsonrpc": "2.0", "id": ident, "result": {}})
        elif ident is not None:
            self.send({"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": "unknown method"}})

    def run(self):
        self.note("start", {"argv": sys.argv, "cwd": os.getcwd(), "env": environment(),
                            "ancestry": ancestry(), "fds": open_fds()})
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except ValueError:
                self.note("garbage", line[:500])
                continue
            self.note("in", message)
            if isinstance(message, dict):
                self.handle(message)
        self.note("eof", {"ancestry": ancestry()})
        return 0


def _chain(ancestry_rows):
    return [{"pid": row["pid"], "comm": os.path.basename(row["comm"]), "lstart": row["lstart"]}
            for row in ancestry_rows]


def summary(directory):
    """One JSON object: a timeline, what each hook event carried, and what each MCP child was told."""
    timeline, events, servers = [], {}, []
    for name in sorted(os.listdir(directory)):
        path = os.path.join(directory, name)
        if name.startswith("hook-") and name.endswith(".json"):
            with open(path, encoding="utf-8") as stream:
                record = json.load(stream)
            data = record["stdin"] if isinstance(record["stdin"], dict) else {}
            entry = events.setdefault(record["event"], {"count": 0, "keys": set(), "env": set(), "samples": [],
                                                        "chains": []})
            entry["count"] += 1
            entry["keys"].update(data)
            entry["env"].update(record["env"]["values"])
            chain = _chain(record["ancestry"])
            if chain not in entry["chains"]:
                entry["chains"].append(chain)
            if len(entry["samples"]) < 2:
                entry["samples"].append(data)
            timeline.append({"t": record["time"], "what": "hook " + record["event"],
                             "session": data.get("session_id") or data.get("conversationId"),
                             "parent": record["ancestry"][1]["pid"] if len(record["ancestry"]) > 1 else None})
        elif name.startswith("mcp-") and name.endswith(".jsonl"):
            server = {"file": name, "calls": [], "eof": False}
            with open(path, encoding="utf-8") as stream:
                for line in stream:
                    row = json.loads(line)
                    value = row["value"]
                    if row["kind"] == "start":
                        server.update(cwd=value["cwd"], env=value["env"]["values"], chain=_chain(value["ancestry"]),
                                      fds=value["fds"])
                        timeline.append({"t": row["t"], "what": "mcp start", "pid": value["ancestry"][0]["pid"],
                                         "parent": value["ancestry"][0]["ppid"]})
                    elif row["kind"] == "in" and isinstance(value, dict):
                        method = value.get("method")
                        if method == "initialize":
                            server["initialize"] = value.get("params")
                        if method == "tools/call":
                            server["calls"].append(value.get("params"))
                        if method:
                            timeline.append({"t": row["t"], "what": "mcp " + method, "file": name})
                    elif row["kind"] == "eof":
                        server["eof"] = True
                        timeline.append({"t": row["t"], "what": "mcp eof", "file": name})
            servers.append(server)
    for entry in events.values():
        entry["keys"], entry["env"] = sorted(entry["keys"]), sorted(entry["env"])
    timeline.sort(key=lambda row: row["t"])
    start = timeline[0]["t"] if timeline else 0
    for row in timeline:
        row["t"] = round(row["t"] - start, 3)
    json.dump({"events": events, "servers": servers, "timeline": timeline}, sys.stdout, ensure_ascii=False, indent=1)
    sys.stdout.write("\n")
    return 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("hook", "mcp", "summary"))
    parser.add_argument("--dir", required=True)
    args = parser.parse_args()
    if args.mode == "hook":
        return hook(args.dir)
    if args.mode == "summary":
        return summary(args.dir)
    return Server(args.dir).run()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except BaseException as error:  # noqa: BLE001 - a probe must not be what breaks the session
        try:
            sys.stderr.write("probe-host-instrument: %r\n" % (error,))
        except OSError:
            pass
        raise SystemExit(0)
