"""The Devin install owns entries inside files that Devin and other tools also write."""
import json
import os
from pathlib import Path
import shutil
from unittest import mock

from tests.test_xsm import TempState, REPO

OTHER = {"hooks": [{"type": "command", "command": "/bin/echo another-tool", "timeout": 10}]}
ORIGINAL = json.dumps({"version": 1, "theme_mode": "dark", "hooks": {"Stop": [OTHER]}}, indent=2) + "\n"


class Checkout(TempState):
    """A copy of the installable tree, so an install snapshots that and not the repository."""
    def setUp(self):
        super().setUp()
        from xsm import install
        self.source = Path(self.tmp, "checkout")
        for part in ("xsm", "hooks", "skills", "bin", ".claude-plugin", ".codex-plugin", "clients", "integrations",
                     "docs/protocol"):
            shutil.copytree(Path(REPO, part), self.source / part, ignore=shutil.ignore_patterns("__pycache__"))
        (self.source / "scripts").mkdir()
        for script in ("conform-host-protocol.py", "check-protocol-schema.py"):
            shutil.copy2(Path(REPO, "scripts", script), self.source / "scripts" / script)
        shutil.copy2(Path(REPO, "LICENSE"), self.source / "LICENSE")
        patch = mock.patch.object(install, "REPO", str(self.source))
        patch.start()
        self.addCleanup(patch.stop)


