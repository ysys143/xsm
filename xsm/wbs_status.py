"""Whether to recommend a WBS (jstack's dag-manager) to a team, and who owns what in it.

Two read-only questions, `xsm wbs status` and `xsm wbs check`; neither writes anything.

status(me, team) reports facts and a recommendation:

- Which dag-manager does the CALLING session use? jstack's when it is enabled for the home the
  session record names (registry.me() for the CLI, the identified caller for MCP; receive.home_of
  is not used: it leans on a hook's transcript_path and falls back to the default home anywhere
  else). That reading is strict (see `detect_jstack`); this module never relaxes install.py's own
  xsm-plugin detection, which counts an omitted `enabled` as on. When jstack's is not enabled, or
  is absent, xsm's bundled copy of the latest dag-manager (xsm/vendor/dag-manager, taken unmodified
  from jstack BUNDLED_VERSION) is used, so a session without jstack gets the same tool. `source`
  says which one; `available` is false only when neither exists.
- Did the team decide? The board item `decision: project-management` must have ONE current
  version whose node names a decision record that exists and verifies (board.load_decision,
  the check the board makes before it prints "decided by"). The answer must be exactly
  "track in WBS" (adopted) or "board only" (declined); anything else is unconfirmed. Whether
  a wbs.json exists is never looked at.
- The workers this session spawned that are running now, counted by parent as
  workers._owned_foreign_busy does; an owned worker counts when busy or idle. Counted from
  one read of the ledger: workers.state() would run owned_requests.recover(), which repairs
  and saves the journal, and a question must not change what it asks about.

The recommendation is yes only when dag-manager is available, the team has no decision
record, a person is known to be at the session (a failed lookup is "unknown", not "attended"),
and the work is worth it: this session made the team, or runs two workers or more. There is
no clock and no event argument: the agent calls `xsm wbs status` after `team create` and after
the second worker, and the answer follows from those facts. A session that belongs to
several teams, a connect pair included, names the team. The recommendation is advice.
Adopting needs the user's yes.

status also says where the WBS lives (team folder, wbs.json, the lead's machine as the
canonical one, and this machine's name), because the files are written there only.

check(me, team) reads the team's wbs.json and compares the owners of unfinished nodes with
the team as it is now (members, then the succession chain of a session that handed over).
It proposes "reassign to <successor>" where the chain of handovers leads to a current member
(every hop finished and moving THIS team's seat), with the whole command that applies it, and
marks for the user what it cannot settle. The board announcement of a handover is not consulted:
it is written before the seats move, a handover that is cancelled leaves it behind, and a
team joined late is moved without one.
"""
from __future__ import annotations

import json
import os
import re

from . import board, teams

JSTACK = "jstack@jstack"
SKILL = "dag-manager"
ITEM = "decision: project-management"
ADOPT, DECLINE = "track in WBS", "board only"
OPTIONS = [ADOPT, DECLINE]
WORKERS_FOR_WBS = 2
FINISHED = ("done", "cancelled", "closed")
BUNDLED_VERSION = "v0.0.8"                  # the jstack tag xsm/vendor/dag-manager was taken from (VENDORED.md)
BUNDLED_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor", "dag-manager")


class WbsError(ValueError):
    pass


# --- jstack detection ---------------------------------------------------------------------

def _read_text(path: str):
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except (OSError, ValueError):
        return None


def _read_json(path: str):
    text = _read_text(path)
    if text is None:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


_HEADER = re.compile(r"^\[plugins\.\"%s\"\][ \t]*$" % JSTACK, re.M)      # column 0, exactly this header
_ARRAY_OF_TABLES = re.compile(r"^[ \t]*\[\[[ \t]*plugins\b", re.M)
_TABLE = re.compile(r"^[ \t]*\[", re.M)


