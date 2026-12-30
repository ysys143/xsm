"""Command surface. Every command is a one-shot process: nothing stays running.

Exit codes are part of the contract, so a caller can branch without parsing
prose: 0 ok (including verified queue acceptance), 2 refused, 3 uncertain,
4 usage or configuration error.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import shlex
import sys
import time

from . import config, consent, envelope, handoff, housekeeping, identity, inbox, install, ledger, paths, \
    policy, probe, receive, registry, resolve, send, workers

from .instructions import HANDSHAKE_TEXT
from .provenance import readable as _readable_json
from .provenance import display_text as _display_text, display_body as _display_body

OK, REFUSED, UNCONFIRMED, USAGE = 0, 2, 3, 4


def _here(args, me=None) -> str:
    """The folder a command speaks for: --dir, else the session running it
    (its own cwd, which the shell may have left), else this shell. A command
    that changes or writes on a folder's behalf takes --dir only from a person:
    otherwise one agent could speak for another project (ADR-0009)."""
    if getattr(args, "dir", None):
        if args.command in ("join", "leave", "link") and not workers.human_terminal():
            raise SystemExit("refused: --dir speaks for another folder; only a person at a "
                             "terminal may use it with %s" % args.command)
        return os.path.realpath(os.path.expanduser(args.dir))
    me = me if me is not None else registry.me()
    return (me and me.get("cwd")) or os.getcwd()


def _in_this_project(row: dict, here: str, me: dict | None) -> bool:
    """Whether a session could be talked to from this folder: the same default
    project, or a named project this folder has joined."""
    probe = dict(me) if me else {}
    probe["cwd"] = here
    return bool(config.scope_for(probe, row)[0])


def _width(text: str) -> int:
    """Terminal columns: wide characters (Korean names, say) take two."""
    import unicodedata
    return sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in text)


def _matches_row(args, row: dict, here: str, me) -> bool:
    """Apply the requested scope to a pointer before probing its runtime."""
    if getattr(args, "runtime", None):
        if row.get("runtime") != args.runtime:
            return False
    if getattr(args, "home", None):
        if args.home not in (row.get("alias"), row.get("home")):
            return False
    if getattr(args, "local_list", False):
        from . import directory
        if directory.excluded(row.get("cwd"), args.exclusions):
            return False
        return True
    return bool(getattr(args, "all", False) or
                (me and row.get("ref") == me.get("ref")) or _in_this_project(row, here, me))


def _provably_gone(row: dict, me) -> bool:
    """Whether a pointer's process is certainly not running, by kill(2) alone. The
    default listing hides stopped sessions, so asking git for the folder of each of
    the hundreds a machine accumulates only to hide them took seconds (#17). Not
    for a pointer with no pid, nor a Codex thread hosted by the home's daemon: its
    pid is the daemon's, replaced when the daemon updates while the thread stays
    loaded, so the daemon decides (identity._state_of). Nor for the caller's own."""
    pid = row.get("pid")
    if not pid or (me and row.get("ref") == me.get("ref")):
        return False
    if row.get("runtime") == "codex" and row.get("app_server"):
        return False
    return not identity.pid_alive(pid)


def _rows(args, me=None) -> list:
    here = _here(args, me)
    rows = [registry._enrich(r) for r in registry.raw_records()
            if (getattr(args, "all", False) or not _provably_gone(r, me))
            and _matches_row(args, r, here, me)]
    if getattr(args, "all", False):
        rows += [r for r in registry.unregistered() if _matches_row(args, r, here, me)]
    if not getattr(args, "all", False):
        # A thread a Codex TUI just opened is what a caller is usually
        # looking for when a name resolves to nothing; -a already has it.
        rows += [r for r in registry.fresh_codex_threads() if not r.get("session_id")
                 and _matches_row(args, r, here, me)]
        rows = [r for r in rows if r.get("state") not in ("stale", "ended")]
    return rows


def cmd_list_clear(args, me) -> int:
    """Forget stopped sessions now instead of after the retention window.
    Live ones and ones whose state cannot be confirmed stay; a cleared session
    that is resumed registers again under the same ref."""
    here = _here(args, me)
    selected = [registry._enrich(r) for r in registry.raw_records()
                if _matches_row(args, r, here, me)]
    rows = [r for r in selected if r.get("state") in ("ended", "stale")]
    for r in rows:
        try:
            filename = registry._existing_path(r["runtime"], r["session_id"], r.get('home'))
            if filename:
                os.unlink(filename)
        except OSError:
            pass
    if not rows:
        print("nothing to clear%s" % ("" if args.all else " in this project; -a clears every "
                                                          "project"))
        return OK
    print("cleared %d stopped session(s): %s" % (len(rows), ", ".join(
        "%s@%s [%s] %s" % (r.get("name"), r.get("alias"), r.get("ref"), r.get("state"))
        for r in rows)))
    return OK


def _compact_groups(rows: list, me: dict | None, here: str) -> list:
    home = os.path.expanduser("~")
    here = os.path.realpath(here)

    def label(cwd: str) -> str:
        real = os.path.realpath(cwd) if cwd else ""
        if real == here:
            return "%s (here)" % cwd.replace(home, "~", 1)
        if real.startswith(here + os.sep):
            return "./" + os.path.relpath(real, here)
        return (cwd or "?").replace(home, "~", 1)

    lines = []
    for folder, members in _folder_groups(rows, me, here, label):
        lines.append(_display_text(folder))
        for r, flags in members:
            lines.append(" %s@%s [%s]%s" % (_display_text(r.get("name")), _display_text(r.get("alias")), _display_text(r.get("ref") or "-"),
                                            (" (" + ", ".join(_display_text(f) for f in flags) + ")") if flags else ""))
    return lines


def _table(rows: list, me: dict | None, here: str) -> list:
    """The same list as a Markdown table, for a TUI to draw: Claude Code and
    Codex both render tables with borders and aligned columns, so the model
    passes it through as it is instead of copying it into a code block."""
    home = os.path.expanduser("~")
    here = os.path.realpath(here)

    def label(cwd: str) -> str:
        real = os.path.realpath(cwd) if cwd else ""
        if real == here:
            return "here"
        if real.startswith(here + os.sep):
            return "./" + os.path.relpath(real, here)
        return (cwd or "?").replace(home, "~", 1)

    def cell(text: str) -> str:
        return _display_text(text or "").replace("|", "\\|")

    lines = ["| folder | session | runtime | ref | note |", "|---|---|---|---|---|"]
    for folder, members in _folder_groups(rows, me, here, label):
        for i, (r, flags) in enumerate(members):
            lines.append("| %s | %s | %s | `%s` | %s |" % (
                cell(folder) if i == 0 else "", cell(r.get("name") or ""),
                cell(r.get("alias") or ""), cell(r.get("ref") or "-"), cell(", ".join(flags))))
    return lines


def _folder_groups(rows: list, me: dict | None, here: str, label) -> list:
    """[(folder label, [(row, flags)])], this folder first, then folders under
    it, then the rest; within a folder, this session first."""
    groups: dict = {}
    for r in rows:
        groups.setdefault(r.get("cwd") or "", []).append(r)
    order = sorted(groups, key=lambda c: (os.path.realpath(c) != here if c else True,
                                          not (c and os.path.realpath(c).startswith(here)), c))
    out = []
    for cwd in order:
        members = []
        mine = sorted(groups[cwd], key=lambda r: not (me and r.get("ref") == me.get("ref")))
        for r in mine:
            flags = [f for f in (
                "you" if me and r.get("ref") == me.get("ref") else "",
                "" if r.get("registered") or r.get("fresh") else "unregistered",
                "out-of-scope" if me and not r.get("scope") and r.get("scope_reason") != "self" else "",
                "would-be-held" if r.get("native") == "hold" else "",
                "interrupted (Esc)" if r.get("interrupted") else "",
                r.get("state") if r.get("state") != "live" and not r.get("fresh") else "") if f]
            if r.get("why"):
                flags.append(r["why"])
            members.append((r, flags))
        out.append((label(cwd), members))
    return out


def cmd_list(args) -> int:
    """A listing is what a person waits on, so no session's folder may hold it up: a
    probe that does not answer in a second is unknown, and each folder is asked about
    once (probe.quick; a stalled folder under ~/Documents froze it, 2026-10-02)."""
    with probe.quick():
        code = _cmd_list(args)
    missed = probe.unanswered()
    if missed:
        print("xsm: %s did not answer in time, so this list may be incomplete; `xsm doctor` "
              "shows more" % _missed_text(missed), file=sys.stderr)
    return code


def _missed_text(missed: dict) -> str:
    """Which kinds of probe did not answer, and how many of each."""
    return ", ".join("%s x%d" % (kind, missed[kind]) for kind in sorted(missed))


def _cmd_list(args) -> int:
    me = registry.me()
    if getattr(args, "action", None) == "clear":
        return cmd_list_clear(args, me)
    here = _here(args, me)
    cfg = config.load()
    args.local_list = not getattr(args, "dir", None) and config.policy("local_messaging", cfg=cfg)
    args.exclusions = cfg.get("directory_excluded_paths", [])
    registry.adopt_open_codex(accept=lambda row: _matches_row(args, row, here, me))
    rows = _rows(args, me)
    for row in rows:
        row["inbound"] = registry.inbound_setting(row.get("home", ""), row.get("cwd")) if \
            row.get("runtime") == "claude" else None
        row["native"] = send.native_forecast(me, row)[0] if me and row.get("ref") != me.get("ref") \
            else "n/a"
        scope, reason = (None, "self") if me and row.get("ref") == me.get("ref") \
            else config.message_scope(me, row) if me else (None, "no registered session here")
        row["scope"] = scope
        row["scope_reason"] = reason
        row["addressable"] = bool(row.get("registered") and row.get("state") == "live" and
                                  (scope or reason == "self"))
        # Informational: a queued message waits in such a thread unless the
        # daemon starts it (ADR-0002 appendix, 2026-09-28).
        row["interrupted"] = bool(row.get("runtime") == "codex" and row.get("state") == "live"
                                  and probe.bounded(registry.codex_interrupted,
                                                    row.get("home") or "",
                                                    str(row.get("session_id") or ""),
                                                    folder=row.get("home") or "", default=False))
    if args.json:
        print(_readable_json(rows))
        return OK
    if not rows:
        if args.local_list and not args.all:
            print("no live local sessions; xsm list -a includes stopped sessions")
        elif args.all:
            print("no sessions registered. Install the hooks first: xsm install --help")
        else:
            others = len(registry.raw_records())
            print("no live sessions in this project (%s)%s" % (
                config.default_project(_here(args, me))[0],
                "; xsm list -a shows registered sessions elsewhere" if others else ""))
        return OK
    if getattr(args, "table", False):
        print("\n".join(_table(rows, me, _here(args, me))))
        return OK
    if args.compact:
        # For a model to copy back verbatim: no alignment padding (every space
        # is a token), and only the flags that change whether a message would
        # arrive. Grouped by folder: a path on every line was most of the
        # output and wrapped each entry onto two or three lines in a narrow
        # Codex pane (2026-09-22). This folder first, a folder under it as ./….
        print("\n".join(_compact_groups(rows, me, _here(args, me))))
        return OK
    if not me:
        # Run from a plain terminal there is no "us" to be in scope with, and
        # saying "out-of-scope" about every row would read as a verdict.
        print("(this terminal is not a registered session, so scope is not shown)")
    width = max(_width("%s@%s" % (r.get("name"), r.get("alias"))) for r in rows)
    for r in rows:
        addr = "%s@%s" % (r.get("name"), r.get("alias"))
        flags = [] if r.get("registered") else ["unregistered"]
        if me and not r.get("scope") and r.get("scope_reason") != "self":
            flags.append("out-of-scope")
        if me and r.get("ref") == me.get("ref"):
            flags.append("you")
        if r.get("native") == "hold":
            flags.append("would be held")
        print("%s  [%s]  %-6s %-7s %-9s %s%s" % (
            addr + " " * (width - _width(addr)), r.get("ref"), r.get("runtime"), r.get("state"),
            r.get("permission_mode") or "mode?", r.get("cwd") or "",
            ("  (" + ", ".join(flags) + ")") if flags else ""))
    return OK


def _md(text) -> str:
    """One Markdown table cell: pipes escaped, newlines folded."""
    return str("" if text is None else text).replace("|", "\\|").replace("\n", " ")


def _short(text, width: int = 20) -> str:
    """Narrow cells keep a table a table: past the pane's width Codex draws
    each row as a stacked card, and ten messages became fifty lines."""
    text = str(text or "").replace("\n", " ")
    return text if len(text) <= width else text[:width - 1] + "…"


def _md_table(headers: list, rows: list) -> list:
    """A Markdown table for a session's TUI to draw (Claude Code and Codex
    both render them). The display commands pass it through bare."""
    return (["| %s |" % " | ".join(headers), "|%s|" % "|".join("---" for _ in headers)] +
            ["| %s |" % " | ".join(_md(c) for c in row) for row in rows])


def cmd_who(args) -> int:
    # me() adopts this session itself when needed. A registered session must
    # not wait for every other Codex window to be discovered (issue #17).
    me = registry.me()
    if not me:
        print(registry.unregistered_reason(), file=sys.stderr)
        return REFUSED
    from . import migration, identity
    if migration.retirement(me) or me.get('retired'):
        owner = migration.current_owner(me)
        me = dict(me, retired=True, current_owner=identity.address(owner) if owner else None)
    extra = getattr(args, 'command', '') == 'whoami'
    if extra:
        from . import delegation
        me = dict(me, projects=sorted(config.joined_projects(me)))
        owner = delegation.parent(me)
        if owner:
            me['coordinator'] = {'ref': owner.get('ref'), 'name': owner.get('name'), 'state': owner.get('state')}
    if args.json:
        print(_readable_json(me))
        return OK
    if getattr(args, "table", False):
        auto = me.get("name_source") and me["name_source"] != "user"
        rows = [("name", me["name"] + (" (%s: can change)" % me["name_source"] if auto else "")),
                ("address", "`%s@%s`, or stable: `ref:%s`" % (me["name"], me["alias"], me["ref"])),
                ("runtime", "%s, home %s" % (me["runtime"], _home_tilde(me.get("home") or ""))),
                ("folder", _home_tilde(me.get("cwd") or ""))]
        if me.get('retired'):
            rows.insert(0, ('state', 'retired; current owner: ' + (me['current_owner'] or 'transfer incomplete')))
        if extra:
            rows.append(('projects', ', '.join(me['projects']) or '(none)'))
            if me.get('coordinator'):
                rows.append(('coordinator', 'ref:' + me['coordinator']['ref']))
        print("\n".join(_md_table(["this session", ""], rows)))
        return OK
    print("%s@%s [%s] %s %s" % tuple(_display_text(v) for v in (me["name"], me["alias"], me["ref"],
                                me["runtime"], me.get("cwd") or "")))
    if me.get('retired'):
        print('retired; current owner: ' + (me['current_owner'] or 'transfer incomplete'))
    if extra:
        print('projects: ' + (', '.join(me['projects']) or '(none)'))
        if me.get('coordinator'):
            print('coordinator: ref:' + me['coordinator']['ref'])
    if me.get("name_source") and me["name_source"] != "user":
        print("this name was %s, not chosen by your user; it can change. "
              "The stable address is ref:%s" % (me["name_source"], me["ref"]))
    return OK


def _home_tilde(path: str) -> str:
    home = os.path.expanduser("~")
    return path.replace(home, "~", 1) if path.startswith(home) else path


def _print_members(scope: dict, root: str) -> None:
    for m in scope.get("members", []):
        mine = os.path.realpath(m.get("root", "")) == root
        print("  %s%s" % (_home_tilde(m.get("root", "")), "  (this project)" if mine else ""))


# The reply of the person that let the last _person_or_refuse through, if
# that is what did; recorded as `by` on what it changed.
_verdict: str | None = None


def _unsure_ctx(ctx, what: str) -> str | None:
    """Why `ctx` may not `what` because the caller is only a guess, or None when
    it may.

    The CLI and the MCP server must guard the same things the same way (P01
    item 2): a shell that carries no session id and matched one live record by
    folder is a guess, and a guess must not widen a permission. A person at this
    terminal is not a guessed session, so their own command is never refused; a
    context that names no rule (a harness-provided record) is left alone too, and
    the command's own checks decide.
    """
    from . import context, workers
    if ctx is None or ctx.sure or ctx.basis == context.BASIS_NONE \
            or workers.human_terminal():
        # `none` means no record matched at all: that is the unregistered case,
        # which has its own refusal and message. Only a *guess* at which session
        # is asking is stopped here.
        return None
    return context.require_sure(ctx, what)


def _unsure_caller(what: str, *, allow_retired=False):
    """(record, why): the caller and, when its identity is only a guess, why it
    may not `what`. The lookup runs here so the caller can hand the record on
    (`_here(args, me=record)`) instead of asking again: a second `me()` would
    open another probe budget for the same question (#17).

    The record is None when nothing matched at all (the unregistered case), and
    `why` is None then too -- that refusal has its own message."""
    from . import probe, registry
    with probe.quick():
        registry.forget_identity()
        me = registry.me()
        ctx = registry.last_identity()
    from . import migration
    return me, _unsure_ctx(ctx, what) or (None if allow_retired else migration.active_error(me))


def _by() -> str:
    """Who decided: the person's own reply when one was given, else the user."""
    return consent.by(_verdict)


def _person_or_refuse(what: str, mcp_tool: str, typed: tuple | None = None,
                      ask: tuple | None = None, binding: dict | None = None) -> str | None:
    """Changing who may talk to whom is the user's decision (ADR-0009). A
    person at this terminal decides; so does the command the person typed
    into the session running this (`typed` = (verb, target[, here]), see
    consent.py), and so does their reply when the agent asked them.

    Asking is the agent's job and the typing too (user decision, 2026-10-01:
    never send the person off to type a command). Without consent the request
    is recorded and the agent is told to ask in plain words. The person's
    latest message in that session is kept as the verdict, and running the
    same command again shows the agent that reply without acting on it (a
    question or a no is not a yes); the run after that goes ahead, once.
    `ask` = (verb, target) does the same for the decisions nobody types as an
    /xsm command (approve, unblock, …)."""
    global _verdict
    _verdict = None
    if workers.human_terminal():
        return None
    me = registry.me()
    if typed and consent.take(me, *typed):
        return None
    if typed and binding is None and consent.codex_user_shell(me):
        # The person ran this very command in their Codex session's shell box: no hook saw
        # it, and the environment is the only witness (#28). Only the commands whose words
        # are the decision (join, leave, link, reach), not the asks that name an id or a
        # plan the person has not seen (approve, unblock, handover, held deliver, ...). The
        # records say how it was known: by() carries the mark to what they write.
        consent.used_via = consent.USER_SHELL
        paths.append_jsonl("decisions.jsonl", {"event": "consent", "verb": typed[0], "target": typed[1],
                                               "by": (me or {}).get("name"), "via": consent.USER_SHELL})
        return None
    key = typed or ask
    if not key:
        return ("%s is your user's decision: ask them %s, then run this again"
                % (what, consent.how((me or {}).get("runtime"))))
    verdict, go, kept = (consent.take_or_request(me, *key, binding=binding) if binding is not None
                         else consent.take_or_request(me, *key))
    if verdict is not None and not go:
        return consent.shown_refusal(verdict, what, kept)
    if verdict is not None:
        _verdict = verdict
        print(consent.approved(key[0], key[1], verdict, kept, (me or {}).get("name")))
        return None
    if not kept:
        return consent.cannot_keep(what, mcp_tool, me)
    tool = " (The %s MCP tool asks with a form instead.)" % mcp_tool \
        if mcp_tool and mcp_tool != "no" else ""
    return consent.asks(what, tool, (me or {}).get("runtime"))


def cmd_join(args) -> int:
    from . import scope_service
    try:
        config.check_join(args.project)         # before the typed consent is used up
    except ValueError as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return USAGE
    if not getattr(args, "leave", False):
        # Joining widens who may talk; leaving narrows, and anyone may narrow.
        me, why = _unsure_caller("join a project")
        if why:
            print("refused: %s" % why, file=sys.stderr)
            return REFUSED
    else:
        me = None
    # refuses an agent's --dir, before the reply is used; the guard's own lookup
    # is reused, so one join asks the process table once (#17).
    here = _here(args, me=me)
    try:
        plan = scope_service.prepare_membership(args.project, here)
    except ValueError as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return USAGE
    if me and not getattr(args, 'dir', None):
        routed = scope_service.route_membership(plan, me)
        if routed['status'] == 'already-joined':
            print('already in project %s: %s' % (args.project, _home_tilde(plan.root)))
            return OK
        if routed['status'] == 'parent-pending':
            print(routed['text'])
            return UNCONFIRMED
    why = _person_or_refuse("joining a project", "xsm_join", ("join", args.project))
    if why:
        print("refused: %s" % why, file=sys.stderr)
        return REFUSED
    try:
        result = scope_service.apply_membership(plan)
        scope, added = result["scope"], result["added"]
    except ValueError as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return USAGE
    root = result["root"]
    print("%s project %s: %s" % ("joined" if added else "already in", args.project,
                                 _home_tilde(root)))
    print("this folder is in: %s" % ", ".join(_memberships(here)))
    print("members:")
    _print_members(scope, root)
    others = [m for m in scope["members"] if os.path.realpath(m["root"]) != root]
    if not others:
        print("no other project has joined %s yet. A session there asks its user and runs: "
              "xsm join %s" % (args.project, args.project))
        return OK
    reachable = [r for r in registry.records()
                 if r.get("state") == "live" and config.project_root(r.get("cwd") or "/") != root
                 and config.scope_for({"cwd": here}, r)[0] == args.project]
    if reachable:
        print("sessions in the other projects you can now reach:")
        for r in reachable:
            print("  %s@%s [%s] %s" % (r.get("name"), r.get("alias"), r.get("ref"),
                                       _home_tilde(r.get("cwd") or "")))
    return OK


def cmd_leave(args) -> int:
    from . import scope_service
    me, why = _unsure_caller('leave a project')
    if why:
        print('refused: %s' % why, file=sys.stderr)
        return REFUSED
    here = _here(args, me=me)
    plan = scope_service.prepare_membership(args.project, here, leaving=True)
    if me and not getattr(args, 'dir', None):
        routed = scope_service.route_membership(plan, me)
        if routed['status'] == 'parent-pending':
            print(routed['text'])
            return UNCONFIRMED
    why = _person_or_refuse("leaving a project", "xsm_join (with leave)", ("leave", args.project))
    if why:
        print("refused: %s" % why, file=sys.stderr)
        return REFUSED
    try:
        result = scope_service.apply_membership(plan)
    except ValueError as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return USAGE
    if result["changed"]:
        print("left project %s: %s" % (args.project, _home_tilde(result["root"])))
        return OK
    print("this project is not in %s" % args.project, file=sys.stderr)
    return REFUSED


def _memberships(here: str) -> list:
    """Every project a session started in `here` belongs to: the default one
    first, then the named ones its folder has joined."""
    default, _ = config.default_project(here)
    root = config.project_root(here)
    named = [s.get("id") for s in config.projects()
             if any(os.path.realpath(m.get("root", "")) == root for m in s.get("members", []))]
    return ["%s (default)" % default] + named


def cmd_reach(args) -> int:
    """Let one running session talk with the sessions of one other folder."""
    from . import probe, scope_service
    registry.forget_identity()
    if args.session:
        found = resolve.resolve(args.session)
        me = found.record if found.ok else None
        if me is None:
            print("refused: %s" % (found.reason or "no such session: %s" % args.session),
                  file=sys.stderr)
            return REFUSED
    else:
        with probe.quick():
            me = registry.me()
    if not args.folder and not args.drop:
        rows = config.reaches()
        if not rows:
            print("no reaches")
        for r in rows:
            print("ref:%s -> %s" % (r.get("ref"), _home_tilde(r.get("root", ""))))
        return OK
    if not me or not me.get("ref"):
        print("refused: which session? name it with --session ref:xxxxxx", file=sys.stderr)
        return USAGE
    # A relative folder is the session's, as consent.take reads it: resolved
    # once, so the consent check and the reach name the same folder. The raw
    # string went to add_reach and was read against the shell's cwd, so after
    # a `cd` another folder was allowed (review, 2026-09-28).
    folder = os.path.join(me.get("cwd") or os.getcwd(), os.path.expanduser(args.folder)) \
        if args.folder else None
    if args.drop:
        n = scope_service.drop_reach(me, folder)
        print("dropped %d reach(es) of ref:%s" % (n, me["ref"]))
        return OK
    # A reach widens who may talk to whom, so the shell that asks must know
    # which session it is: a guess is refused, as the MCP tool refuses one (P01
    # item 2). A named --session is that session's own ref, not a guess.
    if not args.session:
        why = _unsure_ctx(registry.last_identity(), "let a session reach another folder")
        if why:
            print("refused: %s" % why, file=sys.stderr)
            return REFUSED
    try:
        plan = scope_service.prepare_reach(me, folder)
    except ValueError as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return USAGE
    # The typed command is consent only for the session that typed it.
    caller = registry.me()
    typed = ("reach", folder) if caller and caller.get("ref") == me.get("ref") else None
    why = _person_or_refuse("letting a session reach another folder", "xsm_reach", typed)
    if why:
        print("refused: %s" % why, file=sys.stderr)
        return REFUSED
    try:
        result = scope_service.apply_reach(plan, _by())
        entry, added = result["entry"], result["added"]
    except ValueError as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return USAGE
    print("%s: %s@%s [%s] can talk with the sessions in %s while it runs" % (
        "allowed" if added else "already allowed", me.get("name"), me.get("alias"), me["ref"],
        _home_tilde(entry["root"])))
    return OK


def _links_here(root: str) -> list:
    """The folders linked with this project folder, each as its label: a link
    of a folder above this one covers it too, and says so."""
    return [_home_tilde(other) + ("" if mine == root else " (via %s)" % _home_tilde(mine))
            for mine, other in config.links_covering(root)]


def cmd_link(args) -> int:
    """Link this project folder with another one, both ways, until unlinked."""
    from . import scope_service
    registry.forget_identity()
    here = _here(args)
    root = config.project_root(here)
    if not args.folder:
        rows = config.links()
        if not rows:
            print("no links. To link another folder, ask your user and run: xsm link <folder>")
        for ln in rows:
            ends = (os.path.realpath(ln.get("a") or ""), os.path.realpath(ln.get("b") or ""))
            via = any(root.startswith(e.rstrip("/") + "/") for e in ends)
            print("%s <-> %s%s" % (_home_tilde(ln.get("a", "")), _home_tilde(ln.get("b", "")),
                                   "  (this folder)" if root in ends else
                                   "  (covers this folder)" if via else ""))
        return OK
    other = config.project_root(os.path.join(here, os.path.expanduser(args.folder)))
    if args.command == "unlink":
        # Narrowing: anyone may.
        if scope_service.drop_link(here, other):
            print("unlinked: %s and %s" % (_home_tilde(root), _home_tilde(other)))
            return OK
        # The link that applies may be a folder above this one's (review,
        # 2026-09-28): name it and the command that removes it, and leave it.
        above = [m for m, o in config.links_covering(root) if m != root and o == other]
        if above:
            print("no link of %s itself; it is linked with %s through %s. Remove that link "
                  "with: xsm unlink %s --dir %s" % (
                      _home_tilde(root), _home_tilde(other), _home_tilde(above[0]),
                      shlex.quote(other), shlex.quote(above[0])), file=sys.stderr)
            return REFUSED
        print("no link between %s and %s" % (_home_tilde(root), args.folder), file=sys.stderr)
        return REFUSED
    try:
        plan = scope_service.prepare_link(here, os.path.join(here, os.path.expanduser(args.folder)))
    except ValueError as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return USAGE
    # A link widens who may talk to whom, so the shell that asks must know which
    # session it is; a guess is refused, as the MCP tool refuses one (P01 item 2).
    why = _unsure_ctx(registry.last_identity(), "link two folders")
    if why:
        print("refused: %s" % why, file=sys.stderr)
        return REFUSED
    why = _person_or_refuse("linking two folders", "xsm_link", ("link", other, here))
    if why:
        print("refused: %s" % why, file=sys.stderr)
        return REFUSED
    try:
        result = scope_service.apply_link(plan, _by())
        entry, added = result["entry"], result["added"]
    except ValueError as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return USAGE
    there = entry["b"] if os.path.realpath(entry["a"]) == root else entry["a"]
    print("%s: the sessions in %s and in %s can talk, both ways, until `xsm unlink %s`" % (
        "linked" if added else "already linked", _home_tilde(root), _home_tilde(there),
        _home_tilde(there)))
    return OK


def cmd_block(args) -> int:
    ref = config.bare_ref(args.ref)     # the deny list holds bare refs, as `list` shows them
    if not ref or len(ref.split()) != 1:        # before anyone is asked, or anything is stored
        print("usage: xsm %s <ref> (the [ref] `xsm list` shows, e.g. a1b2c3)" % args.command,
              file=sys.stderr)
        return USAGE
    if args.command == "unblock":
        why = _person_or_refuse("lifting the block on session %s" % ref, "no",
                                ask=("unblock", ref))
        if why:
            print("refused: %s" % why, file=sys.stderr)
            return REFUSED
        changed = config.unblock(ref)
    else:
        changed = config.block(ref)
    print("%s %s" % (args.command + "ed" if changed else "no change for", ref))
    return OK


def cmd_frameworks(args) -> int:
    """Whether xsm starts workers inside Orca or herdr. By default it does not
    (the framework owns them); your user can lift that per framework: the agent
    asks them and runs `xsm frameworks ignore <name>`."""
    if args.action in ("ignore", "respect"):
        if not args.name:
            print("usage: xsm frameworks %s orca|herdr|all" % args.action, file=sys.stderr)
            return USAGE
        if args.action == "ignore":
            if args.name not in config.FRAMEWORK_NAMES + ("all",):   # before anyone is asked
                print("unknown framework %r: one of %s, or all" % (
                    args.name, ", ".join(config.FRAMEWORK_NAMES)), file=sys.stderr)
                return USAGE
            why = _person_or_refuse("letting xsm start workers inside %s" % args.name, "no",
                                    ask=("frameworks-ignore", args.name))
            if why:
                print("refused: %s" % why, file=sys.stderr)
                return REFUSED
        try:
            changed = config.set_framework_ignored(args.name, args.action == "ignore")
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return USAGE
        print("%s: %s" % (args.name, "no change" if not changed else
                          "xsm starts workers inside it" if args.action == "ignore" else
                          "xsm leaves its workers to it"))
        return OK
    ignored = config.ignored_frameworks()
    here = workers.framework_host()
    for name in config.FRAMEWORK_NAMES:
        off = name in ignored or "all" in ignored
        print("%-6s %s%s" % (name, "ignored: xsm starts workers inside it" if off else
                             "respected: xsm starts no workers inside it",
                             "  (this terminal)" if here == name else ""))
    return OK


def cmd_projects(args) -> int:
    here = _here(args)
    root = config.project_root(here)
    if getattr(args, "table", False):
        table = [("**this folder**", _home_tilde(root), ", ".join(_memberships(here)))]
        for scope in config.projects():
            for i, m in enumerate(scope.get("members", [])):
                mine = os.path.realpath(m.get("root", "")) == root
                table.append((scope.get("id") if i == 0 else "",
                              _home_tilde(m.get("root", "")) + (" (this folder)" if mine else ""),
                              ""))
        for other in _links_here(root):
            table.append(("linked", other, ""))
        print("\n".join(_md_table(["project", "folder", "member of"], table)))
        if not config.projects() and not _links_here(root):
            print("\nNo links or named projects yet. To connect another folder, ask your user "
                  "and run `xsm link <folder>`.")
        return OK
    print("this folder (%s) is in: %s" % (_home_tilde(root), ", ".join(_memberships(here))))
    for other in _links_here(root):
        print("linked with: %s" % other)
    rows = config.projects()
    if not rows:
        print("no named projects. To connect another folder, ask your user and run: xsm link "
              "<folder>; for a group of several folders: xsm join <name>")
        return OK
    print("named projects:")
    for scope in rows:
        print("%s" % scope.get("id"))
        _print_members(scope, root)
    return OK


def cmd_homes(args) -> int:
    if args.action == "add":
        if not args.path or not args.runtime:
            print("usage: xsm homes add PATH --runtime claude|codex [--alias A]", file=sys.stderr)
            return USAGE
        print(json.dumps(config.add_home(args.path, args.runtime, args.alias), ensure_ascii=False))
        return OK
    if args.action == "remove":
        return OK if config.remove_home(args.path or "") else REFUSED
    for home in config.homes():
        print("%-10s %-7s %s" % (home.get("alias"), home.get("runtime"), home.get("path")))
    return OK


def _question_pump(me, request_id):
    last_scan = [float("-inf")]
    def pump():
        now = time.monotonic()
        if now - last_scan[0] >= .2:
            last_scan[0] = now
            receive.poll_replies(me, request_id)
        return True
    return pump


def _print_group_result(me, result):
    for row in result.get("recipients") or []:
        if row.get("id"):
            receive.poll_replies(me, row["id"])
    from . import question_groups
    if result.get("id") and result.get("status") not in ("not-found", "refused"):
        fresh = question_groups.status(me, result["id"])
        fresh["wait_end_reason"] = result.get("wait_end_reason")
        result = fresh
    return _print_question_result(me, question_groups.with_claims(me, result), claimed=True)


def _group_exit(result) -> int:
    return OK if result.get("replies") else UNCONFIRMED \
        if result.get("status") == "pending" else REFUSED


def _print_question_result(me, result, claimed=False):
    if not claimed:
        result = receive.claim_question_replies(me, result)
    result.update(inbox.pending_fields(me, owner_alive=receive._consumer_alive))
    try:
        print(_readable_json(result), flush=True)
    except BaseException:
        for claim in result['claims']:
            try:
                receive.release_inbox(me, [claim['token']], owner=claim['owner'], generation=claim['generation'])
            except (OSError, ValueError):
                pass  # Preserve the original output error; canonical recovery remains.
        raise
    return result


def cmd_connect(args) -> int:
    from . import question_service
    me, why = _unsure_caller("connect the selected session")
    if why or not me:
        print(why or "this session is not registered", file=sys.stderr)
        return REFUSED
    try:
        value = question_service.connect(me, {"target": args.target, "request_id": args.request_id},
            call=registry.last_identity(), wait=args.wait, pump_factory=lambda ident: _question_pump(me, ident))
    except question_service.QuestionError as exc:
        prefix = "refused: " if str(exc).startswith("request ID does not belong") else ""
        print(prefix + str(exc), file=sys.stderr)
        return REFUSED
    result = _print_question_result(me, value["result"])
    if result.get("handshake") == "declined":
        return REFUSED
    return OK if result.get("handshake") == "completed" else UNCONFIRMED if result.get("id") else REFUSED


def cmd_ask(args) -> int:
    from . import question_service, question_groups, materials, files, teams
    me, why = _unsure_caller("bind a question to this conversation")
    if why or not me:
        print(why or "this session is not registered", file=sys.stderr)
        return REFUSED
    targets = list(args.target)
    grouped = len(targets) > 1 or any(teams.is_address(t) for t in targets)
    if grouped and (args.request_id or args.attachment or args.manifest):
        print("refused: --request-id and attachments take one recipient", file=sys.stderr)
        return USAGE
    arguments = {"repo": args.repo, "dir": args.dir, "text": args.text, "priority": args.priority, "wake": args.wake,
        "request_id": args.request_id, "attachments": args.attachment, "manifest_id": args.manifest,
        "previous_manifest": args.previous_manifest, "attachment_fallback": args.attachment_fallback}
    arguments["targets" if grouped else "target"] = targets if grouped else targets[0]
    try:
        value = question_service.ask(me, arguments, call=registry.last_identity(), material_source="cli", wait=args.wait,
            pump_factory=lambda ident: _question_pump(me, ident), poll=lambda child: receive.poll_replies(me, child))
    except files.FileError as exc:
        print(_readable_json(materials.failure(exc)), file=sys.stderr)
        return REFUSED
    except (question_service.QuestionError, question_groups.GroupError) as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return REFUSED
    if value["grouped"]:
        group = _print_group_result(me, value["result"])
        rows = group.get("recipients", [])
        if rows and all(_accepted_question(row) for row in rows):
            return OK
        return _group_exit(group)
    result = _print_question_result(me, value["result"])
    if _accepted_question(result):
        return OK
    return OK if result.get("replies") else UNCONFIRMED if result.get("status") == "pending" else REFUSED


def _accepted_question(result):
    evidence = result.get("send_evidence") or {}
    status = evidence.get("status")
    return result.get("status") == "pending" and (
        status in ("delivered", "stored") or
        (status == "sent-unconfirmed" and (evidence.get("evidence") or {}).get("queued") is True))


def cmd_question_status(args) -> int:
    from . import question_service
    me, why = _unsure_caller("read this conversation's answer")
    if why or not me:
        print(why or "this session is not registered", file=sys.stderr)
        return REFUSED
    try:
        value = question_service.status(me, args.id, wait=args.wait,
            pump_factory=lambda ident: _question_pump(me, ident), poll=lambda child: receive.poll_replies(me, child))
    except question_service.QuestionError as exc:
        print(str(exc).replace("omit wait", "omit --wait"), file=sys.stderr)
        return REFUSED
    if args.id is None:
        print(_readable_json(value["result"]))
        return OK
    if value["grouped"]:
        return _group_exit(_print_group_result(me, value["result"]))
    result = _print_question_result(me, value["result"])
    return OK if result.get("replies") else UNCONFIRMED if result.get("status") == "pending" else REFUSED


def cmd_decision_status(args) -> int:
    from . import decisions
    me, why = _unsure_caller("read this conversation's human decisions")
    if why or not me:
        print(why or "this session is not registered", file=sys.stderr)
        return REFUSED
    if getattr(args, "drop_consent", None):
        from . import consent
        if not consent.drop_request(me, args.drop_consent):
            print("no open request %s in this conversation" % args.drop_consent, file=sys.stderr)
            return REFUSED
        print("closed %s: it approves nothing and no longer counts as open" % args.drop_consent)
    elif getattr(args, "pending_consent", False):
        from . import consent
        print(_readable_json(consent.pending_status(me)))
    else:
        print(_readable_json(decisions.public_status(me, args.id, args.cancel)))
    return OK


def cmd_discover(args) -> int:
    from . import directory
    me, why = _unsure_caller("discover collaborators for this conversation")
    if why or not me:
        print(why or "this session is not registered", file=sys.stderr)
        return REFUSED
    result = directory.discover(me, machine=args.machine, work=args.work, branch=args.branch,
                                query=" ".join(args.query) if args.query else None)
    if args.table:
        rows = []
        for row in result["candidates"]:
            rows.append([row.get("repository") or "unknown", row.get("name") or "unknown",
                         row.get("runtime"), row.get("ref") or "[-]",
                         (row.get("state") or {}).get("value") or "unknown",
                         "you" if row.get("is_self") else "", row["target"]])
        print("\n".join(_md_table(["repository", "session", "runtime", "ref", "state", "note", "target"], rows)))
        if result.get("reason"):
            print("Discovery %s: %s. This is not a communication-scope decision." % (result["status"], result["reason"]))
        return OK
    print(_readable_json(result))
    return OK


def cmd_publish(args) -> int:
    from . import connect
    me, why = _unsure_caller("publish this conversation")
    if why or not me:
        print(why or "this session is not registered", file=sys.stderr)
        return REFUSED
    result = connect.publication(me, visible=not args.off, call=registry.last_identity())
    print(_readable_json(result))
    return OK if result["status"] in ("published", "hidden") else REFUSED


def cmd_send(args) -> int:
    from . import teams
    targets = list(args.target or [])
    args.target = targets[0] if len(targets) == 1 else (None if not targets else targets)
    if isinstance(args.target, list) or any(teams.is_address(t) for t in targets) \
            or (args.resend and _group_resend(args.resend)):
        if args.repo or args.dir or args.last or args.retry:
            print("these options take one recipient", file=sys.stderr)
            return USAGE
        return _send_many(args, targets)
    body = args.text
    if args.retry:
        if args.text_file or args.text:
            return USAGE
    elif args.held:
        if args.target or args.text or args.text_file or args.resend:
            print("refused: --held sends the message that was kept, as it was kept: give it no "
                  "target, text or --resend", file=sys.stderr)
            return USAGE
    else:
        if not (args.target or args.last or args.reply_to):
            print("usage: xsm send <target> --text \"...\"", file=sys.stderr)
            return USAGE
        if args.text_file:
            body = sys.stdin.read() if args.text_file == "-" else open(args.text_file).read()
        if not body:
            print("nothing to send: pass --text or --text-file", file=sys.stderr)
            return USAGE
        if args.outcome and args.kind != "reply":
            print("refused: --outcome belongs to the reply that closes a task, not to %s"
                  % args.kind, file=sys.stderr)
            return REFUSED
    from . import files, materials, send_service
    me = call = None
    if args.attachment or args.manifest:
        if args.held:
            print("held sends reuse their stored material; do not supply new attachments", file=sys.stderr)
            return REFUSED
        me, why = _unsure_caller("prepare attachments")
        if why or not me:
            print(why or "this session is not registered", file=sys.stderr)
            return REFUSED
        call = registry.last_identity()
    try:
        value = send_service.execute({"repo": args.repo, "dir": args.dir, "last": args.last,
            "retry": args.retry, "target": args.target, "text": body, "kind": args.kind,
            "reply_to": args.reply_to, "priority": args.priority, "wait": args.wait,
            "outcome": args.outcome, "resend": args.resend, "request_id": args.request_id,
            "held": args.held, "wake": args.wake, "attachments": args.attachment,
            "manifest_id": args.manifest, "previous_manifest": args.previous_manifest,
            "attachment_fallback": args.attachment_fallback}, caller=me, call=call, material_source="cli")
    except files.FileError as exc:
        print(_readable_json(materials.failure(exc)), file=sys.stderr)
        return REFUSED
    except send_service.SendError as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return REFUSED
    result, prepared = value["result"], value["materials"]
    if args.json:
        value=result.as_dict()
        if prepared:value["materials"]=materials.public(prepared)
        print(_readable_json(value))
    else:
        print("\n".join(result.lines()))
        if prepared:print("Materials: "+_readable_json(materials.public(prepared)))
    return {"delivered": OK, "stored": OK, "queued": OK, "sent-unconfirmed": UNCONFIRMED, "unknown": UNCONFIRMED,
            "held": REFUSED, "blocked": REFUSED, "refused": REFUSED}.get(result.display_status, USAGE)


def _group_resend(ident: str) -> bool:
    from . import multisend
    return multisend.load_group(ident) is not None


def _send_many(args, targets: list) -> int:
    """One DM to several recipients (ADR-0025): `xsm send A B C --text ...`,
    or `--resend <group id>` to send again to the ones still open."""
    from . import multisend, send_service
    if args.held or args.attachment or args.manifest or args.request_id:
        print("refused: --held, --attachment, --manifest and --request-id take one recipient",
              file=sys.stderr)
        return USAGE
    try:
        if args.resend:
            result = send_service.execute({"resend": args.resend, "wait": args.wait}, group_retry=True)["result"]
        else:
            body = args.text
            if args.text_file:
                body = sys.stdin.read() if args.text_file == "-" else open(args.text_file).read()
            if not body:
                print("nothing to send: pass --text or --text-file", file=sys.stderr)
                return USAGE
            if args.outcome and args.kind != "reply":
                print("refused: --outcome belongs to the reply that closes a task, not to %s"
                      % args.kind, file=sys.stderr)
                return REFUSED
            result = send_service.execute({"targets": targets, "text": body, "kind": args.kind,
                "reply_to": args.reply_to, "priority": args.priority, "wait": args.wait,
                "outcome": args.outcome, "wake": args.wake})["result"]
    except (multisend.MultiError, send_service.SendError) as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return REFUSED
    print(_readable_json(result.as_dict()) if args.json else "\n".join(result.lines()))
    return result.exit_code


def cmd_team(args) -> int:
    """Render the shared team service and collect terminal user decisions."""
    from . import teams, team_service
    if args.action == "list":
        rows = team_service.execute(None, {"action": "list"})["teams"]
        if args.json:
            print(_readable_json({"teams": [_team_view(t) for t in rows]}))
        else:
            for t in rows:
                print("%s: %s%s" % (t["name"], ", ".join(teams.label(m) for m in t["members"]),
                    "  lead %s" % teams.label(t["lead"]) if t.get("lead") else ""))
            if not rows:
                print("no teams. To start one: xsm team create <name>")
        return OK
    if not args.name:
        print("usage: xsm team %s <team> ..." % args.action, file=sys.stderr)
        return USAGE
    me, why = _unsure_caller("change or read a team")
    if why or not me:
        print(why or "this session is not registered", file=sys.stderr)
        return REFUSED
    if args.action in ("add", "remove", "lead") and not args.member:
        print("usage: xsm team %s <team> <session>" % args.action, file=sys.stderr)
        return USAGE
    def authorize(action, team, subject):
        member = teams.member_of(subject) if action == "add" else subject
        label = teams.label(member)
        verb = {"add": "adding", "remove": "removing", "lead": "making"}[action]
        what = ("making %s the lead of team %s" % (label, team["name"])) if action == "lead" else \
               ("%s %s %s team %s" % (verb, label, "to" if action == "add" else "from", team["name"]))
        why = _person_or_refuse(what, "xsm_team", ask=("team-%s-%s" % (action, team["name"]), subject.get("name") or args.member))
        if why:
            raise team_service.DecisionRefused(why)
        return _verdict or "person at the terminal"
    action = "unmute" if args.action == "mute" and args.off else args.action
    try:
        result = team_service.execute(me, {"action": action, "team": args.name,
            "member": getattr(args, "member", None)}, authorize=authorize)
    except teams.TeamError as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return REFUSED
    team = result["team"]
    for note in result["sync_notes"]:
        print(note, file=sys.stderr)
    if action == "show":
        print(_readable_json(_team_view(team)))
    elif action == "create":
        print("created team %s with %s; add members with `xsm team add %s <session>`" % (
            team["name"], teams.label(team["members"][0]), team["name"]))
        from . import wbs_status
        print(wbs_status.create_note(team["name"]))
    elif action in ("mute", "unmute"):
        print("%s team %s's DMs: %s" % ("unmuted" if action == "unmute" else "muted", team["name"],
            "they wake this session again" if action == "unmute" else "they are stored for this session's next turn, without a wake"))
    elif action == "leave":
        print("left team %s" % team["name"])
    elif action == "add":
        print("added %s to team %s (%s)" % (teams.label(result["member"]), team["name"],
            "the lead's own project" if result["approval"] == "lead" else "your user approved"))
    elif action == "remove":
        print("removed %s from team %s" % (teams.label(result["member"]), team["name"]))
    elif action == "lead":
        print("%s is the lead of team %s" % (teams.label(result["member"]), team["name"]))
    else:
        return USAGE
    return OK


CONTENT_HASH_NOTE = (" (by the hook hash; Codex also keeps a content hash xsm cannot check, so "
                     "after a plugin update /hooks may ask again)")


def cmd_board(args) -> int:
    """A team's board (ADR-0026): show, set an item, log, sync to other machines."""
    from . import board, teams
    if args.action == "decide":
        # Your user's own answer, from the person themselves: not a session,
        # so no membership is needed; a session asks with xsm_decide.
        from . import workers
        if not workers.human_terminal():
            print("refused: a decision is your user's own answer. From a session, ask them with "
                  "the xsm_decide MCP tool", file=sys.stderr)
            return REFUSED
        if not args.item or not args.text:
            print("usage: xsm board decide <team> <item> --text \"<the decision>\"", file=sys.stderr)
            return USAGE
        try:
            rec = board.record_decision(None, args.team, args.item, args.text, via="terminal", item=args.item)
        except (board.BoardError, teams.TeamError) as exc:
            print("refused: %s" % exc, file=sys.stderr)
            return REFUSED
        print("recorded decision %s and set %s" % (rec["id"], args.item))
        return OK
    me, why = _unsure_caller("read or write a team board")
    if why or not me:
        print(why or "this session is not registered", file=sys.stderr)
        return REFUSED
    from . import board_service
    text = getattr(args, "text", None)
    if args.action == "set":
        if not args.item:
            print("usage: xsm board set <team> <item> --text ...", file=sys.stderr)
            return USAGE
        if args.text_file:
            text = sys.stdin.read() if args.text_file == "-" else open(args.text_file).read()
    try:
        result = board_service.execute(me, {"action": "unmute" if args.action == "mute" and args.off else args.action,
            "team": args.team, "item": getattr(args, "item", None), "text": text,
            "tag": getattr(args, "tag", None)})
    except (board.BoardError, teams.TeamError) as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return REFUSED
    action = result["action"]
    if action == "show":
        print(result["text"], end="")
    elif action == "log":
        rows = result["nodes"]
        if args.json:
            print(_readable_json({"nodes": rows}))
        else:
            for n in rows:
                print("%s %s [%s] %s: %s" % (n["id"], n["t"], n.get("item"), n["author"],
                    (n["body"].splitlines() or [""])[0][:100]))
    elif action == "decisions":
        rows = result["decisions"]
        print(_readable_json({"decisions": rows}) if args.json else "\n".join(
            "%s %s -> %s%s" % (r["id"], r["question"], r["answer"],
                (" (item %s)" % r["item"]) if r.get("item") else "") for r in rows)
            or "no decisions recorded beside %s's board" % args.team)
    elif action in ("mute", "unmute"):
        print("%s board %s's change lines for this session" % ("unmuted" if action == "unmute" else "muted", result["team"]["name"]))
    elif action == "sync":
        notes = result["sync_notes"]
        print("\n".join(notes) if notes else "sent every node of %s's board to its other machines" % result["team"]["name"])
    elif action == "set":
        for note in result["sync_notes"]:
            print(note, file=sys.stderr)
        print("set %s on %s's board (node %s)" % (args.item, args.team, result["node"]["id"]))
    return OK


def cmd_migrate(args) -> int:
    from . import migration
    me, why = _unsure_caller('transfer this conversation between profiles', allow_retired=True)
    if why or not me:
        print(why or 'this session is not registered', file=sys.stderr)
        return REFUSED
    try:
        if not args.source:
            print(json.dumps(migration.status(me, since=args.since), ensure_ascii=False, indent=1))
            return OK
        plan = migration.prepare(me, args.source)
        def authorize(_plan):
            refusal = _person_or_refuse(migration.question(_plan), 'xsm_migrate',
                typed=('migrate', args.source), binding={'profile_migration': _plan['id']})
            if refusal:
                raise migration.MigrationError(refusal)
            return _verdict or 'person at the terminal'
        record = migration.execute(plan, authorize=authorize)
        print(json.dumps(migration.receipt(record), ensure_ascii=False, indent=1))
        return OK
    except (migration.MigrationError, ValueError) as exc:
        print('refused: ' + str(exc), file=sys.stderr)
        return REFUSED


def cmd_handover(args) -> int:
    """Hand this session's xsm place over to another session (ADR-0025
    decision 20): team places and the lead's seat, owned board items, unread
    DMs, pending questions, and a context summary. The user's decision."""
    from . import handover
    me, why = _unsure_caller("hand this session's xsm place over")
    if why or not me:
        print(why or "this session is not registered", file=sys.stderr)
        return REFUSED
    if args.show:
        from . import handover_service
        rows = handover_service.execute(me, {"action": "show"})["received"]
        print("\n\n".join(r["letter"] for r in rows) if rows else "no session handed its place over to this one")
        return OK
    if not args.target:
        print("usage: xsm handover <session> --summary-file <file> (or --summary TEXT)", file=sys.stderr)
        return USAGE
    summary = args.summary or ""
    if args.summary_file:
        summary = sys.stdin.read() if args.summary_file == "-" else open(args.summary_file, encoding="utf-8").read()
    if not summary.strip():
        print("refused: write the context summary the successor needs (--summary-file), "
              "as the skill's handover section describes", file=sys.stderr)
        return USAGE
    from . import handover_service
    def authorize(target, plan=None):
        from . import handover_links
        copies = handover_links.describe(plan)
        what = "handing this session's xsm place over to %s" % handover.label(target)
        if (plan or {}).get("redirected_from"):
            what += " (%s)" % plan["redirected_from"]
        if copies:
            what += ", which also gets these connections (nothing more than this session had): " + "; ".join(copies)
        why = _person_or_refuse(what, "xsm_handover", ask=("handover", target.get("name") or args.target))
        if why:
            raise handover_service.DecisionRefused(why)
        return _verdict or "person at the terminal"
    try:
        rec = handover_service.execute(me, {"target": args.target, "summary": summary},
                                       authorize=authorize)['record']
    except handover.HandoverError as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return REFUSED
    for note in rec.get("notes") or []:
        print(note, file=sys.stderr)
    print(handover.summary_line(rec))
    return OK


def cmd_wbs(args) -> int:
    """Whether to recommend a WBS to a team (status), and who owns what in it (check).
    Both read; neither writes."""
    from . import wbs_status
    me, why = _unsure_caller("read this session's team and WBS state")
    if why:
        print(why, file=sys.stderr)
        return REFUSED
    try:
        if args.action == "status":
            result = wbs_status.status(me, args.team)
            text = wbs_status.render_status(result)
        else:
            if not me:
                print("this session is not registered; run `xsm doctor`", file=sys.stderr)
                return REFUSED
            result = wbs_status.check(me, args.team)
            text = wbs_status.render_check(result)
    except wbs_status.WbsError as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return REFUSED
    print(_readable_json(result) if args.json else text)
    return OK


def _team_view(team: dict) -> dict:
    from . import teams
    return {"name": team["name"], "lead": teams.label(team["lead"]) if team.get("lead") else None,
            "members": [{"member": teams.label(m), "running": teams.address(m) is not None,
                         "remote": bool(m.get("machine"))} for m in team["members"]],
            "generation": team.get("generation"), "log": team.get("log", [])[-10:]}


def cmd_inbox(args) -> int:
    """Read queued originals for the registered caller without acknowledging consumption."""
    limit = getattr(args, 'limit', None)
    if limit is not None and (type(limit) is not int or not 1 <= limit <= 100):
        print('--limit must be an integer from 1 to 100', file=sys.stderr)
        return REFUSED
    max_bytes = getattr(args, 'max_bytes', None)
    if max_bytes is not None and (type(max_bytes) is not int or not 1 <= max_bytes <= 1048576):
        print('--max-bytes must be an integer from 1 to 1048576', file=sys.stderr)
        return REFUSED
    me, why = _unsure_caller("read this conversation's inbox")
    if why or not me:
        print(why or "this session is not registered; run `xsm doctor`", file=sys.stderr)
        return REFUSED
    if args.wait > 0:
        if args.wait > inbox.MAX_WAIT:
            print("[xsm] --wait clamped to %ds; it blocks one command, it is not a daemon."
                  % inbox.MAX_WAIT, file=sys.stderr)
        inbox.wait_for(me.get("session_id"), args.wait, out=sys.stderr,
            counter=lambda: inbox.pending_fields(me, owner_alive=receive._consumer_alive)['inbox_pending'])
    owner, generation = receive.consumer_for(me)
    try:
        pack = receive.take_inbox_claims(me, owner=owner, generation=generation, limit=limit,
            max_bytes=max_bytes, after_id=getattr(args, 'after_id', None))
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return REFUSED
    pack.update(inbox.pending_fields(me, owner_alive=receive._consumer_alive))
    try:
        if args.json:
            print(_readable_json(pack), flush=True)
        else:
            empty = ('(no messages returned; pending count unknown, originals retained)'
                     if pack['inbox_pending'] is None else '(no messages waiting)')
            print(("\n\n" + "-" * 40 + "\n\n").join(pack["messages"]) or empty)
            if pack["claims"]:
                print("Unconfirmed claims; after reading: xsm ack " + " ".join(c["token"] for c in pack["claims"]))
            sys.stdout.flush()
    except BaseException:
        receive.release_inbox(me, [c["token"] for c in pack["claims"]], owner=owner, generation=generation)
        raise
    return OK


def cmd_ack(args) -> int:
    me, why = _unsure_caller("acknowledge this conversation's inbox")
    if why or not me:
        print(why or "this session is not registered", file=sys.stderr)
        return REFUSED
    owner, generation = receive.consumer_for(me)
    try:
        result = receive.ack_inbox(me, args.tokens, owner=owner, generation=generation)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return REFUSED
    print(_readable_json(result))
    return OK


def cmd_files(args) -> int:
    from . import files
    me,why=_unsure_caller("read this conversation's attachment copies")
    if why or not me:
        print(why or "this session is not registered",file=sys.stderr)
        return REFUSED
    try:
        result = files.read_result(me, args.storage_id, args.entry,
                                   outgoing=args.outgoing, encoding=args.encoding,
                                   manifest_bytes=args.manifest_bytes)
    except (files.FileError,UnicodeError) as exc:
        print(str(exc),file=sys.stderr)
        return REFUSED
    print(_readable_json(result))
    return OK


def cmd_status(args) -> int:
    from . import delivery_attempts
    if not os.path.exists(ledger._entry_path(args.msg_id)):
        me = registry.me()
        attempt = delivery_attempts.get_owned(me, args.msg_id) if me else None
        if attempt:
            print(json.dumps(delivery_attempts.public(attempt), ensure_ascii=False, indent=1))
            return UNCONFIRMED
    scope = ledger.status(args.msg_id).get("scope") or ""
    if scope.startswith("network:"):
        from . import network
        state = network.reconcile(args.msg_id, caller=registry.me(), wait=args.wait)
    elif scope.startswith("remote:"):
        # Its receipt is on the other machine; only the peer can say (issue #4).
        from . import remote
        state = remote.reconcile(args.msg_id, args.wait)
    else:
        state = ledger.wait_for(args.msg_id, args.wait) if args.wait else ledger.status(args.msg_id)
    if not state:
        print("no such message", file=sys.stderr)
        return REFUSED
    # The outcome is the task's, not the delivery's: a task can be delivered and
    # then fail, so it goes after the status rather than in place of it.
    ending = "  (task %s)" % state["outcome"] if state.get("outcome") else ""
    if state.get("note") or state.get("status") in ("unknown", "error", "refused"):
        ending += "  - %s" % (state.get("note") or state.get("error") or "")
    print(json.dumps(state, ensure_ascii=False, indent=1) if args.json
          else "%s  %s -> %s  %s%s" % (state.get("status"), (state.get("from") or {}).get("name"),
                                       (state.get("to") or {}).get("name"), state.get("id"),
                                       ending))
    return OK if state.get("status") == "delivered" else UNCONFIRMED


def _mark_undelivered(rows: list) -> list:
    """A message still `queued` whose target has since stopped will never be
    recorded as delivered. Say so instead of leaving it looking pending."""
    live = {r.get("ref") for r in registry.records() if r.get("state") == "live"}
    for row in rows:
        if row.get("status") == "queued" and str(row.get("scope") or "").startswith("network:"):
            row["note"] = "on the network peer; `xsm status %s` retrieves its delivery evidence" % row.get("id")
        elif row.get("status") == "queued" and (row.get("to") or {}).get("runtime") == "remote":
            # The target lives on the peer, not in this registry; its receipt
            # is there too (issue #4).
            row["note"] = "on %s; `xsm status %s` asks it" % (
                (row.get("scope") or "")[len("remote:"):], row.get("id"))
        elif row.get("status") == "queued" and (row.get("to") or {}).get("ref") not in live:
            row["status"] = "undelivered"
            row["note"] = "target stopped before recording it"
        elif row.get("status") == "queued" and row.get("forecast") == "hold":
            # Claude holds it inside the receiving session, where xsm cannot
            # see it; left as `queued` it read as on its way (report, 2026-09-29).
            row["status"] = "awaiting-approval"
            row["note"] = "Claude held it for its user; it arrives only if they approve it"
    return rows


def cmd_ledger(args) -> int:
    if getattr(args, "mine", False):
        me = registry.me()
        mine = (me or {}).get("ref")
        rows = [r for r in _mark_undelivered(ledger.recent(10 ** 6))
                if mine and mine in ((r.get("from") or {}).get("ref"),
                                     (r.get("to") or {}).get("ref"))][:args.last]
    else:
        rows = _mark_undelivered(ledger.recent(args.last))
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return OK
    if getattr(args, "table", False):
        # Three narrow columns. The id is left out: `xsm ledger` has it, and a
        # sixteen-character cell was what pushed the table past the pane.
        me_ref = (registry.me() or {}).get("ref") if getattr(args, "mine", False) else None

        def who(side: dict) -> str:
            return "you" if me_ref and side.get("ref") == me_ref else _short(side.get("name"), 18)
        print("\n".join(_md_table(["status", "from → to", "message"], [
            ("%s%s" % (row.get("status"),
                       " / task %s" % row["outcome"] if row.get("outcome") else ""),
             "%s → %s" % (who(row.get("from") or {}), who(row.get("to") or {})),
             _short(row.get("preview"), 36))
            for row in rows])) if rows else "no messages")
        return OK
    if args.compact:
        for row in rows:
            print("%s%s %s->%s %s: %s" % (
                row.get("status"), "/%s" % row["outcome"] if row.get("outcome") else "",
                (row.get("from") or {}).get("name"), (row.get("to") or {}).get("name"),
                row.get("id"), (row.get("preview") or "").replace("\n", " ")[:40]))
        if not rows:
            print("no messages")
        return OK
    for row in rows:
        print("%-16s %-17s %s -> %s  %s%s" % (
            row.get("id"), row.get("status"), (row.get("from") or {}).get("name"),
            (row.get("to") or {}).get("name"), (row.get("preview") or "").replace("\n", " ")[:50],
            "  [task %s]" % row["outcome"] if row.get("outcome") else ""))
    return OK


def cmd_metrics(args) -> int:
    from . import telemetry
    report = telemetry.summarize()
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=1))
        return OK
    if telemetry.DISABLED:
        print("telemetry is off (XSM_NO_TELEMETRY is set)")
    if not report["span_count"] and not report["point_count"]:
        print("nothing recorded yet")
        return OK
    print("%d span(s)" % report["span_count"])
    for name, row in sorted(report["spans"].items()):
        print("  %-26s %5d call(s)  %4d error(s)  avg %7.1fms  p95 %7.1fms" % (
            name, row["count"], row["errors"], row["avg_ms"], row["p95_ms"]))
    for name, row in sorted(report["counters"].items()):
        print("  %-26s %5g total over %d point(s)" % (name, row["total"], row["count"]))
    for name, row in sorted(report["histograms"].items()):
        print("  %-26s %5d sample(s)  avg %7.1fms  p95 %7.1fms" % (
            name, row["count"], row["avg_ms"], row["p95_ms"]))
    return OK


