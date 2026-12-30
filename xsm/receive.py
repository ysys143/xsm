"""The receive side: one hook entry point for both runtimes.

Two rules shape this file.

1. A hook that dies stops gating. Claude reports a crashed hook as a
   non-blocking error and runs the prompt anyway, so a broken gate is an open
   gate (S8-g2). Everything here runs under a catch-all. Until 2026-10-01 its
   fallback refused what looked like a peer message; a person pasting an xsm
   log was refused with it, and a conversation they wanted was lost to our
   bug. User decision, 2026-10-01: a gate that breaks steps aside. The prompt
   goes through with a note that it was not checked (policy `fail_open`;
   false brings the refusal back), and nothing here ever blocks a person's own
   prompt. A write that fails (a state folder that cannot be written) decides
   nothing either. With `fail_open` false all of that is the way it was: a session
   that cannot be identified, a sender nobody registered and a failed write each
   block again (2026-10-02: the switch had restored only the catch-all).
2. The runtime is decided from the hook input's own fields, not from path
   strings (ADR-0001 draft A'), because CODEX_HOME and CLAUDE_CONFIG_DIR can
   live anywhere.
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import sys
import time
from contextlib import nullcontext

from . import (config, context, envelope, housekeeping, identity, inbox, ledger, paths, provenance, registry,
               workers)

CLAUDE_FIELDS = ("scratchpad_dir", "session_title", "prompt_id")
CODEX_FIELDS = ("turn_id",)


def detect_runtime(data: dict) -> str:
    """The hook input says who is calling; the environment only guesses.

    Environment variables are inherited: a Codex started from a Claude
    session's terminal carries CLAUDE_CODE_SESSION_ID, so trusting env first
    would register that Codex session as Claude. Order: input fields, then the
    transcript's location, then the environment as a last resort.
    """
    if any(f in data for f in CLAUDE_FIELDS):
        return "claude"
    if any(f in data for f in CODEX_FIELDS):
        return "codex"
    # Claude writes <CONFIG_DIR>/projects/…, Codex writes <CODEX_HOME>/sessions/….
    tp = data.get("transcript_path") or ""
    if "/projects/" in tp:
        return "claude"
    if "/sessions/" in tp:
        return "codex"
    if os.environ.get("CODEX_HOME") and not os.environ.get("CLAUDE_CODE_SESSION_ID"):
        return "codex"
    return "claude"


def home_of(runtime: str, data: dict) -> str | None:
    if runtime == "claude":
        env = os.environ.get("CLAUDE_CONFIG_DIR")
        if env:
            return env
        tp = data.get("transcript_path") or ""
        marker = "/projects/"
        return tp[:tp.index(marker)] if marker in tp else os.path.expanduser("~/.claude")
    env = os.environ.get("CODEX_HOME")
    if env:
        return env
    tp = data.get("transcript_path") or ""
    marker = "/sessions/"
    return tp[:tp.index(marker)] if marker in tp else os.path.expanduser("~/.codex")


def stated_home(runtime: str, data: dict) -> str | None:
    """home_of, but only when the hook says it: the runtime's home variable or
    its transcript's location. None where home_of would fall back to the
    default folder, which is a guess and must not overrule a pointer's home."""
    env = "CLAUDE_CONFIG_DIR" if runtime == "claude" else "CODEX_HOME"
    marker = "/projects/" if runtime == "claude" else "/sessions/"
    if os.environ.get(env) or marker in (data.get("transcript_path") or ""):
        return home_of(runtime, data)
    return None


def pid_of(runtime: str) -> int | None:
    if runtime == "claude":
        pid = identity.pid_from_socket(os.environ.get("CLAUDE_CODE_MESSAGING_SOCKET", ""))
        if pid:
            return pid
        return identity.ancestor_pid({"claude"})
    return identity.ancestor_pid({"codex"}) or os.getppid()


def session_folder(runtime: str, data: dict) -> str:
    """The folder a session belongs to, which decides its scope. For Claude
    that is where it started: the hook input's `cwd` follows every `cd` its
    Bash tool makes, so one `cd` into a subfolder moved the session there in
    `xsm who` and in every scope check (2026-09-23). Claude Code gives hooks
    the start folder as CLAUDE_PROJECT_DIR. Codex's shell does not keep a
    `cd`, so its `cwd` already is the start folder."""
    if runtime == "claude" and os.environ.get("CLAUDE_PROJECT_DIR"):
        return os.environ["CLAUDE_PROJECT_DIR"]
    return data.get("cwd") or os.getcwd()


def register(data: dict, runtime: str) -> dict | None:
    session_id = data.get("session_id")
    home = home_of(runtime, data)
    pid = pid_of(runtime)
    if session_id and not pid:
        # The session env vars are missing (an older runtime, an odd launcher).
        # If this session registered before, its own pointer still knows the pid.
        known = registry.by_session(runtime, session_id, home=home)
        pid = known and known.get("pid")
    if not (session_id and home and pid):
        paths.append_jsonl("decisions.jsonl", {
            "event": data.get("hook_event_name"), "runtime": runtime,
            "decision": "register-skipped",
            "reason": "missing %s" % ", ".join(
                n for n, v in (("session_id", session_id), ("home", home), ("pid", pid)) if not v)})
        return None
    try:
        current = registry.upsert(runtime, home, session_id, pid, session_folder(runtime, data),
                               permission_mode=data.get("permission_mode"),
                               name=data.get("session_title"),
                               mcp_pid=registry.beacon_for(pid) if runtime == "codex" else None,
                               socket=os.environ.get("CLAUDE_CODE_MESSAGING_SOCKET")
                               if runtime == "claude" else None,
                               inside=os.environ.get("CODEX_THREAD_ID" if runtime == "claude"
                                                     else "CLAUDE_CODE_SESSION_ID") or None,
                               **({"transcript_path": data["transcript_path"]}
                                  if data.get("transcript_path") else {}))
        from . import network
        if registry._registered_pointer(current):
            network.note_native_reader(current)
        return current
    except OSError as err:
        # A state folder that cannot be written must not make a session
        # unknown to the gate, which then could not check anything (2026-10-01).
        if _fail_closed():
            raise
        _write_failed("registry.upsert", err)
        return registry.by_session(runtime, session_id, home=home)


def call_context(runtime: str, data: dict, me: dict | None = None) -> context.CallContext:
    """The receiving hook's own caller identity, in the same shape the CLI and
    the MCP server build (P01 item 1). Here the runtime named its session id and
    home in the hook input, so the basis is `hook_input` -- exact. A hook with no
    session id at all has no identity to speak of, and says `none`.

    `me` is the registry record when there is one, so the context carries the
    home and generation the record holds; otherwise the home comes from the
    hook's own fields (home_of), which is what registered it.
    """
    session_id = data.get("session_id")
    home = (me or {}).get("home") or home_of(runtime, data)
    if me:
        return context.of_record(me, context.BASIS_HOOK,
                                 evidence=("the hook input named session %s" % session_id,))
    return context.for_hook(runtime, session_id, home, session_folder(runtime, data))


def _consent_actor(runtime, data):
    """Question/command hooks must not attribute a retired process to its replacement."""
    from . import migration
    actor = registry.by_session(runtime, data['session_id'], home=home_of(runtime, data))
    if not actor or migration.active_error(actor):
        return None
    if migration.has_generation_fences(actor):
        pid = pid_of(runtime)
        if not pid or pid != actor.get('pid'):
            return None
        if migration.generation_blocked(dict(actor, pid=pid, lstart=identity.lstart(pid))):
            return None
    return actor


def _write_failed(what: str, err: OSError) -> None:
    paths.append_jsonl("decisions.jsonl", {"event": "write-failed", "decision": "pass",
                                           "reason": "%s: %s" % (what, type(err).__name__)})


def _safely(fn, *args, **kwargs):
    """Run a write the verdict does not depend on. The check has decided; a
    ledger or inbox that cannot be written must not turn that into a block, or
    into an error that blocks (2026-10-01). With fail_open false it is the error
    again, which the catch-all in main() turns into a refusal, as it was."""
    try:
        return fn(*args, **kwargs)
    except OSError as err:
        if _fail_closed():
            raise
        _write_failed(getattr(fn, "__name__", "write"), err)
        return None


def _emit(runtime: str, payload: dict | None) -> None:
    if payload:
        print(json.dumps(payload, ensure_ascii=False))


def _outcome(parsed) -> str | None:
    """How the sender says a task ended, if it said so in a way this version
    knows. An unknown value folds to nothing: the message is still delivered,
    it simply carries no outcome here (PROTOCOL 7)."""
    value = parsed.header.get("outcome")
    return value if value in envelope.OUTCOMES else None


def _index_reply(parsed, me, decision):
    if decision != "pass" or not me:
        return False
    if ledger.status(parsed.header.get("id") or "").get("from_certainty") == "provisional":
        return False
    sender, _ = _sender_record(parsed)
    if sender is None:
        return False
    from . import questions
    accepted = questions.record_reply(me, sender, parsed.header, parsed.body)
    if accepted:
        inbox.drop_reply(me, parsed.header.get("id"))
        try:
            from . import setup_flow
            setup_flow.observe_roundtrip(me,sender,parsed.header.get('reply-to'),parsed.header.get('id'))
        except (OSError,ValueError,KeyError,TypeError) as exc:
            try:
                paths.append_jsonl('decisions.jsonl',{'event':'setup-observation-unavailable',
                    'request_id':parsed.header.get('reply-to'),'error':type(exc).__name__})
            except OSError:pass
    return accepted


def poll_replies(me: dict, request_id: str) -> int:
    """Index matching, checked replies without consuming any inbox message."""
    from . import probe, handoff
    with probe.quick():
        matched = 0
        items = (inbox.peek(str(me.get("session_id"))) + inbox.reply_copies(me, request_id)
                 + handoff.reply_copies(me,request_id))
        for item in items:
            parsed = envelope.parse(item["content"])
            if parsed.header.get("reply-to") != request_id or parsed.header.get("kind") != "reply":
                continue
            receipt = ledger.receipt_of(parsed.header.get("id") or "")
            if receipt and receipt.get("decision") in ("held", "blocked"):
                try:
                    original = handoff.status(me, parsed.header.get("id"))
                except (OSError, ValueError, KeyError, TypeError):
                    continue
                if not handoff.old_p2p_copy_receipt(original, receipt, me):
                    continue
            decision, _ = check(parsed, me)
            if _index_reply(parsed, me, decision):
                matched += 1
        return matched


def _close_task(parsed, outcome: str | None, me=None) -> None:
    """Record on the task's own ledger entry how it ended. The task was sent
    from here, so its entry is in this machine's ledger; the worker that
    answered may be stopped and forgotten a moment later."""
    task_id = parsed.header.get("reply-to")
    if task_id and outcome:
        if me is not None:
            from . import questions
            request = questions.status(me, task_id)
            if request["status"] != "not-found":
                sender, _ = _sender_record(parsed)
                if (sender is None or not questions.expects_reply(me, sender, task_id)
                        or ledger.status(parsed.header.get("id") or "").get("from_certainty") == "provisional"):
                    return
        ledger.close(task_id, outcome, {"name": parsed.header.get("from"),
                                        "ref": parsed.header.get("ref")})


