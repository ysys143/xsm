"""The session registry: pointers written by hooks, details read from source.

ADR-0001 draft A': a hook records only what identifies a session (runtime,
home, session id, pid, process start, cwd). Everything that changes while the
session runs — its name, its inbox socket — is read from the runtime's own
files at lookup time, so a cached name can never go stale (S7).

Registration is also consent: a session that never ran the hook is listed as
`unregistered` and cannot be addressed, which keeps a mesh from adopting
sessions behind their back (S9 conclusion 6).
"""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
import fcntl
import glob
import hashlib
import json
import os
import sqlite3
import time
import threading

from . import config, identity, paths, probe
_REGISTRATION_LOCKS = threading.local()


def _legacy_path(runtime: str, session_id: str) -> str:
    safe = session_id.replace("/", "_")
    return paths.path(paths.SESSIONS, "%s-%s.json" % (runtime, safe))


def _home(home):
    return os.path.realpath(os.path.expanduser(home))


def _matching_paths(runtime, session_id):
    found = {}
    for filename in glob.glob(paths.path(paths.SESSIONS, '*.json')):
        record = paths.read_json(filename)
        if (not isinstance(record, dict) or record.get('runtime') != runtime
                or record.get('session_id') != session_id):
            continue
        home = _home(record.get('home') or '')
        if home not in found or filename == _record_path(runtime, session_id, home):
            found[home] = filename
    return list(found.values())


def _record_path(runtime: str, session_id: str, home: str | None = None) -> str:
    """Storage for one endpoint. An unqualified legacy caller must be unambiguous."""
    if home is not None:
        key = hashlib.sha256(json.dumps([runtime, _home(home), session_id]).encode()).hexdigest()
        return paths.path(paths.SESSIONS, '%s-%s.json' % (runtime, key))
    matches = _matching_paths(runtime, session_id)
    if len(matches) > 1:
        raise ValueError('session id exists in multiple homes; specify its home')
    return matches[0] if matches else _legacy_path(runtime, session_id)


def _existing_path(runtime, session_id, home=None):
    if home is None:
        matches = _matching_paths(runtime, session_id)
        return matches[0] if len(matches) == 1 else None
    filename = _record_path(runtime, session_id, home)
    if os.path.exists(filename):
        return filename
    legacy = _legacy_path(runtime, session_id)
    record = paths.read_json(legacy)
    if isinstance(record, dict) and record.get('home') and _home(record['home']) == _home(home):
        return legacy
    return None


def _read_pointer(runtime, session_id, home=None):
    filename = _existing_path(runtime, session_id, home)
    return paths.read_json(filename) if filename else None


@contextmanager
def _registration_lock(runtime, session_id):
    """Serialize old-file import and updates across all copies of a native ID."""
    key = hashlib.sha256(json.dumps([runtime, session_id]).encode()).hexdigest()
    filename = paths.path('registration-locks', key + '.lock')
    held = getattr(_REGISTRATION_LOCKS, 'held', None)
    if held is None:
        held = _REGISTRATION_LOCKS.held = set()
    if filename in held:
        yield
        return
    os.makedirs(os.path.dirname(filename), mode=0o700, exist_ok=True)
    with open(filename, 'a') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        held.add(filename)
        try:
            yield
        finally:
            held.remove(filename)
            fcntl.flock(stream, fcntl.LOCK_UN)


@contextmanager
def lock_records(records):
    families = sorted({(r['runtime'], r['session_id']) for r in records
                       if r and r.get('home') and r.get('runtime') and r.get('session_id')})
    with ExitStack() as stack:
        for runtime, sid in families:
            stack.enter_context(_registration_lock(runtime, sid))
        yield


def _store_pointer(record):
    runtime, sid, home = (record[k] for k in ('runtime', 'session_id', 'home'))
    paths.write_json(_record_path(runtime, sid, home), record)
    legacy = _legacy_path(runtime, sid)
    old = paths.read_json(legacy)
    if isinstance(old, dict) and old.get('home') and _home(old['home']) == _home(home):
        os.unlink(legacy)


def save(record):
    with _registration_lock(record['runtime'], record['session_id']):
        _store_pointer(record)


def _registered_pointer(record) -> bool:
    """A rejected registration is not a persisted/addressable caller identity.

    Reject legacy accidentally persisted placeholders too. Ordinary raw pointers
    predate the registered flag, so absence of that flag is not rejection.
    """
    return bool(isinstance(record, dict) and record and not record.get("excluded")
                and record.get("registered") is not False)


def _exclusion_status(cwd: str, roots) -> str:
    if roots == []:
        return "included"  # Preserve the old no-policy lookup/probe cost.
    from . import directory
    return directory.exclusion_status(cwd, roots)


def upsert(runtime: str, home: str, session_id: str, pid: int, cwd: str,
           permission_mode: str | None = None, name: str | None = None,
           mcp_pid: int | None = None, socket: str | None = None,
           inside: str | None | bool = False, transcript_path: str | None = None) -> dict:
    with _registration_lock(runtime, session_id):
        return _upsert(runtime, home, session_id, pid, cwd, permission_mode, name,
                       mcp_pid, socket, inside, transcript_path)


def _upsert(runtime, home, session_id, pid, cwd, permission_mode=None, name=None,
            mcp_pid=None, socket=None, inside=False, transcript_path=None):
    status = _exclusion_status(cwd, config.load().get("directory_excluded_paths", []))
    if status == "excluded":
        return {"runtime": runtime, "home": os.path.realpath(os.path.expanduser(home)),
                "session_id": session_id, "cwd": os.path.realpath(cwd),
                "registered": False, "excluded": True}
    home = os.path.realpath(os.path.expanduser(home))
    record = _read_pointer(runtime, session_id, home) or {}
    if not _registered_pointer(record):
        record = {}
    if status == "unknown":
        record["directory_exclusion_status"] = "unknown"
    else:
        record.pop("directory_exclusion_status", None)
    if cwd and (record.get("cwd") != os.path.realpath(cwd) or "repo_name" not in record):
        with probe.quick():
            top, common = config.git_repo(cwd)
        record.update(repo_name=config.repo_name(common) if common else None, worktree=top)
    previous_pid = record.get("pid")
    from . import migration
    retired = migration.retirement(dict(runtime=runtime, home=home, session_id=session_id))
    actual_start = identity.lstart(pid)
    candidate = dict(record, runtime=runtime, home=home, session_id=session_id, pid=int(pid), lstart=actual_start)
    if migration.registration_blocked(candidate, record):
        return dict(candidate, registered=False, retired=True)
    record.update({
        "runtime": runtime,
        "home": home,
        "alias": config.alias_of(home),
        "session_id": session_id,
        "pid": int(pid),
        "lstart": actual_start,
        "cwd": os.path.realpath(cwd) if cwd else record.get("cwd"),
        "ref": identity.ref_of(runtime, home, session_id),
        "updated": time.time(),
        "profile_migration": migration.REVISION,
    })
    terminal = os.environ.get('ORCA_TERMINAL_HANDLE') or os.environ.get('ORCA_PANE_KEY')
    if terminal:
        record['framework_terminal'] = terminal
        record['framework'] = 'orca'
    elif previous_pid != int(pid):
        record.pop('framework_terminal', None)
        record.pop('framework', None)
    # A session that registers again is alive again: `claude --resume` comes
    # back with the same session id, so an earlier goodbye no longer applies.
    record.pop("ended_at", None)
    record.pop("end_reason", None)
    record.pop("adopted", None)       # the session's own hook has now spoken for it
    record.pop("unprompted", None)
    if permission_mode:
        record["permission_mode"] = permission_mode
    if name:
        record["name"] = name
    if runtime == "claude":
        # The inbox socket as Claude Code exports it to hooks
        # (CLAUDE_CODE_MESSAGING_SOCKET, documented), so sending does not have
        # to find it in Claude's own undocumented sessions/<pid>.json. The file
        # is named after the pid, so a path for another pid is not this one's.
        if socket and identity.pid_from_socket(socket) == int(pid):
            record["socket"] = socket
        elif previous_pid != int(pid) or socket:
            record.pop("socket", None)
    if runtime == "codex":
        # The xsm MCP server serving this thread, or none known (no beacon:
        # the MCP server is not installed in that home, or this is adoption).
        if mcp_pid:
            record["mcp_pid"] = int(mcp_pid)
            record["mcp_lstart"] = identity.lstart(mcp_pid)
        else:
            record.pop("mcp_pid", None)
            record.pop("mcp_lstart", None)
        # Whether the pid is the home's app-server daemon rather than a TUI:
        # then the pid is every hosted thread's, and liveness asks the daemon.
        # Written both ways: a record with no key is a legacy one, and only
        # those cost a process-table probe when liveness is judged.
        record["app_server"] = identity.is_app_server(pid)
    if inside is not False:
        # The other runtime's id this session was started with (its own hook
        # inherits it): the session runs inside that one's shell. Only the
        # session's own hook knows it; adoption leaves it as it was.
        if inside:
            record["inside"] = str(inside)
        else:
            record.pop("inside", None)
    if isinstance(transcript_path, str) and transcript_path:
        canonical = os.path.realpath(os.path.expanduser(transcript_path))
        if os.path.commonpath((home, canonical)) == home:
            record["transcript_path"] = canonical
    _store_pointer(record)
    if not any(h.get("path") == home for h in config.homes()):
        config.add_home(home, runtime)
    if retired:
        return dict(record, registered=False, retired=True, migration=retired['id'])
    return record