def cmd_otlp_export(args) -> int:
    from . import otlp_export
    url = otlp_export.endpoint(args.endpoint)
    if args.follow:
        return otlp_export.run(url, interval=args.interval)
    result = otlp_export.export_once(url)
    if args.json:
        print(_readable_json(result))
        return OK
    if not result["spans_sent"] and not result["points_sent"]:
        failed = False in (result["traces_ok"], result["metrics_ok"])
        print("%s -> %s" % ("could not reach the collector" if failed else "nothing new to send",
                            url))
        return OK
    print("sent %d span(s) and %d metric point(s) -> %s" % (
        result["spans_sent"], result["points_sent"], url))
    return OK


def _held_deliver(args) -> int:
    """Hand the session a message its gate kept, on its user's yes (user decision,
    2026-10-01: a hold is a stop for the person to decide, never a wall). The
    agent asks, runs this to be shown the reply, and once more on a yes; the
    message then comes as this command's output, with the sender's context, and
    leaves the held list. Only the session it was held for takes it, unless the
    person runs the command themselves."""
    name = os.path.basename(args.id or "")
    p = paths.path(paths.HELD, "%s.json" % name)
    entry = paths.read_json(p) if name else None
    if not isinstance(entry, dict):
        from . import outbox
        mine = registry.me()
        if name and mine and outbox.get(name, mine):
            # A refused send says "kept unsent as <id>": that is this session's outbox,
            # not the held list `held deliver` reads (#29).
            print("no such held message: %s is one of your own unsent messages (a send that was "
                  "refused for want of a connection), not one a receiver held. Run the same "
                  "`xsm send` again, or `xsm send --held %s`." % (name, name), file=sys.stderr)
        else:
            print("no such held message", file=sys.stderr)
        return REFUSED
    me = registry.me()
    if entry.get("receiver_ref") and me and me.get("ref") != entry["receiver_ref"] and \
            not workers.human_terminal():
        print("refused: it was held for another session (ref:%s); that session delivers it"
              % entry["receiver_ref"], file=sys.stderr)
        return REFUSED
    # A hold from before receiver_ref was kept names its session only: it goes to the
    # session of that name, or to the person running this themselves (2026-10-02).
    if not entry.get("receiver_ref") and not workers.human_terminal() and \
            (not me or entry.get("receiver") not in (me.get("name"), "%s@%s" % (
                me.get("name"), me.get("alias")))):
        print("refused: an older xsm held this %s" % (
            "for %s, not for this session; that session delivers it" % entry["receiver"]
            if entry.get("receiver") else "without saying which session it was for"),
            file=sys.stderr)
        return REFUSED
    # The sender's own words, once and short: they go into the agent's context.
    who = " ".join(str(entry.get("from") or "an unknown sender").split())[:60]
    why = _person_or_refuse("delivering the held message %s from %s to this session (it was "
                            "held: %s)" % (name, who, " ".join(str(entry.get("reason")).split())[:120]),
                            "no", ask=("held-deliver", name))
    if why:
        print("refused: %s" % why, file=sys.stderr)
        return REFUSED
    header = entry.get("header") or {k: entry[k] for k in ("id", "from", "scope") if entry.get(k)}
    parsed = envelope.Parsed(True, header, entry.get("body") or "", entry.get("attrs") or {})
    runtime = (me or {}).get("runtime") or entry.get("runtime") or "claude"
    if entry.get("id"):
        receive._safely(ledger.receipt, entry["id"], "delivered", me,
                        "released from the held list on your user's reply")
        _consume_held_original(entry, me)
    paths.append_jsonl("decisions.jsonl", {
        "event": "held-deliver", "decision": "pass", "id": entry.get("id"), "held": name,
        "reason": "released on the person's reply: %s" % (_verdict or "")[:200],
        "receiver": (me or {}).get("name")})
    try:
        os.unlink(p)
    except OSError:
        pass                                    # gone already: the message still comes
    print(envelope.sender_context(parsed, runtime, cwd=(me or {}).get("cwd")))
    print()
    print(parsed.body)
    if entry.get("truncated"):
        print("\n[xsm] The held copy was cut at 4000 characters.")
    return OK