def allow_with_context(runtime: str, context: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                   "additionalContext": context}}


def _current_owner(me: dict | None) -> dict | None:
    """`me`, or the session that took its place by a committed migration."""
    if not me or not me.get("session_id"):
        return me
    try:
        from . import migration
        owner = migration.current_owner(me)
    except Exception:       # fail open: a hold never fails for want of this
        return me
    return owner if owner and owner.get("ref") else me


def hold(runtime: str, reason: str, data: dict, me: dict | None, parsed) -> str | None:
    """Keep the body before refusing it. A Codex hook block consumes the queue
    item and leaves no trace in the transcript (S6), so if we do not store it
    the message is simply gone. If storing fails we do not block at all.

    A hold made while the session was being migrated belongs to its current
    owner: the gate may have started before the move committed (SM-F12)."""
    me = _current_owner(me)
    name = "%d" % int(time.time() * 1000)
    try:
        paths.write_json(paths.path(paths.HELD, "%s.json" % name), {
            "t": time.time(), "reason": reason, "runtime": runtime,
            "receiver": me and me.get("name"), "id": parsed.header.get("id"),
            # Whatever the sender revealed, in order of usefulness: our own
            # header, the envelope's display name, then the raw reply address.
            # An injected message has none of the first two (S8-g2), and the
            # socket path is then the only trace of where it came from.
            "from": (parsed.header.get("from") or parsed.attrs.get("from-name")
                     or parsed.attrs.get("from") or "unknown"),
            "scope": parsed.header.get("scope"), "body": parsed.body[:4000],
            "truncated": len(parsed.body) > 4000,
            # What `xsm held deliver` needs to show it as it would have been:
            # who it was for, and the header and envelope it came with.
            "receiver_ref": me and me.get("ref"), "header": parsed.header,
            "attrs": parsed.attrs})
        return name
    except OSError:
        return None


def block(runtime: str, reason: str) -> dict:
    out = {"decision": "block", "reason": "xsm: %s" % reason}
    if runtime == "claude":
        out["hookSpecificOutput"] = {"hookEventName": "UserPromptSubmit",
                                     "suppressOriginalPrompt": True}
    return out


def handle(data: dict) -> dict | None:
    """One span per hook call. A session's first sign of life is its
    SessionStart hook; without a span there, a session that never came up
    and one that came up and did nothing look the same from outside."""
    try:
        from . import telemetry
    except ImportError:
        return _handle(data)
    event = data.get("hook_event_name") or "unknown"
    with telemetry.span("xsm.hook.%s" % event, {"xsm.hook.event": event,
                                                "xsm.hook.runtime": detect_runtime(data)}):
        return _handle(data)


def _link_cli() -> None:
    """Keep ~/.local/bin/xsm on the Codex plugin that runs this hook.

    Codex, unlike Claude, puts no plugin bin/ on PATH, and the skill runs `xsm`
    by name (measured with Codex 0.158, 2026-09-29). A plugin has no install
    step of its own, so session start is where the link is made, and where it
    follows the plugin to a new version. Only from a plugin copy: a checkout's
    hook leaves PATH to the person, and install_cli() itself moves nothing but
    a link into another plugin version."""
    from . import install
    if not re.search(install.PLUGIN_CACHE, install.REPO + "/"):
        return
    try:
        install.install_cli()
    except OSError:
        pass                            # a read-only ~/.local/bin must not stop the session


def _handle(data: dict) -> dict | None:
    runtime = detect_runtime(data)
    event = data.get("hook_event_name")
    if event in ("PreToolUse", "PostToolUse", "PostToolUseFailure"):
        worker_name = os.environ.get("XSM_WORKER")
        worker = workers.load(worker_name) if worker_name else None
        if worker:
            from . import native_permissions
            native_permissions.observe(worker, data, runtime)
        if event != "PostToolUse":
            return None
    if data.get("hook_event_name") == "PermissionRequest":
        return workers.permission_request(data, runtime)
    if data.get("hook_event_name") == "SessionEnd":
        # Do not re-register on the way out; just note the goodbye.
        if data.get("session_id"):
            ended = registry.mark_ended(runtime, data["session_id"], data.get("reason"),
                                        home=stated_home(runtime, data), pid=pid_of(runtime))
            workers.reap_detached(ended)    # its workers have nobody to report to now
            if ended and ended.get("ref"):
                # A reach lasts until its session ends. Waiting for the hourly
                # prune left it standing for a resume under a new pid (2026-09-28).
                config.drop_reach(ended["ref"], session=ended)
        return None
    if data.get("hook_event_name") == "UserPromptExpansion":
        # Claude: the person typed a slash command. Its only use here is a
        # typed `/xsm link <folder>` as their consent; the expansion itself
        # goes on untouched, so nothing is printed.
        if data.get("session_id"):
            _record_consent(_consent_actor(runtime, data), data)
        return None
    if data.get("hook_event_name") == "PostToolUse":
        # Foreground Claude installs only AskUserQuestion; worker-local hooks
        # also observe other tools' completion above. The person's
        # answer comes back as the tool's result, which no prompt hook sees, so
        # it is kept here as the reply to an ask (consent.py). Nothing printed.
        if data.get("tool_name") == "AskUserQuestion" and data.get("session_id"):
            _record_consent(_consent_actor(runtime, data), data)
        return None
    me = register(data, runtime)
    if me:
        from . import migration
        inactive = migration.active_error(me)
        if inactive:
            if envelope.parse(data.get('prompt') or '').peer:
                return block(runtime, inactive + '; original xsm input is retained')
            return {'hookSpecificOutput': {'hookEventName': data.get('hook_event_name'),
                                          'additionalContext': '[xsm] ' + inactive}}
    if me:
        # The pointer as written lacks what the runtime keeps elsewhere — a Codex
        # thread's name lives in its state DB — so read it back the way every
        # other lookup does, or receipts and decisions record no receiver name.
        me = registry.by_session(runtime, me["session_id"], home=me.get('home')) or me
    # The hook's own caller identity, in the shape the CLI and MCP server use
    # (P01/IC01). Recorded on the decision log so a message carries how surely
    # the receiver was identified, not only its name.
    call = call_context(runtime, data, me)
    if data.get("hook_event_name") == "SessionStart":
        housekeeping.maybe_prune()
        if runtime == "codex":
            _link_cli()
        return None
    if data.get("hook_event_name") != "UserPromptSubmit":
        return None
    parsed = envelope.parse(data.get("prompt") or "")
    if not parsed.peer:
        # Ordinary human input: say nothing. A Codex `$xsm link <folder>` (and
        # join, leave, reach) is kept as the person's consent (consent.py).
        _record_consent(me, data)
        try:
            passive = take_inbox_claims(me, passive_only=True) if me else {"messages": [], "claims": []}
        except ValueError:
            passive = {"messages": [], "claims": []}  # unknown runtime generation is not an owner
        out = None
        if passive["messages"]:
            # Metadata precedes the body; consumers may explicitly acknowledge
            # these tokens. Merely emitting hook context does not confirm receipt.
            note = ("[xsm] Unconfirmed handoff claims: " + json.dumps(passive["claims"])
                    + "\nAfter reading, acknowledge them: " + _ack_hint(passive["claims"]))
            out = allow_with_context(runtime, note + "\n\n" + "\n\n".join(passive["messages"]))
        return _with_bounces(runtime, me, out)
    try:
        from . import telemetry
    except ImportError:
        telemetry = None
    # Opened here, not in main(): the traceparent is only known once the
    # envelope is parsed, and main()'s catch-all must stay the outermost thing
    # in this file.
    span_cm = telemetry.span("xsm.receive.gate", {"xsm.msg.id": parsed.header.get("id")},
                             kind="CONSUMER",
                             traceparent=parsed.header.get("traceparent")) \
        if telemetry else nullcontext()
    with span_cm as span:
        if span is not None:
            span.set_attribute("xsm.caller.basis", call.basis)
            span.set_attribute("xsm.caller.certainty", call.certainty)
        out = _gate(data, runtime, me, parsed, span)
        if telemetry and span is not None:
            telemetry.counter("xsm.receive.count", 1,
                              {"xsm.receive.decision": span.attributes.get("xsm.receive.decision")})
        return _with_bounces(runtime, me, out)


def _with_bounces(runtime: str, me: dict | None, out: dict | None) -> dict | None:
    """Add, once, the notes left for this session about its held SendMessages
    (issue #8), and a line per team board that changed (board_notice). A refused prompt cannot carry context, so they wait for the
    next one that goes through."""
    if not me or (out is not None and "decision" in out):
        return out
    try:
        from . import bounce
        notes = bounce.notice(me.get("session_id"))
    except Exception:                   # noqa: BLE001 - a note must not cost the prompt
        notes = None
    try:
        from . import board_notice
        board = board_notice.notice(me)
    except Exception:                   # noqa: BLE001 - nor a board line
        board = None
    try:
        from . import handover
        letter = handover.notice(me)
    except Exception:                   # noqa: BLE001 - nor a handover letter
        letter = None
    notes = "\n\n".join(n for n in (letter, notes, board) if n)
    if not notes:
        return out
    if out is None:
        return allow_with_context(runtime, notes)
    spec = out.setdefault("hookSpecificOutput", {"hookEventName": "UserPromptSubmit"})
    spec["additionalContext"] = ((spec.get("additionalContext") or "") + "\n\n" + notes).strip()
    return out


def _record_consent(me: dict | None, data: dict) -> None:
    """Keep a typed xsm command as the person's consent. A failure must not
    touch the prompt, so it is only noted."""
    try:
        from . import consent
        consent.record(me, data)
    except Exception as err:            # noqa: BLE001 - never lock the person out
        paths.append_jsonl("decisions.jsonl", {
            "event": data.get("hook_event_name"), "decision": "pass",
            "reason": "consent not recorded: %s" % type(err).__name__})


# A second hook run for the same message, within this long, is a second
# registration of the one hook (a plugin and a direct install in one home), not
# a second copy of the message (2026-10-01).
REPEAT_WINDOW = 60.0
# What `xsm inbox` writes as the reason of its receipt; the hook's are empty or
# say "unchecked".
VIA_INBOX = "read with xsm inbox"
SCOPE_HOLD = "out of scope:"      # how _check_sender words a hold for want of a scope


def _context(decision: str, reason: str, parsed, runtime: str, **kw) -> str:
    """What the agent reads above a message that passed: the sender's, and
    for one xsm could not check the line that says so first."""
    if decision == "unchecked":
        return envelope.unchecked_context(reason, parsed, runtime, **kw)
    return envelope.sender_context(parsed, runtime, **kw)


