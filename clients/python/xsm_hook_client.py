"""The hook side of an MCP bridge: find this session's bridge and ask it one thing.

A hook command is short-lived and runs inside the person's turn, so everything here is
bounded and nothing raises: `ask` returns None when there is no bridge, the bridge is
slow, or anything else goes wrong, and the hook then prints nothing. Stdlib only, and no
import of xsm itself.
"""
from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import time


def rendezvous_dir():
    return os.environ.get("XSM_HOST_RENDEZVOUS") or "/tmp/xsm-%d" % os.getuid()


def hint_path(runtime, profile, keys):
    """Where a hook leaves the session its pairing keys name, for a bridge that starts later.

    A host can replace an MCP child in the middle of a session (Devin does after a long idle
    stretch). The new bridge has the same pairing keys as the hooks but has seen no hook yet;
    this note tells it which conversation it serves. A host with no key leaves none."""
    wanted = {name: value for name, value in sorted((keys or {}).items()) if value}
    if not wanted:
        return None
    digest = hashlib.sha256(json.dumps([runtime, profile, wanted]).encode()).hexdigest()[:24]
    return os.path.join(rendezvous_dir(), "h-%s.json" % digest)


def remember(runtime, profile, request, keys):
    """Keep, or drop at the end, the note for this hook's session. Never raises."""
    try:
        path = hint_path(runtime, profile, keys)
        if path is None:
            return
        if request.get("event") == "end":
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
            return
        session, cwd = request.get("session"), request.get("cwd")
        if not isinstance(session, str) or not session or not isinstance(cwd, str) or not os.path.isabs(cwd):
            return
        folder = os.path.dirname(path)
        os.makedirs(folder, mode=0o700, exist_ok=True)
        if os.lstat(folder).st_uid != os.getuid():
            return
        temporary = path + ".%d.tmp" % os.getpid()
        with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as stream:
            json.dump({"session": session, "cwd": cwd, "runtime": runtime, "profile": profile, "t": time.time()}, stream)
        os.replace(temporary, path)
    except Exception:
        pass


def processes():
    """pid -> (parent pid, start time), from one `ps` call."""
    try:
        out = subprocess.run(["ps", "-axo", "pid=,ppid=,lstart="], capture_output=True, text=True,
                             timeout=2).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    table = {}
    for line in out.splitlines():
        fields = line.split(None, 2)
        if len(fields) == 3 and fields[0].isdigit() and fields[1].isdigit():
            table[int(fields[0])] = (int(fields[1]), fields[2].strip())
    return table


def ancestors(table, limit=8):
    chain, pid = [], os.getppid()
    for _ in range(limit):
        if pid <= 1 or pid not in table:
            break
        chain.append(pid)
        pid = table[pid][0]
    return chain


def find(runtime, profile, session, keys=None, table=None):
    """The socket of the bridge that serves this hook's session, or None.

    A bridge qualifies when it is alive, belongs to this runtime and profile, and its
    parent is one of this hook's ancestors. The nearest such ancestor decides. Among
    several bridges under it the host's own pairing keys decide; with no key on either
    side, the bridge already bound to this session, or else the only one not yet bound.
    More than one candidate is never guessed at."""
    keys = {name: value for name, value in (keys or {}).items() if value}
    table = processes() if table is None else table
    chain = ancestors(table)
    if not chain:
        return None
    folder = rendezvous_dir()
    try:
        names = [name for name in os.listdir(folder) if name.startswith("b-") and name.endswith(".json")]
    except OSError:
        return None
    by_parent = {}
    for name in names:
        try:
            with open(os.path.join(folder, name), encoding="utf-8") as stream:
                beacon = json.load(stream)
            pid, parent = beacon["pid"], beacon["ppid"]
            if (beacon["runtime"] != runtime or beacon["profile"] != profile or parent not in chain
                    or table.get(pid, (None, None))[1] != beacon["lstart"]
                    or table.get(parent, (None, None))[1] != beacon["parent_lstart"]):
                continue
            by_parent.setdefault(parent, []).append(beacon)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    for parent in chain:
        beacons = by_parent.get(parent)
        if not beacons:
            continue
        own = {name: value for name, value in keys.items()}
        matching = [b for b in beacons
                    if {name: value for name, value in (b.get("keys") or {}).items() if value} == own]
        if len(matching) > 1:
            bound = [b for b in matching if b.get("session") == session]
            matching = bound or [b for b in matching if b.get("session") is None]
        return matching[0]["socket"] if len(matching) == 1 else None
    return None


def ask(path, request, deadline):
    """Send one request and read one reply before `deadline` (a time.monotonic value)."""
    if not path:
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as link:
            link.settimeout(min(0.25, max(0.01, deadline - time.monotonic())))
            link.connect(path)
            link.settimeout(max(0.01, deadline - time.monotonic()))
            link.sendall((json.dumps(request) + "\n").encode())
            chunks = []
            while True:
                link.settimeout(max(0.01, deadline - time.monotonic()))
                chunk = link.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
                if chunk.endswith(b"\n"):
                    break
        reply = json.loads(b"".join(chunks))
        return reply if isinstance(reply, dict) else None
    except (OSError, ValueError):
        return None


def call(runtime, profile, request, keys=None, seconds=1.5):
    """Find the bridge and ask it, all inside `seconds`. None on any failure."""
    deadline = time.monotonic() + seconds
    remember(runtime, profile, request, keys)
    try:
        path = find(runtime, profile, request.get("session"), keys)
        return ask(path, request, deadline)
    except Exception:
        return None