class DevinInstallTest(Checkout):
    def setUp(self):
        super().setUp()
        self.home = Path(os.path.realpath(self.user_home), "devin")
        self.home.mkdir()
        self.config = self.home / "config.json"
        self.servers = self.home / "mcp_config.json"
        self.config.write_text(ORIGINAL)
        self.config.chmod(0o600)

    def hooks(self):
        return json.loads(self.config.read_text())["hooks"]

    def ours(self, event):
        return [handler["command"] for group in self.hooks()[event] for handler in group["hooks"]
                if "#xsm-devin-hook" in handler["command"]]

    def test_install_adds_its_entries_beside_what_is_there_and_uninstall_takes_out_only_those(self):
        from xsm import host_install, install
        result = host_install.apply("devin", str(self.home))
        self.assertEqual((result["status"], result["hooks"], result["mcp"], result["changed"]),
                         ("installed", "managed", "managed", True))
        root = result["runtime_root"]
        hooks = self.hooks()
        self.assertEqual(sorted(hooks), ["PostToolUse", "SessionEnd", "SessionStart", "Stop", "UserPromptSubmit"])
        self.assertEqual(hooks["Stop"][0], OTHER)
        record = json.loads(Path(host_install.record_path("devin", str(self.home))).read_text())
        for event in hooks:
            command, = self.ours(event)
            self.assertTrue(command.startswith(root + "/hooks/xsm-host-hook integrations/devin/hook.py "))
            self.assertTrue(command.endswith(" --home %s #xsm-devin-hook %s" % (self.home, record["install_id"])))
            # Only the tool boundary waits for mail to be announced before it starts anything.
            self.assertIn(" pending - " if event == "PostToolUse" else " always - ", command)
        server = json.loads(self.servers.read_text())["mcpServers"]["xsm"]
        self.assertEqual((server["command"], server["args"]),
                         (root + "/hooks/xsm-host-mcp", ["integrations/devin/mcp_host.py", "--home", str(self.home)]))
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(self.config.read_text())["theme_mode"], "dark")
        # The snapshot those commands name outlives a refresh.
        self.assertIn(root, host_install.configured_roots())
        self.assertIn(Path(root).name, install._configured_for())
        self.assertEqual(install.prune_snapshots(), [])
        self.assertTrue(os.path.isdir(root))
        self.assertEqual(host_install.inspect("devin", str(self.home))["status"], "managed")
        self.assertFalse(host_install.apply("devin", str(self.home))["changed"])
        removed = host_install.remove("devin", str(self.home))
        self.assertEqual((removed["status"], removed["changed"]), ("removed", True))
        self.assertEqual(self.config.read_text(), ORIGINAL)
        self.assertFalse(self.servers.exists())
        self.assertEqual(host_install.inspect("devin", str(self.home))["status"], "absent")
        self.assertFalse(host_install.remove("devin", str(self.home))["changed"])

    def test_a_dry_run_writes_nothing(self):
        from xsm import host_install
        before = sorted(os.listdir(self.home))
        result = host_install.apply("devin", str(self.home), dry_run=True)
        self.assertEqual((result["dry_run"], result["status"]), (True, "absent"))
        self.assertEqual((sorted(os.listdir(self.home)), self.config.read_text()), (before, ORIGINAL))
        self.assertFalse(os.path.exists(host_install.record_path("devin", str(self.home))))
        host_install.apply("devin", str(self.home))
        installed = self.config.read_text()
        self.assertTrue(host_install.remove("devin", str(self.home), dry_run=True)["dry_run"])
        self.assertEqual(self.config.read_text(), installed)

    def test_a_profile_with_no_files_is_left_with_none(self):
        from xsm import host_install
        self.config.unlink()
        host_install.apply("devin", str(self.home))
        self.assertTrue(self.config.exists() and self.servers.exists())
        host_install.remove("devin", str(self.home))
        self.assertEqual([name for name in os.listdir(self.home) if "xsm-backup" not in name], [])

    def test_entries_someone_edited_are_preserved_and_reported(self):
        from xsm import host_install, install
        host_install.apply("devin", str(self.home))
        data = json.loads(self.config.read_text())
        data["hooks"]["Stop"][1]["hooks"][0]["timeout"] = 99
        self.config.write_text(json.dumps(data, indent=2) + "\n")
        edited = self.config.read_text()
        self.assertEqual(host_install.inspect("devin", str(self.home))["hooks"], "edited")
        for change in (lambda: host_install.apply("devin", str(self.home)),
                       lambda: host_install.remove("devin", str(self.home))):
            with self.assertRaises(install.InstallConflictError):
                change()
            self.assertEqual(self.config.read_text(), edited)
        self.assertTrue(self.servers.exists())

    def test_a_server_entry_that_is_not_xsms_is_never_replaced_or_removed(self):
        from xsm import host_install, install
        theirs = json.dumps({"mcpServers": {"xsm": {"command": "/their/own"}}}, indent=2) + "\n"
        self.servers.write_text(theirs)
        with self.assertRaises(install.InstallConflictError):
            host_install.apply("devin", str(self.home))
        self.assertEqual((self.config.read_text(), self.servers.read_text()), (ORIGINAL, theirs))
        self.servers.unlink()
        host_install.apply("devin", str(self.home))
        data = json.loads(self.servers.read_text())
        data["mcpServers"]["xsm"]["args"].append("--edited")
        self.servers.write_text(json.dumps(data, indent=2) + "\n")
        self.assertEqual(host_install.inspect("devin", str(self.home))["mcp"], "other")
        with self.assertRaises(install.InstallConflictError):
            host_install.remove("devin", str(self.home))
        self.assertIn("--edited", self.servers.read_text())

    def test_a_config_that_is_not_plain_json_or_is_a_link_is_refused_untouched(self):
        from xsm import host_install, install
        commented = '{\n  // a comment Devin tolerates\n  "version": 1\n}\n'
        self.config.write_text(commented)
        with self.assertRaises(install.InstallConflictError):
            host_install.apply("devin", str(self.home))
        self.assertEqual(self.config.read_text(), commented)
        self.assertFalse(self.servers.exists())
        self.config.unlink()
        elsewhere = Path(self.user_home, "elsewhere.json")
        elsewhere.write_text(ORIGINAL)
        self.config.symlink_to(elsewhere)
        with self.assertRaises(install.InstallConflictError):
            host_install.apply("devin", str(self.home))
        self.assertEqual(elsewhere.read_text(), ORIGINAL)

    def test_allowing_the_tools_is_asked_for_and_only_xsms_own_rule_is_taken_back(self):
        from xsm import host_install
        self.assertNotIn("permissions", json.loads(self.config.read_text()))
        host_install.apply("devin", str(self.home))
        self.assertNotIn("permissions", json.loads(self.config.read_text()))
        self.assertIn("asks before each", host_install.inspect("devin", str(self.home))["tools"])
        result = host_install.apply("devin", str(self.home), allow_tools=True)
        self.assertEqual((result["changed"], result["tools"]), (True, "allowed"))
        self.assertEqual(json.loads(self.config.read_text())["permissions"], {"allow": ["mcp__xsm__*"]})
        host_install.remove("devin", str(self.home))
        self.assertEqual(self.config.read_text(), ORIGINAL)
        # A rule the person already had is theirs, whatever it says.
        theirs = json.loads(ORIGINAL)
        theirs["permissions"] = {"allow": ["mcp__xsm__*", "Exec(git status)"]}
        self.config.write_text(json.dumps(theirs, indent=2) + "\n")
        kept = self.config.read_text()
        host_install.apply("devin", str(self.home), allow_tools=True)
        host_install.remove("devin", str(self.home))
        self.assertEqual(self.config.read_text(), kept)
        with self.assertRaises(ValueError):
            host_install.apply("pi", str(Path(self.user_home, "pi")), allow_tools=True)

    def test_entries_a_running_devin_wrote_over_are_reported_lost_and_come_back(self):
        from xsm import host_install
        host_install.apply("devin", str(self.home))
        self.config.write_text(ORIGINAL)
        state = host_install.inspect("devin", str(self.home))
        self.assertEqual((state["status"], state["hooks"], state["mcp"]), ("partial", "absent", "managed"))
        self.servers.unlink()
        self.assertEqual(host_install.inspect("devin", str(self.home))["status"], "lost")
        self.assertTrue(host_install.apply("devin", str(self.home))["changed"])
        self.assertEqual(host_install.inspect("devin", str(self.home))["status"], "managed")
        self.assertEqual(len(self.ours("Stop")), 1)

    def test_an_update_replaces_its_own_entries_and_keeps_the_snapshot_in_use(self):
        from xsm import host_install, install
        first = host_install.apply("devin", str(self.home))["runtime_root"]
        marker = self.source / "xsm" / "__init__.py"
        marker.write_text(marker.read_text() + "\n# a later version\n")
        second = host_install.apply("devin", str(self.home))["runtime_root"]
        self.assertNotEqual(first, second)
        for event in self.hooks():
            command, = self.ours(event)
            self.assertTrue(command.startswith(second + "/"))
        self.assertEqual(self.hooks()["Stop"][0], OTHER)
        self.assertIn(Path(second).name, install._configured_for())
        host_install.remove("devin", str(self.home))
        self.assertEqual(self.config.read_text(), ORIGINAL)
        self.assertNotIn(second, host_install.configured_roots())