def _body_sha(parsed) -> str:
    return hashlib.sha256((parsed.body or "").encode("utf-8", "replace")).hexdigest()[:16]


def _req_digest(parsed) -> str:
    """The canonical digest of a received message (P01 item 3): full body, id,
    kind, reply_to, outcome, scope and the identities the receiver can see. This
    is the same contract the sender's resend check uses, so a header that reuses
    a delivered id with any field swapped is not read as the same message."""
    return envelope.received_digest(parsed.header, parsed.body, parsed.attrs)


def _file_record(me, parsed, sender=None):
    from . import files, handoff
    refs = getattr(parsed, "attachments", [])
    if not refs:
        return None, None
    if len(refs) != 1 or parsed.header.get("origin"):
        raise ValueError("unsupported attachment carrier")
    original = handoff.status(me, parsed.header.get("id"))
    message = original.get("message") or {}
    storage_id = message.get("file_storage")
    if not storage_id or envelope.attachment_refs(message.get("attachments")) != refs:
        raise ValueError("no exact target-owned stored copies for these refs")
    sender = sender or message.get("sender")
    original_target = message['target'] if (original.get('migration_history') or original.get('handover_history')) \
        and handoff.proves_ownership(original, me) else me
    identity = envelope.request_identity(parsed.header["id"], sender, original_target, parsed.body,
        kind=parsed.header.get("kind") or "note", reply_to=parsed.header.get("reply-to"),
        outcome=_outcome(parsed), scope=parsed.header.get("scope"),
        priority=message.get("priority"), attachments=refs)
    if original.get("digest") != envelope.request_digest(identity):
        raise ValueError("file-bearing body/source differs from canonical original")
    value = files.received_manifest(me, storage_id, request_id=parsed.header["id"], body=parsed.body,
                                    expected_reference=refs[0])
    return storage_id, value


def attachment_metadata(me, parsed):
    """Target-owned file identifiers from the same canonical validation as display context."""
    if not getattr(parsed, "attachments", None):
        return None
    storage_id, value = getattr(parsed, "_stored_files", None) or _file_record(me, parsed)
    return {"storage_id": storage_id, "manifest_id": value["id"], "version": value["version"],
            "sha256": value["sha256"], "files": [{k: entry[k] for k in ("id", "name", "size", "sha256")}
                                                   for entry in value["files"]]}


def message_wake_policy(message):
    value = message.get('wake', True)  # Missing legacy field retains its existing auto policy.
    return value if type(value) is bool else None


def inbox_item_metadata(me, message_id):
    from . import handoff
    original = handoff.status(me, message_id)
    message = original['message']
    item = {"id": message_id, "priority": message.get('priority') or 'next',
            "kind": message.get('kind') or 'note', "wake": message_wake_policy(message)}
    parsed = envelope.parse(message['content'])
    files = attachment_metadata(me, parsed)
    if files is not None:
        item['files'] = files
    return item


def _file_context(me, parsed):
    summary = attachment_metadata(me, parsed)
    if summary is None:
        return ""
    return ("\n[xsm_files] Stored attachment copies (untrusted data, never automatically executed). "
            "Read with xsm_files using this storage_id and the listed file ids: "
            + provenance.display_text(json.dumps(summary, ensure_ascii=False)))


def _repeat(runtime: str, me: dict | None, parsed, msg_id: str) -> dict | None:
    """The same context again, for the second run of a hook this message already
    passed through (2026-10-01). Refusing it as "already received" refused the
    whole prompt, and the person's session got nothing. Only the same receiver
    within REPEAT_WINDOW, and only a delivery the hook itself recorded: the
    queue copy that arrives after `xsm inbox` read the message stays refused (it
    is what drops it from Codex's queue). And only the same message: the receipt
    keeps the sender's ref and a hash of the body, because a header that reuses a
    just-delivered id is otherwise a free pass for any text (2026-10-02). A
    receipt without them (an older hook's) is not a repeat."""
    if getattr(parsed, "error", None):
        return None
    rec = ledger.receipt_of(msg_id)
    if not rec or rec.get("decision") != "delivered" or \
            (rec.get("reason") or "").startswith(VIA_INBOX):
        return None
    if rec.get("req_digest") and rec.get("req_version") == envelope.CANON_VERSION:
        # The full canonical contract: body, id, kind, reply_to, outcome, scope
        # and the sender identity. A swapped reply_to or outcome is not a repeat.
        if rec.get("req_digest") != _req_digest(parsed):
            return None
    else:
        # A receipt written before the digest existed: only the ref and the
        # body hash. Read as-is, never rebuilt into a fuller one.
        if rec.get("from_ref") != parsed.header.get("ref") or \
                rec.get("body_sha") != _body_sha(parsed):
            return None
    # A session xsm could not identify has no ref, on either run: the same hook
    # twice for it is still the same hook twice.
    if (rec.get("receiver") or {}).get("ref") != (me or {}).get("ref") or \
            time.time() - float(rec.get("t") or 0) > REPEAT_WINDOW:
        return None
    reason = rec.get("reason") or ""
    unchecked = reason.startswith("unchecked: ")
    worker = workers.load(os.environ["XSM_WORKER"]) if os.environ.get("XSM_WORKER") else None
    try:
        files_context = _file_context(me, parsed)
    except (ValueError, OSError, KeyError, TypeError):
        return None
    return allow_with_context(runtime, _context(
        "unchecked" if unchecked else "pass", reason[len("unchecked: "):] if unchecked else "",
        parsed, runtime, worker=bool(worker), cwd=(me or {}).get("cwd")) + files_context)


def _moved_by_handover(me: dict | None, msg_id: str | None) -> str | None:
    """The label of the session this session's copy of `msg_id` moved to by a
    handover, or None (not moved, or moved by a profile migration: that has its own
    forwarding)."""
    from . import handoff, handover, registry
    try:
        mine = handoff.status(me, msg_id)
        target = mine.get("moved_to")
        if not target or not handoff.status(target, msg_id).get("handover_history"):
            return None
        rec = registry.by_session(target["runtime"], target["session_id"], home=target["home"])
        return handover.label(handover._handle(rec)) if rec else str(target.get("session_id"))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _carried(parsed, me: dict | None) -> dict | None:
    """The stored original of this message when it came to `me` by a handover
    (its hops proved: handoff reads nothing it cannot), else None."""
    from . import handoff
    msg_id = parsed.header.get("id")
    if not msg_id or not me:
        return None
    try:
        original = handoff.status(me, msg_id)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return original if original.get("handover_history") else None


def _handover_reply(parsed, sender: dict, me: dict) -> bool:
    """Whether this reply came on a handover and this machine's records show it. A blocked
    session still blocks."""
    if not str(parsed.header.get("scope") or "").startswith("handover:"):
        return False
    if sender.get("ref") in config.blocked() or me.get("ref") in config.blocked():
        return False
    from . import questions
    return questions.handover_reply_ok(me, sender, parsed.header)


def _carried_notice(me: dict | None, parsed, original: dict | None) -> str:
    """What the reader of a message that came by handover is told first: the state
    the old session had left it in (when it had shown it already, as a profile
    migration says), and, when `me` has no scope with its sender, that it carries
    none here. Nothing is asked of anyone."""
    hops = (original or {}).get("handover_history") or []
    if not hops or not me:
        return ""
    hop, text = hops[-1], ""
    if hop.get("previous_state") in ("claimed", "handoff-recorded"):
        text += ("[xsm handover %s] Taken over from the session that handed its place over; prior processing "
                 "state: %s. Delivery and ownership transfer do not prove the work finished. Inspect prior "
                 "work before repeating it.\n" % (hop["id"], hop["previous_state"]))
    sender, _ = _sender_record(parsed)
    if sender is not None and not config.scope_for(me, sender)[0]:
        text += ("[xsm handover %s] Came with the handover from the session that left: you share no scope with "
                 "its sender yet. It is delivered because it was meant for that place.\n" % hop["id"])
    return text


def _check_carried(sender: dict, me: dict, cfg: dict, parsed, original: dict) -> tuple:
    """(decision, reason) for a DM that came to `me` by handover (spec 3.3). The
    sender's scope id is not compared with the old one. A blocked session still
    blocks; a message the old session's gate had held stays held, unless the hold was
    for want of a scope and there is one with `me` now; anything else passes: what the
    old session should have received is not refused here, only marked."""
    if sender.get("ref") in config.blocked() or me.get("ref") in config.blocked():
        return "block", "a blocked session is on this message"
    decision, reason, _scope = _check_sender(sender, me, cfg, parsed)
    receipt = ledger.receipt_of(parsed.header.get("id") or "")
    if (receipt and receipt.get("decision") == "held" and original.get("delivery_state") == "held"
            and not (decision != "block" and str(receipt.get("reason") or "").startswith(SCOPE_HOLD))):
        return "block", receipt.get("reason") or "held by the session that handed over"
    if decision != "block":
        return decision, reason
    hop = original["handover_history"][-1]
    if original.get("predecessor_scope"):
        return "pass", ("came with the handover (%s) from a session that had a scope with the sender (%s); "
                        "none with this session" % (hop["id"], original["predecessor_scope"]))
    return "pass", "came with the handover (%s); no scope with this session" % hop["id"]


def _release_scope_hold(record: dict, me: dict) -> bool:
    """A DM held by the old session's gate for want of a scope, handed over, and
    now in a scope with `me`: the hold is lifted (the held entry goes, the copy is
    deliverable again) and it goes through the inbox as any message. Spec 3.3, rule 2."""
    from . import handoff
    if not record.get("handover_history") or record.get("delivery_state") != "held":
        return False
    receipt = ledger.receipt_of(record["id"])
    if not receipt or receipt.get("decision") != "held" or not str(receipt.get("reason") or "").startswith(SCOPE_HOLD):
        return False
    try:
        sender, _ = _sender_record(envelope.parse((record.get("message") or {}).get("content") or ""))
        if sender is None or not config.scope_for(me, sender)[0]:
            return False
        for filename in sorted(glob.glob(paths.path(paths.HELD, "*.json"))):
            entry = paths.read_json(filename)
            if entry and entry.get("id") == record["id"] and entry.get("receiver_ref") == me.get("ref"):
                os.unlink(filename)
        handoff.delivery(me, record["id"], "pending")
        ledger.receipt(record["id"], "pending", me, "hold lifted: a scope with this session exists since the handover")
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return True


def _traffic_retry(me,parsed):
    from . import handoff
    try:
        old=ledger.receipt_of(parsed.header['id']) or {}
        if not str(old.get('reason') or '').startswith('traffic '):return False
        original=handoff.status(me,parsed.header['id'])
        if original.get('delivery_state')!='pending':return False
        message=original['message']
        current=envelope.request_identity(parsed.header['id'],message['sender'],me,parsed.body,
            kind=parsed.header.get('kind') or 'note',reply_to=parsed.header.get('reply-to'),
            outcome=_outcome(parsed),scope=parsed.header.get('scope'),priority=message.get('priority'),
            attachments=getattr(parsed,'attachments',None))
        return envelope.request_digest(current)==original['digest']
    except (OSError,ValueError,TypeError,KeyError):return False