def _consume_held_original(entry: dict, me: dict | None) -> None:
    """After the person's yes the held message's canonical original in handoffs/ is closed
    as consumed, so no inbox, migration or handover holds or shows it a second time (F11).
    The receiver is the session the entry was held for. A failure here never stops the
    message from being shown: the person has already said yes."""
    receiver = me
    ref = entry.get("receiver_ref")
    if ref and not (me and me.get("ref") == ref):
        receiver = next((r for r in registry.records() if r.get("ref") == ref), None)
    if not receiver:
        return
    try:
        handoff.consume(receiver, entry["id"], "held-deliver")
    except (OSError, ValueError) as err:
        print("[xsm] could not close the original of %s: %s" % (entry["id"], err), file=sys.stderr)


def _held_for(entry: dict, me: dict | None) -> bool:
    """Whether a held message was kept for this session. Without a registered session
    (a person typing it themselves) every one counts as theirs. An older hold has a receiver
    name only."""
    if not me:
        return True
    if entry.get("receiver_ref"):
        return entry["receiver_ref"] == me.get("ref")
    return entry.get("receiver") in (me.get("name"), "%s@%s" % (me.get("name"), me.get("alias")))


HELD_PRUNE_AGE = 86400.0       # a session that stopped may come back (`claude --resume`): its holds wait a day