def _mask(text: str) -> str:
    """`text` with everything TOML does not read as structure blanked out, line structure kept:
    comments, the inside of multi-line strings (and their quotes), and every line that starts
    inside an array or inline table. What is left of a line is what a table header or a plain
    `key = value` would look like at the top level. Single-line strings stay (a header
    contains one)."""
    out, i, n, depth = [], 0, len(text), 0
    line_start_depth = [0]
    while i < n:
        c = text[i]
        if c == "#":
            while i < n and text[i] != "\n":
                out.append(" ")
                i += 1
            continue
        if text.startswith('"""', i) or text.startswith("'''", i):
            quote = text[i:i + 3]
            out.append("   ")
            i += 3
            while i < n and not (text.startswith(quote, i) and not text.startswith(quote[0], i + 3)):
                if quote == '"""' and text[i] == "\\" and i + 1 < n:
                    out.append(" ")
                    i += 1                                   # the escaped character is content
                out.append("\n" if text[i] == "\n" else " ")
                if text[i] == "\n":
                    line_start_depth.append(depth)
                i += 1
            if i < n:
                out.append("   ")
                i += 3
            continue
        if c in "\"'":
            j = i + 1
            while j < n and text[j] != c and text[j] != "\n":
                j += 2 if (c == '"' and text[j] == "\\") else 1
            out.append(text[i:j + 1] if j < n and text[j] == c else text[i:j])
            i = j + 1 if j < n and text[j] == c else j
            continue
        if c in "[{":
            depth += 1
        elif c in "]}":
            depth = max(0, depth - 1)
        out.append(c)
        if c == "\n":
            line_start_depth.append(depth)
        i += 1
    lines = "".join(out).split("\n")
    return "\n".join(" " * len(line) if d > 0 else line
                     for line, d in zip(lines, line_start_depth + [0] * len(lines)))


def codex_enabled(text: str, use_tomllib: bool = True) -> bool:
    """Whether config.toml has [plugins."jstack@jstack"] with an explicit `enabled = true`.
    An omitted `enabled`, a string, or text that does not parse is off. Python 3.9 has no
    tomllib: the fallback blanks comments, multi-line strings and array bodies first (_mask),
    then reads only the form Codex writes: a header line at column 0 that is exactly
    `[plugins."jstack@jstack"]`, with an `enabled = true` line, and no `[[plugins...` array of
    tables anywhere. Any other spelling (an indented header, a single-quoted key, an inline
    table) is off there, never on: the reader may refuse what tomllib accepts, not the reverse."""
    tomllib = None
    if use_tomllib:
        try:
            import tomllib
        except ImportError:
            tomllib = None
    if tomllib is not None:
        try:
            data = tomllib.loads(text)
        except (tomllib.TOMLDecodeError, ValueError):
            return False
        entry = (data.get("plugins") or {}).get(JSTACK) if isinstance(data.get("plugins"), dict) else None
        return isinstance(entry, dict) and entry.get("enabled") is True
    masked = _mask(text)
    if _ARRAY_OF_TABLES.search(masked) or len(_HEADER.findall(masked)) != 1:
        return False
    body = masked[_HEADER.search(masked).end():]
    nxt = _TABLE.search(body)
    body = body[:nxt.start()] if nxt else body
    values = re.findall(r"^[ \t]*enabled[ \t]*=[ \t]*(.*?)[ \t]*$", body, re.M)
    return len(values) == 1 and values[0] == "true"


def _claude_root(home: str):
    """(root, why not): the install path of jstack in a Claude home that switches it on."""
    settings = _read_json(os.path.join(home, "settings.json"))
    enabled = settings.get("enabledPlugins") if isinstance(settings, dict) else None
    if not (isinstance(enabled, dict) and enabled.get(JSTACK) is True):
        return None, "settings.json does not set enabledPlugins[\"%s\"] to true" % JSTACK
    installed = _read_json(os.path.join(home, "plugins", "installed_plugins.json"))
    entries = (installed.get("plugins") or {}).get(JSTACK) if isinstance(installed, dict) \
        and isinstance(installed.get("plugins"), dict) else None
    entries = entries if isinstance(entries, list) else [entries]
    roots = [e["installPath"] for e in entries
             if isinstance(e, dict) and isinstance(e.get("installPath"), str) and e["installPath"]]
    if not roots:
        return None, "installed_plugins.json has no installPath for %s" % JSTACK
    return roots, None