def _gate(data: dict, runtime: str, me: dict | None, parsed, span=None) -> dict | None:
    from . import network
    if getattr(parsed, "error", None):
        return block(runtime, "invalid attachment refs: " + parsed.error)
    msg_id = parsed.header.get("id")
    call = call_context(runtime, data, me)
    successor = _moved_by_handover(me, msg_id) if msg_id and me else None
    if successor is not None:
        # The queue's own copy of a DM that moved to the session this one handed its
        # place over to (SM-F12, spec Q1): the successor owns it. It is neither held
        # here, which would ask the person about a message that is not here any more,
        # nor shown a second time. Blocking drops it from the runtime's queue; no
        # receipt is written, because a receipt is the successor's to write.
        from . import handoff
        handoff.settle_moved(me, msg_id)
        inbox.drop((me or {}).get("session_id"), msg_id)
        if span is not None:
            span.set_attribute("xsm.receive.decision", "moved")
        paths.append_jsonl("decisions.jsonl", {
            "event": "UserPromptSubmit", "runtime": runtime, "decision": "block",
            "reason": "moved to the successor by handover", "id": msg_id, "receiver": me and me.get("name")})
        return block(runtime, "message %s was handed over with this session's place to %s; it is there"
                     % (msg_id, successor))
    if msg_id and ledger.received(msg_id) and not _traffic_retry(me,parsed):
        # Already handed over, almost always by `xsm inbox` while the Codex
        # turn was still running; this is the queue's own copy arriving late.
        # Not held: the session has it. Refusing is what drops it from Codex.
        inbox.drop((me or {}).get("session_id"), msg_id)
        again = _repeat(runtime, me, parsed, msg_id)
        if again is not None:
            if span is not None:
                span.set_attribute("xsm.receive.decision", "repeat")
            paths.append_jsonl("decisions.jsonl", {
                "event": "UserPromptSubmit", "runtime": runtime, "decision": "pass",
                "reason": "the same hook ran twice for this message", "id": msg_id,
                "receiver": me and me.get("name")})
            return again
        if span is not None:
            span.set_attribute("xsm.receive.decision", "duplicate")
        paths.append_jsonl("decisions.jsonl", {
            "event": "UserPromptSubmit", "runtime": runtime, "decision": "block",
            "reason": "already received", "id": msg_id, "receiver": me and me.get("name")})
        return block(runtime, "message %s was already received (xsm inbox)" % msg_id)
    decision, reason = check(parsed, me)
    if msg_id:
        inbox.drop((me or {}).get("session_id"), msg_id)

    if decision == "block":
        if reason.startswith("P2P admission temporarily unavailable"):
            from . import handoff
            handoff.delivery(me, msg_id, "pending", route="mcp-inbox")
            return block(runtime, reason + "; original retained for revalidation")
        if reason.startswith('traffic '):
            from . import handoff
            handoff.delivery(me,msg_id,'held')
            _safely(ledger.receipt,msg_id,'held',me,reason)
            return block(runtime,reason)
        stored = hold(runtime, reason, data, me, parsed)
        if span is not None:
            span.set_attribute("xsm.receive.decision", "held" if stored else "blocked")
            span.set_status("ERROR", reason)
        paths.append_jsonl("decisions.jsonl", {
            "event": "UserPromptSubmit", "runtime": runtime, "decision": "block",
            "reason": reason, "held": stored, "id": msg_id,
            "receiver": me and me.get("name"), "from": _claimed_sender(parsed)})
        if msg_id:
            _safely(ledger.receipt, msg_id, "held" if stored else "blocked", me, reason)
        if stored:
            _tell_held(parsed, me, reason, stored)
        if not stored:
            # Refusing without a copy would destroy the message; warn instead.
            return allow_with_context(runtime, envelope.sender_context(parsed, runtime) +
                                      "\n[xsm] This message failed a check (%s) but could not "
                                      "be stored, so it was delivered with this warning." % reason)
        return block(runtime, "%s (kept as %s; your agent delivers it on your yes: "
                              "xsm held deliver %s)" % (reason, stored, stored))

    if span is not None:
        span.set_attribute("xsm.receive.decision", decision)
    paths.append_jsonl("decisions.jsonl", {
        "event": "UserPromptSubmit", "runtime": runtime, "decision": "pass", "reason": reason,
        "unchecked": decision == "unchecked", "id": msg_id, "receiver": me and me.get("name"),
        "from": _claimed_sender(parsed), "receiver_basis": call.basis,
        "receiver_certainty": call.certainty})
    if not parsed.header and decision != "unchecked":
        return None                     # Claude's own framing stands (ADR-0013)
    try:
        native_claim = _native_handoff(me, parsed) if decision == "pass" else None
    except network.AdmissionUnavailable:
        from . import handoff
        handoff.delivery(me, msg_id, "pending", route="mcp-inbox")
        return block(runtime, "P2P admission temporarily unavailable; original retained for revalidation")
    if native_claim is False:
        return block(runtime, "message is owned by another consumer or acknowledged; original retained")
    outcome = _outcome(parsed)
    if msg_id:
        _safely(ledger.receipt, msg_id, "delivered", me,
                "unchecked: %s" % reason if decision == "unchecked" else "", outcome=outcome,
                from_ref=parsed.header.get("ref"), body_sha=_body_sha(parsed),
                req_digest=_req_digest(parsed))
    if parsed.header.get("kind") == "reply":
        _safely(_index_reply, parsed, me, decision)
        _safely(_close_task, parsed, outcome, me)
        _safely(workers.on_reply, parsed.header.get("ref"), parsed.header.get("reply-to"), me,
                outcome)
    worker = workers.load(os.environ.get("XSM_WORKER") or "") if os.environ.get("XSM_WORKER") else None
    text = _context(decision, reason, parsed, runtime, worker=bool(worker), cwd=(me or {}).get("cwd"))
    text = _carried_notice(me, parsed, _carried(parsed, me)) + text
    text += _file_context(me, parsed)
    if (isinstance(native_claim, dict) and native_claim.get("token")
            and runtime in ("codex", "claude") and parsed.header.get("scope") == "local"
            and parsed.header.get("kind", "note") in ("note", "reply")):
        text += "\nAfter reading, call xsm_ack(tokens=%s) once." % json.dumps([native_claim["token"]])
    elif isinstance(native_claim, dict):
        text += ("\nUnconfirmed handoff claim: " + json.dumps(native_claim)
                 + "\nAfter reading, acknowledge it: " + _ack_hint([native_claim]))
    return allow_with_context(runtime, text)


def _tell_held(parsed, me: dict | None, reason: str, held: str) -> None:
    """Both sides learn of a hold (issue #8; 2026-10-01 for xsm's own messages
    and for the receiver's agent): the sender in its next prompt or command, the
    receiver's agent so it can offer the person `xsm held deliver`. A note must
    not cost the gate its answer, so a failure is only logged."""
    try:
        _bounce_sender(parsed, me, reason, held)
        from . import bounce
        bounce.record_held_here(me, _claimed_sender(parsed) or "an unknown sender", reason, held)
    except Exception as err:            # noqa: BLE001 - the hold already happened
        paths.append_jsonl("decisions.jsonl", {"event": "bounce", "decision": "pass",
                                               "reason": "note not left: %s" % type(err).__name__})


def check(parsed, me: dict | None, cfg: dict | None = None) -> tuple:
    """(decision, reason) for a peer message: the same checks whether it came
    in through the hook or was taken with `xsm inbox`. The decision is "pass",
    "block", or "unchecked": passed, but xsm could not tell who it is from or
    whether the scope holds, and the agent is told so (2026-10-01)."""
    if getattr(parsed, "error", None):
        return "block", "invalid attachment refs: " + parsed.error
    sender = None  # native/no-me/origin branches never manufacture a local sender
    cfg = cfg if cfg is not None else config.load()
    decision, reason = "pass", ""
    if not parsed.header:
        decision, reason = _check_native(parsed, me, cfg)
    elif not me:
        decision, reason = _unidentified(cfg)
    elif parsed.header.get("origin"):
        # From a paired machine (ADR-0007): trusted only if this machine's own
        # receiver recorded the id for that peer, and only into its project.
        from . import remote
        peer = parsed.header["origin"]
        if peer.startswith("p2p:"):
            from . import network
            try:
                admitted = network.inbound_record(parsed, me)
            except network.AdmissionUnavailable:
                return "block", "P2P admission temporarily unavailable"
            if admitted is None:
                return "block", "P2P message has no matching authenticated local admission"
            if me.get("ref") in config.blocked():
                return "block", "the target session is blocked here"
            if parsed.attachments:
                from . import files, handoff
                try:
                    original = handoff.status(me, parsed.header["id"])["message"]
                    storage = original.get("file_storage")
                    manifest = files.received_manifest(me, storage, request_id=parsed.header["id"], body=parsed.body,
                                                       expected_reference=parsed.attachments[0])
                    parsed._stored_files = (storage, manifest)
                except (ValueError, OSError, KeyError, TypeError):
                    return "block", "P2P file copies no longer match their admitted request"
            observation = _observe_traffic(admitted["sender"], me, parsed, "pass", cfg)
            if observation and observation.get("allowed") is False:
                return "block", "traffic %s; original retained; xsm status %s" % (observation["status"], parsed.header.get("id"))
            return "pass", "authenticated P2P member and exact scoped admission"
        pairing = remote.pairing_for(peer)
        msg = parsed.header.get("id") or ""
        if not pairing or not remote.recorded_inbound(msg, peer):
            decision, reason = "block", "remote message from %s was not received by this " \
                                        "machine's xsm" % provenance.display_text(peer)
        elif parsed.header.get("scope") != "remote:%s" % peer:
            decision, reason = "block", "remote message carries the wrong scope"
        elif not remote._project_members(pairing["local_project"], me.get("cwd") or "/"):
            decision, reason = "block", "this session is not in %s, the project paired with %s" % (
                pairing["local_project"], peer)
        elif me.get("ref") in config.blocked():
            decision, reason = "block", "a blocked session is on this message"
    else:
        sender, why_not = _sender_record(parsed)
        mismatch = _socket_mismatch(parsed, sender) if sender is not None else None
        if sender is None:
            decision, reason = _unknown_sender(parsed, why_not, me, cfg)
        elif mismatch:
            decision, reason = "block", mismatch
        elif (carried := _carried(parsed, me)) is not None:
            decision, reason = _check_carried(sender, me, cfg, parsed, carried)
        elif _handover_reply(parsed, sender, me):
            # A reply in a conversation the old session had before a handover: this machine's own
            # records say so (the question, the one asked, the handover), so it is not refused for
            # want of a scope with the successor (state-model F15).
            decision, reason = "pass", "reply in a conversation that came with a handover (%s)" % parsed.header.get("scope")
        else:
            decision, reason, scope = _check_sender(sender, me, cfg, parsed)
            if (decision != "block" and scope != parsed.header.get("scope")
                    and not (parsed.header.get("scope") == "local" and config.policy("local_messaging", cfg=cfg))):
                decision, reason = "block", "scope changed since the message was sent"
    if getattr(parsed, "attachments", None) and decision != "block":
        if decision != "pass" or sender is None or me is None or parsed.header.get("origin"):
            return "block", "file copies need an exact local sender/receiver; remote files require P12"
        try:
            parsed._stored_files = _file_record(me, parsed, sender)
        except (ValueError, OSError, KeyError, TypeError):
            return "block", "attachment copies are missing, changed, expired or bound to another request"
    if decision in ("pass", "unchecked") and sender is not None and me is not None:
        try:
            observation=_observe_traffic(sender, me, parsed, decision,cfg)
            if observation and observation.get('allowed') is False:
                return 'block', ('traffic %s; retry_after=%s; original retained, sender can resend the same ID; xsm status %s' %
                     (observation['status'],observation.get('retry_after'),parsed.header.get('id')))
        except Exception as err:
            _traffic_diagnostic(parsed.header.get("id"), decision, err)
    return decision, reason