def _held_prune(entries: list, args, me: dict | None) -> int:
    """Drop the held messages that have waited a day (HELD_PRUNE_AGE) and nobody can or
    should take: kept for a session with no record or a stopped one, or kept because they
    came from a socket that is not their claimed sender's. This session's own unless
    --all. A session agent needs its user's yes first (a person typing it themselves does not);
    the original of each goes to legacy-held-originals and, by its id, to held-pruned/
    for `xsm held restore <id>`."""
    from . import receive
    now = time.time()
    records = {r.get("ref"): r for r in registry.raw_records() if r.get("ref")}
    gone = []
    for p in entries:
        entry = paths.read_json(p, {}) or {}
        if not getattr(args, "all", False) and not _held_for(entry, me):
            continue
        try:
            kept_at = float(entry.get("t") or os.path.getmtime(p))
        except (TypeError, ValueError):
            kept_at = os.path.getmtime(p)
        if now - kept_at < HELD_PRUNE_AGE:
            continue
        ref = entry.get("receiver_ref")
        row = records.get(ref)
        row = registry._enrich(row) if row else None
        if receive.SOCKET_MISMATCH in str(entry.get("reason") or ""):
            gone.append((p, entry, "it came from a socket that is not its sender's"))
        elif ref and (row is None or row.get("state") in ("ended", "stale")):
            gone.append((p, entry, "its session has no live process"))
    if not gone:
        print("nothing to prune (only holds older than a day are dropped)")
        return OK
    if not args.dry_run:
        why = _person_or_refuse("dropping %d held message(s) kept for sessions that have stopped "
                                "(a copy of each is kept; `xsm held restore <id>` brings one back)"
                                % len(gone), "no", ask=("held-prune", "all" if args.all else "mine"))
        if why:
            print("refused: %s" % why, file=sys.stderr)
            return REFUSED
    for p, entry, why in gone:
        name = os.path.basename(p)[:-5]
        if args.dry_run:
            print("would drop %s: %s" % (name, why))
            continue
        housekeeping.drop_held(p, entry, restorable=True)
        print("dropped %s: %s (`xsm held restore %s` brings it back)" % (name, why, name))
    return OK


def _held_restore(args) -> int:
    """Put a message `held prune` dropped back on the held list."""
    name = os.path.basename(getattr(args, "id", None) or "")
    saved = paths.read_json(paths.path(housekeeping.PRUNED, "%s.json" % name)) if name else None
    if not isinstance(saved, dict):
        print("no pruned held message %s" % (name or "(give its id)"), file=sys.stderr)
        return REFUSED
    if not getattr(args, "all", False) and not _held_for(saved, registry.me()):
        print("refused: %s was held for another session; --all restores it anyway" % name, file=sys.stderr)
        return REFUSED
    target = paths.path(paths.HELD, "%s.json" % name)
    if os.path.exists(target):
        print("%s is on the held list already" % name)
        return OK
    saved["t"] = time.time()            # restored now: a prune does not take it straight back
    paths.write_json(target, saved, mode=0o600)
    try:
        os.unlink(paths.path(housekeeping.PRUNED, "%s.json" % name))
    except OSError:
        pass
    print("restored %s to the held list" % name)
    return OK


def cmd_held(args) -> int:
    entries = sorted(glob.glob(paths.path(paths.HELD, "*.json")))
    if args.action == "deliver":
        return _held_deliver(args)
    if args.action == "prune":
        return _held_prune(entries, args, registry.me())
    if args.action == "restore":
        return _held_restore(args)
    # An id names a file in held/ and nothing else: `../config` would otherwise be
    # ~/.xsm/config.json, and drop would delete every scope, link and block.
    name = os.path.basename(getattr(args, "id", None) or "")
    if args.action == "show":
        entry = paths.read_json(paths.path(paths.HELD, "%s.json" % name)) if name else None
        if not entry:
            print("no such held message", file=sys.stderr)
            return REFUSED
        print(json.dumps(entry, ensure_ascii=False, indent=1))
        return OK
    if args.action == "drop":
        target = paths.path(paths.HELD, "%s.json" % name)
        if not name or not os.path.exists(target):
            print("no such held message", file=sys.stderr)
            return REFUSED
        # A copy is kept, as prune keeps one: `xsm held restore <id>` brings it back.
        housekeeping.drop_held(target, paths.read_json(target, {}) or {}, restorable=True)
        print("dropped %s (`xsm held restore %s` brings it back)" % (name, name))
        return OK
    me = registry.me()
    others = 0
    if not getattr(args, "all", False):
        mine = []
        for p in entries:
            if _held_for(paths.read_json(p, {}) or {}, me):
                mine.append(p)
            else:
                others += 1
        entries = mine
    note = ("%d more held for other sessions or with no named receiver: `xsm held list --all` shows "
            "them; `xsm held prune` drops, after a day, those whose session has stopped" % others) if others else ""
    if getattr(args, "table", False):
        rows = []
        for p in entries:
            entry = paths.read_json(p, {}) or {}
            body = (entry.get("body") or "").replace("\n", " ")
            rows.append((os.path.basename(p)[:-5], _short(entry.get("from") or "unknown", 18),
                         _short(entry.get("reason"), 30), _short(body, 24)))
        print("\n".join(_md_table(["id", "from", "why it was held", "message"], rows))
              if rows else "nothing held")
        if note:
            print(note)
        return OK
    for p in entries:
        entry = paths.read_json(p, {}) or {}
        body = (entry.get("body") or "").replace("\n", " ")
        print("%-16s %-7s from %-28s %s\n%s%s" % (
            os.path.basename(p)[:-5], entry.get("runtime"), entry.get("from") or "unknown",
            entry.get("reason"), " " * 17, body[:70] + ("…" if len(body) > 70 else "")))
    if not entries:
        print("nothing held")
    if note:
        print(note)
    return OK


def cmd_install(args) -> int:
    """`--dev` is the policy runtime=checkout for this run (policy.py), through
    the variable that overrides it; the variable is put back afterwards, and the
    choice is kept in config.json (`_keep_dev`)."""
    from . import setup_flow
    targets = [(home, "claude") for home in (args.claude_home or [])] + \
              [(home, "codex") for home in (args.codex_home or [])]
    if args.refresh and not targets:
        targets = [(home["path"], home["runtime"]) for home in config.installable_homes()
                   if os.path.isdir(home["path"])]
    flows, seen = [], set()
    if not args.dry_run:
        try:
            for home, runtime in targets:
                target = {"home": os.path.realpath(os.path.expanduser(home)), "runtime": runtime}
                key = (target["home"], runtime)
                if key in seen:
                    continue
                seen.add(key)
                flow = setup_flow.begin(target, steps=("runtime", "harness", "existing-session", "first-roundtrip"),
                                        optional_steps=("existing-session",))
                flows.append(flow)
                print("setup flow %s generation=%s runtime=%s target=%s status=pending" % (
                    flow["flow_id"], flow["generation"], runtime, _home_tilde(target["home"])))
        except (OSError, ValueError) as err:
            print("setup flow could not start: %s" % type(err).__name__, file=sys.stderr)
            return USAGE
    before = os.environ.get("XSM_RUNTIME")
    if args.dev:
        os.environ["XSM_RUNTIME"] = "checkout"
    code = USAGE
    try:
        with setup_flow.installation(flows):
            code = _cmd_install(args)
            if code == OK and args.dev and not args.dry_run and not install.runtime_in_place():
                _keep_dev()
            for flow in flows:
                observed = setup_flow.installation_readback(flow["target"], mcp_requested=not args.no_mcp,
                                                           plugin_allowed=not args.force)
                for step in ("runtime", "harness"):
                    status = "failed" if code == REFUSED and step == "harness" else observed[step]
                    setup_flow.record(flow["flow_id"], flow["target"], flow["generation"], step, status,
                                      evidence={"home_match": True, "observation": "configuration-readback"})
                for step in ("existing-session", "first-roundtrip"):
                    setup_flow.record(flow["flow_id"], flow["target"], flow["generation"], step, "unknown")
                state = setup_flow.read(flow["target"])
                print("setup flow %s generation=%s status=%s first-roundtrip=unknown mcp=%s" % (
                    flow["flow_id"], flow["generation"], state["status"], observed["mcp"]))
                if state["status"] == "failed" and code == OK:
                    code = USAGE
    except (OSError, ValueError) as err:
        print("install/setup failed: %s" % type(err).__name__, file=sys.stderr)
        code = USAGE
        for flow in flows:
            try:
                setup_flow.record(flow["flow_id"], flow["target"], flow["generation"], "harness", "failed",
                                  evidence={"error_code": type(err).__name__})
                print("setup flow %s generation=%s status=failed error=%s" % (
                    flow["flow_id"], flow["generation"], type(err).__name__), file=sys.stderr)
            except (OSError, ValueError) as state_error:
                print("setup flow %s generation=%s result-not-saved=%s" % (
                    flow["flow_id"], flow["generation"], type(state_error).__name__), file=sys.stderr)
    finally:
        if args.dev:
            if before is None:
                os.environ.pop("XSM_RUNTIME", None)
            else:
                os.environ["XSM_RUNTIME"] = before
    return code


def _keep_dev() -> None:
    """`--dev` is a choice, and `xsm install --refresh` or `xsm doctor` run later
    without the flag moved the hooks back to a copy unasked and called the dev
    install out of date (2026-10-02). It is saved as the policy, the same switch
    anyone can set; deleting the line goes back to a copy."""
    if config.set_value("runtime", "checkout"):
        print("runtime=checkout is saved in %s, so `xsm install --refresh` and `xsm doctor` keep "
              "running from this checkout; delete the `runtime` line there to go back to a copy"
              % _home_tilde(paths.path(config.CONFIG)))


def _cmd_install(args) -> int:
    targets = [(h, "claude") for h in (args.claude_home or [])] + \
              [(h, "codex") for h in (args.codex_home or [])]
    if args.refresh and not targets:
        # Every home xsm already knows: the commands, skills and MCP entry it
        # wrote there are copies, and a copy eight versions behind is what a
        # second profile quietly ran for a day (2026-09-23).
        targets = [(h["path"], h["runtime"]) for h in config.installable_homes()]
        # A home its user deleted stays in the list; writing into it would
        # bring back a profile they threw away (2026-09-27).
        for home, runtime in list(targets):
            if not os.path.isdir(home):
                print("%s: gone; skipped (forget it with `xsm homes remove %s`)"
                      % (_home_tilde(home), home))
                targets.remove((home, runtime))
        if not targets and config.installable_homes():
            return OK
        if not targets:
            print("nothing installed yet; name a home: --claude-home ~/.claude", file=sys.stderr)
            return USAGE
    if not targets:
        print("name at least one home: --claude-home ~/.claude-3 --codex-home ~/.codex\n"
              "or refresh the ones already installed: xsm install --refresh", file=sys.stderr)
        return USAGE
    for home, runtime in list(targets):
        plugin = install.plugin_installed(home)
        if not plugin or args.force:
            continue
        if args.refresh:
            # Refreshing every home it knows must not stop at one that has
            # moved to the plugin; the plugin updates itself by version. What
            # an earlier direct install left there is still ours to clear.
            missing = install.plugin_missing_hooks(home)
            print("%s: the xsm plugin (%s) %s; skipped" % (
                _home_tilde(home), plugin, install.plugin_outdated_note(missing, home) if missing
                else "keeps it up to date"))
            _print_retired(home, install.remove_retired(home))
            if runtime == "claude":
                _claude_settings(home, quiet=True)
            if runtime == "codex":
                cleared = install.clear_codex_leftovers(home)
                if cleared:
                    print("  removed what an earlier `xsm install` left beside the plugin: %s"
                          % ", ".join(cleared))
            targets.remove((home, runtime))
            continue
        print("refused: %s has the xsm plugin (%s), which brings its own hooks; installing "
              "again would run every hook twice. Remove the plugin, or pass --force if you "
              "know why you want both." % (_home_tilde(home), plugin), file=sys.stderr)
        return REFUSED
    if not targets:
        print("every home xsm knows is on the plugin; nothing to refresh")
        return OK
    code = _install(args, targets)
    if code == OK and not args.dry_run:
        print(RESTART_NOTE)
    return code


# Printed after every install: a running MCP server keeps the tool list it
# started with, so a session opened before an update had no xsm_link while its
# newly loaded skill told it to call one (review, 2026-09-28).
RESTART_NOTE = ("Sessions already open keep the xsm tools and hooks they started with: start a new "
                "session, or reconnect the MCP server (Claude Code: /mcp, then xsm), to use new "
                "ones. Until then, the agent runs the shell command (e.g. `xsm link <folder>`), "
                "which asks for your reply.")