def _codex_root(home: str):
    text = _read_text(os.path.join(home, "config.toml"))
    if text is None or not codex_enabled(text):
        return None, "config.toml has no [plugins.\"%s\"] with enabled = true" % JSTACK
    cache = os.path.join(home, "plugins", "cache", "jstack", "jstack")
    try:
        versions = [v for v in os.listdir(cache) if os.path.isdir(os.path.join(cache, v))]
    except OSError:
        versions = []
    if not versions:
        return None, "no jstack in the plugin cache of this Codex home"
    from .install import version_key
    newest = os.path.join(cache, max(versions, key=version_key))
    if not os.path.exists(os.path.join(newest, ".codex-plugin")):
        return None, "the newest cached jstack has no .codex-plugin"
    return [newest], None


def detect_jstack(me) -> dict:
    """What `me`'s own runtime and home say about jstack's dag-manager. Any failure is
    "not available" with the reason; nothing here raises."""
    out = {"available": False, "why": None, "runtime": None, "home": None, "root": None,
           "skill": None, "cli": None, "version": None}
    try:
        if not isinstance(me, dict) or not me.get("runtime") or not me.get("home"):
            out["why"] = "no calling session with a recorded runtime and home"
            return out
        runtime = out["runtime"] = me["runtime"]
        home = out["home"] = os.path.realpath(os.path.expanduser(me["home"]))
        if runtime == "claude":
            roots, why = _claude_root(home)
        elif runtime == "codex":
            roots, why = _codex_root(home)
        else:
            out["why"] = "jstack is not detected for runtime %s" % runtime
            return out
        if not roots:
            out["why"] = why
            return out
        for root in roots:
            skill = os.path.join(root, "payload", "skills", SKILL, "SKILL.md")
            cli = os.path.join(root, "payload", "skills", SKILL, "scripts", "wbs.py")
            if os.path.isfile(skill) and os.path.isfile(cli):
                out.update(available=True, root=os.path.abspath(root), skill=os.path.abspath(skill),
                           cli=os.path.abspath(cli), version=os.path.basename(os.path.abspath(root)))
                return out
        out["why"] = "dag-manager's SKILL.md and scripts/wbs.py are not in the installed jstack"
    except Exception as exc:                    # fail open: the recommendation is advice
        out["available"] = False
        out["why"] = "jstack could not be read (%s)" % exc.__class__.__name__
    return out


def bundled() -> dict:
    """xsm's own copy of the latest dag-manager (xsm/vendor/dag-manager, from jstack
    BUNDLED_VERSION, unmodified). It is a folder of files run as a command, never a package."""
    root = BUNDLED_ROOT
    skill, cli = os.path.join(root, "SKILL.md"), os.path.join(root, "scripts", "wbs.py")
    if os.path.isfile(skill) and os.path.isfile(cli):
        return {"available": True, "why": None, "root": root, "skill": skill, "cli": cli}
    return {"available": False, "why": "xsm's bundled dag-manager (%s) is missing its SKILL.md or scripts/wbs.py"
            % root, "root": None, "skill": None, "cli": None}


def detect(me) -> dict:
    """The dag-manager this session uses: jstack's when it is enabled for the session's own
    home (detect_jstack, strict), else xsm's bundled copy. `source` says which; `jstack_why`
    says why jstack's was not used. `available` is false only when neither exists. Never raises."""
    found = detect_jstack(me)
    if found["available"]:
        return dict(found, source="jstack %s" % found["version"], source_kind="jstack", jstack_why=None)
    try:
        copy = bundled()
    except Exception as exc:                    # fail open
        copy = {"available": False, "why": "the bundled dag-manager could not be read (%s)" % exc.__class__.__name__,
                "root": None, "skill": None, "cli": None}
    out = dict(found, jstack_why=found["why"], available=copy["available"], root=copy["root"],
               skill=copy["skill"], cli=copy["cli"])
    if copy["available"]:
        out.update(why=None, version=BUNDLED_VERSION, source="xsm bundled (dag-manager from jstack %s)" % BUNDLED_VERSION,
                   source_kind="bundled")
    else:
        out.update(why="jstack: %s; bundled: %s" % (found["why"], copy["why"]), source=None, source_kind=None)
    return out


# --- the team's decision --------------------------------------------------------------------

