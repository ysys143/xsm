"""Owned Antigravity CLI (agy) plugin folder: three generated files and the skill under <config root>/plugins/xsm.

`--home` is the agy customization root (`~/.gemini/config`, or `<HOME>/.gemini/config` of
another profile). agy loads a plugin folder placed there by hand, with its hooks and its
MCP server (measured on 1.5.24). Nothing else in that root is touched: not the person's
own hooks.json or mcp_config.json, not config.json, not another plugin.

`--allow-tools` is the one thing outside the folder, and only on request: agy asks before
every MCP tool call and waits as long as it takes, longer than a claim's lease, so an ACK
can be lost behind an unanswered prompt. With the option, the rules for xsm's own tools
go into agy's settings.json and are taken out again on uninstall.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import uuid

from . import host_install as host, host_skill, install

RUNTIME = "agy"
PLUGIN = "xsm"
SERVER = "xsm"
FILES = ("plugin.json", "mcp_config.json", "hooks.json")
ASSETS = ("integrations/agy/mcp_host.py", "integrations/agy/hook.py", "hooks/xsm-host-hook", "hooks/xsm-host-mcp",
          "clients/python/xsm_mcp_host.py", "clients/python/xsm_hook_client.py", "clients/python/xsm_host.py",
          "clients/python/xsm_client.py", "xsm/protocol.py", "clients/python/xsm_acp_worker.py",
          "integrations/agy/worker_frontend.py", host_skill.SOURCE)
# A turn's first model call always reaches the hook; later ones only when mail is waiting.
FIRST_CALL = '"invocationNum" *: *0[^0-9]'
HOOK_SECONDS = 10


def _folder(home):
    return os.path.join(home, "plugins", PLUGIN)


def read_record(home):
    filename = host.record_path(RUNTIME, home)
    if os.path.islink(filename):
        raise install.InstallConflictError("host ownership symlink preserved")
    if not os.path.exists(filename):
        return None
    value = json.loads(Path(filename).read_text())
    valid_hash = lambda v: isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v)
    if (not isinstance(value, dict) or value.get("bindingInstall") != 2 or
            value.get("runtime") != RUNTIME or value.get("home") != home or
            value.get("file") != _folder(home) or
            value.get("phase") not in ("prepared", "installed", "removing", "removed") or
            not isinstance(value.get("install_id"), str) or
            not re.fullmatch(r"[0-9a-f]{32}", value["install_id"]) or
            not isinstance(value.get("root"), str) or not os.path.isabs(value["root"]) or
            not isinstance(value.get("files"), dict) or set(value["files"]) != set(FILES) or
            not isinstance(value.get("allowed", []), list)):
        raise install.InstallConflictError("invalid agy ownership record preserved")
    for item in value["files"].values():
        if (not isinstance(item, dict) or not valid_hash(item.get("sha256")) or
                (item.get("previous_sha256") is not None and not valid_hash(item["previous_sha256"]))):
            raise install.InstallConflictError("invalid agy ownership digest preserved")
    return value


@contextlib.contextmanager
def directory(home, create=False):
    hfd, pfd = host._open_dirs(home, "plugins", create)
    fd = None
    try:
        if create:
            try:
                os.mkdir(PLUGIN, mode=0o700, dir_fd=pfd)
            except FileExistsError:
                pass
        fd = os.open(PLUGIN, os.O_RDONLY | host.DIRECTORY | host.NOFOLLOW, dir_fd=pfd)

        def guard():
            host._guard(home, "plugins", hfd, pfd)
            info = os.stat(PLUGIN, dir_fd=pfd, follow_symlinks=False)
            if host._identity(info) != host._identity(os.fstat(fd)):
                raise install.InstallConflictError("agy plugin directory changed")
        guard()
        yield fd, guard
    finally:
        if fd is not None:
            os.close(fd)
        os.close(pfd)
        os.close(hfd)


def owned(content, name, record):
    """These files are JSON and carry no comment line: the recorded digest is the mark."""
    if content is None:
        return
    if not record or record["phase"] == "removed":
        raise install.InstallConflictError("unowned agy plugin preserved")
    item = record["files"][name]
    allowed = {item["sha256"]}
    if record["phase"] in ("prepared", "removing"):
        allowed.add(item.get("previous_sha256"))
    if hashlib.sha256(content).hexdigest() not in allowed:
        raise install.InstallConflictError("edited agy plugin preserved")


def _strangers(fd):
    """Anything in the folder that is not one of the three files."""
    return sorted(name for name in os.listdir(fd) if name not in FILES and not name.startswith(".xsm-host-"))


def _other_servers(home):
    """Other plugins of this root that also carry an MCP server named like ours: an
    imported Claude Code setup does. agy then shows two sets of xsm tools."""
    found = []
    folder = os.path.join(home, "plugins")
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return found
    for name in names:
        if name == PLUGIN:
            continue
        try:
            with open(os.path.join(folder, name, "mcp_config.json"), encoding="utf-8") as stream:
                servers = (json.load(stream) or {}).get("mcpServers")
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(servers, dict) and SERVER in servers:
            found.append(name)
    return found


def settings_file(home):
    """agy keeps permission rules beside the customization root, in its application data."""
    return os.path.join(os.path.dirname(home), "antigravity-cli", "settings.json")


def tool_rules():
    from .operation_schema import TOOLS
    return ["mcp(%s_%s/%s)" % (PLUGIN, SERVER, tool["name"]) for tool in TOOLS]


def _allowed_now(home):
    try:
        with open(settings_file(home), encoding="utf-8") as stream:
            allow = ((json.load(stream) or {}).get("permissions") or {}).get("allow")
    except (OSError, ValueError, AttributeError):
        return []
    return allow if isinstance(allow, list) else []


def inspect(home):
    record = read_record(home)
    state = dict(runtime=RUNTIME, home=home, file=_folder(home), status="absent", requires_reload=True,
                 runtime_root=(record or {}).get("root"), revisions={})
    try:
        with directory(home) as (fd, guard):
            for name in FILES:
                content, revision, _ = host._read_at(fd, name)
                owned(content, name, record)
                state["revisions"][name] = revision
            guard()
    except FileNotFoundError:
        pass
    else:
        present = sum(v != "missing" for v in state["revisions"].values())
        state["status"] = "managed" if present == len(FILES) else "partial" if present else "absent"
    state["skill"] = host_skill.state(_folder(home), record)
    others = _other_servers(home)
    if others:
        state["other_xsm_servers"] = others
    added = (record or {}).get("allowed") or []
    present = _allowed_now(home)
    state["tools"] = ("allowed" if added and all(rule in present for rule in added)
                      else "agy asks before each xsm tool call; install with --allow-tools to allow them")
    return state


def assets(root):
    for name in ASSETS:
        if not os.path.isfile(os.path.join(root, name)):
            raise ValueError("runtime snapshot lacks agy assets; update xsm first")


def _hook(root, home, ident, gate, pattern):
    return "%s integrations/agy/hook.py %s %s --home %s #xsm-agy-hook %s" % (
        shlex.quote(os.path.join(root, "hooks/xsm-host-hook")), gate, shlex.quote(pattern), shlex.quote(home), ident)


def payloads(root, python, ident, home):
    handler = lambda gate, pattern="-": {"type": "command", "command": _hook(root, home, ident, gate, pattern),
                                         "timeout": HOOK_SECONDS}
    hooks = {PLUGIN: {"SessionStart": [handler("always")],
                      "PreInvocation": [handler("pending", FIRST_CALL)],
                      "Stop": [handler("always")]}}
    server = {"command": os.path.join(root, "hooks/xsm-host-mcp"),
              "args": ["integrations/agy/mcp_host.py", "--home", home],
              "env": {"XSM_PYTHON": python}}
    encode = lambda value: (json.dumps(value, indent=2) + "\n").encode()
    return {"plugin.json": encode({"name": PLUGIN}),
            "mcp_config.json": encode({"mcpServers": {SERVER: server}}),
            "hooks.json": encode(hooks)}


def replace(fd, guard, name, data, revision, mode):
    staged = ".xsm-host-" + uuid.uuid4().hex
    descriptor = os.open(staged, os.O_CREAT | os.O_EXCL | os.O_WRONLY | host.NOFOLLOW, mode or 0o600, dir_fd=fd)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            os.fchmod(stream.fileno(), mode if mode is not None else 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        guard()
        if host._read_at(fd, name)[1] != revision:
            raise install.InstallConflictError("agy plugin changed before commit")
        os.replace(staged, name, src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
    finally:
        try:
            os.unlink(staged, dir_fd=fd)
        except FileNotFoundError:
            pass


def _allow(home, previous):
    """Add the rules for xsm's tools to agy's settings.json; return the ones this added."""
    target = settings_file(home)
    data, expected = install._read_settings(target)
    permissions = data.setdefault("permissions", {})
    if not isinstance(permissions, dict) or not isinstance(permissions.setdefault("allow", []), list):
        raise install.InstallConflictError("agy settings permissions are not a list xsm can extend; preserved")
    held = list(previous or [])
    added = [rule for rule in tool_rules() if rule not in permissions["allow"]]
    if added:
        permissions["allow"].extend(added)
        install._write_settings(target, data, expected, "agy-tools", held + added)
    return held + added


def _disallow(home, rules):
    """Take out exactly the rules an install added. A rule the person removed stays removed."""
    target = settings_file(home)
    if not rules or not os.path.exists(target):
        return False
    data, expected = install._read_settings(target)
    allow = (data.get("permissions") or {}).get("allow") if isinstance(data.get("permissions"), dict) else None
    if not isinstance(allow, list) or not any(rule in allow for rule in rules):
        return False
    data["permissions"]["allow"] = [rule for rule in allow if rule not in rules]
    install._write_settings(target, data, expected, "agy-tools", [])
    return True


def apply(home, dry_run=False, allow_tools=False):
    with install._target_lock(_folder(home)):
        before = inspect(home)
        assets(install.REPO)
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
        data = payloads(root, python, ident, home)
        with directory(home, True) as (fd, guard):
            if (not previous or previous["phase"] == "removed") and _strangers(fd):
                raise install.InstallConflictError("an unowned agy plugin folder named xsm exists; preserved")
            current = {name: host._read_at(fd, name) for name in FILES}
            for name, (content, revision, _) in current.items():
                owned(content, name, previous)
                if revision != before["revisions"].get(name, "missing"):
                    raise install.InstallConflictError("agy plugin changed after inspection")
            record = dict(bindingInstall=2, runtime=RUNTIME, home=home, file=_folder(home), root=root, python=python,
                          install_id=ident, phase="prepared", allowed=list((previous or {}).get("allowed") or []),
                          files={name: dict(sha256=hashlib.sha256(data[name]).hexdigest(),
                                            previous_sha256=hashlib.sha256(current[name][0]).hexdigest()
                                            if current[name][0] is not None else None) for name in FILES})
            record["skill"] = list((previous or {}).get("skill") or [])
            record["skill_dirs"] = list((previous or {}).get("skill_dirs") or [])
            host_skill.check(_folder(home), previous)
            host.save_record(record)
            changed = False
            for name, (content, revision, mode) in current.items():
                if content != data[name]:
                    replace(fd, guard, name, data[name], revision, mode)
                    changed = True
            guard()
            changed = host_skill.write(_folder(home), root, record, host.save_record) or changed
            guard()
            if allow_tools:
                rules = _allow(home, record["allowed"])
                changed = changed or rules != record["allowed"]
                record["allowed"] = rules
            record["phase"] = "installed"
            for item in record["files"].values():
                item["previous_sha256"] = None
            host.save_record(record)
        return dict(inspect(home), status="installed", changed=changed)


def remove(home, dry_run=False):
    with install._target_lock(_folder(home)):
        before = inspect(home)
        if dry_run:
            return dict(before, action="remove", dry_run=True)
        record = read_record(home)
        if before["status"] == "absent":
            changed = bool(record) and _disallow(home, record.get("allowed"))
            if record:
                host.save_record(dict(record, phase="removed", allowed=[]))
            return dict(before, changed=changed)
        with directory(home) as (fd, guard):
            host.save_record(dict(record, phase="removing"))
            for name in FILES:
                guard()
                content, revision, _ = host._read_at(fd, name)
                owned(content, name, record)
                if revision != before["revisions"][name]:
                    raise install.InstallConflictError("agy plugin changed before removal")
                if content is not None:
                    os.unlink(name, dir_fd=fd)
                    os.fsync(fd)
            host_skill.remove(_folder(home), record)
            empty = not os.listdir(fd)
        if empty:
            # Only a folder this made and that holds nothing of anyone else's.
            try:
                os.rmdir(_folder(home))
            except OSError:
                pass
        _disallow(home, record.get("allowed"))
        host.save_record(dict(record, phase="removed", allowed=[], skill=[], skill_dirs=[]))
        return dict(before, status="removed", changed=True)


def roots(record):
    result = [record["root"]] if record["phase"] != "removed" else []
    try:
        with directory(record["home"]) as (fd, guard):
            for name in ("mcp_config.json", "hooks.json"):
                content, _, _ = host._read_at(fd, name)
                if content:
                    result.extend(install.runtime_dir(sid) for sid in install._snapshot_ids(content.decode()))
            guard()
    except FileNotFoundError:
        pass
    return result