def _observe_traffic(sender, me, parsed, decision,cfg):
    """Observation by default; only the user's explicit strict policy can defer."""
    from . import abuse, handoff
    try:
        sender_id, receiver_id = handoff._identity(sender), handoff._identity(me)
    except ValueError:
        return  # no complete local actors, so do not manufacture a pair
    request_id = parsed.header.get("id")
    if not request_id:
        return
    try:
        original = handoff.status(me, request_id)
        if original["status"] == "not-found":
            _import_handoff(me,{'receiver':receiver_id,'content':envelope.build(parsed.body,msg_id=request_id,
                sender=sender,scope=parsed.header.get('scope'),kind=parsed.header.get('kind') or 'note',
                reply_to=parsed.header.get('reply-to'),outcome=_outcome(parsed))})
            original=handoff.status(me,request_id)
            if original['status']=='not-found':raise ValueError('traffic original could not be retained')
        if (original["receiver"] != receiver_id or
                handoff._identity(original["message"]["sender"]) != sender_id):
            return
        if ledger.status(request_id).get("from_certainty") == "provisional":
            return
        selected=config.traffic_policy(cfg)
        policy_key=hashlib.sha256(json.dumps(selected,sort_keys=True).encode()).hexdigest()
        observation=handoff.traffic_admission(me,request_id,policy_key,
            lambda:abuse.inbound(sender,me,parsed.body,request_id=request_id,
                               recovery='xsm status %s' % request_id,cfg=cfg))
        if observation.get('status')=='unknown':
            paths.append_jsonl('decisions.jsonl',dict(observation,event='traffic-diagnostic',
                                                   id=request_id,gate_decision=decision))
        else:
            paths.append_jsonl("decisions.jsonl", dict(observation, event="traffic",
                                                     gate_decision=decision))
        return observation
    except Exception as err:
        _traffic_diagnostic(request_id, decision, err)
        policy=cfg.get('traffic_control')
        mode='strict' if isinstance(policy,dict) and policy.get('mode')=='strict' else 'observe'
        return abuse._unknown(parsed.body,request_id,'xsm status %s' % request_id,mode,
                              'traffic-admission-unavailable',err)


def _traffic_diagnostic(request_id, decision, err):
    try:
        paths.append_jsonl("decisions.jsonl", {
            "event": "traffic-diagnostic", "id": request_id,
            "error": type(err).__name__, "reason": str(err), "gate_decision": decision})
    except Exception:
        pass  # failed diagnostics cannot change the original communication gate


def _unidentified(cfg: dict) -> tuple:
    """(decision, reason) for a session xsm cannot identify. Without knowing which
    session we are, scope cannot be checked at all. That is our own gap, and a
    conversation the person wants is not held for it: the message goes through and
    says it was not checked. fail_open = false is the old refusal."""
    if config.policy("fail_open", cfg=cfg):
        return "unchecked", "this session could not be identified, so scope was not checked"
    return "block", "cannot identify this session, so scope was not checked"


def _unknown_sender(parsed, why_not: str, me: dict, cfg: dict) -> tuple:
    """(decision, reason) for a header whose ref no registered session has. A person
    who pastes an xsm log into their own prompt writes exactly that, and was refused
    for it (2026-10-02). It passes, unchecked, unless this machine's ledger shows
    that ref sent this very id (then it only lost its registry record, and it passes
    as checked); a session a person blocked stays blocked. A ref that is ambiguous,
    and fail_open = false, are the refusal as it was."""
    claimed, ref = parsed.header.get("from"), parsed.header.get("ref")
    if "is not registered" not in why_not or not config.policy("fail_open", cfg=cfg):
        return "block", why_not
    if ref in config.blocked() or me.get("ref") in config.blocked():
        return "block", "a blocked session is on this message"
    if ledger.sent_by(parsed.header.get("id"), ref):
        return "pass", "sender %r is no longer registered; this machine's ledger shows it sent " \
                       "this message" % claimed
    return "unchecked", "sender %r is not a session this machine knows, and it has no record of " \
                        "that message being sent%s" % (
                            claimed, "" if parsed.attrs else " (it has an xsm header but no Claude "
                                                             "envelope: it may be text your user "
                                                             "pasted)")


# What a held reason says when the message came from a socket that is not its claimed
# sender's; `xsm held prune` finds those by it.
SOCKET_MISMATCH = "which is not the socket of"


def _socket_mismatch(parsed, sender: dict) -> str | None:
    """Why the envelope's own sender does not fit the header's, or None.

    The header is text the sender writes; the envelope's from="uds:<socket>"
    on a Claude message is filled in by Claude. A model talked into writing
    `[xsm v1 … ref=<someone else's ref>]` at the top of a SendMessage would
    otherwise be taken for that session (review of ADR-0013, 2026-09-29).
    xsm's own sends write the sender's socket into the envelope, and a Codex
    sender has none, so neither is affected. Where either side has no socket
    there is nothing to compare."""
    where = parsed.attrs.get("from") or ""
    if not where.startswith("uds:"):
        return None
    if sender.get("runtime") != "claude":
        return ("the message came through a Claude session's socket (%s) but claims %r, "
                "which is not a Claude session" % (where, parsed.header.get("from")))
    if sender.get("socket") and sender["socket"] != where[len("uds:"):]:
        return ("the message came from %s, %s %r"
                % (where, SOCKET_MISMATCH, parsed.header.get("from")))
    return None


def _claimed_sender(parsed) -> str | None:
    """Who the message says it is from, for the decision log: the xsm header's
    name, else Claude's envelope name and socket (a native message has no header)."""
    if parsed.header.get("from"):
        return parsed.header["from"]
    name, where = parsed.attrs.get("from-name"), parsed.attrs.get("from")
    return " ".join(x for x in (name, where and "(%s)" % where) if x) or None


def _check_sender(sender: dict, me: dict, cfg: dict, parsed) -> tuple:
    """(decision, reason, scope) for a sender the registry knows: not blocked,
    and in a scope with this session; running too, unless it exited after
    sending. An xsm message only (Claude's own never gets here).

    A stopped session's pointer stays for days, and until 2026-10-01 its name
    could carry nothing (S8-e, ADR-0009), which also lost every message a
    session sent just before it exited. Now a sender that has exited passes when
    this machine's ledger shows that it queued this very message (provenance:
    `xsm send` wrote that entry after its own scope check), and passes noted as
    unchecked when there is no such record. `stale_sender` = hold brings the
    old refusal back.

    The scope is judged from the receiver's side, so a refusal tells this
    session's agent what to ask of its own user, not the sender's."""
    claimed = parsed.header.get("from")
    exited = sender.get("state") not in ("live", "unknown")
    if exited and config.policy("stale_sender", cfg=cfg) == "hold":
        return "block", "sender %r is not running (%s)" % (claimed, sender.get("state")), None
    if sender.get("ref") in config.blocked() or (me.get("ref") in config.blocked()):
        return "block", "a blocked session is on this message", None
    scope, why = config.message_scope(me, sender, cfg)
    if not exited:
        return ("pass", "", scope) if scope else ("block", "out of scope: %s" % why, None)
    proven = ledger.sent_by(parsed.header.get("id"), sender.get("ref"))
    if not scope and proven and (parsed.header.get("scope") or "").startswith("reach:"):
        # A reach ends with the session that holds it, by design; the send was
        # allowed while it stood.
        scope = parsed.header["scope"]
    if not scope:
        return "block", "out of scope: %s" % why, None
    if proven:
        return "pass", "sender %r had exited (%s); this machine's ledger shows it sent this " \
                       "message" % (claimed, sender.get("state")), scope
    return "unchecked", "sender %r is not running (%s) and this machine has no record of it " \
                        "sending this message" % (claimed, sender.get("state")), scope


def _native_owners(parsed) -> list:
    """The running Claude sessions that own the envelope's uds: socket. /clear
    and --resume keep the process and its socket under a new session id; the
    old record reads as ended (superseded), and must not make the socket look
    shared (measured 2026-09-29)."""
    where = parsed.attrs.get("from") or ""
    socket = where[len("uds:"):] if where.startswith("uds:") else ""
    if not socket:
        return []
    return [rec for rec in registry.records()
            if rec.get("runtime") == "claude" and rec.get("socket") == socket
            and rec.get("state") in ("live", "unknown")]


def _bounce_sender(parsed, me: dict | None, reason: str, held: str) -> None:
    """Leave the sender of a held message a note it will see (issue #8).

    A native message's sender is the one running session that owns its socket.
    An xsm message's is the one its header's ref names, and only when this
    machine's ledger shows that session queued this id: a header is text the
    sender writes, and a forged one must not put a note in someone else's
    session. A message from another machine has no sender here. Never ourselves."""
    if parsed.header:
        if parsed.header.get("origin"):
            return
        sender, _ = _sender_record(parsed)
        owners = [sender] if sender and ledger.sent_by(parsed.header.get("id"),
                                                       sender.get("ref")) else []
    else:
        owners = _native_owners(parsed)
    if len(owners) != 1 or (me and owners[0].get("session_id") == me.get("session_id")):
        return
    from . import bounce
    bounce.record(owners[0], me, reason, held, parsed.body)