def default_codex_name(thread_id: str) -> str:
    """For a thread nobody named. Codex thread ids are UUIDv7, time first:
    two threads opened minutes apart shared their first eight characters
    and so their name (2026-09-23). The random tail tells them apart."""
    return "codex-%s" % thread_id.replace("-", "")[-6:]


def _claude_native(home: str, pid) -> dict:
    """Claude's own registry entry: authoritative name and inbox socket.

    nameSource tells us how stable the name is. Observed values: `user` (given
    with --name or /rename), `derived` (built from the folder, e.g.
    graduate-school-path-7b) and `auto` (generated from the conversation). Only
    a user-set name is something a person chose, so anything written down should
    use the ref instead.
    """
    data = paths.read_json(os.path.join(home, "sessions", "%s.json" % pid), {}) or {}
    return {"name": data.get("name"), "socket": data.get("messagingSocketPath"),
            "name_source": data.get("nameSource"),
            "native_session_id": data.get("sessionId")}


def _codex_thread_name(home: str, thread_id: str) -> str | None:
    db = os.path.join(home, "state_5.sqlite")
    if not os.path.exists(db):
        return None
    try:
        con = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=2)
    except sqlite3.Error:
        return None
    try:
        row = con.execute("select name from threads where id = ?", (thread_id,)).fetchone()
    except sqlite3.Error:
        return None
    finally:
        con.close()
    return row[0] if row and row[0] else None


def codex_rollout(home: str, thread_id: str) -> str | None:
    """The rollout file of a Codex thread: its `threads` row names it, and the
    file name ends in the thread id when the row cannot be read."""
    db = os.path.join(home, "state_5.sqlite")
    if os.path.exists(db):
        try:
            con = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=2)
            try:
                row = con.execute("select rollout_path from threads where id = ?",
                                  (thread_id,)).fetchone()
            finally:
                con.close()
            if row and row[0] and os.path.exists(row[0]):
                return row[0]
        except sqlite3.Error:
            pass
    found = glob.glob(os.path.join(home, "sessions", "*", "*", "*", "rollout-*-%s.jsonl" % thread_id))
    return max(found) if found else None


ROLLOUT_TAIL = 256 * 1024


def codex_interrupted(home: str, thread_id: str) -> bool:
    """Whether the thread's last turn ended with Esc and none has started since.

    Codex's queue does not start anything in such a thread until its user
    types (0.158; ADR-0002 appendix), so `xsm list` says so. The rollout's
    last turn event decides: `turn_aborted` with reason `interrupted`, not
    followed by `task_started` or `task_complete` (measured 2026-09-28).
    Reads only the file's tail; a turn longer than that reads as not
    interrupted, which only loses the note."""
    path = codex_rollout(home, thread_id) if home and thread_id else None
    if not path:
        return False
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - ROLLOUT_TAIL))
            tail = fh.read().decode("utf-8", "replace")
    except OSError:
        return False
    for line in reversed(tail.splitlines()):
        if '"turn_aborted"' not in line and '"task_started"' not in line and \
                '"task_complete"' not in line:
            continue
        try:
            payload = (json.loads(line).get("payload") or {})
        except (ValueError, AttributeError):
            continue
        kind = payload.get("type") if isinstance(payload, dict) else None
        if kind == "turn_aborted":
            return payload.get("reason") == "interrupted"
        if kind in ("task_started", "task_complete"):
            return False
    return False


def _enrich(record: dict) -> dict | None:
    if not _registered_pointer(record):
        return None
    out = dict(record)
    if record.get("runtime") == "claude":
        home, pid = record.get("home", ""), record.get("pid")
        # Not bounded: a file in the Claude home, not in a project folder. Skipped
        # when the budget is spent, a live session lost its socket and read as
        # `stale`, so `list` hid it and `list clear` deleted its pointer (#17).
        native = probe.remember(("claude_native", home, pid),
                                lambda: _claude_native(home, pid))
        out["name"] = native["name"] or record.get("name") or "claude-%s" % record.get("pid")
        out["socket"] = record.get("socket") or native["socket"]
        out["name_source"] = native["name_source"]
        out["native_session_id"] = native["native_session_id"]
    elif record.get("runtime") == "codex":
        from . import workers           # lazy: workers imports this module
        worker = workers.for_session(record.get("session_id"), home=record.get('home'), runtime='codex')
        out["name"] = (probe.bounded(_codex_thread_name, record.get("home", ""),
                                    str(record.get("session_id") or ""),
                                    folder=record.get("home", ""))
                       or (worker or {}).get("name") or record.get("name")
                       or default_codex_name(str(record.get("session_id") or "")))
    else:
        out["name"] = record.get("name") or "%s-%s" % (
            record.get("runtime"), str(record.get("session_id", ""))[:8])
    out["state"], why = identity.state_reason(out)
    out["state_why"] = why
    if why in ('profile_migrated', 'profile_generation_retired'):
        out['retired'] = True
    if why == "thread_replaced":
        # The TUI is alive but opened another thread (Codex /new, resume);
        # this one is closed inside it and takes nothing from its queue.
        out["end_reason"] = out.get("end_reason") or "thread_replaced"
    elif why == "thread_unloaded":
        # No TUI holds the thread any more; the daemon that hosted it let it go.
        out["end_reason"] = out.get("end_reason") or "thread_unloaded"
    if out["state"] == "live" and record.get("runtime") == "claude" and \
            out.get("native_session_id") and out["native_session_id"] != record.get("session_id"):
        # The process is alive but now runs another session: /clear and
        # --resume change the id in place (measured: three ids on one pid).
        out["state"] = "ended"
        out["end_reason"] = out.get("end_reason") or "superseded"
    out["registered"] = True
    return out