def _install(args, targets) -> int:
    try:
        chosen = install.resolve_python(args.python)
    except ValueError as err:
        print(str(err), file=sys.stderr)
        return USAGE
    if args.dry_run:
        print("hooks would run under %s" % chosen)
    else:
        record = install.pin_python(chosen)
        print("hooks will run under %s%s" % (record["path"],
                                            " (%s)" % record["version"] if record["version"] else ""))
    root = _make_runtime(args.dry_run)
    failed, linked = False, False
    for home, runtime in targets:
        if args.dry_run:
            print(install.diff(home, runtime, root))
            continue
        result = install.apply(home, runtime)
        if result.get("error"):
            print("%s: %s" % (result["file"], result["error"]), file=sys.stderr)
            failed = True
            continue
        if result.get("unchanged"):
            print("already installed in %s (nothing changed)" % result["file"])
        else:
            print("installed into %s (backup: %s)" % (result["file"], result.get("backup", "none")))
        _print_retired(home, install.remove_retired(home))
        if runtime == "claude":
            _claude_settings(home)
        if not linked:
            linked = True
            _link_cli()
        if not args.no_commands:
            state, detail = install.install_skill(home, refresh=args.refresh)
            print("  skill: %s" % {
                "linked": "linked to the installed runtime",
                "copy-current": "a copy is in place and matches the runtime",
                "copy-stale": "a copy has fallen behind; refresh it with `xsm install --refresh`",
                "link-stale": "linked to an older runtime or plugin version; refresh it with "
                              "`xsm install --refresh`",
                "nested-link": "a link sits inside the existing directory (%s);\n"
                               "           remove it: rm %s" % (detail, detail),
                "foreign": "something else is at skills/xsm; left alone",
            }.get(state, state))
            print("  commands: %s" % ("/xsm list, /xsm send <target> <message>, … "
                                      "(the skill takes them as arguments)" if runtime == "claude"
                                      else "$xsm list, $xsm send <target> <message>, …"))
        if runtime == "claude" and args.statusline:
            outcome = install.install_statusline(home)
            print("  statusLine: %s" % {
                "installed": "set to `xsm statusline` (no model call)",
                "already": "already set",
                "composed": "kept yours and added one xsm line under it",
            }[outcome])
        if not args.no_mcp:
            outcome = install.install_mcp(home, runtime)
            print("  MCP server: %s" % {
                "added": "registered (xsm_send, xsm_board, xsm_decide)",
                "current": "already registered",
                "replaced": "re-registered with the current command",
            }.get(outcome, outcome))
        if runtime == "codex":
            print("  Codex asks you to trust hooks once, at the next session start. "
                  "Until you do, the hook does not run. Codex has no SessionEnd, so a "
                  "stopped Codex session always reads as stale. A hook already trusted keeps "
                  "the command it has, so a refresh never asks again; its script stays where "
                  "it was, and only the plugin (`codex plugin add xsm@xsm`) moves it.")
    if not args.dry_run:
        try:
            gone = install.prune_snapshots()
        except OSError:
            gone = []
        if gone:
            print("removed %d older runtime cop%s no session or config uses: %s" % (
                len(gone), "y" if len(gone) == 1 else "ies", ", ".join(gone)))
    return USAGE if failed else OK


def _make_runtime(dry_run: bool) -> str:
    """Make the folder the hooks, the MCP server and `xsm` on PATH will run from,
    and say which it is. A copy of this checkout under ~/.xsm/runtime, unless
    this CLI is one already (a snapshot, a plugin copy), or the policy says
    checkout (--dev). Failing to copy is not failing to install: the hooks then
    run from the checkout, as they did before there were copies."""
    if install.runtime_in_place():
        print("runtime: %s (this is a copy already; nothing to copy)" % _home_tilde(install.REPO))
        return install.runtime_root()
    if policy.get("runtime") == "checkout":
        print("runtime: this checkout, %s (--dev): a session that macOS keeps out of this folder "
              "cannot run the hooks" % _home_tilde(install.REPO))
        return install.REPO
    if dry_run:
        root = install.runtime_root(planned=True)
        print("hooks would run from a copy of this checkout at %s" % _home_tilde(root))
        return root
    try:
        snapshot = install.make_snapshot()
    except OSError as err:
        print("warning: could not copy the runtime under %s (%s); the hooks run from this "
              "checkout" % (_home_tilde(paths.HOME), err), file=sys.stderr)
        return install.REPO
    print("runtime: %s, a copy of %s%s (hooks, MCP server and `xsm` run from it, outside the "
          "folders macOS guards)" % (
              _home_tilde(snapshot["path"]), _home_tilde(install.REPO),
              " at %s" % (snapshot.get("describe") or snapshot["rev"][:7])
              if snapshot.get("describe") or snapshot.get("rev") else ""))
    return snapshot["path"]


def _link_cli() -> None:
    """`xsm` on PATH is the runtime's launcher, whichever runtime the home is."""
    state = install.install_cli()
    if state == "foreign":
        print("  cli: ~/.local/bin/xsm is something else; link the launcher onto PATH yourself: "
              "ln -s %s <directory-on-PATH>/xsm" % shlex.quote(install.launcher()))
        return
    print("  cli: %s (~/.local/bin/xsm)" % state)
    if os.path.expanduser("~/.local/bin") not in os.environ.get("PATH", "").split(os.pathsep):
        print("  warning: add ~/.local/bin to PATH")


def _claude_settings(home: str, quiet: bool = False) -> None:
    """What install writes into a Claude home's settings.json besides the hooks:
    the allow rules, crossSessionInbound, and the path in xsm's own statusLine.
    `quiet` (a home that is on the plugin) says only what changed."""
    state = install.allow_form_tools(home)
    if state == "invalid":
        print(_settings_invalid_note(home))
        return
    if state == "updated":
        print("  took out allow rules an earlier xsm added and no longer wants")
    elif state == "added" or not quiet:
        print("  allow rules: %s (the xsm skill, the approval forms and the messaging commands and "
              "tools; so Claude's auto and default modes never stop a message or its ask)" % state)
    inbound = install.set_inbound(home)
    if inbound == "set":
        print("  crossSessionInbound: set to \"accept\" (Claude delivers a message from another "
              "of your sessions whatever the two permission modes are)")
    elif inbound.startswith("kept:"):
        print("  crossSessionInbound: this home says \"%s\", which is yours, so it stays; Claude "
              "will %s the messages from your other sessions" % (
                  inbound[5:], "hold for you" if inbound[5:] == "hold" else inbound[5:]))
    if install.refresh_statusline(home):
        print("  statusLine: now runs the installed runtime")


def _settings_invalid_note(home: str) -> str:
    """A Claude settings file xsm cannot read is left as it is, and named."""
    return ("  %s is not valid JSON, so xsm left it as it is and added no allow rules; fix it, "
            "then run `xsm install --refresh`" % _home_tilde(install.settings_invalid(home) or home))


def _print_retired(home: str, gone: list) -> None:
    if gone:
        print("  removed %d per-command file(s) from before /xsm <command>: %s" % (
            len(gone), ", ".join(os.path.basename(p) for p in gone)))


def cmd_uninstall(args) -> int:
    targets = [(h, "claude") for h in (args.claude_home or [])] + \
              [(h, "codex") for h in (args.codex_home or [])]
    targets = targets or [(h["path"], h["runtime"]) for h in config.installable_homes()]
    failed = False
    for home, runtime in targets:
        try:
            mcp_removed = install.remove_mcp(home, runtime)
        except (OSError, ValueError) as exc:
            print("%s: uninstall incomplete: %s; hooks and remaining components retained" % (
                home, _display_text(str(exc))), file=sys.stderr)
            failed = True
            continue
        result = install.remove(home, runtime)
        if mcp_removed:
            print("%s: removed the MCP server" % home)
        gone = install.remove_retired(home)
        if gone:
            print("%s: removed %d command file(s) from an earlier version" % (home, len(gone)))
        if install.remove_skill(home):
            print("%s: unlinked the skill" % home)
        if runtime == "claude":
            if install.remove_statusline(home):
                print("%s: removed the xsm statusLine" % home)
            if install.remove_inbound(home):
                print("%s: removed the crossSessionInbound xsm set" % home)
            if install.remove_form_tools(home):
                print("%s: removed the xsm skill, approval-form tools, asking commands and "
                      "messaging rules from permissions.allow" % home)
        print("%s: removed %s xsm hook group(s)%s" % (
            result.get("file"), result.get("removed", 0),
            "" if not result.get("error") else " (%s)" % result["error"]))
    if not failed:
        _uninstall_runtime(targets)
    return USAGE if failed else OK


def _uninstall_runtime(done: list) -> None:
    """What uninstall leaves of the runtime (2026-10-02): the `xsm` link on PATH goes
    when it points into a copy and no other home keeps xsm's hooks; the copies
    themselves are a folder for the person to delete once no session runs from it."""
    gone = {os.path.realpath(os.path.expanduser(h)) for h, _ in done}
    left = [h for h in config.installable_homes() if os.path.realpath(h["path"]) not in gone
            and os.path.isdir(h["path"]) and any(
                a["action"] != "add" for a in install.plan(h["path"], h["runtime"]).get("actions", []))]
    if left:
        return
    if install.remove_cli():
        print("removed the ~/.local/bin/xsm link to the runtime copy")
    if os.path.isdir(install.runtime_dir()):
        print("%s still holds the runtime copies the hooks ran from: delete that folder once no "
              "session runs from it" % _home_tilde(install.runtime_dir()))


def cmd_doctor(args) -> int:
    from . import setup_flow
    report = install.doctor()
    report["policy"] = policy.report()
    report["policy_health"] = config.policy_health()
    report["unfinished_handovers"] = _unfinished_handovers()
    try:
        report["setup"] = setup_flow.doctor_report(report)
    except (OSError, ValueError) as err:
        report["setup"] = {"status": "unavailable", "error": type(err).__name__,
                           "active_probe":"not-run","homes": []}
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=1))
        return OK
    if getattr(args, "table", False):
        print("\n".join(_md_table(["check", "result"], _doctor_rows(report))))
        return OK
    print("xsm        %s" % (report.get("version") or "?"))
    cli = report.get("cli")
    if cli:
        print("cli        %s" % install.cli_text(cli))
        for other in cli.get("on_path") or []:
            print("cli        also on PATH as %s: %s" % (other["via"], install.cli_text(other)))
    print("state      %s" % report["xsm_home"])
    for line in _runtime_lines(report.get("runtime") or {}):
        print("runtime    %s" % line)
    if report.get("policy"):
        print("policy     %s" % _policy_note(report["policy"]))
    if report["policy_health"]["health"] != "healthy":
        print("policy     %s (new grants disabled): %s" % (report["policy_health"]["source"], report["policy_health"]["error"]))
    for check, result in _doctor_rows(report):
        if check in ("setup", "setup flow", "readback", "ownership", "supply", "profile copies"):
            print("%-10s %s" % (check, result))
    print("python     %s%s" % (report["interpreter"], "" if report["interpreter_ok"] else "  TOO OLD"))
    versions = report.get("codex_binaries") or []
    if not versions:
        print("codex      not found on PATH")
    for path, note in versions:
        broken = note.startswith("does not run")
        print("codex      %-45s %s%s" % (_home_tilde(path), note,
                                         "  <- xsm skips this one" if broken else ""))
    print("sessions   %s" % _sessions_note(report["sessions"]))
    if report.get("probes"):
        print("probes     %s" % _probes_note(report["probes"]))
    print("hooks      %d decision(s) recorded, %d internal error(s)"
          % (report["decisions_seen"], report["hook_errors_recent"]))
    print("held       %d message(s)" % report["held"])
    print("native     %s" % _native_note(report))
    for row in report.get("unfinished_handovers") or []:
        print("handover   %s" % row["note"])
    for pid, folder in report.get("orphaned_servers") or []:
        print("orphaned   %s" % _orphan_note(pid, folder))
    for plan in report["installs"]:
        if plan.get("error"):
            print("install    %s: %s" % (plan["file"], plan["error"]))
            continue
        states = ", ".join("%s:%s" % (a["event"], a["action"]) for a in plan["actions"])
        print("install    %-45s %s" % (plan["file"], states))
        for line in _hook_form_lines(plan):
            print("hooks      %s" % line)
    for home in report.get("gone") or []:
        print("gone       %s: deleted; forget it with `xsm homes remove %s`" % (_home_tilde(home), home))
    for home, trust in (report.get("codex_trust") or {}).items():
        if not trust:
            print("codex      %s: xsm hooks not installed" % home)
            continue
        missing = [e for e, ok in trust.items() if not ok]
        print("codex      %s: hooks %s" % (home, ("trusted" + CONTENT_HASH_NOTE
                                                  if install.codex_content_hashed(home) else "trusted")
              if not missing else
              "NOT trusted for %s — start codex there and choose 'Trust all and continue'"
              % ", ".join(missing)))
    if not report.get("tmux"):
        print("tmux       not found: `xsm spawn` needs it (messaging does not)")
    for home, plugin in (report.get("plugins") or {}).items():
        if plugin:
            missing = (report.get("plugin_missing_hooks") or {}).get(home)
            root = (report.get("plugin_roots") or {}).get(home)
            older = (report.get("plugin_older") or {}).get(home)
            print("plugin     %-45s xsm %s%s%s%s" % (
                _home_tilde(home), plugin, " at %s" % root if root else "",
                "  " + older if older else "",
                ("  " + install.plugin_outdated_note(missing, home)) if missing else ""))
    for home, missing in (report.get("allow_missing") or {}).items():
        if missing:
            print("allow      %s" % _allow_note(home, missing))
    for home in report.get("settings_invalid") or {}:
        print("allow      %s" % _settings_invalid_note(home).strip())
    for home, value in (report.get("inbound") or {}).items():
        note = _inbound_note(home, value, report.get("policy") or {})
        if note:
            print("inbound    %s" % note)
    for home, files in (report.get("stale") or {}).items():
        if files:
            print("stale      %s: %d file(s) behind the repo; refresh with `xsm install --refresh`"
                  % (_home_tilde(home), len(files)))
    runtimes = {h["path"]: h.get("runtime") for h in config.homes()}
    for home, files in (report.get("leftovers") or {}).items():
        if files and runtimes.get(home) == "codex":
            print("leftover   %s: %s from an earlier `xsm install` beside the plugin; its hooks run "
                  "twice and the second refuses every message. Remove with `xsm install --refresh`"
                  % (_home_tilde(home), ", ".join(_home_tilde(f) for f in files)))
        elif files:
            print("leftover   %s: a skills/xsm from an earlier `xsm install`; bare /xsm goes to "
                  "it, not to the plugin. Remove with `xsm uninstall --claude-home %s`"
                  % (_home_tilde(home), _home_tilde(home)))
    for home, files in (report.get("retired") or {}).items():
        if files:
            print("retired    %s: %d per-command file(s) from before /xsm <command>; clear them "
                  "with `xsm install --refresh`" % (_home_tilde(home), len(files)))
    if not report.get("xsm_on_path"):
        print("path       `xsm` is not on PATH; the skill runs it by that name "
              "(ln -s %s ~/.local/bin/xsm)" % install.launcher())
    for line in _stuck_lines(report.get("stuck") or {}):
        print("stuck      %s" % line)
    for note in report["limits"]:
        print("limit      %s" % note)
    return OK


def _sessions_note(sessions: dict) -> str:
    """The counts first, as they have always read; then what is stopped, how long
    pointers are kept, and when the last prune finished."""
    last = sessions.get("last_prune")
    return ("%(registered)d registered, %(live)d live, %(unregistered)d unregistered; "
            "%(stopped)d stopped, pointers kept %(retention_days)g days, last pruned "
            % sessions) + ("never" if last is None else
                           time.strftime("%Y-%m-%d %H:%M", time.localtime(last)))


def _probes_note(missed: dict) -> str:
    return ("%s did not answer (a timeout, a spent budget or a stalled folder), so the "
            "session counts above may be incomplete" % _missed_text(missed))


def _stuck_lines(stuck: dict) -> list:
    """What is waiting on someone. Each of these cost an investigation once."""
    lines = []
    for req in stuck.get("approvals") or []:
        if req.get("parent"):
            lines.append("%s has waited %ds for a yes or no from you: %s (the session that "
                         "started it asks you and runs `xsm approve %s`)" % (
                             req.get("worker"), req.get("waiting_s"), req.get("tool"),
                             req.get("id")))
        else:        # no session started it, and only a session's parent asks about a worker
            lines.append("%s has waited %ds for approval from whoever started it: %s [%s] (no "
                         "session did, so only a person at a terminal can answer)" % (
                             req.get("worker"), req.get("waiting_s"), req.get("tool"),
                             req.get("id")))
    for row in stuck.get("undelivered") or []:
        lines.append("%s -> %s is still queued: %s" % (
            (row.get("from") or {}).get("name"), (row.get("to") or {}).get("name"), row.get("id")))
    for row in stuck.get("uncertain") or []:
        lines.append("%s -> %s may or may not have arrived: %s (xsm status %s)" % (
            (row.get("from") or {}).get("name"), (row.get("to") or {}).get("name"), row.get("id"),
            row.get("id")))
    for reason, count in sorted((stuck.get("send_failures") or {}).items()):
        lines.append("%d send(s) failed with %s" % (count, reason))
    for rec in stuck.get("threads_replaced") or []:
        lines.append("%s [%s] is a Codex thread its TUI has left; it reads nothing" % (
            rec.get("name"), rec.get("ref")))
    return lines


# From this version on the MCP server loads every module at start (mcp.preload),
# so one running from a removed folder keeps working on its old version.
PRELOADS_FROM = "0.4.9"


def _orphan_note(pid: int, folder: str) -> str:
    """A server whose folder a plugin update removed: broken before 0.4.9, only
    old after it (issue #6)."""
    version = os.path.basename(folder)
    if version[:1].isdigit() and install.version_key(version) >= install.version_key(PRELOADS_FROM):
        return ("xsm MCP server pid %d still runs %s (its folder was removed; it keeps working); "
                "restart that session to use the installed version" % (pid, version))
    return ("xsm MCP server pid %d runs from %s, which was removed; its xsm tools fail until "
            "that session restarts" % (pid, _home_tilde(folder)))


def _allow_note(home: str, missing: list) -> str:
    """A Claude home whose settings lack the rules that let the agent ask
    (issue #9): auto mode can refuse the skill or the command before xsm asks.
    Only `xsm install --refresh` writes them (never a hook), and the agent runs it.
    Whether this home runs in auto mode is not knowable from here (a flag, a
    project setting or Shift+Tab turns it on per session), so it says it only
    matters there (2026-10-01)."""
    return ("%s: %d xsm allow rule(s) missing from settings.json (the skill, the approval "
            "forms, the commands that ask you, and the messaging commands and tools). Claude's "
            "auto mode and default mode can stop the agent on them, before xsm asks you or "
            "before a message goes; your agent can add them by running `xsm install --refresh`"
            % (_home_tilde(home), len(missing)))


def _runtime_lines(rt: dict) -> list:
    """Which runtime the installed hooks run from, and whether the checkout it
    was copied from has moved on (the agent then runs `install --refresh`)."""
    if rt.get("mode") == "checkout":
        return ["the checkout %s (policy runtime=checkout, or --dev): the hooks, the MCP server "
                "and `xsm` run from it, and a session macOS keeps out of that folder cannot run "
                "them; delete the `runtime` line in ~/.xsm/config.json (and unset XSM_RUNTIME), "
                "then `xsm install --refresh`, to move them to a copy"
                % _home_tilde(rt.get("running_from") or "")]
    snap = rt.get("snapshot")
    if not snap:
        if rt.get("in_place"):
            return ["this CLI runs from %s, a copy already" % _home_tilde(rt.get("running_from"))]
        return ["no copy installed: the hooks, the MCP server and `xsm` run from the checkout %s, "
                "and a session macOS keeps out of that folder cannot run them; your agent can "
                "run `xsm install --refresh` to make a copy under ~/.xsm/runtime"
                % _home_tilde(rt.get("running_from") or "")]
    stamp = snap.get("describe") or (snap.get("rev") or "")[:7]
    out = ["snapshot %s (xsm %s) at %s, copied from %s%s" % (
        snap.get("id"), snap.get("version") or "?", _home_tilde(snap.get("path") or ""),
        _home_tilde(snap.get("source") or "?"), " at %s" % stamp if stamp else "")]
    checkout = rt.get("checkout")
    if checkout and checkout.get("gone"):
        out.append("the checkout %s it was copied from is gone; the copy keeps working"
                   % _home_tilde(checkout["path"]))
    elif checkout and not checkout.get("same"):
        ahead = checkout.get("ahead")
        out.append("the checkout %s is %s the copy: your agent can update it by running `%s "
                   "install --refresh`" % (
                       _home_tilde(checkout["path"]),
                       "%d commit(s) ahead of" % ahead if ahead else "different from",
                       os.path.join(checkout["path"], "bin", "xsm")))
    return out


def _policy_note(values: dict) -> str:
    """Every switch and its value (policy.py, config.POLICY_DEFAULTS; set in
    config.json or XSM_<NAME>); the ones moved off their open default are named,
    so a machine put back on the old rules says so."""
    shown = " ".join("%s=%s" % (k, str(v).lower()) for k, v in sorted(values.items()))
    base = policy.defaults()
    changed = sorted(k for k, v in values.items() if v != base.get(k))
    return shown + ("  (not the default: %s)" % ", ".join(changed) if changed else "")


