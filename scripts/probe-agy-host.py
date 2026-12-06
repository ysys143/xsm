#!/usr/bin/env python3
"""A disposable Antigravity CLI (agy) profile wired to the host instrumenter. Interaction is by hand in tmux.

  probe-agy-host.py setup --root DIR     writes the profile, the workspace and DIR/env.sh
  probe-agy-host.py collect --root DIR   prints the instrumenter's summary of DIR/dump

The hooks and the MCP server are placed as a plugin folder by hand (no `agy plugin install`), which is the
form an owned install would take. Nothing here reads or copies credentials, and nothing is written outside
--root. See docs/plan/runtime-protocol/devin-agy-probes.md for the questions this serves.
"""
import argparse
import json
from pathlib import Path
import shlex
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
INSTRUMENT = ROOT / "scripts/probe-host-instrument.py"
FLAT = ("SessionStart", "PreInvocation", "PostInvocation", "Stop")
CLEARED = ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CONFIG_DIR",
           "CLAUDE_PROJECT_DIR", "CLAUDE_PLUGIN_ROOT", "CODEX_HOME", "CODEX_THREAD_ID")


def command(mode, directory):
    return "%s %s %s --dir %s" % (shlex.quote(sys.executable), shlex.quote(str(INSTRUMENT)), mode,
                                  shlex.quote(str(directory)))


def setup(root, plugin_name):
    root = root.resolve()
    plugin = root / "home/.gemini/config/plugins" / plugin_name
    for path in (plugin, root / "xsm", root / "work", root / "dump"):
        path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(root / "work")], check=True)
    (root / "work/README.md").write_text("probe workspace\n")
    handler = {"type": "command", "command": command("hook", root / "dump"), "timeout": 10}
    group = {event: [handler] for event in FLAT}
    group["PostToolUse"] = [{"matcher": "*", "hooks": [handler]}]
    (plugin / "plugin.json").write_text(json.dumps({"name": plugin_name}, indent=2) + "\n")
    (plugin / "hooks.json").write_text(json.dumps({"xsm-probe": group}, indent=2) + "\n")
    (plugin / "mcp_config.json").write_text(json.dumps({"mcpServers": {"xsm-probe": {
        "command": sys.executable, "args": [str(INSTRUMENT), "mcp", "--dir", str(root / "dump")]}}}, indent=2) + "\n")
    lines = ["unset %s" % " ".join(CLEARED),
             "export HOME=%s" % shlex.quote(str(root / "home")),
             "export XSM_HOME=%s" % shlex.quote(str(root / "xsm")),
             "cd %s" % shlex.quote(str(root / "work"))]
    (root / "env.sh").write_text("\n".join(lines) + "\n")
    print(root / "env.sh")
    return 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("setup", "collect"))
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--plugin-name", default="xsm-probe")
    args = parser.parse_args()
    if args.action == "setup":
        return setup(args.root, args.plugin_name)
    return subprocess.run([sys.executable, str(INSTRUMENT), "summary", "--dir",
                           str(args.root.resolve() / "dump")]).returncode


if __name__ == "__main__":
    raise SystemExit(main())