def raw_records() -> list:
    """Pointers, newest first, without process, socket or runtime database probes."""
    out = {}
    for p in sorted(glob.glob(paths.path(paths.SESSIONS, "*.json"))):
        rec = paths.read_json(p)
        if _registered_pointer(rec) and rec.get("session_id"):
            key = (rec.get('runtime'), _home(rec.get('home') or ''), rec['session_id'])
            if key not in out or p == _record_path(key[0], key[2], key[1]):
                out[key] = rec
    return sorted(out.values(), key=lambda r: r.get("updated", 0), reverse=True)


def records() -> list:
    """Every registered session with its current details, newest first."""
    rows = raw_records()
    excluded_roots = config.load().get("directory_excluded_paths", [])
    if excluded_roots != []:
        kept = []
        with probe.quick():
            for record in rows:
                status = _exclusion_status(record.get("cwd"), excluded_roots)
                if status == "excluded":
                    continue
                if status == "unknown":
                    record = dict(record, directory_exclusion_status="unknown")
                kept.append(record)
        rows = kept
    return [_enrich(rec) for rec in rows]


def _codex_recent_threads(home: str, within: float = 86400.0) -> list:
    """Threads touched recently in a Codex home. A Codex session only runs its
    hook at the first prompt, so a thread that exists but never prompted — say,
    only /rename'd — is invisible to the registry. Listing it lets the sender be
    told why instead of "no such session"."""
    return probe.bounded(_read_codex_recent_threads, home, within, folder=home, default=[])


def _read_codex_recent_threads(home: str, within: float) -> list:
    db = os.path.join(home, "state_5.sqlite")
    if not os.path.exists(db):
        return []
    try:
        con = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=2)
    except sqlite3.Error:
        return []
    try:
        rows = con.execute(
            "select id, name, cwd, rollout_path, created_at, updated_at from threads "
            "where archived = 0 and updated_at >= ?", (int(time.time() - within),)).fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        con.close()
    return rows


def _running_codex() -> list:
    return probe.remember(("running_codex",), _scan_codex)


def _scan_codex() -> list:
    """Codex TUIs running right now: (cwd, start_epoch, resumed_thread_id).

    Without a hook there is no pid in any record, so the process table is the
    only way to tell a thread someone has open from one touched earlier today.
    """
    out = probe.command(["ps", "-axo", "pid=,args="])
    if out is None:
        return []
    candidates = {}
    for line in out.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2:
            continue
        pid, args = parts
        argv = args.split()
        if not argv or os.path.basename(argv[0]) != "codex":
            continue
        if len(argv) > 1 and argv[1] in ("app-server", "mcp", "mcp-server", "exec", "queue"):
            continue
        candidates[pid] = _resumed_thread(argv)
    if not candidates:
        return []
    # One lsof for the process table, once per command, rather than one per
    # TUI per Codex home (issue #17/#18: dozens of serial five-second waits).
    # -b -w: no kernel calls that can block, same output. With one pid of the batch
    # gone lsof prints the others and exits 1 (measured 2026-10-12), so any exit
    # code is read, or one closed window emptied the whole scan.
    res = probe.command(["lsof", "-b", "-w", "-a", "-p", ",".join(candidates),
                         "-d", "cwd", "-Fpn"], any_exit=True)
    found, pid = [], None
    for row in (res or "").splitlines():
        if row.startswith("p"):
            pid = row[1:]
        if not row.startswith("n") or pid not in candidates:
            continue
        cwd = row[1:]
        started = identity.lstart(int(pid))
        try:
            epoch = time.mktime(time.strptime(started, "%a %b %d %H:%M:%S %Y")) if started else 0
        except ValueError:
            epoch = 0
        found.append((os.path.realpath(cwd), epoch, candidates[pid], int(pid)))
    return found


def _resumed_thread(argv: list) -> str | None:
    """The thread a `codex ... resume <id>` command line opened; "?" for
    `codex resume` from the picker (some older thread, unknown which); None
    when it resumed nothing. Options may come first: `codex --no-alt-screen
    resume <id>` was read as a fresh TUI and handed a newer thread in its
    folder — a stopped worker's (issue #5)."""
    if "resume" not in argv[1:]:
        return None
    rest = argv[argv.index("resume", 1) + 1:]
    return rest[0] if rest and not rest[0].startswith("-") else "?"


def _open_codex_threads(home: str) -> list:
    """The one thread each running Codex TUI has open: the one it resumed, or
    the most recently touched thread in its folder since it started."""
    threads = _codex_recent_threads(home, within=7 * 86400)
    chosen = []
    for cwd, epoch, resumed, pid in _running_codex():
        if resumed and resumed != "?":
            chosen += [t + (pid,) for t in threads if t[0] == resumed]
            continue
        if not epoch and resumed is None:
            # `ps` gave no start time (a tight probe budget), and an epoch of 0
            # makes every thread of the folder "newer than the window": the newest
            # was adopted on a guess and written as a pointer (#17, 2026-10-12).
            continue
        here = [t for t in threads if os.path.realpath(t[2] or "") == cwd]
        # A fresh TUI has open only a thread created after it started. Falling
        # back to an older thread in the same folder adopted the wrong one when
        # the new thread was not written yet (measured with a worker whose folder
        # held an earlier worker's thread).
        # A thread opened with /resume inside that TUI was created earlier but is
        # touched after the TUI started; it counts only when no newer one exists.
        since = here if resumed == "?" else (
            [t for t in here if t[4] >= epoch - 5] or [t for t in here if t[5] >= epoch + 2])
        if since:
            chosen.append(max(since, key=lambda t: t[5]) + (pid,))
    return chosen


def _hooks_will_register(home: str) -> bool:
    """Whether Codex will run both xsm hooks in this home. SessionStart alone
    is not enough: UserPromptSubmit is the gate every message passes, and a
    home trusting only SessionStart was adopted into a session that could
    never take a message (adversarial review, 2026-09-28). workers.spawn
    requires the same two."""
    from . import install                          # lazy: keeps hook imports small
    trust = probe.bounded(install.codex_trust, home, folder=home, default={})
    return all(trust.get(k) for k in ("SessionStart", "UserPromptSubmit"))


def _codex_thread_row(home: str, thread_id: str):
    """(name, cwd, parent_thread_id) of one thread in a Codex home's state DB,
    or None if the home does not have it. Read-only. A sub-agent thread names
    its parent in `source` as {"subagent":{"thread_spawn":{"parent_thread_id":..}}}
    (measured 2026-09-30 in a Codex 0.158 state_5.sqlite)."""
    db = os.path.join(os.path.expanduser(home), "state_5.sqlite")
    if not os.path.exists(db):
        return None
    try:
        con = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=2)
    except sqlite3.Error:
        return None
    try:
        row = con.execute("select name, cwd, source from threads where id = ?",
                          (thread_id,)).fetchone()
    except sqlite3.Error:
        return None
    finally:
        con.close()
    if not row:
        return None
    parent = None
    try:
        spawn = ((json.loads(row[2]) or {}).get("subagent") or {}).get("thread_spawn") or {}
        parent = spawn.get("parent_thread_id")
    except (ValueError, AttributeError, TypeError):
        pass
    return row[0], row[1], parent if isinstance(parent, str) else None