def adoption(team: str) -> dict:
    """{"state", "answer", "decision", "versions", "record", "note"} for the board item.
    Never looks at wbs.json.

    A decision record is accepted from any path xsm itself treats as the user's own answer:
    the xsm_decide form and the person's own `xsm board decide` command (board.
    record_decision, which refuses any other `via`). That is xsm's existing rule for what
    counts as the user's decision, so a terminal answer of exactly "track in WBS" adopts the
    same way a form answer does."""
    heads = board.current(team).get(ITEM, [])
    out = {"state": "unconfirmed", "answer": None, "decision": None, "versions": len(heads),
           "record": False, "note": None}
    if not heads:
        out["note"] = "no decision on the board yet"
        return out
    verified = []
    for node in heads:
        rec = board.load_decision(team, node["decision"]) if node.get("decision") else None
        if rec and rec.get("item") == ITEM and rec.get("team") == team:
            verified.append((node, rec))
    out["record"] = bool(verified)
    if len(heads) > 1:
        out["note"] = "%d versions of the item at once: settle them first" % len(heads)
        return out
    if not verified:
        out["note"] = "the item has no verified decision record behind it"
        return out
    node, rec = verified[0]
    out.update(answer=rec.get("answer"), decision=node["decision"])
    if rec.get("answer") == ADOPT:
        out["state"] = "adopted"
    elif rec.get("answer") == DECLINE:
        out["state"] = "declined"
    else:
        out["note"] = "the recorded answer is neither %r nor %r" % (ADOPT, DECLINE)
    return out


# --- workers this session spawned -----------------------------------------------------------

def _ledger(owner, ledgers: dict):
    """The owner's journal, read once per owner and checked as owned_requests._locked checks
    it (right owner, version 1, `requests`, `contexts` and `slots` all present): None when it
    is missing, the string "invalid" when it cannot be trusted."""
    from . import owned_requests
    try:
        key = json.dumps(owned_requests._native(owner), sort_keys=True)
    except (owned_requests.OwnedError, TypeError):
        return "invalid"
    if key not in ledgers:
        try:
            state = owned_requests._load(owner)
        except (owned_requests.OwnedError, OSError, ValueError):
            state = "invalid"
        if isinstance(state, dict) and any(not isinstance(state.get(k), dict) for k in ("requests", "contexts", "slots")):
            state = "invalid"
        ledgers[key] = state
    return ledgers[key]


def _owned_state(worker: dict, ledgers: dict | None = None) -> str:
    """busy, idle or unknown for an owned worker, from one read of its owner's journal. The
    same answer workers.state() gives, without owned_requests.recover(): that function repairs
    the journal (a request whose controller died becomes `unknown`) and saves it, and a
    question must not change what it asks about. The repairs are applied to a copy. A journal
    that fails the structural checks recover would refuse is `unknown`, never `idle`."""
    from . import owned_requests
    state = _ledger(worker.get("owner"), {} if ledgers is None else ledgers)
    if state == "invalid":
        return "unknown"
    seen = []
    for request in ((state or {}).get("requests") or {}).values():
        if not isinstance(request, dict) or (request.get("worker") or {}).get("id") != worker.get("id"):
            continue
        phase = request.get("state")
        controller = (request.get("reservation") or {}).get("controller")
        if phase in ("reserved", "acknowledged") and owned_requests._alive(controller) is False:
            phase = "queued"
        elif phase == "running" and owned_requests._alive(controller) is False:
            phase = "unknown"
        seen.append(phase)
    if "unknown" in seen:
        return "unknown"
    return "busy" if any(p in owned_requests.ACTIVE for p in seen) else "idle"


def running_workers(me) -> list:
    """Names of the workers `me` spawned that run now: the parent test of
    workers._owned_foreign_busy; state != gone for an ordinary worker, busy or idle for an
    owned one. Reads only: no journal is recovered, nothing is written, and each owner's
    journal is read once."""
    from . import owned_requests, workers
    try:
        parent = owned_requests._native(me)
    except owned_requests.OwnedError:
        parent = None
    names, ledgers = [], {}
    for worker in workers.all_workers():
        same = (worker.get("parent_native") == parent if worker.get("parent_native")
                else worker.get("parent_ref") == (me or {}).get("ref"))
        if not same:
            continue
        try:
            state = _owned_state(worker, ledgers) if worker.get("mode") == "owned" else workers.state(worker)
        except Exception:
            continue
        if state in ("busy", "idle") if worker.get("mode") == "owned" else state != "gone":
            names.append(worker.get("name"))
    return names


