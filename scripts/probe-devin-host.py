#!/usr/bin/env python3
"""A disposable Devin CLI profile wired to the host instrumenter. Interaction is done by hand in tmux.

  probe-devin-host.py setup --root DIR     writes the profile, the workspace and DIR/env.sh
  probe-devin-host.py collect --root DIR   prints the instrumenter's summary of DIR/dump

Nothing here reads or copies credentials, and nothing is written outside --root.
See docs/plan/runtime-protocol/devin-agy-probes.md for the questions this serves.
"""
import argparse
import json
from pathlib import Path
import shlex
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
INSTRUMENT = ROOT / "scripts/probe-host-instrument.py"
EVENTS = ("SessionStart", "UserPromptSubmit", "PostToolUse", "Stop", "SessionEnd", "PostCompaction")
CLEARED = ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CONFIG_DIR",
           "CLAUDE_PROJECT_DIR", "CLAUDE_PLUGIN_ROOT", "CODEX_HOME", "CODEX_THREAD_ID", "DEVIN_SESSIONS_DIR",
           "DEVIN_SESSION_STORE")


def command(mode, directory):
    return "%s %s %s --dir %s" % (shlex.quote(sys.executable), shlex.quote(str(INSTRUMENT)), mode,
                                  shlex.quote(str(directory)))


def hooks(directory):
    return {event: [{"hooks": [{"type": "command", "command": command("hook", directory), "timeout": 10}]}]
            for event in EVENTS}


def setup(root):
    root = root.resolve()
    for name in ("home", "config/devin", "data", "cache", "xsm", "work", "dump", "dump-v1"):
        (root / name).mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(root / "work")], check=True)
    (root / "work/README.md").write_text("probe workspace\n")
    config = root / "config/devin"
    (config / "config.json").write_text(json.dumps({"version": 1, "hooks": hooks(root / "dump")}, indent=2) + "\n")
    # P0-8: is a user-level hooks.v1.json read at all? It writes to its own folder so the answer is visible.
    (config / "hooks.v1.json").write_text(json.dumps(hooks(root / "dump-v1"), indent=2) + "\n")
    (config / "mcp_config.json").write_text(json.dumps({"mcpServers": {"xsm-probe": {
        "command": sys.executable, "args": [str(INSTRUMENT), "mcp", "--dir", str(root / "dump")]}}}, indent=2) + "\n")
    lines = ["unset %s" % " ".join(CLEARED)]
    for key, value in (("HOME", root / "home"), ("XDG_CONFIG_HOME", root / "config"),
                       ("XDG_DATA_HOME", root / "data"), ("XDG_CACHE_HOME", root / "cache"),
                       ("XSM_HOME", root / "xsm")):
        lines.append("export %s=%s" % (key, shlex.quote(str(value))))
    lines.append("cd %s" % shlex.quote(str(root / "work")))
    (root / "env.sh").write_text("\n".join(lines) + "\n")
    print(root / "env.sh")
    return 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("setup", "collect"))
    parser.add_argument("--root", type=Path, required=True)
    args = parser.parse_args()
    if args.action == "setup":
        return setup(args.root)
    return subprocess.run([sys.executable, str(INSTRUMENT), "summary", "--dir",
                           str(args.root.resolve() / "dump")]).returncode


if __name__ == "__main__":
    raise SystemExit(main())