def adopt_codex_thread(thread_id: str, pid: int, homes: list, mcp_pid: int | None = None):
    """Register the Codex thread that just called the MCP server, so a call
    from a thread with no record yet connects instead of being refused (user
    decision, 2026-09-30: prefer connecting over refusing).

    `homes` are candidate Codex homes, likeliest first; the first whose state
    DB has the thread is its home. Consent is adopt_open_codex's: xsm installed
    there with both hooks trusted; otherwise None and the caller falls back.
    `pid` is the app-server daemon's, as for any hosted thread.

    A sub-agent thread is not registered: it lives minutes and there are
    hundreds of them (1693 spawn edges in one home), so it signs as its parent
    when the parent has a live record on this pid. An orphan (parent unknown or
    unregistered) is registered as itself. Returns the record to act as."""
    for home in homes:
        found = _codex_thread_row(home, thread_id)
        if not found:
            continue
        if not _hooks_will_register(home):
            return None
        name, cwd, parent = found
        if parent:
            if _exclusion_status(cwd or "", config.load().get("directory_excluded_paths", [])) == "excluded":
                return None
            live = by_session("codex", parent, home=home)
            if live and live.get("state") == "live" and live.get("pid") == pid:
                return live
        rec = upsert("codex", home, thread_id, pid, cwd or "", name=name, mcp_pid=mcp_pid)
        if not _registered_pointer(rec):
            return None
        rec["adopted"] = True
        save(rec)
        return _enrich(rec)
    return None


def adopt_open_codex(accept=None) -> list:
    """Register open Codex threads that have not run their hook yet.

    Codex runs hooks only from a thread's first prompt, so a freshly started
    (or only /rename'd) session is invisible and cannot be messaged — which is
    exactly when someone wants to hand it its first task. Registration is
    consent (ADR-0001), and here the consent was already given: xsm is
    installed in that Codex home and its hooks are trusted. So the CLI records
    the pointer itself. Homes without trusted hooks are left alone; the sender
    is told why instead.

    The first message delivered becomes the thread's first prompt, at which
    point Codex's own hook re-registers it properly and gates the message.
    Not called from hooks: reading the process table costs a few hundred ms.
    """
    adopted = []
    known = {(r.get("home"), r.get("session_id")) for r in raw_records() if r.get('runtime') == 'codex'}
    trusted = {h["path"] for h in config.homes()
               if h.get("runtime") == "codex" and _hooks_will_register(h["path"])}
    for home in config.homes():
        if home["path"] not in trusted:
            continue
        from . import codex_daemon               # lazy: keeps hook imports small
        for row in _open_codex_threads(home["path"]):
            thread_id, name, cwd, _rollout, _created, _updated, pid = row
            if (_home(home['path']), thread_id) in known:
                continue
            if accept and not accept({"runtime": "codex", "home": home["path"],
                                      "alias": home.get("alias"), "cwd": cwd}):
                continue
            loaded = codex_daemon.loaded_threads(home["path"])     # cached per home
            if loaded is not None and thread_id not in loaded:
                # The TUI-and-folder match is a guess, and it handed a closed
                # thread to whichever TUI was open in that folder (issue #5).
                # Where the home's daemon answers, a thread it has not loaded
                # is not open in any of its TUIs; one open in an embedded TUI
                # is registered by its own hook at its first prompt instead.
                continue
            rec = upsert("codex", home["path"], thread_id, pid, cwd or "", name=name,
                         mcp_pid=beacon_for(pid))
            if not _registered_pointer(rec):
                continue
            rec["adopted"] = True
            save(rec)
            adopted.append(rec)
            known.add((_home(home['path']), thread_id))
    # A thread with no prompt yet is in no Codex table; its beacon and Codex's
    # log name it. Its MCP server's pid keeps its liveness honest.
    for row in fresh_codex_threads():
        if not row.get("session_id") or (_home(row['home']), row["session_id"]) in known or row["home"] not in trusted:
            continue
        if accept and not accept(row):
            continue
        rec = upsert("codex", row["home"], row["session_id"], row["pid"], row.get("cwd") or "",
                     mcp_pid=row["mcp_pid"])
        if not _registered_pointer(rec):
            continue
        rec["adopted"] = True
        rec["unprompted"] = True
        save(rec)
        adopted.append(rec)
        known.add((_home(row['home']), row["session_id"]))
    return adopted