def _hook_form_lines(plan: dict) -> list:
    """What the hook commands in a Claude home's settings.json can do to a person:
    the old forms are `python <script>`, whose status 2 for a script it cannot
    open is "block" to Claude Code (2026-10-01)."""
    if plan.get("runtime") != "claude":
        return []
    forms = {f for a in plan.get("actions", []) for f in a.get("forms", [])}
    gone = sorted({s for a in plan.get("actions", []) for s in a.get("gone", [])})
    where = _home_tilde(plan.get("file") or "")
    out = []
    if "unguarded" in forms:
        out.append("%s: a hook here is the old `python <script>` form. If python cannot open the "
                   "script (a folder macOS denies a session, a moved checkout) it exits 2 and "
                   "Claude BLOCKS every prompt. Your agent can replace it by running "
                   "`xsm install --refresh`" % where)
    elif "guarded" in forms:
        out.append("%s: a hook here is the `python <script> || exit 1` form. It no longer blocks "
                   "a prompt, but stops working when that python or path goes away. Your agent "
                   "can replace it by running `xsm install --refresh`" % where)
    if gone:
        out.append("%s: the hook script %s is gone, so those hooks fail on every event; `xsm "
                   "install --refresh`" % (where, ", ".join(_home_tilde(s) for s in gone)))
    return out


def _inbound_note(home: str, value, changed: dict) -> str | None:
    """What a Claude home's crossSessionInbound means for the messages it gets, or
    None when it is "accept" or xsm was told to leave it."""
    if value == "accept" or changed.get("claude_inbound") == "leave":
        return None
    where = _home_tilde(home)
    if value is None:
        return ("%s: crossSessionInbound is not set, so Claude holds a message from a session in "
                "another permission mode for its user; your agent can run `xsm install "
                "--refresh`, which sets \"accept\" (the setting is documented from Claude Code "
                "2.1.224)" % where)
    return ("%s: crossSessionInbound is \"%s\"%s, so Claude %s messages from your other "
            "sessions; `xsm install` leaves a value that is set" % (
                where, value, " (yours)" if value in ("hold", "refuse") else
                ", which Claude does not recognize",
                "drops" if value == "refuse" else "holds"))


def _native_note(report: dict) -> str:
    """How the gate treats Claude's own messages (no xsm header), ADR-0013."""
    if report.get("strict_peers"):
        return "Claude messages without an xsm header are all held (strict_peers)"
    off_machine = ("from off it they are held (remote_native)"
                   if (report.get("policy") or {}).get("remote_native") == "hold" else
                   "from off it they pass, with a note naming where they came from")
    return ("Claude messages without an xsm header pass from this machine, whatever the scope; "
            + off_machine)


def _unfinished_handovers() -> list:
    """Handovers a crash left `moving`: what is done, and the command that
    finishes them (the summary the record kept is used, so any text will do)."""
    from . import handover
    try:
        rows = handover.unfinished()
    except (OSError, ValueError, TypeError):
        return []
    out = []
    for rec in rows:
        done = [s for s in handover.STEPS if s in (rec.get("steps") or {})]
        left = [s for s in handover.STEPS if s not in done]
        out.append({"from": rec.get("from"), "to": rec.get("to"), "done": done, "left": left,
                    "note": "%s -> %s did not finish (left: %s); finish it from the old session with "
                            "`xsm handover ref:%s --summary \"resume\"` (it keeps the summary it began with)"
                            % (handover.label(rec.get("from") or {}), handover.label(rec.get("to") or {}),
                               ", ".join(left) or "the letter", (rec.get("to") or {}).get("ref"))})
    return out


def _doctor_rows(report: dict) -> list:
    rows = [("state", _home_tilde(report["xsm_home"])),
            ("python", report["interpreter"] + ("" if report["interpreter_ok"] else " **TOO OLD**")),
            ("codex", report["codex_binary"] or "not found on PATH"),
            *[(item["runtime"], "%s; xsm binding in %s: %s%s" % (
                _home_tilde(item["cli"]), _home_tilde(item["home"]), item["binding"],
                "" if item["binding"] == "managed" else
                "; to connect it: xsm protocol install %s --home %s" % (item["runtime"], _home_tilde(item["home"]))))
              for item in report.get("host_clis") or []],
            ("sessions", _sessions_note(report["sessions"]))]
    for group in report.get('session_profiles', []):
        copies = ['%s (%s%s%s)' % (item['address'], item['state'], ', retired' if item['retired'] else '',
                  ', forwarding %s; owner %s (%s)' % (item['forwarding'], item['current_owner'], item['owner_state'])
                  if item.get('forwarding') else '') for item in group['copies']]
        rows.append(('profile copies', group['runtime'] + ': ' + '; '.join(copies)))
    if report.get("probes"):
        rows.append(("probes", _probes_note(report["probes"])))
    rows += [("hooks", "%d decision(s) recorded, %d internal error(s)"
              % (report["decisions_seen"], report["hook_errors_recent"])),
             ("held", "%d message(s)" % report["held"]),
             ("native", _native_note(report))]
    for row in report.get("unfinished_handovers") or []:
        rows.append(("handover", row["note"]))
    if report.get("cli"):
        rows.insert(0, ("cli", install.cli_text(report["cli"])))
    for line in _runtime_lines(report.get("runtime") or {}):
        rows.append(("runtime", line))
    if report.get("policy"):
        rows.append(("policy", _policy_note(report["policy"])))
    health = report.get("policy_health") or {}
    if health and health.get("health") != "healthy":
        rows.append(("policy health", "%s (new grants disabled): %s" % (health.get("source"), health.get("error"))))
    setup = report.get("setup") or {}
    if setup:
        rows.append(("setup", "%s; active probe %s" % (
            setup.get("status", "unknown"),
            setup.get("active_probe", "not-run"))))
        supply = setup.get("supply") or {}
        rows.append(("supply", "checksum=%s signature=%s license=%s" % (
            supply.get("checksum", "unknown"), supply.get("signature", "unknown"), supply.get("license", "unknown"))))
        for home in setup.get("homes", []):
            label = "%s home=%s" % (home["runtime"], home["home_id"][:12])
            flow = home.get("flow") or {}
            rows.append(("setup flow", "%s id=%s generation=%s status=%s" % (
                label, flow.get("flow_id", "unknown"), flow.get("generation", "unknown"), flow.get("status", "unknown"))))
            rows.append(("readback", "%s trust=%s process=%s socket=%s mcp=%s first-roundtrip=%s" % (
                label, home["trust"], home["process"], home["socket"], home["mcp"], home["first_roundtrip"])))
            ownership = home.get("ownership")
            rows.append(("ownership", "%s %s" % (label, ", ".join(sorted(ownership)) if isinstance(ownership, dict) else "unknown")))
    for pid, folder in report.get("orphaned_servers") or []:
        rows.append(("orphaned", _orphan_note(pid, folder)))
    for plan in report["installs"]:
        rows.append(("install", "%s: %s" % (_home_tilde(plan["file"]), plan["error"])
                     if plan.get("error") else "%s: %s" % (
                         _home_tilde(plan["file"]),
                         ", ".join("%s %s" % (a["event"], a["action"]) for a in plan["actions"]))))
        for line in _hook_form_lines(plan):
            rows.append(("hooks", line))
    for home, trust in (report.get("codex_trust") or {}).items():
        missing = [e for e, ok in (trust or {}).items() if not ok]
        rows.append(("codex trust", "%s: %s" % (_home_tilde(home), (
            "xsm hooks not installed" if not trust else
            ("hooks trusted" + (CONTENT_HASH_NOTE if install.codex_content_hashed(home) else ""))
            if not missing else
            "**NOT trusted** for %s: start codex there and choose 'Trust all and continue'"
            % ", ".join(missing)))))
    for home, missing in (report.get("plugin_missing_hooks") or {}).items():
        if missing:
            rows.append(("plugin", "%s: %s" % (_home_tilde(home),
                                               install.plugin_outdated_note(missing, home))))
    for home, older in (report.get("plugin_older") or {}).items():
        if older:
            rows.append(("plugin", "%s: xsm %s at %s, %s" % (
                _home_tilde(home), report["plugins"][home], report["plugin_roots"][home], older)))
    for home, missing in (report.get("allow_missing") or {}).items():
        if missing:
            rows.append(("allow", _allow_note(home, missing)))
    for home in report.get("settings_invalid") or {}:
        rows.append(("allow", _settings_invalid_note(home).strip()))
    for home, value in (report.get("inbound") or {}).items():
        note = _inbound_note(home, value, report.get("policy") or {})
        if note:
            rows.append(("inbound", note))
    for home, files in (report.get("stale") or {}).items():
        if files:
            rows.append(("stale", "%s: %d file(s) behind; refresh with `xsm install --refresh`"
                         % (_home_tilde(home), len(files))))
    runtimes = {h["path"]: h.get("runtime") for h in config.homes()}
    for home, files in (report.get("leftovers") or {}).items():
        if files:
            rows.append(("leftover", "%s: %s from an earlier `xsm install` beside the plugin; "
                         "remove with %s" % (
                             _home_tilde(home), ", ".join(_home_tilde(f) for f in files),
                             "`xsm install --refresh`" if runtimes.get(home) == "codex"
                             else "`xsm uninstall --claude-home %s`" % _home_tilde(home))))
    for note in report["limits"]:
        rows.append(("limit", note))
    return rows


def cmd_selftest(args) -> int:
    """Prove what the hook does with a peer message when its own code breaks: it
    lets it through with a note that it was not checked (policy fail_open, the
    default, user decision 2026-10-01), or refuses it when fail_open is off. A
    person's own prompt is never touched, and no status of 2 comes back."""
    import subprocess
    entry = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "hooks", "xsm-hook.py")
    probe = json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": "selftest",
                        "cwd": os.getcwd(), "prompt": "<cross-session-message from-mode=\"bypass\">\n"
                                                      "[xsm v1 id=selftest]\nhi\n</cross-session-message>"})
    env = dict(os.environ, XSM_FORCE_ERROR="1")
    out = subprocess.run([sys.executable, entry], input=probe, capture_output=True, text=True, env=env)
    blocked = '"decision": "block"' in out.stdout
    noted = not blocked and "could not check" in out.stdout
    closed = not config.policy("fail_open")
    human = subprocess.run([sys.executable, entry], input=json.dumps(
        {"hook_event_name": "UserPromptSubmit", "session_id": "selftest", "cwd": os.getcwd(),
         "prompt": "just me typing"}), capture_output=True, text=True, env=env)
    passed = (blocked if closed else noted) and not human.stdout.strip() \
        and out.returncode != 2 and human.returncode != 2
    print("peer message on a broken hook: %s" % (
        ("blocked (fail_open is off, as set)" if blocked else "PASSED THROUGH") if closed else
        "passed through with a note that it was not checked (good)" if noted else
        "BLOCKED, or passed with no note"))
    print("human prompt on a broken hook: %s" % ("passed (good)" if not human.stdout.strip()
                                                 else "BLOCKED"))
    return OK if passed else USAGE


def cmd_statusline(args) -> int:
    """xsm's line for Claude's statusLine, which runs on every render and calls
    no model. Deliberately cheap: pointer files plus a kill(pid, 0) each, no
    socket probes and no `ps`, so it costs nothing to show continuously.

    With --base, the user's own statusLine (kept at install) runs first with
    the same input and its output goes out unchanged; xsm adds one line under
    it and nothing else — a dashboard or Orca's line stays exactly as it was."""
    raw = "" if sys.stdin.isatty() else sys.stdin.read()
    if getattr(args, "base", None):
        _run_base_statusline(args.base, raw)
    try:
        rows = registry.cheap_records()
    except Exception:                              # a statusline must never break the UI
        print("xsm ?")
        return OK
    # Claude hands a statusLine command the session as JSON on stdin; fall back
    # to the environment when run by hand.
    session_id = os.environ.get("CLAUDE_CODE_SESSION_ID")
    try:
        session_id = (json.loads(raw or "{}") or {}).get("session_id") or session_id
    except ValueError:
        pass
    me = next((r for r in rows if r.get("session_id") == session_id), None)
    others = [r for r in rows if r is not me]
    held = 0
    try:
        held = len([f for f in os.listdir(paths.path(paths.HELD)) if f.endswith(".json")])
    except OSError:
        pass
    parts = ["xsm %d peer%s" % (len(others), "" if len(others) == 1 else "s")]
    if me:
        parts.append("as %s" % (me.get("name") or "ref:%s" % me.get("ref")))
    if held:
        parts.append("%d held" % held)
    parts.extend(_worker_status(me))
    print(" · ".join(parts))
    return OK


def _run_base_statusline(settings_file: str, raw: str) -> None:
    """Print what the user's own statusLine prints. Its failure or slowness
    must not take xsm's line with it, and it must not print xsm's line twice."""
    try:
        original = (install.statusline_base(settings_file) or {}).get("command")
        if not original or install.MARKER in original:
            return
        import subprocess
        out = subprocess.run(["/bin/sh", "-c", original], input=raw, capture_output=True,
                             text=True, timeout=5).stdout
        if out.strip():
            print(out.rstrip("\n"))
    except Exception:                              # a statusline must never break the UI
        pass


def _worker_status(me: dict | None) -> list:
    """The workers this session started, for the statusline: a background one
    has no pane beside you, so this is where you see it is still there and
    whether it is waiting for you. kill(pid, 0) only — no `ps` on every render."""
    try:
        from . import identity
        mine = [w for w in workers.all_workers()
                if not me or w.get("parent_ref") == me.get("ref")]
        if not mine:
            return []
        waiting = {}
        for req in workers.approvals():
            waiting[req.get("worker")] = waiting.get(req.get("worker"), 0) + 1
        shown = []
        for w in mine:
            alive = bool(w.get("pid")) and identity.pid_alive(w["pid"])
            tags = [t for t in ("bg" if w.get("mode") == "background" else "",
                                "" if alive else "gone",
                                "%d asks" % waiting[w["name"]] if waiting.get(w["name"]) else "")
                    if t]
            shown.append("%s%s" % (w["name"], "(%s)" % ",".join(tags) if tags else ""))
        return ["workers " + " ".join(shown)]
    except Exception:                              # a statusline must never break the UI
        return ["workers ?"]


def cmd_owned(args) -> int:
    from . import owned_requests
    me,why=_unsure_caller("operate this conversation's owned workers")
    if why or not me:
        print(why or "owned workers require a registered native conversation",file=sys.stderr)
        return REFUSED
    try:
        from . import owned_service
        if args.action == 'run' and (not args.text or not args.work):
            print("run requires --text and --work", file=sys.stderr)
            return USAGE
        if args.action in ('retry', 'reconcile') and not args.request_id:
            print("reply recovery requires --request-id", file=sys.stderr)
            return USAGE
        if args.action == 'cancel' and not args.request_id:
            print('cancel requires --request-id', file=sys.stderr)
            return USAGE
        result = owned_service.execute(me, {"action": args.action, "name": args.name,
            "runtime": args.runtime, "dir": args.dir, "home": args.home, "model": args.model,
            "effort": args.effort, "grant": args.grant, "text": args.text, "work_context": args.work,
            "request_id": args.request_id, "independent": args.fresh})
    except (workers.WorkerError,owned_requests.OwnedError,ValueError) as exc:
        print(str(exc),file=sys.stderr)
        return REFUSED
    print(_readable_json(result))
    return OK if result.get("status") in (None,"published","requests") or (
        args.action == 'cancel' and result.get('status') == 'cancelled') else UNCONFIRMED


def cmd_spawn(args) -> int:
    caller = registry.me()
    if args.once and not args.task:
        print("refused: --once stops the worker when its answer to --task arrives, so it "
              "needs --task", file=sys.stderr)
        return USAGE
    if args.task and not caller:
        print("refused: --task needs a registered session to send it from and to report back "
              "to; run spawn from a session", file=sys.stderr)
        return REFUSED
    # The id is on record before the task leaves, so the answer can never
    # arrive ahead of it (a `once` worker stops only on that exact answer).
    task = {"id": envelope.new_id(), "text": args.task} if args.task else None
    try:
        worker = workers.spawn(args.runtime, name=args.name, model=args.model, effort=args.effort,
                               cwd=args.dir, home=args.home, once=args.once,
                               background=args.background,
                               approval_timeout=args.approval_timeout,
                               wait=args.wait, caller=caller, max_depth=args.max_depth,
                               full_access=args.full_access, trust_hooks=args.trust_hooks,
                               grant=args.grant, task=task, retry_of=args.retry_of)
    except workers.WorkerError as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return REFUSED
    where = ("tmux pane %s" if worker["mode"] == "pane" else
             "background, tmux " + workers.BACKGROUND_SESSION + " %s") % worker.get("pane")
    print("started %s (%s, %s%s) [%s] in %s" % (
        worker["name"], worker["runtime"], where,
        ", model %s" % worker["model"] if worker.get("model") else "",
        worker.get("ref") or "not registered yet", worker["cwd"]))
    if worker.get("waiting"):
        return _spawn_waiting_for_trust(worker)
    if task:
        result = workers.send_task(worker, task, caller, wait=args.task_wait)
        print("task %s: %s%s" % (result.msg_id or "-", result.status,
                                 ": " + result.reason if result.reason else ""))
    print("stop it: xsm stop %s" % worker["name"])
    if worker.get("once"):
        print("it stops by itself once its answer to the task reaches this session")
    return OK


def _spawn_waiting_for_trust(worker: dict) -> int:
    """The worker stopped at a folder-trust screen. A person at this terminal
    answers here; an agent is told to put the question to its user now."""
    req_id = worker["waiting"]
    question = "%s asks to trust %s" % (worker["name"], worker["cwd"])
    if workers.human_terminal():
        with open("/dev/tty", "w") as tty_out, open("/dev/tty") as tty_in:
            tty_out.write("%s. Trust it? Type yes to trust: " % question)
            tty_out.flush()
            yes = tty_in.readline().strip().lower() == "yes"
        workers.answer(req_id, yes, None if yes else "the person said no")
        print("%s; the worker %s" % ("trusted" if yes else "not trusted",
                                     "carries on" if yes else "is being stopped"))
        return OK if yes else REFUSED
    print("waiting: %s. Call the xsm_approve MCP tool with id %s now: it puts the question to "
          "your user. Do not decide it yourself. Once they answer, the worker %s on its own%s."
          % (question, req_id, "starts" , ", and its task goes to it" if worker.get("pending_task")
             else ""))
    return UNCONFIRMED


def cmd_worker_finish(args) -> int:
    return workers.finish(args.name)


def cmd_reap(args) -> int:
    if args.after_pid:
        from . import identity
        deadline = time.time() + 120
        while identity.pid_alive(args.after_pid) and time.time() < deadline:
            time.sleep(0.5)
    for name, why in workers.reap():
        print("stopped %s: %s" % (name, why))
    return OK


def cmd_workers(args) -> int:
    if getattr(args, "policy", False):
        print("what a background worker does without asking (PROTOCOL 5.5):")
        for name, rule in workers.WORKER_POLICY.items():
            print("  %-6s %s" % (name, rule))
        print("  claude tools: %s" % ", ".join(
            list(workers.CLAUDE_WORKER_TOOLS) + list(workers.CLAUDE_WORKER_MCP)))
        print("  codex:        -s workspace-write -a never, xsm store writable, MCP approved")
        return OK
    if getattr(args, "action", "list") == "read":
        return _cmd_workers_read(args)
    return _cmd_workers(args)


def _cmd_workers_read(args) -> int:
    """The worker's screen, for a caller that cannot go to its pane."""
    if not args.name:
        print("which worker? xsm workers read <name>", file=sys.stderr)
        return USAGE
    try:
        text = workers.screen(args.name, args.lines)
    except workers.WorkerError as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return REFUSED
    print(text if text.strip() else "(no screen: the tmux pane is gone)")
    return OK


def _cmd_workers(args) -> int:
    for name, why in workers.reap():
        print("stopped %s: %s" % (name, why))
    rows = workers.all_workers()
    if not rows:
        print("no workers")
        return OK
    for w in rows:
        # A worker that has already answered its task says how it ended, so a
        # caller reading this list does not have to look the task up.
        done = ledger.status(w.get("task_id") or "").get("outcome") if w.get("task_id") else None
        print("%s [%s] %s %s %s %s depth %s/%s%s%s%s%s" % (
            w["name"], w.get("ref"), w["runtime"], w["mode"], workers.state(w),
            w.get("model") or "-", w.get("depth", 1), w.get("max_depth", 1),
            "  once" if w.get("once") else "", "  task %s" % done if done else "",
            "  FULL-ACCESS" if w.get("full_access") else "",
            "  hooks-untrusted" if w.get("trust_hooks") else ""))
    return OK


