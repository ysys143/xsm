"""Owned entries in a Devin CLI profile: hook groups in config.json, one server in mcp_config.json, the skill.

`--home` is Devin's config folder (`~/.config/devin`, or `$XDG_CONFIG_HOME/devin` of
another profile). Devin reads user-level hooks only from the `hooks` key of config.json
(a user-level hooks.v1.json is not read: measured on 3000.15.14), and that file is shared:
Devin rewrites it, and other tools keep their own hook groups in the same lists. So xsm
owns entries, not the file. Each of its hook commands ends with a marker that names this
install, the server entry is recorded whole, and uninstall takes out exactly those and
nothing that was edited since.

A server named `xsm` here replaces the one Devin imports from Claude Code's config
(measured). `read_config_from`, workspace trust and credentials are never touched, and
`devin plugins` is not used: it records plugins in the person's cloud account.

`--allow-tools` adds one permission rule, on request only: Devin asks before every MCP
tool call, and an ACK waiting behind an unanswered prompt outlives its claim.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import uuid

from . import host_install as host, host_skill, install

RUNTIME = "devin"
SERVER = "xsm"
MARKER = "#xsm-devin-hook"
RULE = "mcp__%s__*" % SERVER
ASSETS = ("integrations/devin/mcp_host.py", "integrations/devin/hook.py", "hooks/xsm-host-hook",
          "hooks/xsm-host-mcp", "clients/python/xsm_mcp_host.py", "clients/python/xsm_hook_client.py",
          "clients/python/xsm_host.py", "clients/python/xsm_client.py", "xsm/protocol.py", "clients/python/xsm_acp_worker.py",
          "integrations/devin/worker_frontend.py", host_skill.SOURCE)
# event -> the launcher's gate. A tool boundary starts no python until mail is waiting.
EVENTS = (("SessionStart", "always"), ("UserPromptSubmit", "always"), ("PostToolUse", "pending"),
          ("Stop", "always"), ("SessionEnd", "always"))
HOOK_SECONDS = 10


def _config(home):
    return os.path.join(home, "config.json")


def _servers(home):
    return os.path.join(home, "mcp_config.json")


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


def read_record(home):
    filename = host.record_path(RUNTIME, home)
    if os.path.islink(filename):
        raise install.InstallConflictError("host ownership symlink preserved")
    if not os.path.exists(filename):
        return None
    value = json.loads(Path(filename).read_text())
    valid_hash = lambda v: v is None or (isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v))
    if (not isinstance(value, dict) or value.get("bindingInstall") != 3 or
            value.get("runtime") != RUNTIME or value.get("home") != home or
            value.get("file") != _config(home) or
            value.get("phase") not in ("prepared", "installed", "removing", "removed") or
            not isinstance(value.get("install_id"), str) or
            not re.fullmatch(r"[0-9a-f]{32}", value["install_id"]) or
            not isinstance(value.get("root"), str) or not os.path.isabs(value["root"]) or
            not valid_hash(value.get("hooks_sha256")) or not valid_hash(value.get("server_sha256")) or
            type(value.get("allowed", False)) is not bool or not isinstance(value.get("created", []), list)):
        raise install.InstallConflictError("invalid Devin ownership record preserved")
    return value


def _read(target):
    """A config file as plain JSON, or a refusal: a file with comments would lose them."""
    try:
        return install._read_settings(target)
    except json.JSONDecodeError as error:
        raise install.InstallConflictError(
            "%s is not plain JSON (%s); preserved" % (os.path.basename(target), error.msg)) from error


def _ours(group, ident):
    marker = "%s %s" % (MARKER, ident)
    return isinstance(group, dict) and any(
        isinstance(handler, dict) and str(handler.get("command") or "").rstrip().endswith(marker)
        for handler in group.get("hooks") or ())


def _held(data, ident):
    """event -> this install's groups, as the file has them now."""
    hooks = data.get("hooks") if isinstance(data.get("hooks"), dict) else {}
    found = {event: [group for group in groups if _ours(group, ident)] for event, groups in hooks.items()}
    return {event: groups for event, groups in found.items() if groups}


def _command(root, home, ident, gate):
    return "%s integrations/devin/hook.py %s - --home %s %s %s" % (
        shlex.quote(os.path.join(root, "hooks/xsm-host-hook")), gate, shlex.quote(home), MARKER, ident)