def create_note(team: str, mcp: bool = False) -> str:
    """The line `team create` ends with: in the CLI, and (mcp=True) in the MCP tool."""
    ask = ('xsm_wbs(action="status", team="%s")' % team) if mcp else "`xsm wbs status --team %s`" % team
    return "WBS: to see whether a WBS (jstack's dag-manager) is worth recommending for this team, run %s" % ask


# --- status ---------------------------------------------------------------------------------

def _pick_team(me: dict, team: str | None):
    """(team record or None, names to choose from). Every team counts, a pair team made by
    `connect` too: with more than one the caller names the team."""
    if team:
        try:
            record = teams.require(team)
        except teams.TeamError as exc:
            raise WbsError(str(exc))
        if not teams.is_member(record, me):
            raise WbsError("this session is not a member of team %s" % team)
        return record, []
    names = sorted(t["name"] for t in teams.teams_of(me))
    if len(names) == 1:
        return teams.load(names[0]), []
    return None, names


def _founder(team: dict, me: dict) -> bool:
    """Whether `me` is the session that made the team: the creator's native identity (runtime,
    home, session id), stored when the team was made, is this session's. A team record without
    it (made before it was kept) has no known founder, and another session that reuses the
    founder's name and home is not the founder."""
    from . import handoff
    creator = team.get("creator")
    if not isinstance(creator, dict):
        return False
    try:
        return creator == handoff._identity(me)
    except (ValueError, TypeError):
        return False


def _where(team: dict) -> dict:
    """Where the team's WBS lives: its folder and wbs.json on THIS machine, which machine
    is the canonical one (the lead's: only the lead writes it), and this machine's name as xsm
    names it (remote.this_host(): XSM_HOSTNAME, else the host name). With a remote lead the
    path is this machine's local copy, not the canonical file."""
    from . import remote as host
    folder = teams.folder(team["name"])
    lead = team.get("lead")
    out = {"team_folder": folder, "wbs": os.path.join(folder, "wbs.json"),
           "machine": host.this_host(), "canonical_machine": None, "canonical_here": None}
    if lead:
        far = bool(lead.get("machine"))
        out["canonical_here"] = not far
        out["canonical_machine"] = ("machine %s (the lead's endpoint id)" % lead["machine"]) if far \
            else "this machine (%s)" % out["machine"]
    return out


def status(me, team: str | None = None) -> dict:
    from . import consent
    found = detect(me)
    out = {"available": found["available"], "why_unavailable": found["why"],
           "source": found["source"], "jstack_note": found["jstack_why"],
           "runtime": found["runtime"], "home": found["home"], "skill": found["skill"],
           "cli": found["cli"], "team": None, "choose_team": [], "lead": None,
           "team_folder": None, "wbs": None, "machine": None, "canonical_machine": None,
           "canonical_here": None,
           "adoption": None, "running_workers": 0, "workers": [], "unattended": False,
           "founder": False, "recommend": "no", "reason": None}
    if not isinstance(me, dict) or not me.get("ref"):
        out["reason"] = "no calling session; run this from a registered session"
        return out
    out["workers"] = running_workers(me)
    out["running_workers"] = len(out["workers"])
    try:
        out["unattended"] = bool(consent.unattended(me))
    except Exception:
        out["unattended"] = None        # unknown: nothing is recommended on a guess
    record, choose = _pick_team(me, team)
    out["choose_team"] = choose
    if record:
        out["team"] = record["name"]
        out["lead"] = teams.label(record["lead"]) if record.get("lead") else None
        out.update(_where(record))
        out["adoption"] = adoption(record["name"])
        out["founder"] = _founder(record, me)
    if not out["available"]:
        out["reason"] = "no dag-manager is available to this session: %s" % found["why"]
    elif choose:
        out["reason"] = "this session is in teams %s: name one with --team" % ", ".join(choose)
    elif not record:
        out["reason"] = ("this session is in no team%s"
                         % ("; with %d workers running, form a team first (xsm team create <name>)"
                            % out["running_workers"] if out["running_workers"] >= WORKERS_FOR_WBS else ""))
    elif out["unattended"] is None:
        out["reason"] = "whether a person is at this session is unknown, so nothing is recommended"
    elif out["unattended"]:
        out["reason"] = "no person is at this session: send the suggestion to your parent or the lead"
    elif out["adoption"]["record"]:
        out["reason"] = "the team already has a decision record on %s (answer: %r)" % (
            ITEM, out["adoption"]["answer"])
    elif not (out["founder"] or out["running_workers"] >= WORKERS_FOR_WBS):
        out["reason"] = ("this session did not make the team and runs %d worker(s): "
                         "ask again when it runs %d or more" % (out["running_workers"], WORKERS_FOR_WBS))
    else:
        out["recommend"] = "yes"
        out["reason"] = ("%s, and the team has no decision on %s: judge whether the work meets "
                         "dag-manager's \"use it\" criteria, then ask your user with xsm_decide"
                         "(options=%s, team=%s, item=%r)"
                         % ("this session made the team" if out["founder"] and
                            out["running_workers"] < WORKERS_FOR_WBS
                            else "this session runs %d workers" % out["running_workers"],
                            ITEM, json.dumps(OPTIONS), record["name"], ITEM))
    return out


