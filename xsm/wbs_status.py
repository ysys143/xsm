"""Whether to recommend a WBS (jstack's dag-manager) to a team, and who owns what in it.

Two read-only questions, `xsm wbs status` and `xsm wbs check`; neither writes anything.

status(me, team) reports facts and a recommendation:

- Is dag-manager usable by the CALLING session? Read from the runtime and home the session
  record names (registry.me() for the CLI, the identified caller for MCP). receive.home_of
  is not used: it leans on a hook's transcript_path and falls back to the default home
  anywhere else. The reading is strict (see `detect`); this module never relaxes
  install.py's own xsm-plugin detection, which counts an omitted `enabled` as on.
- Did the team decide? The board item `decision: project-management` must have ONE current
  version whose node names a decision record that exists and verifies (board.load_decision,
  the check the board makes before it prints "decided by"). The answer must be exactly
  "track in WBS" (adopted) or "board only" (declined); anything else is unconfirmed. Whether
  a wbs.json exists is never looked at.
- The workers this session spawned that are running now, counted by parent as
  workers._owned_foreign_busy does; an owned worker counts when busy or idle.

The recommendation is yes only when dag-manager is available, the team has no decision
record, nobody is absent from the session (no worker without a person), and the work is
worth it: the caller formed the team a moment ago, or runs two workers or more. The
trigger is derived from those facts, so `xsm wbs status` takes no event argument: the
agent calls it after `team create` and after the second worker, and the answer follows.
The recommendation is advice. Adopting needs the user's yes through xsm_decide.

check(me, team) reads the team's wbs.json and compares the owners of unfinished nodes with
the team as it is now (members, then the succession chain of a session that handed over).
It proposes "reassign to <successor>" where the chain leads to a current member, and marks
for the user what it cannot settle. The board announcement of a handover is not consulted:
it is written before the seats move, a handover that is cancelled leaves it behind, and a
team joined late is moved without one.
"""
from __future__ import annotations

import json
import os
import re
import time

from . import board, teams

JSTACK = "jstack@jstack"
SKILL = "dag-manager"
ITEM = "decision: project-management"
ADOPT, DECLINE = "track in WBS", "board only"
OPTIONS = [ADOPT, DECLINE]
JUST_FORMED_SECONDS = 1800
WORKERS_FOR_WBS = 2
FINISHED = ("done", "cancelled", "closed")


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


_HEADER = re.compile(r"^\[plugins\.(?:\"%s\"|'%s')\][ \t]*(?:#.*)?$" % (JSTACK, JSTACK), re.M)


def codex_enabled(text: str, use_tomllib: bool = True) -> bool:
    """Whether config.toml has [plugins."jstack@jstack"] with an explicit `enabled = true`.
    An omitted `enabled`, a string, or text that does not parse is off. Without tomllib
    (3.9) only the form Codex writes is read."""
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
    if len(_HEADER.findall(text)) != 1:
        return False
    body = text[_HEADER.search(text).end():]
    nxt = re.search(r"^[ \t]*\[", body, re.M)
    body = body[:nxt.start()] if nxt else body
    values = re.findall(r"^[ \t]*enabled[ \t]*=[ \t]*(.*?)[ \t]*(?:#.*)?$", body, re.M)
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


def detect(me) -> dict:
    """What `me`'s own runtime and home say about jstack's dag-manager. Any failure is
    "not available" with the reason; nothing here raises."""
    out = {"available": False, "why": None, "runtime": None, "home": None, "root": None,
           "skill": None, "cli": None}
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
                           cli=os.path.abspath(cli))
                return out
        out["why"] = "dag-manager's SKILL.md and scripts/wbs.py are not in the installed jstack"
    except Exception as exc:                    # fail open: the recommendation is advice
        out["available"] = False
        out["why"] = "jstack could not be read (%s)" % exc.__class__.__name__
    return out


# --- the team's decision --------------------------------------------------------------------

def adoption(team: str) -> dict:
    """{"state", "answer", "decision", "versions", "record", "note"} for the board item.
    Never looks at wbs.json."""
    heads = board.current(team).get(ITEM, [])
    out = {"state": "unconfirmed", "answer": None, "decision": None, "versions": len(heads),
           "record": False, "note": None}
    if not heads:
        out["note"] = "no decision on the board yet"
        return out
    verified = []
    for node in heads:
        rec = board.load_decision(team, node["decision"]) if node.get("decision") else None
        if rec and rec.get("item") == ITEM:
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

