"""Whether another agent CLI stands between this process and a Claude Code or Codex session.

xsm finds a Claude Code or Codex session by walking up to its process, or from what that
session exports to the shells it starts. Other agent CLIs break both signs without meaning
to: they import Claude Code's hooks and MCP servers (Devin does by default), and they are
started from Claude's and Codex's own shells, where they inherit the session's socket and
ids. Then xsm's Claude hook, MCP server or command runs inside the other CLI while every
sign still points at the session outside it: a hook registered a second record under the
outer Claude's pid, and a command signed as that Claude.

Those CLIs take part through their own bindings (integrations/<runtime>/). Here the three
entry points that speak for Claude Code and Codex ask one question, and step aside when
the answer names another host: the hook prints nothing, the MCP server offers no tools,
the command has no caller.

No runtime is named in this file. The hosts come from integrations/host-processes.json,
which a binding extends. Any failure answers None, which is the behaviour before this
existed.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from . import identity, probe

CATALOG = Path(__file__).resolve().parents[1] / "integrations" / "host-processes.json"
NATIVE = ("claude", "codex")


def catalog() -> dict:
    """runtime -> {"processes": [...], "hook_environment": [...]}; empty when there is none."""
    try:
        value = json.loads(CATALOG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {name: entry for name, entry in value.items()
            if isinstance(name, str) and isinstance(entry, dict)} if isinstance(value, dict) else {}


def processes() -> dict | None:
    """pid -> (parent pid, command name) from one `ps` call; None where `ps` cannot run."""
    out = probe.command(["ps", "-axo", "pid=,ppid=,comm="])
    if not out:
        return None
    table = {}
    for line in out.splitlines():
        fields = line.split(None, 2)
        if len(fields) == 3 and fields[0].isdigit() and fields[1].isdigit():
            table[int(fields[0])] = (int(fields[1]), os.path.basename(fields[2].strip()))
    return table


def nearer(*, hook: bool = False, environ=None, table=None, start=None) -> str | None:
    """The runtime of a catalogued host that is a nearer ancestor than any Claude Code or
    Codex process, or None.

    Nearer is strict. A Claude Code started from another CLI's shell is found first on the
    way up and stays Claude's own: by its command name, or by the pid its inbox socket is
    named after when the name says nothing (an npm install runs as `node`).

    `hook` is for the hook path, which runs at every prompt: a catalogued host sets its own
    variable for the hooks it runs, so without one there is no process table to read.
    """
    try:
        hosts = catalog()
        if not hosts:
            return None
        environ = os.environ if environ is None else environ
        if hook and not any(environ.get(name) for entry in hosts.values()
                            for name in entry.get("hook_environment") or ()):
            return None
        names = {name: runtime for runtime, entry in hosts.items() for name in entry.get("processes") or ()}
        table = processes() if table is None else table
        if not table:
            return None
        own_socket = identity.pid_from_socket(environ.get("CLAUDE_CODE_MESSAGING_SOCKET") or "")
        pid = os.getppid() if start is None else start
        for _ in range(16):
            if pid <= 1 or pid not in table:
                return None
            parent, name = table[pid]
            if name in NATIVE or pid == own_socket:
                return None
            if name in names:
                return names[name]
            pid = parent
        return None
    except Exception:                    # noqa: BLE001 - a guard that breaks is no guard: as before
        return None