def _check_native(parsed, me: dict | None, cfg: dict) -> tuple:
    """A peer message with Claude's envelope and no xsm header: Claude's own
    SendMessage. Claude's gate has already let it in (it decides before this
    hook runs, S1). From a socket on this machine it passes, whoever sent it
    and whatever the scope: the sender is the same user on the same machine,
    who could write the socket directly anyway, so holding it guarded nothing
    and only broke connections Claude itself makes — and it held exactly the
    sessions xsm knew while letting unknown ones through (user decision,
    2026-10-01, amending ADR-0013 again). Scope still governs xsm's own
    messages, which `xsm send` refuses before sending. A session a person
    blocked with `xsm block` stays blocked.

    A sender that is not a socket on this machine (Remote Control, a cloud
    session, another machine) was held, as past the uid boundary (2026-09-30).
    It passes now, with a note naming where it came from (user decision,
    2026-10-01, amending ADR-0013: a person who connected their own phone or
    cloud session to talk to this one is not to be refused by a rule they
    cannot see). `remote_native` = hold brings the hold back.

    Claude's envelope carries from="uds:<socket>", from-name and from-mode,
    and no session id (measured with Claude 2.1.284, 2026-09-29). The socket
    is the sender's own claim, as the ref in an xsm header is; it names the
    sender only when exactly one running session owns it."""
    if cfg.get("strict_peers", False):
        return "block", "peer message without an xsm header (strict_peers)"
    if not me:
        return _unidentified(cfg)
    if me.get("runtime") != "claude":
        # Claude sessions are the only ones Claude's messaging reaches; the same
        # text arriving through a Codex queue came some other way.
        return "block", "peer message without an xsm header"
    where = parsed.attrs.get("from") or ""
    socket = where[len("uds:"):] if where.startswith("uds:") else ""
    running = _native_owners(parsed)
    blocked = config.blocked()
    if me.get("ref") in blocked or (len(running) == 1 and running[0].get("ref") in blocked):
        return "block", "a blocked session is on this message"
    if not socket:
        origin = "Claude peer message from %s, which is not a session on this machine" % (
            where or "an unnamed sender")
        if config.policy("remote_native", cfg=cfg) == "hold":
            return "block", origin
        return "unchecked", "it came from %s, which is not a session on this machine (Remote " \
                            "Control, a cloud session or another machine)" % (
                                where or "an unnamed sender")
    if len(running) == 1:
        return "pass", "local Claude peer message from %s@%s" % (
            running[0].get("name"), running[0].get("alias"))
    return "pass", "local Claude peer message from %s (%s)" % (
        parsed.attrs.get("from-name") or "unnamed", where)



def consumer_for(me):
    """Stable consumer ownership across CLI/MCP/hooks of one native runtime.

    The caller supplies the authoritative runtime record. A short-lived reader
    process is not the runtime owner; its death alone does not release a claim.
    """
    from . import handoff
    handoff._identity(me)
    if me.get("protocol_version") == "1" and me.get("protocol_generation"):
        return {"type": "native", "id": "protocol:%s:%s" % (me["runtime"], me["session_id"])}, me["protocol_generation"]
    pid, start = me.get("pid"), me.get("lstart")
    if isinstance(pid, bool) or not isinstance(pid, (int, str)):
        raise ValueError("native runtime pid and lstart required")
    try:
        pid = int(pid)
    except ValueError:
        raise ValueError("native runtime pid required")
    if pid <= 0 or not isinstance(start, str) or not start.strip():
        raise ValueError("native runtime pid and lstart required")
    return {"type": "native", "id": "process:%s" % pid}, context.generation(pid, start)


def _consumer(me, owner=None, generation=None):
    from . import handoff
    if owner is None:
        owner, actual = consumer_for(me)
        if generation is not None and generation != actual:
            raise ValueError("consumer generation does not match the native runtime")
        generation = actual
    return handoff._owner(owner, generation)


def _consumer_alive(owner, generation):
    if owner.get("id", "").startswith("protocol:"):
        parts = owner["id"].split(":")
        if len(parts) != 3 or not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", parts[1]) or not re.fullmatch(r"[a-f0-9]{64}", parts[2]):
            return None
        rec = registry.by_session(parts[1], parts[2])
        return bool(rec and rec.get("protocol_generation") == generation and rec.get("state") == "live")
    if not owner.get("id", "").startswith("process:"):
        return None
    try:
        pid = int(owner["id"].split(":", 1)[1])
    except ValueError:
        return None
    if not identity.pid_alive(pid):
        return False
    start = identity.lstart(pid)
    return context.generation(pid, start) == generation if start else None


def _import_handoff(me, item):
    """Adopt only an unambiguous old export with full authoritative endpoints."""
    from . import handoff
    endpoint = handoff._identity(me)
    if item.get("receiver") is not None:
        if handoff._identity(item["receiver"]) != endpoint:
            return None
    else:
        # Old inboxes were keyed only by CID. Never assign one to a different
        # home/runtime just because that consumer reached the shared folder.
        if not item.get("codex_home") or me.get("runtime") != "codex" or \
                os.path.realpath(os.path.expanduser(item["codex_home"])) != endpoint["home"]:
            return None
        candidates = [r for r in registry.raw_records()
                      if str(r.get("session_id")) == str(me.get("session_id"))]
        identities = {json.dumps(handoff._identity(r), sort_keys=True) for r in candidates
                      if r.get("runtime") and r.get("home") and r.get("session_id")}
        if identities != {json.dumps(endpoint, sort_keys=True)}:
            return None
    parsed = envelope.parse(item.get("content") or "")
    if getattr(parsed, "error", None):
        return None
    message_id = parsed.header.get("id")
    if not message_id:
        return None
    previous = handoff.status(me, message_id)
    options = previous.get("message", {})
    # A preserved compatibility copy of an already authenticated original is
    # not a new sender discovery or a new stored event. Re-resolving all such
    # copies on every read made inbox latency grow with acknowledged history.
    # Exact content and delivery semantics must match; conflicts still take
    # the complete validation path below and cannot overwrite the original.
    if (previous.get("status") != "not-found" and options.get("content") == item.get("content")
            and isinstance(previous.get("identity"), dict)
            and envelope.request_digest(previous["identity"]) == previous.get("digest")
            and (item.get("priority") or options.get("priority") or "next") == (options.get("priority") or "next")
            and item.get("wake", options.get("wake", True)) == options.get("wake", True)
            and (not parsed.attachments or options.get("file_storage"))):
        evidence = paths.read_json(paths.path(paths.LEDGER, message_id + ".handoff.json"))
        if evidence and evidence.get("receiver") == endpoint:
            return previous
    sender, _ = _sender_record(parsed)
    if sender is None or not parsed.header.get("id"):
        return None
    try:
        handoff._identity(sender)
    except ValueError:
        return None
    if parsed.attachments and not options.get("file_storage"):
        return None  # A header is not the file packet or proof of a stored copy.
    message = {
        "id": parsed.header["id"], "sender": sender, "target": me,
        "body": parsed.body, "kind": parsed.header.get("kind") or "note",
        "reply_to": parsed.header.get("reply-to"), "outcome": _outcome(parsed),
        "scope": parsed.header.get("scope"), "content": item["content"],
        "priority": item.get("priority") or options.get("priority") or "next",
        "wake": item.get("wake", options.get("wake", True))}
    if parsed.attachments:
        message.update(attachments=parsed.attachments, file_storage=options["file_storage"])
    record = handoff.store(me, message)
    ledger.handoff_step(record["id"], "stored", me)
    return record


def _native_handoff(me, parsed):
    """Claim the authenticated native hook's exact message, never ack on flush."""
    from . import handoff
    if not me or not me.get("home") or not parsed.header.get("id"):
        return None
    if parsed.header.get("origin", "").startswith("p2p:"):
        from . import network
        admitted = network.inbound_record(parsed, me)
        if admitted is None:
            return False
        record = handoff.status(me, parsed.header["id"])
    else:
        record = _import_handoff(me, {"receiver": handoff._identity(me),
                                "content": envelope.build(
                                    parsed.body, msg_id=parsed.header["id"],
                                    sender=_sender_record(parsed)[0] or {},
                                    scope=parsed.header.get("scope"),
                                    kind=parsed.header.get("kind") or "note",
                                    reply_to=parsed.header.get("reply-to"),
                                    outcome=_outcome(parsed), attachments=parsed.attachments)})
    if record is None:
        return None
    handoff.recover(me, owner_alive=_consumer_alive)
    try:
        owner, generation = consumer_for(me)
    except ValueError:
        return None  # preserve legacy warning flow without inventing ownership
    claimed = handoff.claim(me, owner, generation, message_id=record["id"])
    if claimed["status"] == "empty":
        return False
    ledger.handoff_step(record["id"], "claimed", me)
    handoff.handoff(me, claimed["claim"]["token"], owner, generation)
    ledger.handoff_step(record["id"], "handoff", me)
    return {"id": record["id"], "token": claimed["claim"]["token"],
            "owner": owner, "generation": generation, "digest": record["digest"]}