def cmd_attempts(args) -> int:
    """What has been tried and how it went. `clear` is a person's: an agent that
    could lift its own limit does not have one."""
    from . import attempts
    if args.action == "clear":
        if not args.key:
            print("which lineage? xsm attempts clear <key>", file=sys.stderr)
            return USAGE
        why = _person_or_refuse(
            "clearing the attempts of %s (tell them what failed and what the worker said it "
            "needed)" % args.key, "no", ask=("attempts-clear", args.key))
        if why:
            print("refused: %s" % why, file=sys.stderr)
            return REFUSED
        print("cleared %s" % args.key if attempts.clear(args.key) else "no such lineage %s"
              % args.key)
        return OK
    if args.action == "show":
        rec = attempts.read(args.key or "")
        if not rec:
            print("no such lineage", file=sys.stderr)
            return REFUSED
        print(json.dumps(rec, ensure_ascii=False, indent=1) if args.json else
              "\n".join(["%s  %s  %s" % (rec["key"], rec.get("cwd"), rec.get("text"))] +
                        ["  %s %s %s" % (time.strftime("%m-%d %H:%M", time.localtime(t.get("t", 0))),
                                         t.get("worker"), t.get("outcome") or "no answer")
                         for t in rec.get("tries") or []]))
        return OK
    rows = attempts.all_records()
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return OK
    if not rows:
        print("nothing tried yet")
        return OK
    for rec in rows:
        failed = attempts.failures(rec["key"])
        print("%s  %d try/tries, %d failure(s) since the last success  %s" % (
            rec["key"], len(rec.get("tries") or []), failed,
            (rec.get("text") or "").replace("\n", " ")[:50]))
    return OK


def cmd_stop(args) -> int:
    try:
        if not args.internal:           # the hook's own once-stop is not a framework's call
            workers.refuse_inside_framework()
        worker = workers.stop(args.name, user_requested=not args.internal)
    except workers.WorkerError as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return REFUSED
    print("stopped %s and removed its records" % worker["name"])
    return OK


def cmd_attach(args) -> int:
    try:
        return workers.attach(args.name)
    except workers.WorkerError as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return REFUSED


def cmd_approvals(args) -> int:
    rows = workers.approvals()
    if not rows:
        print("no approvals waiting")
        return OK
    for r in rows:
        print("[%s] %s asks: %s  (xsm approve %s | xsm deny %s)" % (
            r["id"], r["worker"], r["summary"], r["id"], r["id"]))
    return OK


def cmd_answer(args) -> int:
    approve = args.command == "approve"
    approver = None
    expected_fingerprint = None
    if approve:
        req = next((r for r in workers.approvals() if r["id"] == args.id), None)
        if req is None:
            print('refused: no pending approval request %s' % args.id, file=sys.stderr)
            return REFUSED
        expected_fingerprint = workers.approval_fingerprint(
            req, workers.load(req.get('worker') or '') or {}, include_display=True)
        if req and not workers.human_terminal():
            # The agent asks and runs it; their reply is the decision (user
            # decision, 2026-10-01). Denying narrows, so anyone may. Only the
            # session that started the worker asks about it, as MCP
            # `xsm_approve` does (workers.answer_asked).
            caller_ref = (registry.me() or {}).get("ref")
            parent = (workers.load(req.get("worker") or "") or {}).get("parent_ref")
            if not parent:
                print("refused: request %s belongs to a worker no session started; it waits for "
                      "the person who started it" % req["id"], file=sys.stderr)
                return REFUSED
            if not caller_ref or caller_ref != parent:
                print("refused: request %s belongs to a worker another session started; only "
                      "that session asks its user about it" % req["id"], file=sys.stderr)
                return REFUSED
            why = _person_or_refuse("approving worker %s's request [%s]: %s" % (
                req["worker"], req["id"], req["summary"]), "xsm_approve",
                ask=("approve", req["id"]), binding={'worker_approval': expected_fingerprint})
            if why:
                print("refused: %s" % why, file=sys.stderr)
                return REFUSED
            approver = _by()
        if req and workers.human_terminal():
            # Separate read and write handles: a tty opened "r+" in text mode
            # is not seekable and Python refuses it.
            with open("/dev/tty", "w") as tty_out, open("/dev/tty") as tty_in:
                tty_out.write("%s asks: %s\nType yes to approve: " % (req["worker"], req["summary"]))
                tty_out.flush()
                if tty_in.readline().strip().lower() != "yes":
                    print("not approved")
                    return REFUSED
    try:
        req = workers.answer(args.id, approve, args.reason, approver=approver,
                             expected_fingerprint=expected_fingerprint)
    except workers.WorkerError as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return REFUSED
    print("%s %s: %s" % (req["status"], req["id"], req["summary"]))
    return OK


def _decided_by_reply(me: dict | None, what: str, mcp_tool: str, ask: tuple) -> dict | None:
    """A person's decision made through their reply (user decision,
    2026-10-01): the author is the person, with their words. None after
    printing the ask when there is no reply yet."""
    why = _person_or_refuse(what, mcp_tool, ask=ask)
    if why:
        print("refused: %s" % why, file=sys.stderr)
        return None
    return {"kind": "human", "name": os.environ.get("USER") or "person", "via": "verdict",
            "verdict": _verdict, "asked_by": (me or {}).get("ref"),
            "runtime": (me or {}).get("runtime")}


def cmd_doc(args) -> int:
    from . import doc, doc_service
    try:
        me = registry.me() if args.action == 'add' else None
        author = None
        arguments = {"action": args.action, "doc": args.doc}
        if args.action == "add":
            body = open(args.file, encoding="utf-8").read() if args.file else (args.text or "")
            author = doc.author_here(me)
            if "endorsed" in (args.tag or []) and author.get("kind") != "human":
                author = _decided_by_reply(me, "endorsing in %s: %s" % (args.doc, body[:120]),
                                           "xsm_doc_endorse",
                                           ("endorse", consent.digest(args.doc, body, args.parent)))
                if author is None:
                    return REFUSED
            arguments.update(text=body, tags=args.tag or ["result"], parents=args.parent or [])
        elif args.action == "next":
            arguments['limit'] = args.limit
        elif args.action == "show":
            arguments['node'] = args.node
        result = doc_service.execute(me, arguments, author=author, base=os.getcwd())
        if args.action == "add":
            node = result['node']
            print("added node %s [%s] to %s" % (node["id"], ", ".join(node["tags"]),
                                                 os.path.basename(doc.nodes_dir(args.doc))))
        elif args.action == "render":
            print("rendered %s from %d node(s)" % (args.doc, result['nodes']))
        elif args.action == "log":
            print(doc.log(result['nodes']) or "(no nodes)")
        elif args.action == "next":
            if args.json:
                print(json.dumps({k: v for k, v in result.items() if k != 'text'}, ensure_ascii=False, indent=1))
            else:
                print(result['text'])
        elif args.action == "leaves":
            print("\n".join(doc._one_line(n) for n in result['nodes']) or "(no nodes)")
        elif args.action == "show":
            print(doc._serialize(result['node']))
    except (doc.DocError, OSError) as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return REFUSED
    return OK


def cmd_remote(args) -> int:
    from . import remote
    try:
        if args.action == "add":
            if not workers.human_terminal():
                g = workers.use_grant(args.grant, registry.me(), "remote:%s" % args.host,
                                      _here(args), ["remote"])
            if not args.host or not args.project:
                raise remote.RemoteError("usage: xsm remote add <ssh host> --project <name> "
                                         "[--remote-project <name>] [--reach-me-as <name>]")
            entry = remote.add(args.host, args.project, args.remote_project, args.reach_me_as,
                               args.remote_xsm, here=_here(args))
            print("paired %s: project %s here <-> %s there; both directions reach"
                  % (entry["peer"], entry["local_project"], entry["remote_project"]))
        elif args.action == "accept":
            if not os.environ.get("SSH_CONNECTION"):
                raise remote.RemoteError("accept runs on the far side of `xsm remote add`, over SSH")
            print(json.dumps(remote.accept(args.peer, args.reach_as, args.project,
                                           args.remote_project, args.key)))
        elif args.action == "list":
            rows = remote.pairings()
            for p in rows:
                print("%s (ssh %s): %s here <-> %s there" % (p["peer"], p["host"],
                                                           p["local_project"], p["remote_project"]))
            if not rows:
                print("no paired remotes")
        elif args.action == "remove":
            done = remote.remove(args.host)
            print("removed %s: pairing %s, key %s, told peer %s" % (
                args.host, done["pairing"], done["key"], done["told_peer"]))
        elif args.action == "sessions":
            reply = remote.call(args.host, {"op": "sessions"})
            for s in reply.get("sessions") or []:
                print("%s@%s@%s [%s] %s" % (s["name"], s["alias"], args.host, s["ref"], s["runtime"]))
            if not reply.get("sessions"):
                print("no live sessions in the paired project on %s" % args.host)
    except (remote.RemoteError, workers.WorkerError) as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return REFUSED
    return OK


def cmd_mcp(args) -> int:
    from . import mcp
    return mcp.main()


def cmd_prune(args) -> int:
    removed = housekeeping.prune(dry_run=args.dry_run)
    verb = "would remove" if args.dry_run else "removed"
    lines = removed.get("telemetry") or {}
    print("%s %d session pointer(s), %d ledger record(s), %d held message(s), %d inbox copy(ies), "
          "%d telemetry line(s), %d ask file(s), %d held send(s)" % (
              verb, len(removed["sessions"]), len(removed["ledger"]), len(removed["held"]),
              len(removed.get("inbox") or []), sum(lines.values()),
              len(removed.get("asked") or []), len(removed.get("outbox") or [])))
    for name in removed["sessions"]:
        print("  session %s" % name)
    for name, count in sorted(lines.items()):
        print("  %s: %d line(s) already exported" % (name, count))
    copies=removed.get('files') or {}
    print('  attachment copies: %s %d; cleanup errors %d' %
          (verb,len(copies.get('removed') or []),len(copies.get('errors') or [])))
    return REFUSED if copies.get('errors') else OK


class _Version(argparse.Action):
    """`xsm --version`: which xsm this is and where it runs from. Git is asked
    here, not on every command."""

    def __init__(self, option_strings, dest, **kwargs):
        super().__init__(option_strings, dest, nargs=0, default=argparse.SUPPRESS,
                         help="the version, the git describe of a checkout, and this CLI's path")

    def __call__(self, parser, namespace, values, option_string=None):
        print(install.cli_text(install.cli_info()))
        parser.exit()