def render_status(result: dict) -> str:
    adopt = result["adoption"]
    lines = ["team: %s%s" % (result["team"] or "(none)",
                             "  lead %s" % result["lead"] if result["lead"] else
                             ("  no lead" if result["team"] else ""))]
    if result["choose_team"]:
        lines[0] = "team: (several: %s)" % ", ".join(result["choose_team"])
    if result["team_folder"]:
        lines.append("WBS location: %s%s  (folder %s)" % (
            result["wbs"], " (a local path on this machine; the canonical copy is on the lead's)"
            if result["canonical_here"] is False else "", result["team_folder"]))
        lines.append("canonical machine: %s; this machine: %s" % (
            result["canonical_machine"] or "not set until the team has a lead", result["machine"]))
    lines.append("dag-manager: %s" % ("available, from %s" % result["source"] if result["available"]
                                      else "not available (%s)" % result["why_unavailable"]))
    if result["available"]:
        lines += ["  skill: %s" % result["skill"], "  cli: %s" % result["cli"]]
        if result["jstack_note"]:
            lines.append("  (jstack's own is not used: %s)" % result["jstack_note"])
    if adopt:
        lines.append("adoption: %s%s%s" % (adopt["state"], " (%s)" % adopt["answer"] if adopt["answer"] else "",
                                          " - %s" % adopt["note"] if adopt["note"] else ""))
    lines.append("running workers: %d%s" % (result["running_workers"],
                                           " (%s)" % ", ".join(result["workers"]) if result["workers"] else ""))
    lines.append("unattended: %s" % {True: "yes", False: "no", None: "unknown"}[result["unattended"]])
    lines.append("recommend: %s - %s" % (result["recommend"], result["reason"]))
    return "\n".join(lines)


# --- check ----------------------------------------------------------------------------------

def _members_named(team: dict, word: str) -> list:
    """The members `word` names: those whose qualified label (name@home) it is, else those
    with that name."""
    by_label = [m for m in team.get("members", []) if teams.label(m) == word]
    return by_label or [m for m in team.get("members", []) if m.get("name") == word]


def _name_of(member: dict) -> str:
    return member.get("name") or teams.label(member)


def _label_of(handle: dict) -> str | None:
    """The qualified name `teams.label` gives a session: name@home."""
    if not isinstance(handle, dict) or not handle.get("name") or not handle.get("home"):
        return None
    return "%s@%s" % (handle["name"], os.path.basename(str(handle["home"]).rstrip("/")).lstrip(".") or "?")


def _carriers(word: str) -> dict:
    """identity-key -> identity of every session known to have carried the name `word`
    (bare, or qualified as name@home): registered sessions, and sessions a handover record
    shows under it."""
    from . import handoff, handover, paths, registry
    found = {}

    def add(record):
        try:
            ident = handoff._identity(record)
        except (ValueError, TypeError):
            return
        found[json.dumps(ident, sort_keys=True)] = ident

    def named(handle):
        return isinstance(handle, dict) and word in (handle.get("name"), _label_of(handle))

    for rec in registry.records():
        if named(rec):
            add(rec)
    try:
        names = os.listdir(paths.path(handover.DIRECTORY))
    except OSError:
        names = []
    for name in names:
        rec = paths.read_json(paths.path(handover.DIRECTORY, name)) if name.endswith(".json") else None
        if isinstance(rec, dict) and named(rec.get("from")):
            add(rec.get("from_identity") or {})
    return found