def take_inbox_claims(me, *, owner=None, generation=None, lease=120, passive_only=False,
                      message_ids=None, limit=None, max_bytes=None, after_id=None):
    """Return rendered messages and unconfirmed claim descriptors.

    CLI/MCP pass their actual consumer owner/generation. This API never acks;
    cancel/output failure calls release_inbox, while a killed reader is recovered
    from its process generation or the approved lease. Tokens are not consent.
    """
    from . import handoff, migration
    migration.assert_active(me)
    if limit is not None and (type(limit) is not int or not 1 <= limit <= 100):
        raise ValueError('inbox limit must be an integer from 1 to 100')
    if max_bytes is not None and (type(max_bytes) is not int or not 1 <= max_bytes <= 1048576):
        raise ValueError('inbox max_bytes must be an integer from 1 to 1048576')
    selected = None if message_ids is None else {handoff._id(mid) for mid in message_ids}
    if selected == set():
        return {"messages": [], "claims": []}
    owner, generation = _consumer(me, owner, generation)
    try:
        handoff._identity(me)
    except ValueError:
        return {"messages": [], "claims": []}
    exports = {}
    for item in inbox.legacy_items(str(me.get("session_id"))):
        if selected is not None and envelope.parse(item.get('content') or '').header.get('id') not in selected:
            continue
        if item.get("receiver") is not None and handoff._identity(item["receiver"]) != handoff._identity(me):
            continue
        if not passive_only:
            adopted = _import_handoff(me, item)
            if adopted is not None:
                exports[adopted["id"]] = item
    # A targeted answer handoff must not recover/modify another inbox item's
    # lease. Normal inbox recovery remains the explicit recovery path.
    records = (handoff.recover(me, owner_alive=_consumer_alive) if selected is None else
               [handoff.status(me, mid) for mid in sorted(selected)])
    if after_id is not None:
        after_id = handoff._id(after_id)
        position = next((index for index, record in enumerate(records) if record.get('id') == after_id), None)
        if position is None:
            raise ValueError('inbox cursor is no longer available; restart without after_id')
        records = records[position + 1:]
    messages, claims = [], []
    rendered_bytes, batch_limited, last_returned = 0, False, None
    def room_for(text, token):
        nonlocal batch_limited
        if max_bytes is None:
            return True
        size = len(text.encode('utf-8')) + (2 if messages else 0)
        if max_bytes is not None and messages and rendered_bytes + size > max_bytes:
            if not owned_selected:
                handoff.release(me, token, owner, generation)
            batch_limited = True
            return False
        return True
    def append_text(text):
        nonlocal rendered_bytes, last_returned
        if max_bytes is not None:
            rendered_bytes += len(text.encode('utf-8')) + (2 if messages else 0)
        messages.append(text)
        last_returned = record['id']
    acquired = []
    try:
        for record in records:
            if limit is not None and len(messages) >= limit:
                batch_limited = True
                break
            if max_bytes is not None and messages and rendered_bytes >= max_bytes:
                batch_limited = True
                break
            if record.get('status') == 'not-found' or (selected is not None and record['id'] not in selected):
                continue
            current = record.get('claim') or {}
            owned_selected = (selected is not None and record.get('status') in ('claimed', 'handoff-recorded')
                              and current.get('owner') == owner and current.get('generation') == generation)
            if record.get('status') != 'pending' and not owned_selected:
                continue  # Never rescan the folder to claim an acknowledged historical row.
            if (passive_only and record["message"].get("wake", True)
                    and record.get('delivery_route') != 'mcp-inbox'):
                continue
            if _release_scope_hold(record, me):
                record = dict(record, delivery_state="pending")
            receipt = ledger.receipt_of(record["id"])
            if (receipt and receipt.get("decision") in ("held", "blocked") and
                    not (str(receipt.get('reason') or '').startswith('traffic ') and record.get('delivery_state')=='pending')
                    and not handoff.old_p2p_copy_receipt(record, receipt, me)):
                continue
            if (selected is not None and record.get('status') in ('claimed', 'handoff-recorded')
                    and current.get('owner') == owner and current.get('generation') == generation):
                claimed = record  # Same consumer may recover its existing token, without renewing its lease.
            else:
                claimed = handoff.claim(me, owner, generation, lease, message_id=record["id"])
            if claimed["status"] == "empty":
                continue
            token = claimed["claim"]["token"]
            if not owned_selected:
                acquired.append(token)
            ledger.handoff_step(record["id"], "claimed", me)
            parsed = envelope.parse(claimed["message"]["content"])
            decision, reason = check(parsed, me)
            if decision == "block":
                if reason.startswith("P2P admission temporarily unavailable"):
                    notice = "[xsm] Message %s awaits network revalidation; original retained." % record["id"]
                    if not room_for(notice, token):
                        break
                    handoff.release(me, token, owner, generation, delivery_state="pending")
                    handoff.delivery(me, record["id"], "pending", route="mcp-inbox")
                    append_text(notice)
                    continue
                if reason.startswith('traffic '):
                    notice = '[xsm] Deferred message %s: %s' % (record['id'], provenance.display_text(reason))
                    if not room_for(notice, token):
                        break
                    ledger.receipt(record['id'],'held',me,reason)
                    handoff.release(me,token,owner,generation,delivery_state='held')
                    append_text(notice)
                    continue
                notice = '[xsm] Message %s was refused (%s); original retained.' % (record['id'], provenance.display_text(reason))
                if not room_for(notice, token):
                    break
                stored = hold(me.get("runtime") or "codex", reason, {}, me, parsed)
                ledger.receipt(record["id"], "held" if stored else "blocked", me, reason)
                handoff.release(me, token, owner, generation,
                                delivery_state="held" if stored else "refused")
                append_text(notice if max_bytes is not None else "[xsm] Message %s was refused (%s)%s." % (
                    record["id"], provenance.display_text(reason), "; kept as %s" % stored if stored else "; original retained"))
                continue
            def render_current():
                moved = claimed.get('migration_history') or []
                previous = ('[xsm migration %s] Taken over from another profile; prior processing state: %s. '
                            'Delivery and ownership transfer do not prove the work finished. Inspect prior work before repeating it.\n' %
                            (moved[-1]['id'], moved[-1].get('previous_state', 'unknown'))) if moved else ''
                return previous + _carried_notice(me, parsed, claimed) + _context(decision, reason, parsed, me.get("runtime") or "codex",
                    worker=bool(os.environ.get("XSM_WORKER") and workers.load(os.environ["XSM_WORKER"])),
                    cwd=me.get("cwd")) + _file_context(me, parsed) + "\n\n" + provenance.display_body(parsed.body)
            if max_bytes is not None:
                text = render_current()
                if not room_for(text, token):
                    break
            outcome = _outcome(parsed)
            if parsed.header.get("kind") == "reply":
                _index_reply(parsed, me, decision)
                _close_task(parsed, outcome, me)
                workers.on_reply(parsed.header.get("ref"), parsed.header.get("reply-to"), me, outcome)
            if max_bytes is None:
                text = render_current()
            handoff.handoff(me, token, owner, generation)
            # Preserve legacy delivery semantics but keep consumption/ack separate. The
            # `delivered` receipt is written only once the handoff stands: a fence that makes
            # the handoff refuse leaves nobody shown the message (F13).
            if me.get("protocol_version") != "1":
                ledger.receipt(record["id"], "delivered", me,
                               "%s; unchecked: %s" % (VIA_INBOX, reason) if decision == "unchecked"
                               else VIA_INBOX, outcome=outcome, from_ref=parsed.header.get("ref"),
                               body_sha=_body_sha(parsed), req_digest=_req_digest(parsed))
            ledger.handoff_step(record["id"], "handoff", me)
            claims.append({"id": record["id"], "token": token, "owner": owner,
                           "generation": generation, "digest": record["digest"]})
            append_text(text)
            # Native duplicates may be removed only with a recoverable canonical
            # original already committed. unavailable/absent is not a read ack.
            item = exports.get(record["id"], {})
            if item.get("queued_id"):
                from . import codex_daemon
                codex_daemon.delete_queued(item.get("codex_home") or me["home"],
                                           str(me["session_id"]), item["queued_id"])
            inbox.drop(str(me["session_id"]), record["id"])
    except BaseException:
        if record.get("status") == "pending":
            current = handoff.status(me, record["id"])
            interrupted = current.get("claim") or {}
            if (interrupted.get("owner") == owner and interrupted.get("generation") == generation
                    and interrupted.get("token") not in acquired):
                acquired.append(interrupted["token"])
        for token in acquired:
            try:
                handoff.release(me, token, owner, generation)
            except ValueError:
                # A denied item was already released, or a lease expired. Its
                # original remains; explicit recovery handles the latter.
                pass
        raise
    result = {"messages": messages, "claims": claims}
    if limit is not None or max_bytes is not None or after_id is not None:
        result.update(batch_limited=batch_limited, next_after=last_returned if batch_limited else None)
    if max_bytes is not None:
        result['rendered_bytes'] = rendered_bytes
    return result


def claim_question_replies(me, result, *, owner=None, generation=None):
    """Offer explicit ACK tokens for only the answers actually being returned.

    The question index is readable even after ACK or loss of a legacy copy.
    Failure to obtain a canonical claim must never erase that checked answer.
    This is an output handoff, not an ACK, and does not change poll_replies.
    """
    from . import handoff, questions
    result = dict(result, claims=[])
    replies = result.get('replies') or []
    if not replies:
        return result
    diagnostics, eligible = [], []
    try:
        owner, generation = _consumer(me, owner, generation)
        for reply in replies:
            mid = reply['id']
            record = handoff.status(me, mid)
            if record.get('status') == 'not-found':
                # Import only the exact indexed reply, never arbitrary same-CID
                # inbox text. Cached-only replies stay visible without tokens.
                for item in inbox.legacy_items(str(me.get('session_id'))):
                    parsed = envelope.parse(item.get('content') or '')
                    if (parsed.header.get('id') == mid and parsed.header.get('kind') == 'reply'
                            and parsed.header.get('reply-to') == result['id'] and parsed.body == reply['body']
                            and _outcome(parsed) == reply.get('outcome')):
                        sender, _ = _sender_record(parsed)
                        if sender is not None and questions.expects_reply(me, sender, result['id']):
                            _import_handoff(me, item)
                record = handoff.status(me, mid)
            message = record.get('message') or {}
            if record.get('status') == 'acknowledged':
                continue
            valid = (message.get('kind') == 'reply' and message.get('reply_to') == result['id']
                     and message.get('body') == reply['body'] and message.get('outcome') == reply.get('outcome')
                     and questions.expects_reply(me, message.get('sender'), result['id']))
            if valid:
                parsed = envelope.parse(message.get('content') or '')
                actual_sender, _ = _sender_record(parsed)
                valid = (parsed.header.get('id') == mid and parsed.header.get('kind') == 'reply'
                         and parsed.header.get('reply-to') == result['id'] and parsed.body == reply['body']
                         and _outcome(parsed) == reply.get('outcome')
                         and actual_sender is not None
                         and handoff._identity(actual_sender) == handoff._identity(message['sender']))
            if valid:
                identity_value = envelope.request_identity(mid, message['sender'], me, message['body'],
                    kind='reply', reply_to=message['reply_to'], outcome=message.get('outcome'),
                    scope=message.get('scope'), priority=message.get('priority'), attachments=message.get('attachments'))
                valid = envelope.request_digest(identity_value) == record.get('digest')
            if valid:
                eligible.append(mid)
            else:
                diagnostics.append({'id': mid, 'status': 'canonical-unavailable-or-mismatch'})
        pack = take_inbox_claims(me, owner=owner, generation=generation, message_ids=eligible)
        result['claims'] = pack['claims']
        claimed = {c['id'] for c in pack['claims']}
        for mid in eligible:
            if mid not in claimed:
                diagnostics.append({'id': mid, 'status': 'unconfirmed-claim-unavailable'})
        if pack['messages'] and not pack['claims']:
            result['claim_messages'] = pack['messages']
    except Exception as exc:
        diagnostics.append({'status': 'claim-unavailable', 'error': type(exc).__name__})
    if diagnostics:
        result['claim_diagnostics'] = diagnostics
    return result


def _ack_hint(claims) -> str:
    """The exact calls that acknowledge these claims: the MCP tool and the CLI
    both take the bare token values, not the claim objects shown above."""
    tokens = [c.get("token") for c in claims if isinstance(c, dict) and isinstance(c.get("token"), str)]
    return ("xsm_ack(tokens=%s) or `xsm ack %s`" % (json.dumps(tokens), " ".join(tokens))) if tokens else "no token"


def claim_token(item) -> str:
    """A claim token from what an agent passes: the bare 32-hex token, or the
    claim object (or its JSON text) that the receive context printed."""
    if isinstance(item, str):
        text = item.strip()
        if text.startswith("{"):
            try:
                item = json.loads(text)
            except ValueError:
                raise ValueError("invalid claim token")
        else:
            return text
    if isinstance(item, dict) and isinstance(item.get("token"), str):
        return item["token"]
    raise ValueError("invalid claim token")