def running_workers(me) -> list:
    """Names of the workers `me` spawned that run now: the parent test of
    workers._owned_foreign_busy; state != gone for an ordinary worker, busy or idle for an
    owned one."""
    from . import owned_requests, workers
    try:
        parent = owned_requests._native(me)
    except owned_requests.OwnedError:
        parent = None
    names = []
    for worker in workers.all_workers():
        same = (worker.get("parent_native") == parent if worker.get("parent_native")
                else worker.get("parent_ref") == (me or {}).get("ref"))
        if not same:
            continue
        try:
            state = workers.state(worker)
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
    """(team record or None, names to choose from)."""
    if team:
        try:
            record = teams.require(team)
        except teams.TeamError as exc:
            raise WbsError(str(exc))
        if not teams.is_member(record, me):
            raise WbsError("this session is not a member of team %s" % team)
        return record, []
    names = sorted(t["name"] for t in teams.teams_of(me))
    own = [n for n in names if not (teams.load(n) or {}).get("pair")]
    names = own or names
    if len(names) == 1:
        return teams.load(names[0]), []
    return None, names


def _just_formed(team: dict, me: dict) -> bool:
    try:
        return bool(team.get("created_by") and teams.matches(team["created_by"], me)
                    and time.time() - float(team.get("created_at") or 0) <= JUST_FORMED_SECONDS)
    except (TypeError, ValueError):
        return False


