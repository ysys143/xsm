"""Antigravity CLI (agy) hook: tells this conversation's xsm bridge what the host just did.

agy runs this through hooks/xsm-host-hook at SessionStart, PreInvocation and Stop. It
finds the process's MCP bridge, asks it one thing, and prints agy's own hook output when
there is mail to hand over. On any failure it prints nothing and ends with status 0: a
broken hook steps aside, it never blocks a turn.
"""
import json
import re
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = "agy"


def request(data):
    """The bridge request for this hook input, or None when the event is not ours."""
    event, session = data.get("hookEventName"), data.get("conversationId")
    if not isinstance(session, str) or not session:
        return None
    # A subagent runs as its own conversation under the root one. It is not a participant:
    # agy names the root, never the direct parent, so its place in the lineage is unknown.
    if data.get("rootConversationId") not in (None, "", session):
        return None
    folder = data.get("cwd") if isinstance(data.get("cwd"), str) else None
    if event == "SessionStart":
        return {"event": "start", "session": session, "cwd": folder}
    if event == "PreInvocation":
        # Only echo our random wake marker. Never forward ordinary user input.
        marker = re.match(r"^XSM notification \[([0-9a-f]{32})\]", str(data.get("lastUserInput", "")))
        request_data = {"event": "boundary", "turn": data.get("invocationNum") == 0,
                        "session": session, "cwd": folder, "data": {"transcriptPath": data.get("transcriptPath")}}
        if marker:
            request_data["wake_id"] = marker.group(1)
        return request_data
    if event == "Stop":
        # A cancelled turn fires no Stop at all (measured), and only a turn that ended on
        # its own may be kept going. agy leaves continuationActive false after a Stop hook
        # continued the turn, so executionNum is the guard against a loop.
        natural = data.get("terminationReason") == "NO_TOOL_CALL" and data.get("fullyIdle") is True
        return {"event": "stop", "session": session, "cwd": folder,
                "natural_idle": natural,
                "may_continue": (natural and data.get("executionNum") == 0 and data.get("continuationActive") is not True)}
    return None


def output(data, reply):
    """agy's hook output for the bridge's reply, or None for nothing."""
    event = data.get("hookEventName")
    if event == "PreInvocation" and isinstance(reply.get("inject"), str) and reply["inject"]:
        # A userMessage: the person sees it in the conversation, as they see their own prompt.
        return {"injectSteps": [{"userMessage": reply["inject"]}]}
    if event == "Stop" and isinstance(reply.get("continue"), str) and reply["continue"]:
        return {"decision": "continue", "reason": reply["continue"]}
    return None


def main(argv):
    home = argv[argv.index("--home") + 1]
    data = json.loads(sys.stdin.read())
    asked = request(data) if isinstance(data, dict) else None
    if asked is None:
        return
    sys.path.insert(0, str(ROOT / "clients/python"))
    import xsm_hook_client
    reply = xsm_hook_client.call(RUNTIME, os.path.realpath(home), asked)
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