def claude_home_here() -> str:
    """The Claude home of the session running this command."""
    return os.path.realpath(os.path.expanduser(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude"))


def claude_homes_here() -> list:
    """Claude homes a session running here may belong to, likeliest first: the one
    this shell names, the declared ones, then the default."""
    found = []
    for h in [claude_home_here()] + [h.get("path") for h in config.homes()
                                     if h.get("runtime") == "claude"] + ["~/.claude"]:
        if h:
            h = os.path.realpath(os.path.expanduser(h))
            if h not in found:
                found.append(h)
    return found


def codex_homes(codex_rows=()) -> list:
    """Candidate CODEX_HOMEs for a thread with no record, likeliest first: this
    process's own env, the homes of records sharing the daemon, the declared Codex
    homes, then the default. The caller keeps the first one whose state DB knows
    the thread."""
    found = []
    for h in ([os.environ.get("CODEX_HOME")] + [r.get("home") for r in codex_rows]
              + [h.get("path") for h in config.homes() if h.get("runtime") == "codex"]
              + ["~/.codex"]):
        if h:
            h = os.path.realpath(os.path.expanduser(h))
            if h not in found:
                found.append(h)
    return found


def self_consent(home: str) -> str | None:
    """Why the calling Claude session cannot be adopted, or None if it can.

    The consent test is the one adopt_open_codex applies to Codex: xsm is
    installed in that home. The plugin counts: it brings the hooks itself, so a
    home on it has none in settings.json and every session started before the
    plugin was enabled stayed unregistered and unable to send (audit,
    2026-10-01). Otherwise only declared homes count, so an XSM_HOME that never
    installed anything (a test's, a spike's) adopts nothing.
    """
    from . import install                          # lazy: keeps hook imports small
    if install.plugin_installed(home) and not install.plugin_disabled(home):
        return None
    if not any(h.get("runtime") == "claude" and os.path.realpath(h.get("path", "")) == home
               for h in config.homes()):
        return "xsm is not installed in %s; run: xsm install --claude-home %s" % (home, home)
    plan = install.plan(home, "claude")
    ours = [a for a in plan.get("actions", []) if a["event"] == "UserPromptSubmit"]
    if plan.get("error") or not ours or ours[0]["action"] == "add":
        return "the xsm hooks are missing from %s; run: xsm install --claude-home %s" % (
            plan.get("file", home), home)
    return None


def adopt_self() -> dict | None:
    """Register the Claude session running this command when its hook has not
    run yet.

    Installing xsm into a home whose sessions are already open leaves each one
    unregistered until its next prompt, and a display command like /xsm who
    runs its shell before that prompt's hook fires — so the first thing a
    person tried after installing reported "not registered" (2026-09-22).
    Registration is consent (ADR-0001), and here it was already given: the
    xsm hook is in this session's own settings (see self_consent). The next
    prompt's hook re-registers the session properly and clears "adopted".

    Claude's own record of the session (`<home>/sessions/<pid>.json`) says which
    process it is. Without it (a shell that cannot read the home, another Claude
    version) the shell's own environment does: the inbox socket is named after
    the pid, and Claude exports CLAUDE_PID (measured with Claude Code 2.1.286,
    2026-10-01), so a session whose hooks never ran can still send."""
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID")
    home = claude_home_here()
    if not sid or self_consent(home):
        return None
    native = next((d for d in (paths.read_json(p, {}) or {}
                               for p in glob.glob(os.path.join(home, "sessions", "*.json")))
                   if str(d.get("sessionId")) == sid), None)
    sock = os.environ.get("CLAUDE_CODE_MESSAGING_SOCKET") or ""
    if native:
        pid = native.get("pid")
    else:
        try:
            pid = identity.pid_from_socket(sock) or int(os.environ.get("CLAUDE_PID") or 0)
        except ValueError:
            pid = None
        if sock and identity.socket_live(sock) is False:
            return None                 # the socket this shell names is gone: not a live session
    if not pid or not identity.pid_alive(pid):
        return None
    return _adopt_claude(home, sid, pid, (native or {}).get("cwd") or os.getcwd(), sock or None)


def _adopt_claude(home: str, sid: str, pid, cwd: str, socket: str | None) -> dict | None:
    try:
        rec = upsert("claude", home, sid, pid, cwd, socket=socket)
        if not _registered_pointer(rec):
            if rec.get('retired'):
                return _enrich(dict(rec, registered=True))
            return None
        rec["adopted"] = True
        save(rec)
    except OSError:
        return None                     # a state folder this shell cannot write: not registered
    return by_session("claude", sid, home=home) or rec


def adopt_claude_process(pid: int) -> dict | None:
    """Register the Claude session whose process is `pid`, from Claude's own record
    of it (`<home>/sessions/<pid>.json`), for the xsm MCP server: a server's
    parent is the session, and the server has no session id in its environment.
    The same consent and the same record as adopt_self."""
    for home in claude_homes_here():
        native = paths.read_json(os.path.join(home, "sessions", "%s.json" % pid), {}) or {}
        sid = native.get("sessionId")
        if not sid or self_consent(home) or not identity.pid_alive(pid):
            continue
        return _adopt_claude(home, str(sid), pid, native.get("cwd") or os.getcwd(),
                             native.get("messagingSocketPath"))
    return None


def adopt_codex_self() -> dict | None:
    """Register the Codex thread running this command (CODEX_THREAD_ID) when its
    hook has not run yet, as the MCP server already does for a thread that calls
    it. The agent process says where the thread lives when `ps` can run; where it
    cannot (the Codex sandbox) the process table scan of adopt_open_codex is the
    other way. Same consent as both: xsm installed there, hooks trusted."""
    thread = os.environ.get("CODEX_THREAD_ID")
    if not thread:
        return None
    home = os.path.realpath(os.path.expanduser(os.environ.get('CODEX_HOME') or '~/.codex'))
    try:
        pid = identity.ancestor_pid({"codex"})
        if pid:
            found = adopt_codex_thread(thread, pid, [home])
            if found:
                return found
        adopt_open_codex()
    except OSError:
        return None                     # a state folder this shell cannot write: not registered
    return by_session("codex", thread, home=home)


def mcp_beacons() -> list:
    """Running xsm MCP servers, from the beacons they wrote; a beacon whose
    process is gone is removed here."""
    out = []
    for p in glob.glob(paths.path(paths.MCP, "*.json")):
        rec = paths.read_json(p) or {}
        if rec.get("pid") and identity.pid_alive(rec["pid"]):
            out.append(rec)
        else:
            try:
                os.unlink(p)
            except OSError:
                pass
    return out


def beacon_for(codex_pid) -> int | None:
    """The newest xsm MCP server under this Codex process: the one serving
    the thread the TUI has open now."""
    mine = [b for b in mcp_beacons() if b.get("ppid") == int(codex_pid)]
    return max(mine, key=lambda b: b.get("started", 0))["pid"] if mine else None


def fresh_codex_threads() -> list:
    """Threads a Codex TUI has open that its hook has not registered: it has
    an xsm MCP server (so the thread is open) but no record points at that
    server. Codex writes no thread row, rollout or hook call before the first
    prompt; its log database does name the thread within seconds, and that is
    enough to address it (adapters.thread_of_process). A row with a
    session_id can be adopted; one without is shown as waiting.
    Read once per command, not in hooks: it runs `ps` and reads Codex's logs."""
    from . import adapters
    recs = raw_records()
    served = {r.get("mcp_pid") for r in recs if r.get("runtime") == "codex"}
    claude_pids = {r.get("pid") for r in recs if r.get("runtime") == "claude"}
    codex_homes = [h["path"] for h in config.homes() if h.get("runtime") == "codex"]
    out = []
    for b in mcp_beacons():
        ppid = b.get("ppid")
        if not ppid or b["pid"] in served or ppid in claude_pids or not identity.pid_alive(ppid):
            continue
        if not any(r.get("pid") == ppid for r in recs) and identity.comm(ppid) != "codex":
            continue
        thread, home = None, None
        for h in codex_homes:
            thread = probe.bounded(adapters.thread_of_process, h, ppid,
                                   b.get("started") or time.time(), folder=h)
            if thread:
                home = h
                break
        age = int(time.time() - b.get("started", time.time()))
        row = {"runtime": "codex", "home": home or "", "alias": config.alias_of(home) if home
               else "codex", "session_id": thread, "pid": ppid, "mcp_pid": b["pid"],
               "name": "codex-%d" % ppid, "cwd": b.get("cwd"), "registered": False,
               "state": "unknown",
               "ref": identity.ref_of("codex", home, thread) if thread and home else None,
               "fresh": True}
        # The wording is the whole message here: "no prompt yet" was read as
        # "send it a prompt" by a model answering from it (eval, 2026-09-23),
        # which is the one thing that cannot be done.
        row["why"] = ("a Codex window nobody has typed in yet (%dm%02ds)%s" % (
            age // 60, age % 60, "" if thread else
            "; it takes an address once its own user types there or runs /rename, and until "
            "then it cannot be messaged"))
        out.append(row)
    return out


CLAUDE_UNREGISTERED = ("its xsm hook has not run in it (it started before xsm was installed or "
                       "its plugin enabled); it registers itself at its next prompt, or the first "
                       "time that session runs an xsm command or tool: have your user type any "
                       "message in it, or ask it to run `xsm who`")


def unregistered() -> list:
    """Sessions visible in a Claude or Codex home that never ran the hook. Shown
    for diagnosis only — they have no pointer, so they are not addressable until
    the session registers itself."""
    pointers = raw_records()
    known = {(r["runtime"], _home(r.get('home') or ''), str(r.get("session_id"))) for r in pointers}
    known_pids = {(r["runtime"], str(r.get("pid"))) for r in pointers}
    out = []
    declared = config.homes()
    # A Claude home no hook has reported yet (the plugin was enabled after its
    # sessions started, so none of them ran a hook) is in no list, and a session
    # in it was "no such session" to a sender (audit, 2026-10-01). Claude's own
    # sessions/ folder names them.
    seen = {os.path.realpath(h.get("path", "")) for h in declared}
    extra = [{"path": h, "alias": config.alias_of(h), "runtime": "claude"}
             for h in claude_homes_here()
             if h not in seen and os.path.isdir(os.path.join(h, "sessions"))
             and not self_consent(h)]       # only a home xsm is installed in (the plugin)
    for home in declared + extra:
        if home.get("runtime") == "codex":
            from . import install                         # lazy: keeps hook imports small
            trust = install.codex_trust(home["path"])
            trusted = not trust or all(trust.get(k) for k in ("SessionStart", "UserPromptSubmit"))
            for thread_id, name, cwd, rollout, _created, _updated, _pid in _open_codex_threads(home["path"]):
                if ("codex", _home(home['path']), str(thread_id)) in known:
                    continue
                if not trusted:
                    why = "the xsm hooks are not trusted in %s; start codex and choose " \
                          "'Trust all and continue'" % home["path"]
                elif not rollout or not os.path.exists(rollout):
                    why = "no prompt yet; Codex registers a session at its first prompt"
                else:
                    why = "its hook has not run since it started"
                out.append({"runtime": "codex", "home": home["path"], "alias": home.get("alias"),
                            "session_id": thread_id, "name": name or default_codex_name(thread_id),
                            "cwd": cwd, "registered": False, "state": "unknown", "why": why,
                            "ref": identity.ref_of("codex", home["path"], thread_id)})
            continue
        if home.get("runtime") != "claude":
            continue
        for p in glob.glob(os.path.join(home["path"], "sessions", "*.json")):
            data = paths.read_json(p, {}) or {}
            sid, pid = str(data.get("sessionId") or ""), str(data.get("pid") or "")
            if not pid or ("claude", _home(home['path']), sid) in known or ("claude", pid) in known_pids:
                continue
            rec = {"runtime": "claude", "home": home["path"], "alias": home.get("alias"),
                   "session_id": sid, "pid": data.get("pid"), "cwd": data.get("cwd"),
                   "name": data.get("name"), "socket": data.get("messagingSocketPath"),
                   "name_source": data.get("nameSource"),
                   # Claude writes procStart in UTC while `ps lstart` prints local
                   # time, so the two are not comparable; liveness for a session we
                   # did not register rests on pid plus a live socket.
                   "native_start": data.get("procStart"), "registered": False,
                   "why": CLAUDE_UNREGISTERED,
                   "ref": identity.ref_of("claude", home["path"], sid)}
            rec["state"] = identity.state_of(rec)
            out.append(rec)
    out += fresh_codex_threads()
    return out


def mark_ended(runtime: str, session_id: str, reason: str | None,
               home: str | None = None, *, pid=None, lstart=None, protocol_generation=None) -> dict | None:
    """Record a clean exit. The SessionEnd hook calls this, and so does
    stopping a worker (reason `worker-stopped`); a crash never does, which is
    exactly how `ended` and `stale` come apart.

    `home` names the exact copy. A home-less ambiguous goodbye changes neither."""
    with _registration_lock(runtime, session_id):
        rec = _read_pointer(runtime, session_id, home)
        if not _registered_pointer(rec):
            return None
        from . import migration
        if protocol_generation is not None and rec.get('protocol_generation') != protocol_generation:
            return None
        if migration.has_generation_fences(rec):
            if pid is None or rec.get('pid') != pid or lstart is not None and rec.get('lstart') != lstart:
                return None
        rec["ended_at"] = time.time()
        rec["end_reason"] = reason or "unknown"
        _store_pointer(rec)
        return rec


def cheap_records() -> list:
    """Pointers whose process is still alive, without the expensive checks.

    `records()` runs `ps` per session and probes each socket, which is right for
    addressing but far too slow for something drawn on every keystroke. Here a
    dead pid is enough to drop a row; a recycled pid may survive one render.
    """
    out = []
    for rec in raw_records():
        if _registered_pointer(rec) and rec.get("pid") and identity.pid_alive(rec["pid"]):
            out.append(rec)
    return out


def by_session(runtime: str, session_id: str, home: str | None = None) -> dict | None:
    rec = _read_pointer(runtime, session_id, home)
    return _enrich(rec) if rec else None


def explicitly_ended(session: dict | None) -> bool:
    """Read one exact local registration's exit marker, without runtime probes."""
    if not isinstance(session, dict) or session.get("remote") or \
            "home_id" in session or "machine" in session:
        return False
    if any(not isinstance(session.get(k), str) or not session[k]
           for k in ("runtime", "home", "session_id")):
        return False
    rec = _read_pointer(session["runtime"], session["session_id"], session["home"])
    if not _registered_pointer(rec) or not rec.get("ended_at") or \
            not isinstance(rec.get("home"), str) or not rec["home"]:
        return False
    return (all(rec.get(k) == session[k] for k in ("runtime", "session_id")) and
            os.path.realpath(os.path.expanduser(rec["home"])) ==
            os.path.realpath(os.path.expanduser(session["home"])))


def me(session_id: str | None = None, cwd: str | None = None):
    """The record for the session running the command.

    Environment first: two sessions can share a working directory, and only the
    session id (or its inbox socket) tells them apart. cwd is the fallback for
    a shell that inherited neither — never for one that knows its session id,
    where a cwd match would be some other session's identity.
    """
    # Bounded here, not by each caller: a Codex thread with no pointer reaches the
    # process scan from inbox, join, ledger --mine ... (#17). Inside another
    # `quick` this is the same block.
    with probe.quick():
        rec, how = _me(session_id, cwd)
    try:
        from . import telemetry
        telemetry.annotate("xsm.identity.via", how)
    except ImportError:
        pass
    _remember_identity(rec, how)
    return rec


# Which rule found the session -> how sure the identity is (context.py). A rule
# that names the session outright is exact; cwd is a guess between live sessions.
BASIS_FOR_HOW = {"session_id": "session_id", "codex_thread_id": "thread_id",
                 "adopted": "adopted", "socket": "socket", "ancestor": "ancestor",
                 "cwd": "cwd"}

# The context of the caller lookup the last `me()`/`me_context()` in this process
# ran, so a caller that only wants the record can still ask how surely it was
# found (P01 item 2: the CLI widening commands guard on this). None when the
# record was provided directly -- a harness or a test -- and there is no guess
# to guard against.
_last_identity = None


def last_identity():
    """The CallContext of the most recent caller lookup here, or None when the
    record came from somewhere that does not name a rule. Read-only; the lookup
    is not repeated (a second `me()` would open another probe budget, #17)."""
    return _last_identity


def forget_identity() -> None:
    """Drop the remembered lookup. A caller that is about to run `me()` and then
    ask `last_identity()` calls this first, so a value left by an earlier lookup
    in this process is never read as this one's (P01 item 2, the CLI guards)."""
    global _last_identity
    _last_identity = None


def _remember_identity(rec, how):
    global _last_identity
    from . import context
    _last_identity = context.of_record(rec, BASIS_FOR_HOW.get(how, "none"),
                                      evidence=("registry rule: %s" % how,))
    return _last_identity


def me_context(session_id: str | None = None, cwd: str | None = None):
    """(record, CallContext): the caller, and *how* it was identified. The CLI
    path and the MCP path both hand a context onward, so the same meaning
    travels whichever entry point ran (P01 item 1).

    `how` starts with `none:` when nothing matched; that is a context with no
    runtime, marked provisional, rather than another session's identity."""
    from . import context
    with probe.quick():
        rec, how = _me(session_id, cwd)
    basis = BASIS_FOR_HOW.get(how, "none")
    try:
        from . import telemetry
        telemetry.annotate("xsm.identity.via", how)
    except ImportError:
        pass
    ctx = context.of_record(rec, basis, evidence=("registry rule: %s" % how,))
    global _last_identity
    _last_identity = ctx
    return rec, ctx


def _runtime_here(rows: list | None = None) -> str | None:
    """Which runtime's shell this is: "claude", "codex", "ambiguous" for a
    shell carrying both ids that nothing attributes, or None for a shell
    that carries neither runtime's id.

    Each runtime sets its own id in the shells it runs, but leaves the other's
    alone: a Codex started from a shell a Claude session made (a tmux server
    first opened there, say) still carries that Claude's id, and took that
    session for itself (2026-09-27). With both set, the nearer agent process
    decides. Where the walk cannot run, that is not proof of Codex: a Claude
    shell in its own OS sandbox is refused `ps` too (adversarial review,
    2026-09-28), and a Claude started from a Codex shell carries that
    thread's id — so _nested_runtime weighs what else there is."""
    own_session = os.environ.get("CLAUDE_CODE_SESSION_ID")
    thread = os.environ.get("CODEX_THREAD_ID")
    if not (own_session and thread):
        return "claude" if own_session else "codex" if thread else None
    rows = rows if rows is not None else raw_records()
    own = identity.ancestor_pid({"claude", "codex"})
    if not own:
        return _nested_runtime(rows, own_session, thread)
    rec = next((r for r in rows if r.get("pid") == own), None)
    if rec and rec.get("runtime") in ("claude", "codex"):
        return rec["runtime"]
    return "claude" if identity.comm(own) == "claude" else "codex"


def _started(rec: dict | None) -> float | None:
    try:
        return time.mktime(time.strptime(rec["lstart"], "%a %b %d %H:%M:%S %Y"))
    except (TypeError, KeyError, ValueError):
        return None


def _nested_runtime(rows: list, own_session: str, thread: str) -> str:
    """The runtime of a shell carrying both ids when the process walk cannot
    run. One of the two sessions was started from the other's shell, so:
    a session whose process is gone is not the one running this; of two
    live ones the one whose hook saw the other's id is the inner one; else
    the later started is, the one whose shell this
    is (both start times were taken by hooks, outside any sandbox); then
    the sandbox markers each side sets (xsm's for a Claude worker, Codex's
    own); then whichever id has a record. Only when none of that points
    either way is the answer "ambiguous" — no record rather than another
    session's."""
    sock_pid = identity.pid_from_socket(os.environ.get("CLAUDE_CODE_MESSAGING_SOCKET") or "")
    claude_home = _home(claude_home_here())
    codex_home = _home(os.environ.get('CODEX_HOME') or os.path.expanduser('~/.codex'))
    claude = next((r for r in rows if r.get("runtime") == "claude"
        and _home(r.get('home') or '') == claude_home and (
        r.get("pid") == sock_pid if sock_pid else r.get("session_id") == own_session)), None)
    codex = next((r for r in rows if r.get("runtime") == "codex"
                  and r.get("session_id") == thread
                  and _home(r.get('home') or '') == codex_home), None)
    claude_pid = sock_pid or (claude or {}).get("pid")
    if claude_pid and not identity.pid_alive(claude_pid):
        return "codex"
    if codex and not identity.pid_alive(codex.get("pid")):
        return "claude"
    # What each session's own hook saw: the other runtime's id in the
    # environment it was started with means it runs inside that one's shell,
    # so it is the inner session, whose shell this is. Start order said the
    # opposite once the outer Codex resumed and its record's start time
    # became the newer one (review, 2026-09-28).
    claude_inside = (claude or {}).get("inside") == thread
    codex_inside = (codex or {}).get("inside") == own_session
    if claude_inside != codex_inside:
        return "claude" if claude_inside else "codex"
    ours, theirs = _started(claude), _started(codex)
    if ours and theirs and ours != theirs:
        return "claude" if ours > theirs else "codex"
    if os.environ.get("XSM_SANDBOXED"):
        return "claude"
    if os.environ.get("CODEX_SANDBOX"):
        return "codex"
    if bool(claude) != bool(codex):
        return "claude" if claude else "codex"
    return "ambiguous"


def _caller_record(record):
    """A retired process must not borrow a restored instance's pointer."""
    from . import migration
    if not migration.has_generation_fences(record):
        return _enrich(record)
    sock = os.environ.get('CLAUDE_CODE_MESSAGING_SOCKET') if record['runtime'] == 'claude' else None
    pid = identity.pid_from_socket(sock or '') or identity.ancestor_pid({record['runtime']})
    if not pid:
        return None  # A sandbox without generation evidence uses the native MCP binding.
    caller = dict(record, pid=pid, lstart=identity.lstart(pid))
    if sock:
        caller['socket'] = sock
    return _enrich(caller)


def _me(session_id: str | None, cwd: str | None) -> tuple:
    """(record or None, which rule found it) — the rule is what a span of a
    refused command needs, since "cannot tell who is writing" has one cause
    per rule that could have matched and did not.

    The shell's own runtime is settled first, and only that runtime's id is
    looked up. Falling through to the other rules from a shell that knows its
    id handed it some other session's identity: a Codex thread not registered
    yet took whichever live session shared its folder (via=cwd), and a Codex
    carrying an inherited Claude id took that Claude session (adversarial
    review, 2026-09-28) — and `xsm send` then signed as them."""
    rows = raw_records()
    if session_id:
        # A hook names its session outright; that is not an inherited guess.
        matches = []
        for record in rows:
            if record.get('session_id') != session_id:
                continue
            variable = 'CLAUDE_CONFIG_DIR' if record.get('runtime') == 'claude' else 'CODEX_HOME'
            home = os.environ.get(variable)
            if not home or _home(record.get('home') or '') == _home(home):
                matches.append(record)
        rec = matches[0] if len(matches) == 1 else None
        return (_caller_record(rec), "session_id") if rec else (None, "none:unregistered-session")
    from . import foreign_host
    if foreign_host.nearer():
        # A shell another agent CLI runs. What it inherited (a Claude session's id and
        # socket, a Codex thread id) and the folder it stands in all name some other
        # session; signing as that one is what this refuses.
        return None, "none:foreign-host"
    runtime = _runtime_here(rows)
    if runtime == "ambiguous":
        return None, "none:ambiguous-runtime"
    if runtime == "codex":
        # Codex puts its thread id in every shell it runs, and the thread id is
        # what a Codex record is keyed by. Only that key counts: the process
        # walk cannot run in the Codex sandbox, and where it can, a pid match
        # may be an older thread of the same TUI after /new.
        thread = os.environ.get("CODEX_THREAD_ID")
        home = os.environ.get('CODEX_HOME') or os.path.expanduser('~/.codex')
        for rec in rows:
            if (rec.get("runtime") == "codex" and rec.get("session_id") == thread
                    and _home(rec.get('home') or '') == _home(home)):
                return _caller_record(rec), "codex_thread_id"
        # Its hook has not run (a thread started before xsm was trusted, or not
        # prompted yet): where xsm is installed with its hooks trusted, that is
        # consent enough to register it now (user decision, 2026-09-30: prefer
        # connecting over refusing).
        adopted = adopt_codex_self()
        if adopted:
            return adopted, "adopted"
        return None, "none:codex-thread-unregistered"
    own_session = os.environ.get("CLAUDE_CODE_SESSION_ID")
    if runtime == "claude":
        for rec in rows:
            if (rec.get('runtime') == 'claude' and rec.get("session_id") == own_session
                    and _home(rec.get('home') or '') == _home(claude_home_here())):
                return _caller_record(rec), "session_id"
    # /clear and --resume give the same Claude process a new session id before
    # its hook records it, so the rules that name the process still hold.
    same_runtime = (lambda rec: rec.get("runtime") == "claude") if runtime else (lambda rec: True)
    sock = os.environ.get("CLAUDE_CODE_MESSAGING_SOCKET")
    if sock:
        pid = identity.pid_from_socket(sock)
        for rec in rows:
            if rec.get("pid") == pid and same_runtime(rec):
                return _enrich(rec), "socket"
    # The CLI runs as a descendant of the session process, so walking up to the
    # agent gives an exact answer even when two sessions share a directory.
    own = identity.ancestor_pid({"claude", "codex"})
    if own:
        for rec in rows:
            if rec.get("pid") == own and same_runtime(rec):
                return _enrich(rec), "ancestor"
    if runtime == "claude":
        adopted = adopt_self()
        return adopted, "adopted" if adopted else "none:unregistered-session"
    # cwd only for a shell that carries neither id — never for one that knows
    # its session id, where a cwd match would be some other session's identity.
    cwd = os.path.realpath(cwd or os.getcwd())
    candidates = [_enrich(r) for r in rows if r.get("cwd") == cwd]
    live = [r for r in candidates if r.get("state") == "live"]
    if len(live) == 1:
        return live[0], "cwd"
    return None, "none:cwd-%d-live" % len(live)


def unregistered_reason(runtime: str | None = None, thread: str | None = None) -> str:
    """What to tell a session that has no record. A Codex thread is registered
    by its hooks at its next prompt, so right after installing or trusting
    them the thread running the command is not known yet — "no hook record for
    this cwd" read as a broken install (a tester's report, 2026-09-28). The
    runtime is decided as `me` decides it: a Codex that inherited a Claude
    session id was told to install xsm into that Claude's home."""
    from . import foreign_host
    host = foreign_host.nearer()
    if host:
        return ("this shell runs under %s, not under a Claude Code or Codex session, so the xsm command "
                "has no session to speak for here. %s takes part through its own binding: use the xsm "
                "tools that session offers (set up with `xsm protocol install %s --home <profile>`)"
                % (host, host, host))
    runtime = runtime or _runtime_here()
    if runtime == "ambiguous":
        return ("this shell carries both a Claude Code session id (%s) and a Codex thread id (%s) "
                "- one runtime was started from the other's shell - and nothing here tells which "
                "session runs it, so xsm will not sign as either; run it from the session's own "
                "shell, or run `xsm doctor`" % (os.environ.get("CLAUDE_CODE_SESSION_ID"),
                                                os.environ.get("CODEX_THREAD_ID")))
    if runtime == "codex":
        return ("this Codex thread (%s) is not registered yet: xsm's hooks register a thread at "
                "its next prompt, so if they were just installed or trusted, send any message in "
                "this session and try again; if it persists, run `xsm doctor`"
                % (thread or os.environ.get("CODEX_THREAD_ID")))
    why = self_consent(claude_home_here()) if runtime == "claude" else None
    if why:
        return "this session is not registered: %s" % why
    return ("this session is not registered: no hook record for it. If xsm was just installed, "
            "send any message in the session first; otherwise run `xsm doctor`. "
            "A background job without a hook record cannot decide here; use a registered foreground "
            "session rather than assuming another message will register the job")


INBOUND_LADDER = ("accept", "hold", "refuse")


def inbound_setting(home: str, cwd: str | None = None) -> str | None:
    """The receiver's crossSessionInbound: its user settings, tightened by the
    project's.

    Claude decides an explicit setting before it compares permission modes, so
    "accept" is what makes a cross-mode message arrive at all (S1). A project's
    .claude/settings.json or settings.local.json may only tighten it along
    accept < hold < refuse; Claude 2.1.284 held a message from a repository set
    to "hold" while the user settings said "accept", and xsm had forecast it as
    accepted (2026-09-29). A session launched with --settings or
    --setting-sources may still differ, which is why callers treat this as a
    prediction, not a verdict.

    The project's files are in a folder that may not answer (under ~/Documents, on a
    stalled mount): each is read with a deadline, and one that does not answer tightens
    nothing, as one that is not there (2026-10-02, probe.py).
    """
    def read(path):
        value = (paths.read_json(path, {}) or {}).get("crossSessionInbound")
        return value if value in INBOUND_LADDER else None

    def read_project(path):
        return probe.remember(("inbound", path), lambda: probe.bounded(read, path, folder=cwd))
    value = read(os.path.join(home, "settings.json"))
    for name in ("settings.json", "settings.local.json"):
        stricter = read_project(os.path.join(cwd, ".claude", name)) if cwd else None
        if stricter and (value is None or
                         INBOUND_LADDER.index(stricter) > INBOUND_LADDER.index(value)):
            value = stricter
    return value


def mode_class(record: dict) -> str | None:
    """bypass | prompting | None(unknown). Claude compares classes, not modes."""
    mode = record.get("permission_mode")
    if not mode:
        return None
    return "bypass" if mode in ("bypassPermissions", "bypass") else "prompting"


def _capability_endpoint(record):
    """Current exact native generation, never a cwd/neighbor/anonymous claim."""
    if not _registered_pointer(record) or record.get("certainty") == "provisional" \
            or record.get("identity_certainty") == "provisional" \
            or record.get("basis") in ("cwd", "neighbor", "none") \
            or record.get("identity_basis") in ("cwd", "neighbor", "none"):
        return None
    if any(not isinstance(record.get(k), str) or not record[k] for k in ("runtime", "home", "session_id", "lstart")):
        return None
    current = _read_pointer(record["runtime"], record["session_id"], record["home"])
    if not _registered_pointer(current) or current.get("ended_at"):
        return None
    fields = ("runtime", "session_id", "pid", "lstart")
    if any(current.get(k) != record.get(k) for k in fields) \
            or os.path.realpath(current.get("home") or "") != os.path.realpath(record["home"]) \
            or record.get("native_session_id") not in (None, record["session_id"]):
        return None
    pid = current.get("pid")
    if not identity.pid_alive(pid) or identity.lstart(pid) != current["lstart"]:
        return None
    return {"runtime": current["runtime"], "home": os.path.realpath(current["home"]),
            "session_id": current["session_id"], "pid": pid, "lstart": current["lstart"]}


def _capability_path(endpoint):
    import hashlib
    key = hashlib.sha256(json.dumps(endpoint, sort_keys=True).encode()).hexdigest()
    return paths.path("capability-observations", key + ".json")


def note_capabilities(me, capabilities, *, reader_pid):
    """MCP sure-context adapter only: bind to exact native generation and reader.

    Failure only disables files, never an unrelated messaging call. Peer data
    cannot supply this observation; the MCP adapter supplies its actual pid.
    """
    try:
        endpoint = _capability_endpoint(me)
        files = capabilities.get("files") if isinstance(capabilities, dict) else None
        if endpoint is None or not isinstance(files, dict) or files.get("status") != "observed" \
                or type(files.get("version")) is not int or files["version"] != 1 \
                or type(reader_pid) is not int or reader_pid <= 0 or not identity.pid_alive(reader_pid):
            return False
        start = identity.lstart(reader_pid)
        if not start:
            return False
        observation = {"endpoint": endpoint, "reader_pid": reader_pid, "reader_lstart": start,
                       "observed_at": time.time(), "files": {"status": "observed", "version": 1,
                                                               "source": "mcp-reader"}}
        paths.write_json(_capability_path(endpoint), observation)
        return True
    except (OSError, ValueError, TypeError):
        return False


def file_capability(target):
    """Observed only while the same native generation AND reader are alive."""
    unknown = {"status": "unknown", "version": None, "source": "registry:reader-observation"}
    try:
        endpoint = _capability_endpoint(target)
        if endpoint is None:
            return dict(unknown, reason="native identity/generation unverified")
        value = paths.read_json(_capability_path(endpoint))
        if not isinstance(value, dict) or value.get("endpoint") != endpoint:
            return dict(unknown, reason="no current reader observation")
        pid, start = value.get("reader_pid"), value.get("reader_lstart")
        if type(pid) is not int or not start or not identity.pid_alive(pid) or identity.lstart(pid) != start:
            return dict(unknown, reason="reader absent or generation changed")
        if value.get("files") != {"status": "observed", "version": 1, "source": "mcp-reader"}:
            return dict(unknown, reason="malformed observation")
        return dict(value["files"], observed_at=value.get("observed_at"), reader_pid=pid)
    except (OSError, ValueError, TypeError):
        return dict(unknown, reason="capability observation unavailable")