def wanted(root, python, ident, home):
    hooks = {event: [{"hooks": [{"type": "command", "command": _command(root, home, ident, gate),
                                 "timeout": HOOK_SECONDS}]}] for event, gate in EVENTS}
    server = {"command": os.path.join(root, "hooks/xsm-host-mcp"),
              "args": ["integrations/devin/mcp_host.py", "--home", home], "env": {"XSM_PYTHON": python}}
    return hooks, server


def assets(root):
    for name in ASSETS:
        if not os.path.isfile(os.path.join(root, name)):
            raise ValueError("runtime snapshot lacks Devin assets; update xsm first")


def _allow_list(data):
    permissions = data.get("permissions")
    allow = permissions.get("allow") if isinstance(permissions, dict) else None
    return allow if isinstance(allow, list) else None


def inspect(home):
    record = read_record(home)
    ident = (record or {}).get("install_id")
    config, _ = _read(_config(home))
    servers, _ = _read(_servers(home))
    active = record is not None and record["phase"] != "removed"
    held = _held(config, ident) if ident else {}
    entry = (servers.get("mcpServers") or {}).get(SERVER) if isinstance(servers.get("mcpServers"), dict) else None
    hooks_ours = bool(held) and active
    server_ours = entry is not None and active and _digest(entry) == record.get("server_sha256")
    state = dict(runtime=RUNTIME, home=home, file=_config(home), mcp_file=_servers(home), requires_reload=True,
                 runtime_root=(record or {}).get("root"),
                 hooks="managed" if hooks_ours else "absent",
                 mcp="managed" if server_ours else "other" if entry is not None else "absent")
    if hooks_ours and active and _digest(held) != record.get("hooks_sha256"):
        state["hooks"] = "edited"
    if state["hooks"] == "managed" and state["mcp"] == "managed":
        state["status"] = "managed"
    elif state["hooks"] == "absent" and state["mcp"] in ("absent", "other"):
        # A profile xsm installed into and that no longer has its entries: Devin rewrites
        # config.json from what it held when it started, which drops entries added meanwhile.
        state["status"] = "lost" if active and record["phase"] == "installed" else "absent"
    else:
        state["status"] = "partial"
    state["skill"] = host_skill.state(home, record)
    process_model = config.get("process_model")
    if isinstance(process_model, str):
        state["process_model"] = process_model
    allow = _allow_list(config) or []
    state["tools"] = ("allowed" if RULE in allow or "mcp__*" in allow
                      else "Devin asks before each xsm tool call; install with --allow-tools to allow them")
    return state


def apply(home, dry_run=False, allow_tools=False):
    with install._target_lock(_config(home)), install._target_lock(_servers(home)):
        before = inspect(home)
        assets(install.REPO)
        if before["mcp"] == "other":
            raise install.InstallConflictError(
                "mcp_config.json already has a server named %s that xsm did not write; preserved" % SERVER)
        if before["hooks"] == "edited":
            raise install.InstallConflictError("xsm's Devin hook entries were edited; preserved")
        host_skill.check(home, read_record(home))
        if dry_run:
            return dict(before, action="install", dry_run=True, allow_tools=bool(allow_tools))
        previous = read_record(home)
        python = install.resolve_python(None)
        probe = install.subprocess.run([python, "-c", "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)"],
                                       capture_output=True, timeout=5)
        if probe.returncode:
            raise ValueError("native host requires Python 3.9 or newer")
        root = install.REPO if install.runtime_in_place() else install.make_snapshot()["path"]
        assets(root)
        ident = (previous or {}).get("install_id") or uuid.uuid4().hex
        hooks, server = wanted(root, python, ident, home)
        os.makedirs(home, mode=0o700, exist_ok=True)
        # A file this install brings into being is taken away again when nothing else is in it.
        created = set((previous or {}).get("created") or ()) if previous and previous["phase"] != "removed" else set()
        created |= {os.path.basename(target) for target in (_config(home), _servers(home))
                    if not os.path.lexists(target)}
        record = dict(bindingInstall=3, runtime=RUNTIME, home=home, file=_config(home), root=root, python=python,
                      install_id=ident, phase="prepared", hooks_sha256=_digest(hooks), server_sha256=_digest(server),
                      allowed=bool((previous or {}).get("allowed")), created=sorted(created),
                      skill=list((previous or {}).get("skill") or []),
                      skill_dirs=list((previous or {}).get("skill_dirs") or []))
        host.save_record(record)
        # The server first: hooks with no bridge to find do nothing, a bridge with no hooks
        # still serves its tools.
        servers, expected = _read(_servers(home))
        table = servers.setdefault("mcpServers", {})
        if not isinstance(table, dict):
            raise install.InstallConflictError("mcp_config.json mcpServers is not an object; preserved")
        changed = table.get(SERVER) != server
        if changed:
            table[SERVER] = server
            install._write_settings(_servers(home), servers, expected, "devin-server", server)
        config, expected = _read(_config(home))
        original = copy.deepcopy(config)
        table = config.setdefault("hooks", {})
        for event in list(table):
            table[event] = [group for group in table[event] if not _ours(group, ident)]
            if not table[event] and event not in hooks:
                del table[event]
        for event, groups in hooks.items():
            table.setdefault(event, []).extend(copy.deepcopy(groups))
        if allow_tools:
            permissions = config.setdefault("permissions", {})
            if not isinstance(permissions, dict) or not isinstance(permissions.setdefault("allow", []), list):
                raise install.InstallConflictError("config.json permissions are not a list xsm can extend; preserved")
            if RULE not in permissions["allow"]:
                permissions["allow"].append(RULE)
                record["allowed"] = True
        if config != original:
            install._write_settings(_config(home), config, expected, "devin-hooks",
                                    {"hooks": hooks, "allowed": record["allowed"]})
            changed = True
        changed = host_skill.write(home, root, record, host.save_record) or changed
        record["phase"] = "installed"
        host.save_record(record)
        return dict(inspect(home), status="installed", changed=changed)


