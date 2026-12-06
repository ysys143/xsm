"""Devin CLI 3000.15.14 hook: tells this session's xsm bridge what the host just did.

Devin runs this through hooks/xsm-host-hook at SessionStart, UserPromptSubmit,
PostToolUse, Stop and SessionEnd. It finds the session's MCP bridge, asks it one thing,
and prints Devin's own hook output when there is mail to hand over. On any failure it
prints nothing and ends with status 0: a broken hook steps aside, it never blocks a prompt.
"""
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = "devin"


def keys():
    # Devin gives a session's MCP children and all of its hooks the same DEVIN_TRACEPARENT
    # (measured on 3000.15.14). It is the only thing that tells two sessions of one daemon
    # apart. A session made by /clear has none; then only an unambiguous bridge is taken.
    return {"trace": os.environ.get("DEVIN_TRACEPARENT") or ""}


def request(data):
    """The bridge request for this hook input, or None when the event is not ours."""
    event, session = data.get("hook_event_name"), data.get("session_id")
    if not isinstance(session, str) or not session:
        return None
    folder = os.environ.get("DEVIN_PROJECT_DIR") or None
    if event == "SessionStart":
        return {"event": "start", "session": session, "cwd": folder}
    if event == "UserPromptSubmit":
        return {"event": "boundary", "turn": True, "session": session, "cwd": folder}
    if event == "PostToolUse":
        return {"event": "boundary", "session": session, "cwd": folder}
    if event == "Stop":
        return {"event": "stop", "session": session, "cwd": folder,
                "may_continue": data.get("stop_hook_active") is False}
    if event == "SessionEnd":
        return {"event": "end", "session": session}
    return None


def output(data, reply):
    """Devin's hook output for the bridge's reply, or None for nothing."""
    event = data.get("hook_event_name")
    if event in ("UserPromptSubmit", "PostToolUse") and isinstance(reply.get("inject"), str) and reply["inject"]:
        return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": reply["inject"]}}
    if event == "Stop" and isinstance(reply.get("continue"), str) and reply["continue"]:
        return {"decision": "block", "reason": reply["continue"]}
    return None


def main(argv):
    home = argv[argv.index("--home") + 1]
    data = json.loads(sys.stdin.read())
    asked = request(data) if isinstance(data, dict) else None
    if asked is None:
        return
    sys.path.insert(0, str(ROOT / "clients/python"))
    import xsm_hook_client
    reply = xsm_hook_client.call(RUNTIME, os.path.realpath(home), asked, keys())
    result = output(data, reply) if isinstance(reply, dict) else None
    if result is not None:
        sys.stdout.write(json.dumps(result))
        sys.stdout.flush()


if __name__ == "__main__":
    try:
        main(sys.argv)
    except BaseException:  # noqa: BLE001 - nothing here may fail the person's turn
        pass
    raise SystemExit(0)