def status(me, team: str | None = None) -> dict:
    from . import consent
    found = detect(me)
    out = {"available": found["available"], "why_unavailable": found["why"],
           "runtime": found["runtime"], "home": found["home"], "skill": found["skill"],
           "cli": found["cli"], "team": None, "choose_team": [], "lead": None,
           "adoption": None, "running_workers": 0, "workers": [], "unattended": False,
           "just_formed": False, "recommend": "no", "reason": None}
    if not isinstance(me, dict) or not me.get("ref"):
        out["reason"] = "no calling session; run this from a registered session"
        return out
    out["workers"] = running_workers(me)
    out["running_workers"] = len(out["workers"])
    try:
        out["unattended"] = bool(consent.unattended(me))
    except Exception:
        out["unattended"] = False
    record, choose = _pick_team(me, team)
    out["choose_team"] = choose
    if record:
        out["team"] = record["name"]
        out["lead"] = teams.label(record["lead"]) if record.get("lead") else None
        out["adoption"] = adoption(record["name"])
        out["just_formed"] = _just_formed(record, me)
    if not out["available"]:
        out["reason"] = "dag-manager is not available to this session: %s" % found["why"]
    elif choose:
        out["reason"] = "this session is in teams %s: name one with --team" % ", ".join(choose)
    elif not record:
        out["reason"] = ("this session is in no team%s"
                         % ("; with %d workers running, form a team first (xsm team create <name>)"
                            % out["running_workers"] if out["running_workers"] >= WORKERS_FOR_WBS else ""))
    elif out["unattended"]:
        out["reason"] = "no person is at this session: send the suggestion to your parent or the lead"
    elif out["adoption"]["record"]:
        out["reason"] = "the team already has a decision record on %s (answer: %r)" % (
            ITEM, out["adoption"]["answer"])
    elif not (out["just_formed"] or out["running_workers"] >= WORKERS_FOR_WBS):
        out["reason"] = ("the team was not formed just now and this session runs %d worker(s): "
                         "ask again when it runs %d or more" % (out["running_workers"], WORKERS_FOR_WBS))
    else:
        out["recommend"] = "yes"
        out["reason"] = ("%s, and the team has no decision on %s: judge whether the work meets "
                         "dag-manager's \"use it\" criteria, then ask your user with xsm_decide"
                         "(options=%s, team=%s, item=%r)"
                         % ("the team was formed just now" if out["just_formed"]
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
    lines.append("jstack dag-manager: %s" % ("available" if result["available"]
                                             else "not available (%s)" % result["why_unavailable"]))
    if result["available"]:
        lines += ["  skill: %s" % result["skill"], "  cli: %s" % result["cli"]]
    if adopt:
        lines.append("adoption: %s%s%s" % (adopt["state"], " (%s)" % adopt["answer"] if adopt["answer"] else "",
                                          " - %s" % adopt["note"] if adopt["note"] else ""))
    lines.append("running workers: %d%s" % (result["running_workers"],
                                           " (%s)" % ", ".join(result["workers"]) if result["workers"] else ""))
    lines.append("unattended: %s" % ("yes" if result["unattended"] else "no"))
    lines.append("recommend: %s - %s" % (result["recommend"], result["reason"]))
    return "\n".join(lines)


# --- check ----------------------------------------------------------------------------------

def _members_named(team: dict, word: str) -> list:
    return [m for m in team.get("members", []) if word in (m.get("name"), teams.label(m))]


def _name_of(member: dict) -> str:
    return member.get("name") or teams.label(member)


def _carriers(word: str) -> dict:
    """identity-key -> identity of every session known to have carried the name `word`:
    registered sessions, and sessions a handover record shows under it."""
    from . import handoff, handover, paths, registry
    found = {}

    def add(record):
        try:
            ident = handoff._identity(record)
        except (ValueError, TypeError):
            return
        found[json.dumps(ident, sort_keys=True)] = ident

    for rec in registry.records():
        if rec.get("name") == word:
            add(rec)
    try:
        names = os.listdir(paths.path(handover.DIRECTORY))
    except OSError:
        names = []
    for name in names:
        rec = paths.read_json(paths.path(handover.DIRECTORY, name)) if name.endswith(".json") else None
        if isinstance(rec, dict) and (rec.get("from") or {}).get("name") == word:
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


def _successor(identity: dict):
    """(identity, why not): where the chain of finished handovers from `identity` ends."""
    from . import handover
    first = handover.load(identity)
    if first is not None and not handover.is_done(first):
        return None, "its handover to %s did not finish" % ((first.get("to") or {}).get("name") or "another session")
    try:
        nxt = handover.successor_identity(identity)
    except (ValueError, TypeError):
        nxt = None
    if not nxt:
        return None, "no handover or migration record names a successor"
    return nxt, None


def check(me, team: str | None = None) -> dict:
    if not isinstance(me, dict) or not me.get("ref"):
        raise WbsError("no calling session; run this from a registered session")
    record, choose = _pick_team(me, team)
    if choose:
        raise WbsError("this session is in teams %s: name one with --team" % ", ".join(choose))
    if not record:
        raise WbsError("this session is in no team")
    path = os.path.join(teams.folder(record["name"]), "wbs.json")
    out = {"team": record["name"], "wbs": path, "exists": False, "unfinished": 0,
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
        if _members_named(record, owner):
            continue
        if owner not in cache:
            cache[owner] = _resolve(record, owner)
        kind, detail, successor = cache[owner]
        item = {"node": node.get("id"), "title": node.get("title"), "owner": owner}
        if kind != "successor":
            out["ask"].append(dict(item, kind=kind, detail=detail))
            continue
        name = _name_of(successor)
        verifier = str(node.get("verifier") or "").strip()
        proposal = dict(item, reassign_to=name, update=["--id", str(node.get("id")), "--owner", name])
        if verifier and verifier.lower() in (name.lower(), teams.label(successor).lower()):
            proposal["verifier_conflict"] = True
            out["ask"].append(dict(item, kind="verifier_conflict", detail=(
                "%s would own and verify this node%s: pick another verifier before it is marked done"
                % (name, " (cross_verify is on)" if node.get("cross_verify") else ""))))
        out["proposals"].append(proposal)
    return out


def _resolve(team: dict, owner: str):
    """(kind, detail, successor member) for an owner that is not in the team."""
    carried = _carriers(owner)
    if not carried:
        return "ambiguous_owner", "no session by the name %r is known here" % owner, None
    if len(carried) > 1:
        return "ambiguous_owner", "%d sessions have carried the name %r" % (len(carried), owner), None
    identity = next(iter(carried.values()))
    nxt, why = _successor(identity)
    if not nxt:
        return "no_succession", "%s: %s" % (owner, why), None
    member = current_member(team, nxt)
    if not member:
        return "successor_not_member", ("%s handed its place to a session that is not in team %s"
                                        % (owner, team["name"])), None
    return "successor", None, member


def render_check(result: dict) -> str:
    if not result["exists"]:
        return "team %s has no wbs.json (%s)" % (result["team"], result["wbs"])
    lines = ["team %s: %s, %d unfinished owned node(s), %d to reassign, %d for your user"
             % (result["team"], result["wbs"], result["unfinished"], len(result["proposals"]),
                len(result["ask"]))]
    for p in result["proposals"]:
        lines.append("propose: node %s %s: owner %s -> %s  (wbs.py update --id %s --owner %s)"
                     % (p["node"], json.dumps(p["title"], ensure_ascii=False), p["owner"], p["reassign_to"],
                        p["node"], p["reassign_to"]))
    for a in result["ask"]:
        lines.append("ask your user: node %s (owner %s): %s: %s" % (a["node"], a["owner"], a["kind"], a["detail"]))
    return "\n".join(lines)