def current_member(team: dict, identity: dict):
    """The member of `team` that session `identity` is, now. The one place `check` asks where
    a seat actually is."""
    from . import registry
    record = None
    try:
        record = registry.by_session(identity["runtime"], identity["session_id"], home=identity["home"])
    except (KeyError, ValueError, TypeError):
        pass
    record = record or dict(identity)
    for member in team.get("members", []):
        if teams.matches(member, record):
            return member
    return None


def _walk(team: dict, identity: dict):
    """(kind, detail, member): follow the handovers from `identity` hop by hop. A hop counts
    only if it is finished AND moved this team's seat (the finished record lists the teams it
    moved); the walk ends at the first session that now holds a seat in the team."""
    from . import handover, migration
    seen, current, hops = set(), identity, 0
    for _ in range(handover.CHAIN):
        key = json.dumps(current, sort_keys=True)
        if key in seen:
            break
        seen.add(key)
        rec = handover.load(current)
        if rec is None:
            moved = migration.retirement(current)
            if moved and moved["status"] == "committed":
                current = handover._identity(moved["target"])      # a profile migration moves every seat
            else:
                if hops:
                    return "successor_not_member", "the chain of handovers ends at a session that is not in team %s" % team["name"], None
                return "no_succession", "no handover or migration record names a successor", None
        else:
            if not handover.is_done(rec):
                return "no_succession", "its handover to %s did not finish" % (
                    (rec.get("to") or {}).get("name") or "another session"), None
            if team["name"] not in {t.get("team") for t in rec.get("teams") or [] if isinstance(t, dict)}:
                return "seat_not_moved", "its handover did not move its seat in team %s" % team["name"], None
            current = rec["to_identity"]
        hops += 1
        member = current_member(team, current)
        if member:
            return "successor", None, member
    return "successor_not_member", "the chain of handovers ends at a session that is not in team %s" % team["name"], None


def _walk_remote(team: dict, endpoint: dict):
    """The same for a session on another machine, from the handover testimony kept here
    (handover.testified_chain). A testimony names two endpoints and nothing else: no team and
    no completion state. It cannot show that THIS team's seat moved, so it never makes a
    proposal: when it leads to a current member, the user is told what it says."""
    from . import handover, network_identity
    chain = handover.testified_chain(endpoint)
    if not chain:
        return "no_succession", "no handover testimony names a successor", None
    for hop in chain:
        member = current_member(team, hop)
        if member:
            return "remote_succession_unverified", (
                "machine %s testified that its session handed over to %s, which is now in team %s; a testimony "
                "names no team and no completed move, so it does not show that this seat moved: confirm with "
                "that session before reassigning" % (endpoint["machine"][:8], network_identity.target(hop),
                                                     team["name"])), None
    return "successor_not_member", "the testified chain of handovers ends at a session that is not in team %s" % team["name"], None