def _short_help():
    print("xsm list        — find known sessions\n"
          "xsm publish     — make this conversation discoverable\n"
          "xsm discover    — find a collaborator by their work\n"
          "xsm send        — send a message\n"
          "xsm ask         — ask and collect the actual answer\n\n"
          "Ask your agent in ordinary language for teams, boards or your inbox.\n"
          "Identity, history and diagnostics are available when needed.\n"
          "More commands: xsm --help")
    return OK


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="xsm", description="cross-session messaging")
    p.add_argument("--version", action=_Version)
    p.add_argument("--xsm-home", help="state directory (default ~/.xsm or $XSM_HOME)")
    sub = p.add_subparsers(dest="command", required=True)
    from . import network
    network.configure_parser(sub)
    from . import protocol
    protocol.configure_parser(sub)

    ls = sub.add_parser("list", help="registered sessions")
    ls.add_argument("action", nargs="?", choices=["clear"],
                    help="clear: forget stopped (ended/stale) sessions now; with -a in every project")
    ls.add_argument("-a", "--all", action="store_true",
                    help="every project, plus stopped and unregistered sessions "
                         "(default: live sessions this folder can talk to)")
    ls.add_argument("--dir", help="list for this folder instead of this session's")
    ls.add_argument("--runtime", choices=["claude", "codex"])
    ls.add_argument("--home", help="alias or path")
    ls.add_argument("--json", action="store_true")
    ls.add_argument("--compact", action="store_true", help="short lines, no padding (for agents)")
    ls.add_argument("--table", action="store_true",
                    help="a Markdown table, for a session's TUI to draw (`/xsm <command>` uses it)")
    ls.set_defaults(func=cmd_list)

    who = sub.add_parser("who", aliases=["whoami"], help="identity of the session running this command")
    who.add_argument("--table", action="store_true", help="a Markdown table (for a session's TUI)")
    who.add_argument("--json", action="store_true")
    who.set_defaults(func=cmd_who)

    short_help = sub.add_parser("help", help="short getting-started guide")
    short_help.set_defaults(func=lambda _args: _short_help())

    for verb, helptext, func in (
            ("join", "put this project in a named xsm project (both sides must join)", cmd_join),
            ("leave", "take this project out of a named xsm project", cmd_leave)):
        sp = sub.add_parser(verb, help=helptext)
        sp.add_argument("project")
        sp.add_argument("--dir", help="the folder to speak for (default: this session's)")
        sp.set_defaults(func=func)
    tm = sub.add_parser("team", help="teams of sessions working together: create, add, remove, "
                                     "lead, leave, list, show, mute (adding outside this project, "
                                     "and the lead, are your user's decision)")
    tm.add_argument("action", choices=["create", "add", "remove", "lead", "leave", "list", "show", "mute"])
    tm.add_argument("name", nargs="?")
    tm.add_argument("member", nargs="?", help="add: a session (name, ref:xxxxxx, net:...); "
                                              "remove/lead: a member's name or ref")
    tm.add_argument("--off", action="store_true", help="mute: unmute")
    tm.add_argument("--json", action="store_true")
    tm.set_defaults(func=cmd_team)
    bd = sub.add_parser("board", help="a team's board: show, set <team> <item> --text, log, sync, mute")
    bd.add_argument("action", choices=["show", "set", "log", "sync", "decisions", "decide", "mute"])
    bd.add_argument("team")
    bd.add_argument("item", nargs="?", help="set/log: the item, e.g. 'decision: cache' or 'owner/bee'")
    bd.add_argument("--text")
    bd.add_argument("--text-file", help="file path, or - for stdin")
    bd.add_argument("--tag", help="optional; default update")
    bd.add_argument("--json", action="store_true")
    bd.add_argument("--off", action="store_true", help="mute: show the change lines again")
    bd.set_defaults(func=cmd_board)
    wb = sub.add_parser("wbs", help="status: whether to recommend a WBS (jstack's dag-manager) to a team; "
                                    "check: owners of unfinished WBS nodes against the team now (both read only)")
    wb.add_argument("action", choices=["status", "check"])
    wb.add_argument("--team", help="the team (default: the only team this session is in; check needs it when several)")
    wb.add_argument("--json", action="store_true")
    wb.set_defaults(func=cmd_wbs)
    mi = sub.add_parser('migrate', help='take over this native conversation from another profile; no source shows status')
    mi.add_argument('source', nargs='?', help='original ref or peer address; this session takes over')
    mi.add_argument('--since', type=float, help='catch-up history since this Unix timestamp')
    mi.set_defaults(func=cmd_migrate)
    ho = sub.add_parser("handover", help="hand this session's xsm place over to another session "
                                         "(your user's decision)")
    ho.add_argument("target", nargs="?", help="the session that takes over")
    ho.add_argument("--summary", help="the context summary for the successor")
    ho.add_argument("--summary-file", help="file path, or - for stdin")
    ho.add_argument("--show", action="store_true", help="show the handovers made to this session")
    ho.set_defaults(func=cmd_handover)
    service=sub.add_parser("owned",help="journal requests to an explicitly owned headless worker")
    service.add_argument("action",choices=["create","run","status","retry","reconcile","cancel"])
    service.add_argument("name")
    from .native_workers import runtimes as owned_runtimes
    service.add_argument("--runtime",choices=owned_runtimes())
    service.add_argument("--dir")
    service.add_argument("--home")
    service.add_argument("--model")
    service.add_argument("--effort")
    service.add_argument("--grant")
    service.add_argument("--text")
    service.add_argument("--work",help="stable unit of work; contexts are also partitioned by native sender")
    service.add_argument("--request-id")
    service.add_argument("--fresh",action="store_true",help="independent context for this request")
    service.set_defaults(func=cmd_owned)

    sp = sub.add_parser("spawn", help="start a worker session, optionally with a task")
    sp.add_argument("runtime", choices=["claude", "codex"])
    sp.add_argument("--name")
    sp.add_argument("--model")
    sp.add_argument("--effort", help="reasoning effort (claude --effort, codex model_reasoning_effort)")
    sp.add_argument("--dir", help="working folder (default: this session's)")
    sp.add_argument("--home", help="CONFIG_DIR / CODEX_HOME (default: this session's, else env)")
    sp.add_argument("--task", help="send this as a task once the worker is up")
    sp.add_argument("--task-wait", type=float, default=30.0)
    sp.add_argument("--once", action="store_true", help="stop the worker when its answer arrives")
    sp.add_argument("--background", action="store_true",
                    help="run in the detached tmux session %s even from inside tmux"
                    % workers.BACKGROUND_SESSION)
    sp.add_argument("--approval-timeout", type=int, default=workers.APPROVAL_TIMEOUT)
    sp.add_argument("--wait", type=float, default=90.0, help="seconds to wait for it to register")
    sp.add_argument("--full-access", action="store_true",
                    help="no sandbox, no approvals (Codex --dangerously-bypass-approvals-and-sandbox, "
                         "Claude bypassPermissions); needs --grant from an agent")
    sp.add_argument("--trust-hooks", action="store_true",
                    help="Codex pane worker: --dangerously-bypass-hook-trust; needs --grant from an agent")
    sp.add_argument("--grant", help="the id xsm_grant returned after your user allowed it")
    sp.add_argument("--retry-of", help="the task id this one tries again: it joins that task's "
                    "lineage even if you reworded it")
    sp.add_argument("--max-depth", type=int, help="worker levels this worker's subtree may use "
                    "(default: XSM_MAX_DEPTH or config max_depth, 1; a worker can only lower it)")
    sp.set_defaults(func=cmd_spawn)
    wk = sub.add_parser("workers", help="workers xsm started, and what one's screen says")
    wk.add_argument("action", nargs="?", default="list", choices=["list", "read"])
    wk.add_argument("name", nargs="?", help="the worker to read")
    wk.add_argument("--lines", type=int, default=80,
                    help="how far back into its screen to read (max %d)" % workers.MAX_READ_LINES)
    wk.add_argument("--policy", action="store_true",
                    help="what a background worker may do without asking")
    wk.set_defaults(func=cmd_workers)
    rp = sub.add_parser("reap", help=argparse.SUPPRESS)
    rp.add_argument("--after-pid", type=int)
    rp.set_defaults(func=cmd_reap)
    for verb, helptext, func in (("stop", "stop a worker and remove its records", cmd_stop),
                                 ("attach", "go to a worker's tmux pane", cmd_attach),
                                 ("worker-finish", argparse.SUPPRESS, cmd_worker_finish)):
        sp = sub.add_parser(verb, help=helptext)
        sp.add_argument("name")
        if verb == "stop":
            sp.add_argument("--internal", action="store_true", help=argparse.SUPPRESS)
        sp.set_defaults(func=func)
    dc = sub.add_parser("doc", help="shared documents as immutable nodes (add, render, log, "
                        "next, leaves, show)")
    dc.add_argument("action", choices=["add", "render", "log", "next", "leaves", "show"])
    dc.add_argument("doc", help="the document, e.g. docs/research/cache.md")
    dc.add_argument("node", nargs="?", help="show: the node id")
    dc.add_argument("--tag", action="append", help="setup, result, insight, hypothesis, "
                    "verification, report, wip; endorsed is a person's")
    dc.add_argument("--parent", action="append", help="a node this builds on or revises")
    dc.add_argument("--text")
    dc.add_argument("--file")
    dc.add_argument("--json", action="store_true", help="next: the candidates as JSON")
    dc.add_argument("--limit", type=int, default=0, help="next: show at most this many")
    dc.set_defaults(func=cmd_doc)
    rm = sub.add_parser("remote", help="pair with another machine over two-way SSH (add, list, "
                        "remove, sessions)")
    rm.add_argument("action", choices=["add", "accept", "list", "remove", "sessions"])
    rm.add_argument("host", nargs="?", help="ssh host (add), or the paired peer (remove, sessions)")
    rm.add_argument("--project", help="the project here to pair")
    rm.add_argument("--remote-project", help="the project there (default: same name)")
    rm.add_argument("--reach-me-as", help="the name the other machine uses to ssh back here")
    rm.add_argument("--remote-xsm", help="path of bin/xsm on the other machine (default: same as here)")
    rm.add_argument("--grant", help="from an agent: the id xsm_grant returned")
    rm.add_argument("--peer")
    rm.add_argument("--reach-as")
    rm.add_argument("--key")
    rm.set_defaults(func=cmd_remote)
    mc = sub.add_parser("mcp", help=argparse.SUPPRESS)
    mc.set_defaults(func=cmd_mcp)
    ap = sub.add_parser("approvals", help="permission requests waiting for a person")
    ap.set_defaults(func=cmd_approvals)
    for verb in ("approve", "deny"):
        sp = sub.add_parser(verb, help="%s a worker's permission request (approve is your "
                            "user's decision)" % verb)
        sp.add_argument("id")
        sp.add_argument("--reason")
        sp.set_defaults(func=cmd_answer)

    for verb, helptext in (
            ("link", "link this project folder with another, both ways, until unlinked (your user "
                     "decides); no folder: list links"),
            ("unlink", "take a link away (anyone)")):
        lk = sub.add_parser(verb, help=helptext)
        if verb == "link":
            lk.add_argument("folder", nargs="?")
        else:
            lk.add_argument("folder")
        lk.add_argument("--dir", help="this side's folder (default: this session's)")
        lk.set_defaults(func=cmd_link)
    rc = sub.add_parser("reach", help="let one session talk with the sessions of another folder "
                                      "while it runs (your user decides); no folder: list them")
    rc.add_argument("folder", nargs="?")
    rc.add_argument("--session", help="the session to allow (default: the one running this)")
    rc.add_argument("--drop", action="store_true", help="take the reach away (all, if no folder)")
    rc.set_defaults(func=cmd_reach)
    for verb, helptext in (("block", "stop one session from sending or receiving"),
                           ("unblock", "lift a block (your user decides)")):
        bp = sub.add_parser(verb, help=helptext)
        bp.add_argument("ref")
        bp.set_defaults(func=cmd_block)
    at = sub.add_parser("attempts", help="how often a task has been handed to a worker, and "
                                         "how it went (clear is your user's decision)")
    at.add_argument("action", nargs="?", default="list", choices=["list", "show", "clear"])
    at.add_argument("key", nargs="?")
    at.add_argument("--json", action="store_true")
    at.set_defaults(func=cmd_attempts)
    fw = sub.add_parser("frameworks", help="whether xsm starts workers inside Orca or herdr "
                                           "(ignore is your user's decision)")
    fw.add_argument("action", nargs="?", default="list", choices=["list", "ignore", "respect"])
    fw.add_argument("name", nargs="?")
    fw.set_defaults(func=cmd_frameworks)
    pj = sub.add_parser("projects", help="named xsm projects and their member folders")
    pj.add_argument("--table", action="store_true", help="a Markdown table (for a session's TUI)")
    pj.add_argument("--dir", help="mark membership relative to this folder")
    pj.set_defaults(func=cmd_projects)

    homes = sub.add_parser("homes", help="declared CONFIG_DIR / CODEX_HOME list")
    homes.add_argument("action", nargs="?", default="list", choices=["list", "add", "remove"])
    homes.add_argument("path", nargs="?")
    homes.add_argument("--runtime", choices=["claude", "codex"])
    homes.add_argument("--alias")
    homes.set_defaults(func=cmd_homes)

    prune = sub.add_parser("prune", help="remove what has outlived its retention window "
                                          "(also runs on its own at most hourly)")
    prune.add_argument("--dry-run", action="store_true")
    prune.set_defaults(func=cmd_prune)

    con = sub.add_parser("connect", help="collaborate with the selected conversation only")
    con.add_argument("target", help="the exact handle selected from the directory")
    con.add_argument("--wait", type=float, default=0, help="wait for the peer's actual reply")
    con.add_argument("--request-id", help="resume the same handshake after a timeout")
    con.set_defaults(func=cmd_connect)
    ask = sub.add_parser("ask", help="send one question and collect its actual correlated reply")
    ask.add_argument("target", nargs="+",
                     help="the session to ask; name several to ask each (each is told who else was asked)")
    ask.add_argument("--repo")
    ask.add_argument("--dir")
    ask.add_argument("--text", required=True)
    ask.add_argument("--wait", type=float, default=0)
    ask.add_argument("--request-id")
    ask.add_argument("--priority", choices=["next", "now"], default="next")
    ask.add_argument("--wake", choices=["auto", "now", "never"], default="auto",
                     help="never stores a local question without queueing or waking the peer")
    ask.add_argument("--attachment", action="append", help="snapshot a file using this CLI's own read permission")
    ask.add_argument("--manifest", help="reuse the frozen manifest for this same request ID and body")
    ask.add_argument("--previous-manifest", help="prior manifest for a new version under a new request ID")
    ask.add_argument("--attachment-fallback", choices=["inline"], help="explicit UTF-8 body fallback for an older or unknown peer")
    ask.set_defaults(func=cmd_ask)
    qs = sub.add_parser("question-status", help="recover actual replies, including late replies")
    qs.add_argument("id", nargs="?", help="omit to recover your request IDs after a cancelled response")
    qs.add_argument("--wait", type=float, default=0)
    qs.set_defaults(func=cmd_question_status)
    decision = sub.add_parser("decision-status", help="recover or withdraw this conversation's pending human question")
    decision.add_argument("id", nargs="?")
    decision.add_argument("--cancel", action="store_true")
    decision.add_argument("--pending-consent", action="store_true", help="list this conversation's consent requests and unbound answers")
    decision.add_argument("--drop-consent", metavar="MARK", help="close one open consent request by its [xsm:<id>] mark; it approves nothing")
    decision.set_defaults(func=cmd_decision_status)
    ds = sub.add_parser("discover", help="find local sessions and visible remote conversations")
    ds.add_argument("query", nargs="*", help="words in a repository, session name, title or task")
    ds.add_argument("--table", action="store_true", help="show candidates as a table")
    ds.add_argument("--machine")
    ds.add_argument("--work")
    ds.add_argument("--branch")
    ds.set_defaults(func=cmd_discover)
    pub = sub.add_parser("publish", help="make this conversation discoverable; does not connect it")
    pub.add_argument("--off", action="store_true", help="stop publishing this conversation")
    pub.set_defaults(func=cmd_publish)
    snd = sub.add_parser("send", help="send a message to another session")
    snd.add_argument("target", nargs="*",
                     help="name, name@home, name [ref], ref:xxxxxx, claude:ID, codex:ID; "
                          "name several to send one DM to each (each is told who else got it)")
    snd.add_argument("--repo", help="repository name of one session")
    snd.add_argument("--dir", help="folder containing one session")
    snd.add_argument("--last", action="store_true", help="use your last local DM recipient")
    snd.add_argument("--retry", metavar="ID", help="recover a local send or select a retained candidate")
    snd.add_argument("--text")
    snd.add_argument("--text-file", help="file path, or - for stdin")
    snd.add_argument("--kind", choices=list(envelope.KINDS), default="note")
    snd.add_argument("--reply-to", help="message id being answered")
    snd.add_argument("--outcome", choices=list(envelope.OUTCOMES),
                     help="on a reply that closes a task: how the task ended")
    snd.add_argument("--resend", metavar="ID",
                     help="send the message with this id again, unchanged: same target, same text "
                          "and kind, and only while it is queued, unknown or error. The receiver "
                          "drops an id it already has, so it cannot run twice")
    snd.add_argument("--held", metavar="ID",
                     help="send the message a refused send kept under this id (out of scope: it "
                          "waits for your user's yes to connect, then goes with it)")
    snd.add_argument("--priority", choices=["next", "now", "later"], default="next")
    snd.add_argument("--wake", choices=["auto", "never"], default="auto",
                     help="never stores a local FYI without queueing or waking the peer")
    snd.add_argument("--wait", type=float, default=2.0,
                     help="seconds to wait for the receiver's own record of delivery")
    snd.add_argument("--json", action="store_true")
    snd.add_argument("--request-id", help="stable ID for an initial send; --resend explicitly retries an earlier attempt")
    snd.add_argument("--attachment", action="append", help="snapshot a file using this CLI's own read permission")
    snd.add_argument("--manifest", help="reuse the frozen manifest for this same request ID and body")
    snd.add_argument("--previous-manifest", help="prior manifest for a new version under a new request ID")
    snd.add_argument("--attachment-fallback", choices=["inline"], help="explicit UTF-8 body fallback for an older or unknown peer")
    snd.set_defaults(func=cmd_send)
    reply = sub.add_parser("reply", help="reply to a local message by ID")
    reply.add_argument("reply_to")
    reply.add_argument("--text")
    reply.add_argument("--text-file")
    reply.add_argument("--outcome", choices=list(envelope.OUTCOMES))
    reply.add_argument("--wait", type=float, default=2)
    reply.add_argument("--json", action="store_true")
    reply.set_defaults(func=cmd_send, target=[], kind="reply", priority="next", wake="auto",
                       resend=None, held=None, request_id=None, attachment=None, manifest=None,
                       previous_manifest=None, attachment_fallback=None, repo=None, dir=None,
                       retry=None, last=False)

    ib = sub.add_parser("inbox", help="read messages waiting for this conversation")
    ib.add_argument("--wait", type=float, default=0.0,
                    help="block until a message arrives, at most this many seconds (max %d); "
                         "returns the moment one does, and 0 either way" % inbox.MAX_WAIT)
    ib.add_argument("--json", action="store_true")
    ib.add_argument("--limit", type=int, help="maximum messages or notices in this read (1 to 100)")
    ib.add_argument("--max-bytes", type=int, help="UTF-8 budget; one oversized first item is returned alone")
    ib.add_argument("--after-id", help="continue after next_after from a bounded read")
    ib.set_defaults(func=cmd_inbox)

    ack = sub.add_parser("ack", help="acknowledge inbox claim tokens after reading")
    ack.add_argument("tokens", nargs="+")
    ack.set_defaults(func=cmd_ack)

    copies=sub.add_parser("files",help="read this conversation's received attachment copies")
    copies.add_argument("storage_id")
    copies.add_argument("--entry",help="one copied entry ID; omit to read the manifest")
    copies.add_argument("--outgoing",action="store_true",help="read your own outgoing snapshot")
    copies.add_argument('--manifest-bytes', action='store_true', help='read exact manifest digest bytes as base64; omit --entry')
    copies.add_argument("--encoding",choices=["text","base64"],default="text")
    copies.set_defaults(func=cmd_files)

    st = sub.add_parser("status", help="delivery state of one message")
    st.add_argument("msg_id")
    st.add_argument("--wait", type=float, default=0.0)
    st.add_argument("--json", action="store_true")
    st.set_defaults(func=cmd_status)

    lg = sub.add_parser("ledger", help="recent messages and their delivery state")
    lg.add_argument("--table", action="store_true", help="a Markdown table (for a session's TUI)")
    lg.add_argument("--last", type=int, default=20)
    lg.add_argument("--json", action="store_true")
    lg.add_argument("--compact", action="store_true")
    lg.add_argument("--mine", action="store_true",
                    help="only messages to or from the session running this")
    lg.set_defaults(func=cmd_ledger)

    mt = sub.add_parser("metrics", help="what xsm's own telemetry has recorded here")
    mt.add_argument("--json", action="store_true")
    mt.set_defaults(func=cmd_metrics)

    ox = sub.add_parser("otlp-export", help="send that telemetry to an OTLP collector "
                                            "(OTEL_EXPORTER_OTLP_ENDPOINT)")
    ox.add_argument("--endpoint", help="OTLP/HTTP base url; default http://localhost:4318")
    mode = ox.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="send what is pending and exit (default)")
    mode.add_argument("--follow", action="store_true",
                      help="keep sending every --interval seconds until interrupted")
    ox.add_argument("--interval", type=float, default=5.0)
    ox.add_argument("--json", action="store_true")
    ox.set_defaults(func=cmd_otlp_export)

    hd = sub.add_parser("held", help="messages this machine refused and kept")
    hd.add_argument("--table", action="store_true", help="a Markdown table (for a session's TUI)")
    hd.add_argument("--all", action="store_true",
                    help="list/prune every session's held messages, not just this session's")
    hd.add_argument("--dry-run", action="store_true", help="prune: only say what would go")
    hd.add_argument("action", nargs="?", default="list",
                    choices=["list", "show", "drop", "deliver", "prune", "restore"],
                    help="deliver: hand one to this session, on your user's yes; prune: drop holds "
                         "older than a day that were kept for a session that is gone, or from a "
                         "socket that is not its sender's (restore <id> brings one back)")
    hd.add_argument("id", nargs="?")
    hd.set_defaults(func=cmd_held)

    ins = sub.add_parser("install", help="add the xsm hooks to a home (merges, never overwrites)")
    ins.add_argument("--claude-home", action="append")
    ins.add_argument("--codex-home", action="append")
    ins.add_argument("--python", help="interpreter for the hooks: an absolute path, or a version "
                                     "like 3.12 resolved via `uv python find`")
    ins.add_argument("--dry-run", action="store_true")
    ins.add_argument("--statusline", action="store_true",
                     help="also show peers in Claude's statusLine (never replaces an existing one)")
    ins.add_argument("--no-commands", action="store_true",
                     help="hooks only: do not link the skill")
    ins.add_argument("--no-mcp", action="store_true", help="do not register the xsm MCP server")
    ins.add_argument("--refresh", action="store_true",
                     help="re-write what xsm installed in every home it knows")
    ins.add_argument("--force", action="store_true",
                     help="install into a home that already has the xsm plugin")
    ins.add_argument("--dev", action="store_true",
                     help="run the hooks, the MCP server and `xsm` from this checkout instead of a "
                          "copy under ~/.xsm/runtime (for developing xsm; saved as the policy "
                          "runtime=checkout, so a later refresh keeps it)")
    ins.set_defaults(func=cmd_install)

    un = sub.add_parser("uninstall", help="remove only the hook groups xsm added")
    un.add_argument("--claude-home", action="append")
    un.add_argument("--codex-home", action="append")
    un.set_defaults(func=cmd_uninstall)

    doc = sub.add_parser("doctor", help="what is installed, what is running, what is not covered")
    doc.add_argument("--table", action="store_true", help="a Markdown table (for a session's TUI)")
    doc.add_argument("--json", action="store_true")
    doc.set_defaults(func=cmd_doctor)

    sl = sub.add_parser("statusline", help="one line for Claude's statusLine (no model call)")
    sl.add_argument("--base", help=argparse.SUPPRESS)      # the settings file whose own
                                                            # statusLine runs first
    sl.set_defaults(func=cmd_statusline)

    stest = sub.add_parser("selftest", help="check what the hook does with a peer message when it "
                                           "breaks")
    stest.set_defaults(func=cmd_selftest)
    for name in ASKING:
        sub.choices[name].add_argument(
            "--question", metavar="TEXT",
            help="the exact original question for --answer-request; native user evidence "
                 "must match it before recovery")
        sub.choices[name].add_argument(
            "--answer-request", metavar="QUESTION_ID",
            help="read back the actual native answer to this exact harness question id "
                 "when its hook missed it; never supplies an answer")
        sub.choices[name].add_argument(
            "--reply", metavar="TEXT",
            help="your user's answer to the question you asked them, in their exact words, "
                 "only when xsm's hook did not record it (it is shown to you first, as a "
                 "recorded one is)")
    return p


# The commands that ask your user, and so take their words with --reply when the
# hook that keeps replies did not (consent.supplied).
ASKING = ("join", "leave", "spawn", "doc", "remote", "approve", "link", "reach", "unblock",
          "attempts", "frameworks", "send", "held", "connect", "publish", "team", "handover")


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == 'help':
        return _short_help()
    if args.xsm_home:
        os.environ["XSM_HOME"] = os.path.expanduser(args.xsm_home)
        paths.HOME = os.environ["XSM_HOME"]
    if args.command == "protocol" and args.protocol_action == "describe":
        # Contract inspection must not create state, prune snapshots, or emit telemetry.
        return args.func(args)
    from . import migration
    # Server/bootstrap and read-only diagnostics still work in a retired tab.
    readonly = {'help', 'who', 'whoami', 'doctor', 'status', 'ledger', 'metrics', 'otlp-export',
                'statusline', 'mcp', 'protocol', 'hook', 'migrate'}
    if args.command == 'list' and not getattr(args, 'clear', False) and getattr(args, 'action', None) != 'clear':
        readonly.add('list')
    if args.command not in readonly and os.path.isdir(paths.path(migration.DIRECTORY)):
        inactive = migration.cli_inactive()
        if inactive:
            print('refused: ' + inactive, file=sys.stderr)
            return REFUSED
    try:
        paths.ensure_home()
    except OSError as err:
        # A sandboxed or read-only shell cannot make the state folder, and every
        # command died here with a traceback (audit, 2026-10-01). What only
        # reads still works; what writes says why, below.
        if not paths.blocked_write(err):
            raise
    consent.supplied = consent.used_via = None
    consent.answer_request = getattr(args, "answer_request", None)
    consent.question_text = getattr(args, "question", None)
    if consent.answer_request and consent.question_text is None:
        print("refused: --answer-request requires --question with the exact original question", file=sys.stderr)
        return REFUSED
    if getattr(args, "reply", None):
        if config.policy("reply_flag"):
            consent.supplied = args.reply
        else:
            print("xsm: --reply is switched off here (reply_flag), so it is ignored",
                  file=sys.stderr)
    if args.command not in ("hook", "statusline", "prune", "reap", "mcp", "worker-finish",
                            "list", "who", "send"):
        housekeeping.maybe_prune()
    try:
        from . import telemetry
    except ImportError:
        telemetry = None
    # Long-running (mcp) or redrawn on every prompt (statusline): a span
    # each would be noise, or would never close. And the two that read the
    # telemetry itself: each export would leave a span for the next export to
    # ship, and metrics would count its own calls.
    try:
        if telemetry is None or args.command in ("mcp", "statusline",
                                                 "metrics", "otlp-export"):
            code = args.func(args)
        else:
            code = _traced(telemetry, args)
    except OSError as err:
        if not paths.blocked_write(err):
            raise
        print(paths.sandbox_blocked(err), file=sys.stderr)
        return REFUSED
    _inbox_notice(args.command)
    return code


def _inbox_notice(command: str) -> None:
    """A Codex session mid-turn does not know anything arrived; every xsm
    command it runs tells it. On stderr, so `--json` output stays parseable."""
    if command in ("hook", "mcp", "statusline", "worker-finish"):
        return
    thread = os.environ.get("CODEX_THREAD_ID")
    caller = registry.last_identity()
    me = caller.record if caller is not None and caller.sure else None
    text = (inbox.notice(me.get('session_id'), receiver=me, owner_alive=receive._consumer_alive)
            if me and command != 'inbox' else '')
    # Either runtime's session: a Claude session learns here that a
    # SendMessage it sent was held on the other side (issue #8).
    from . import bounce
    held = bounce.notice(thread or os.environ.get("CLAUDE_CODE_SESSION_ID"))
    for line in (text, held):
        if line:
            print(line, file=sys.stderr)


class _StderrTail:
    """Passes stderr through and keeps its last line: a refusal's reason is
    printed there, and it is what a span of a failed command should say."""

    def __init__(self, inner):
        self.inner, self.tail = inner, ""

    def write(self, text):
        line = text.strip()
        if line:
            self.tail = line.splitlines()[-1][:300]
        return self.inner.write(text)

    def __getattr__(self, name):
        return getattr(self.inner, name)


def _traced(telemetry, args) -> int:
    """One span per command. Before this only send and receive were traced,
    and the S10 pilot ran three sessions for half an hour on doc, list and
    post — several hundred calls, some of them refused, and not one span."""
    attrs = {"xsm.cli.command": args.command}
    if isinstance(getattr(args, "action", None), str):
        attrs["xsm.cli.action"] = args.action
    with telemetry.span("xsm.cli.%s" % args.command, attrs) as span:
        tail = _StderrTail(sys.stderr)
        sys.stderr = tail
        try:
            code = args.func(args)
        finally:
            sys.stderr = tail.inner
        if span is not None:
            span.set_attribute("xsm.cli.exit", code)
            if code:
                span.set_status("ERROR", tail.tail or "exit %s" % code)
        return code