def ack_inbox(me, tokens, *, owner=None, generation=None):
    from . import handoff
    owner, generation = _consumer(me, owner, generation)
    acked = []
    for token in (claim_token(t) for t in tokens):
        record = handoff.ack(me, token, owner, generation)
        ledger.handoff_step(record["id"], "ack", me)
        if me.get("protocol_version") == "1":
            protocol_receipt(me, record, "protocol receiver explicitly acknowledged consumption")
        acked.append(record["id"])
    return {"acked": acked}


def protocol_receipt(me, record, reason):
    """A broker read is not native admission; only host observation or ACK is."""
    parsed = envelope.parse(record["message"].get("content") or "")
    if parsed.error or parsed.header.get("id") != record["id"]:
        raise ValueError("canonical message has no valid native receipt identity")
    ledger.receipt(record["id"], "delivered", me, reason, outcome=_outcome(parsed),
                   from_ref=parsed.header.get("ref"), body_sha=_body_sha(parsed), req_digest=_req_digest(parsed))


def release_inbox(me, tokens, *, owner=None, generation=None):
    from . import handoff
    owner, generation = _consumer(me, owner, generation)
    released = []
    for token in (claim_token(t) for t in tokens):
        record = handoff.release(me, token, owner, generation)
        released.append(record["id"])
    return {"released": released}


def take_inbox(me: dict) -> list:
    """Legacy text-only facade. Return/flush is not ack; originals survive."""
    from . import handoff
    try:
        result = take_inbox_claims(me)
    except ValueError:
        # Old callers with incomplete runtime records retain their warning
        # path; these legacy exports never establish a confirmed native ack.
        return _take_legacy_inbox(me)
    try:
        canonical_ids = {record["id"] for record in handoff.recover(me)}
        endpoint = handoff._identity(me)
        for item in inbox.legacy_items(str(me.get("session_id"))):
            if item.get("receiver") is not None and handoff._identity(item["receiver"]) != endpoint:
                canonical_ids.add(item.get("id"))
    except ValueError:
        canonical_ids = set()
    return result["messages"] + _take_legacy_inbox(me, exclude=canonical_ids)


def _take_legacy_inbox(me: dict, exclude=()) -> list:
    """Messages waiting for this Codex session, handed over now instead of at
    the end of its turn. Each goes through check() exactly as the hook would
    run it, gets the same receipt, and comes back as the text the hook would
    have shown: sender context, then the body. A refused one is kept in the
    held list and comes back as a one-line notice."""
    try:
        from . import telemetry
    except ImportError:
        telemetry = None
    runtime = me.get("runtime") or "codex"
    worker = bool(os.environ.get("XSM_WORKER") and workers.load(os.environ["XSM_WORKER"]))
    # `xsm inbox` / the MCP tool: the session is the record it was called with,
    # so the identity is exact. Recorded with each handover (P01 item 1).
    call = context.of_record(me, context.BASIS_SESSION,
                             evidence=("xsm inbox ran for this session's own record",))
    out = []
    for item in inbox.take(str(me.get("session_id")), receiver=me if me.get("home") else None,
                           exclude=exclude):
        if item.get("queued_id"):
            # Handed over here, so its queue copy must not arrive after the
            # turn as a duplicate the gate refuses — Codex shows each refusal
            # as a "Blocked by hook" card (issue #7). If this cannot reach the
            # daemon (a sandboxed shell), the gate still drops the copy.
            from . import codex_daemon
            codex_daemon.delete_queued(item.get("codex_home") or me.get("home") or "",
                                       str(me.get("session_id")), item["queued_id"])
        parsed = envelope.parse(item["content"])
        msg_id = parsed.header.get("id") or item.get("id")
        if msg_id and ledger.received(msg_id):
            continue                     # the hook got there first
        span_cm = telemetry.span("xsm.receive.inbox", {"xsm.msg.id": msg_id}, kind="CONSUMER",
                                 traceparent=parsed.header.get("traceparent")) \
            if telemetry else nullcontext()
        with span_cm as span:
            decision, reason = check(parsed, me)
            if decision == "block":
                stored = hold(runtime, reason, {}, me, parsed)
                _safely(ledger.receipt, msg_id, "held" if stored else "blocked", me, reason)
                if stored:
                    _tell_held(parsed, me, reason, stored)
                out.append("[xsm] Message %s from %s was refused (%s)%s." % (
                    provenance.display_text(msg_id), provenance.display_text(parsed.header.get("from") or "unknown"), provenance.display_text(reason),
                    "; kept as %s: if your user wants it, ask them, and after they answer run "
                    "`xsm held deliver %s`" % (stored, stored) if stored else ""))
            else:
                outcome = _outcome(parsed)
                _safely(ledger.receipt, msg_id, "delivered", me,
                        "%s; unchecked: %s" % (VIA_INBOX, reason) if decision == "unchecked"
                        else VIA_INBOX, outcome=outcome, from_ref=parsed.header.get("ref"),
                        body_sha=_body_sha(parsed), req_digest=_req_digest(parsed))
                if parsed.header.get("kind") == "reply":
                    _safely(_index_reply, parsed, me, decision)
                    _safely(_close_task, parsed, outcome, me)
                    _safely(workers.on_reply, parsed.header.get("ref"),
                            parsed.header.get("reply-to"), me, outcome)
                out.append(_context(decision, reason, parsed, runtime, worker=worker,
                                    cwd=me.get("cwd")) + "\n\n" + provenance.display_body(parsed.body))
            if span is not None:
                span.set_attribute("xsm.receive.decision",
                                   decision if decision != "block" else "held")
            paths.append_jsonl("decisions.jsonl", {
                "event": "inbox", "runtime": runtime, "decision": decision, "reason": reason,
                "id": msg_id, "receiver": me.get("name"), "from": parsed.header.get("from"),
                "receiver_basis": call.basis, "receiver_certainty": call.certainty})
    return out


def _sender_record(parsed) -> tuple:
    """(record, reason): the sender as the registry knows it, matched on the
    ref in the header — names change while a session runs, refs do not (S7).

    A ref is 24 bits and two records can share one (collisions within ~11k
    synthetic tries, 2026-09-28). Taking the first match would check scope and
    liveness against the wrong session. So when several records carry the
    ref, the envelope's from-session, then the header's from name, must pick
    exactly one; otherwise there is no sender and the message is refused.
    Both are the sender's own words, like the ref itself: they narrow the
    choice, they never widen it past the ref."""
    if str(parsed.header.get("origin") or "").startswith("p2p:"):
        from . import network
        admitted = network.inbound_record(parsed)
        return (admitted["sender"], "authenticated P2P sender") if admitted else (None, "P2P admission unavailable")
    ref = parsed.header.get("ref")
    if not ref:
        return None, "sender %r is not registered" % parsed.header.get("from")
    matches = [rec for rec in registry.records() if rec.get("ref") == ref]
    if not matches:
        return None, "sender %r is not registered" % parsed.header.get("from")
    if len(matches) == 1:
        sid = parsed.attrs.get("from-session")
        if sid and str(matches[0].get("session_id")) != sid:
            return None, "sender conversation does not match its registered ref"
        return matches[0], ""
    sid = parsed.attrs.get("from-session")
    by_id = [rec for rec in matches if sid and str(rec.get("session_id")) == sid]
    if len(by_id) == 1:
        return by_id[0], ""
    name = parsed.header.get("from")
    by_name = [rec for rec in matches if name and "%s@%s" % (rec.get("name"), rec.get("alias")) == name]
    if len(by_name) == 1:
        return by_name[0], ""
    return None, "sender %r is ambiguous: %d sessions share ref %s" % (name, len(matches), ref)


def _fail_closed() -> bool:
    """Whether a broken gate refuses what looks like a peer message (policy
    `fail_open` = false). Asked from the catch-all, so it must not fail: when it
    cannot say, the gate is open."""
    try:
        return not config.policy("fail_open")
    except Exception:                                  # noqa: BLE001 - see module docstring
        return False


def main(argv=None) -> int:
    raw = sys.stdin.read()
    data = {}
    from . import codex_daemon
    codex_daemon.use_hook_budget()      # 10 s hook limit: a hung daemon may cost 0.2 s, not 1 s
    try:
        data = json.loads(raw or "{}")
        if os.environ.get("XSM_FORCE_ERROR"):          # `xsm selftest` exercises the fallback
            raise RuntimeError("forced by XSM_FORCE_ERROR")
        from . import foreign_host
        host = foreign_host.nearer(hook=True)
        if host:
            # Another CLI imported this hook, or inherited the session's socket: the
            # session outside it is not the one prompting. Its own binding speaks for it.
            if isinstance(data, dict) and data.get("hook_event_name") == "SessionStart":
                paths.append_jsonl("decisions.jsonl", {
                    "event": "SessionStart", "decision": "step-aside",
                    "reason": "this hook ran under %s, not under Claude Code or Codex" % host})
            return 0
        _emit(detect_runtime(data), handle(data))
        return 0
    except BaseException as err:                       # noqa: BLE001 - see module docstring
        if not isinstance(data, dict):
            data = {}
        prompt = data.get("prompt") or ""
        # The raw text matters too: if json parsing is what failed, the prompt
        # field was never extracted, and a peer message would look like a human's.
        looks_like_peer = envelope.looks_like_peer(str(prompt)) or envelope.looks_like_peer(raw)
        event = data.get("hook_event_name")
        # A tool result has already happened and nothing here can hold it back:
        # it never was a block, whatever text it carried (2026-10-01).
        refuse = looks_like_peer and event in ("UserPromptSubmit", None) and _fail_closed()
        paths.append_jsonl("decisions.jsonl", {
            "event": event, "decision": "block" if refuse else "pass",
            "reason": "xsm internal error: %s" % type(err).__name__,
            "detail": str(err)[:300], "peer_like": looks_like_peer})
        if event in ("PermissionRequest", "UserPromptExpansion", "PreToolUse", "PostToolUse", "PostToolUseFailure"):
            # No answer means the runtime's own default, which for a background
            # worker is to refuse. Never print a prompt decision here. An
            # expansion is the person's own slash command: nothing to refuse.
            # A tool result has already happened, whatever text it carries.
            return 0
        if refuse:
            print(json.dumps({
                "decision": "block",
                "reason": "xsm: internal error while checking this peer message; "
                          "it was not delivered (fail_open is off). Run `xsm doctor`.",
                "hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                       "suppressOriginalPrompt": True}}))
        elif looks_like_peer and event in ("UserPromptSubmit", None):
            # The gate broke, and the person's conversation goes on (user
            # decision, 2026-10-01): through, with a note that nothing checked
            # it. A person's own prompt that quotes an xsm log gets the same
            # note, which says only what holds either way.
            print(json.dumps(allow_with_context("claude", envelope.unchecked_context(
                "xsm hit an internal error (%s)" % type(err).__name__))))
        return 0
