"""The skill a hook-and-MCP host gets, so that its person has an xsm command to type.

Such a host cannot use the Claude Code and Codex skill: that one runs the `xsm` shell
command, which has no session to speak for there. This one goes through the binding's
tools. It is one owned file, `<base>/skills/xsm/SKILL.md`; the installer's record keeps
the digests it may replace or remove, and anything else is preserved.
"""
from __future__ import annotations

import hashlib
import os

from . import install

SOURCE = "integrations/host-skill/SKILL.md"
PARTS = ("skills", "xsm", "SKILL.md")


def path(base):
    return os.path.join(base, *PARTS)


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _current(base):
    """The file's bytes, or None. A symlink anywhere on the way is someone else's choice."""
    step = base
    for part in PARTS:
        step = os.path.join(step, part)
        if os.path.islink(step):
            raise install.InstallConflictError("xsm skill path is a symlink; preserved")
    try:
        with open(step, "rb") as stream:
            return stream.read()
    except FileNotFoundError:
        return None


def state(base, record):
    """absent, managed (what this install wrote), or other (not ours, or edited since)."""
    try:
        data = _current(base)
    except (OSError, install.InstallConflictError):
        return "other"
    if data is None:
        return "absent"
    return "managed" if _digest(data) in ((record or {}).get("skill") or ()) else "other"


def check(base, record):
    """Refuse before anything is written when the skill's place holds someone else's file."""
    if state(base, record) == "other":
        raise install.InstallConflictError("%s is not what xsm wrote; preserved" % path(base))


def write(base, root, record, save):
    """Put the skill in place and note it in `record`. Returns whether the file changed."""
    check(base, record)
    with open(os.path.join(root, SOURCE), "rb") as stream:
        data = stream.read()
    current = _current(base)
    if current == data:
        record["skill"] = [_digest(data)]
        return False
    # Recorded before it is written, with the old digest, so an interrupted install stays ours.
    record["skill"] = sorted({_digest(data)} | ({_digest(current)} if current is not None else set()))
    made: list[str] = list(record.get("skill_dirs") or ())
    step = base
    for part in PARTS[:-1]:
        step = os.path.join(step, part)
        if not os.path.isdir(step):
            os.mkdir(step, 0o700)
            made.append(os.path.relpath(step, base))
    record["skill_dirs"] = made
    save(record)
    target = path(base)
    staged = target + ".xsm-new"
    descriptor = os.open(staged, os.O_CREAT | os.O_TRUNC | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(data)
    os.replace(staged, target)
    record["skill"] = [_digest(data)]
    return True


def remove(base, record):
    """Take out the skill this install wrote, and the folders it made if they are empty."""
    changed = False
    if state(base, record) == "managed":
        os.unlink(path(base))
        changed = True
    for name in sorted((record or {}).get("skill_dirs") or (), key=len, reverse=True):
        try:
            os.rmdir(os.path.join(base, name))
        except OSError:
            pass
    return changed