def check(me, team: str | None = None) -> dict:
    if not isinstance(me, dict) or not me.get("ref"):
        raise WbsError("no calling session; run this from a registered session")
    record, choose = _pick_team(me, team)
    if choose:
        raise WbsError("this session is in teams %s: name one with --team" % ", ".join(choose))
    if not record:
        raise WbsError("this session is in no team")
    where = _where(record)
    path = where["wbs"]
    out = {"team": record["name"], "wbs": path, "canonical_here": where["canonical_here"],
           "canonical_machine": where["canonical_machine"], "exists": False, "unfinished": 0,
           "proposals": [], "ask": []}
    if not os.path.exists(path):
        return out
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise WbsError("cannot read %s: %s" % (path, exc))
    nodes = data.get("nodes") if isinstance(data, dict) else None
    if not isinstance(nodes, list):
        raise WbsError("%s has no nodes list" % path)
    out["exists"] = True
    cli = detect(me).get("cli")
    cache = {}
    for node in nodes:
        if not isinstance(node, dict) or node.get("kind") == "group":
            continue
        status = str(node.get("status") or "open").strip().lower()
        owner = node.get("owner")
        if status in FINISHED or not isinstance(owner, str) or not owner.strip():
            continue
        owner = owner.strip()
        out["unfinished"] += 1
        item = {"node": node.get("id"), "title": node.get("title"), "owner": owner}
        seated = _members_named(record, owner)
        if not seated and _is_endpoint(owner) and current_member(record, _is_endpoint(owner)):
            continue                       # the owner's own endpoint is a current member: no search
        if len(seated) > 1:
            out["ask"].append(dict(item, kind="ambiguous_owner", detail=(
                "%d members of team %s are called %r: name the owner as name@home" % (len(seated), record["name"], owner))))
            continue
        if seated:
            continue
        if owner not in cache:
            cache[owner] = _resolve(record, owner)
        kind, detail, successor = cache[owner]
        if kind != "successor":
            out["ask"].append(dict(item, kind=kind, detail=detail))
            continue
        name = _name_of(successor)
        verifier = str(node.get("verifier") or "").strip()
        arguments = _arguments(where, str(node.get("id")), name)
        proposal = dict(item, reassign_to=name, update=["--id", str(node.get("id")), "--owner", name],
                        arguments=arguments, command=_command(cli, arguments))
        if verifier and verifier.lower() in (name.lower(), teams.label(successor).lower()):
            proposal["verifier_conflict"] = True
            out["ask"].append(dict(item, kind="verifier_conflict", detail=(
                "%s would own and verify this node%s: pick another verifier before it is marked done"
                % (name, " (cross_verify is on)" if node.get("cross_verify") else ""))))
        out["proposals"].append(proposal)
    return out


def _arguments(where: dict, node: str, owner: str) -> list:
    """What jstack's wbs.py is given to apply a proposal: the file, the node and owner, and the
    two render targets (without them WBS.md and WBS.html go stale)."""
    folder = where["team_folder"]
    return ["update", where["wbs"], "--id", node, "--owner", owner,
            "--render", os.path.join(folder, "WBS.md"), "--render-html", os.path.join(folder, "WBS.html")]


def _command(cli, arguments: list):
    """The whole command, or None when this session cannot name dag-manager's wbs.py: then
    there is nothing to run, and the arguments are what wbs.py will need."""
    import shlex
    if not cli:
        return None
    return " ".join(shlex.quote(x) for x in ["python3", cli] + arguments)


def _is_endpoint(owner: str):
    """The remote endpoint a `net:` owner names, or None."""
    from . import network_identity
    if not owner.startswith("net:"):
        return None
    try:
        return network_identity.parse_target(owner)
    except ValueError:
        return None


def _resolve(team: dict, owner: str):
    """(kind, detail, successor member) for an owner that is not in the team."""
    endpoint = _is_endpoint(owner)
    if endpoint:
        return _walk_remote(team, endpoint)
    carried = _carriers(owner)
    if not carried:
        return "ambiguous_owner", "no session by the name %r is known here" % owner, None
    if len(carried) > 1:
        return "ambiguous_owner", "%d sessions have carried the name %r: name the owner as name@home" % (len(carried), owner), None
    return _walk(team, next(iter(carried.values())))


def render_check(result: dict) -> str:
    if not result["exists"]:
        return "team %s has no wbs.json (%s)" % (result["team"], result["wbs"])
    lines = ["team %s: %s%s, %d unfinished owned node(s), %d to reassign, %d for your user"
             % (result["team"], result["wbs"],
                " (a local copy on this machine; the canonical one is on %s)" % result["canonical_machine"]
                if result["canonical_here"] is False else "",
                result["unfinished"], len(result["proposals"]), len(result["ask"]))]
    for p in result["proposals"]:
        how = p["command"] if p["command"] else (
            "needs dag-manager's wbs.py, which this session cannot find (jstack is not available to it); "
            "give it these arguments: " + " ".join(p["arguments"]))
        lines.append("propose: node %s %s: owner %s -> %s\n    %s"
                     % (p["node"], json.dumps(p["title"], ensure_ascii=False), p["owner"], p["reassign_to"], how))
    for a in result["ask"]:
        lines.append("ask your user: node %s (owner %s): %s: %s" % (a["node"], a["owner"], a["kind"], a["detail"]))
    return "\n".join(lines)