def remove(home, dry_run=False):
    with install._target_lock(_config(home)), install._target_lock(_servers(home)):
        before = inspect(home)
        if dry_run:
            return dict(before, action="remove", dry_run=True)
        record = read_record(home)
        if record is None or record["phase"] == "removed":
            return dict(before, changed=False)
        if before["hooks"] == "edited":
            raise install.InstallConflictError("xsm's Devin hook entries were edited; preserved")
        ident = record["install_id"]
        host.save_record(dict(record, phase="removing"))
        changed = False
        config, expected = _read(_config(home))
        original = copy.deepcopy(config)
        table = config.get("hooks") if isinstance(config.get("hooks"), dict) else {}
        for event in list(table):
            table[event] = [group for group in table[event] if not _ours(group, ident)]
            if not table[event]:
                del table[event]
        if "hooks" in config and not config["hooks"]:
            del config["hooks"]
        allow = _allow_list(config)
        if record.get("allowed") and allow is not None and RULE in allow:
            allow.remove(RULE)
            if not allow:
                del config["permissions"]["allow"]
                if not config["permissions"]:
                    del config["permissions"]
        created = record.get("created") or []
        if config != original:
            if not config and "config.json" in created:
                _unlink(_config(home), expected)
            else:
                install._write_settings(_config(home), config, expected, "devin-hooks", {})
            changed = True
        servers, expected = _read(_servers(home))
        table = servers.get("mcpServers") if isinstance(servers.get("mcpServers"), dict) else {}
        if SERVER in table:
            if _digest(table[SERVER]) != record["server_sha256"]:
                raise install.InstallConflictError("xsm's Devin server entry was edited; preserved")
            del table[SERVER]
            if servers == {"mcpServers": {}} and "mcp_config.json" in created:
                _unlink(_servers(home), expected)
            else:
                install._write_settings(_servers(home), servers, expected, "devin-server", {})
            changed = True
        changed = host_skill.remove(home, record) or changed
        host.save_record(dict(record, phase="removed", allowed=False, created=[], skill=[], skill_dirs=[]))
        return dict(before, status="removed", changed=changed)


def _unlink(target, expected):
    """Remove a file this install created, unless it changed since it was read."""
    if install.file_revision(target) != expected:
        raise install.InstallConflictError("installer-conflict: target changed before removal")
    os.unlink(target)


def roots(record):
    result = [record["root"]] if record["phase"] != "removed" else []
    for target in (_config(record["home"]), _servers(record["home"])):
        try:
            with open(target, encoding="utf-8") as stream:
                text = stream.read()
        except OSError:
            continue
        result.extend(install.runtime_dir(sid) for sid in install._snapshot_ids(text))
    return result
