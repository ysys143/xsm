"""The agy install owns one plugin folder and nothing else in the customization root."""
import json
import os
from pathlib import Path

from tests.test_devin_install import Checkout

USER_HOOKS = '{"another-tool": {"Stop": []}}\n'


class AgyInstallTest(Checkout):
    def setUp(self):
        super().setUp()
        self.profile = Path(os.path.realpath(self.user_home), ".gemini")
        self.home = self.profile / "config"
        (self.home / "plugins" / "imported").mkdir(parents=True)
        (self.home / "hooks.json").write_text(USER_HOOKS)
        (self.home / "mcp_config.json").write_text("")
        (self.home / "config.json").write_text('{"plugins": {"imported": {"enabled": true}}}\n')
        self.imported = self.home / "plugins" / "imported" / "mcp_config.json"
        self.imported.write_text('{"mcpServers": {"xsm": {"command": "/old/claude/xsm-mcp"}}}\n')
        self.plugin = self.home / "plugins" / "xsm"
        self.settings = self.profile / "antigravity-cli" / "settings.json"

    def untouched(self):
        return ((self.home / "hooks.json").read_text(), (self.home / "mcp_config.json").read_text(),
                (self.home / "config.json").read_text(), self.imported.read_text())

    def test_install_writes_one_plugin_folder_and_uninstall_removes_it_and_nothing_else(self):
        from xsm import host_install, install
        before = self.untouched()
        result = host_install.apply("agy", str(self.home))
        self.assertEqual((result["status"], result["changed"], result["file"]), ("installed", True, str(self.plugin)))
        root = result["runtime_root"]
        self.assertEqual(sorted(os.listdir(self.plugin)), ["hooks.json", "mcp_config.json", "plugin.json", "skills"])
        self.assertEqual(json.loads((self.plugin / "plugin.json").read_text()), {"name": "xsm"})
        server = json.loads((self.plugin / "mcp_config.json").read_text())["mcpServers"]["xsm"]
        self.assertEqual((server["command"], server["args"]),
                         (root + "/hooks/xsm-host-mcp", ["integrations/agy/mcp_host.py", "--home", str(self.home)]))
        hooks = json.loads((self.plugin / "hooks.json").read_text())["xsm"]
        self.assertEqual(sorted(hooks), ["PreInvocation", "SessionStart", "Stop"])
        for event, handlers in hooks.items():
            handler, = handlers
            self.assertEqual((handler["type"], handler["timeout"]), ("command", 10))
            self.assertTrue(handler["command"].startswith(root + "/hooks/xsm-host-hook integrations/agy/hook.py "))
            self.assertIn(" --home %s #xsm-agy-hook " % self.home, handler["command"])
        # Every model call passes this hook, so it runs only for a turn's first call or waiting mail.
        self.assertIn(""" pending '"invocationNum" *: *0[^0-9]' """, hooks["PreInvocation"][0]["command"])
        self.assertIn(" always - ", hooks["Stop"][0]["command"])
        self.assertEqual(self.untouched(), before)
        self.assertEqual(result["other_xsm_servers"], ["imported"])
        self.assertIn(root, host_install.configured_roots())
        self.assertIn(Path(root).name, install._configured_for())
        self.assertEqual(install.prune_snapshots(), [])
        self.assertEqual(host_install.inspect("agy", str(self.home))["status"], "managed")
        self.assertFalse(host_install.apply("agy", str(self.home))["changed"])
        removed = host_install.remove("agy", str(self.home))
        self.assertEqual((removed["status"], removed["changed"]), ("removed", True))
        self.assertFalse(self.plugin.exists())
        self.assertEqual(self.untouched(), before)
        self.assertEqual(sorted(os.listdir(self.home / "plugins")), ["imported"])
        self.assertFalse(self.settings.exists())
        self.assertNotIn(root, host_install.configured_roots())

    def test_a_dry_run_writes_nothing(self):
        from xsm import host_install
        result = host_install.apply("agy", str(self.home), dry_run=True)
        self.assertEqual((result["dry_run"], result["status"]), (True, "absent"))
        self.assertFalse(self.plugin.exists())
        self.assertFalse(os.path.exists(host_install.record_path("agy", str(self.home))))

    def test_a_folder_or_file_xsm_did_not_write_is_preserved(self):
        from xsm import host_install, install
        self.plugin.mkdir()
        (self.plugin / "plugin.json").write_text('{"name": "someone elses xsm"}\n')
        with self.assertRaises(install.InstallConflictError):
            host_install.apply("agy", str(self.home))
        self.assertEqual(os.listdir(self.plugin), ["plugin.json"])
        (self.plugin / "plugin.json").unlink()
        (self.plugin / "skills").mkdir()
        with self.assertRaises(install.InstallConflictError):
            host_install.apply("agy", str(self.home))
        (self.plugin / "skills").rmdir()
        host_install.apply("agy", str(self.home))
        # An edit to an owned file, and a note left beside the owned files.
        (self.plugin / "note.txt").write_text("keep")
        edited = (self.plugin / "hooks.json").read_text().replace('"timeout": 10', '"timeout": 99')
        (self.plugin / "hooks.json").write_text(edited)
        for change in (lambda: host_install.apply("agy", str(self.home)),
                       lambda: host_install.remove("agy", str(self.home))):
            with self.assertRaises(install.InstallConflictError):
                change()
        self.assertEqual((self.plugin / "hooks.json").read_text(), edited)
        (self.plugin / "hooks.json").write_text(edited.replace('"timeout": 99', '"timeout": 10'))
        host_install.remove("agy", str(self.home))
        self.assertEqual(os.listdir(self.plugin), ["note.txt"])

    def test_allowing_the_tools_is_asked_for_and_only_xsms_own_rules_are_taken_back(self):
        from xsm import host_install
        from xsm.operation_schema import TOOLS
        self.settings.parent.mkdir()
        theirs = {"model": "auto", "permissions": {"allow": ["command(git status)", "mcp(xsm_xsm/xsm_inbox)"]}}
        self.settings.write_text(json.dumps(theirs, indent=2) + "\n")
        kept = self.settings.read_text()
        host_install.apply("agy", str(self.home))
        self.assertEqual(self.settings.read_text(), kept)
        self.assertIn("asks before each", host_install.inspect("agy", str(self.home))["tools"])
        result = host_install.apply("agy", str(self.home), allow_tools=True)
        self.assertEqual((result["changed"], result["tools"]), (True, "allowed"))
        allow = json.loads(self.settings.read_text())["permissions"]["allow"]
        self.assertEqual(allow[:2], theirs["permissions"]["allow"])
        self.assertEqual(sorted(allow), sorted({"command(git status)"} | {
            "mcp(xsm_xsm/%s)" % tool["name"] for tool in TOOLS}))
        self.assertFalse(host_install.apply("agy", str(self.home), allow_tools=True)["changed"])
        host_install.remove("agy", str(self.home))
        self.assertEqual(json.loads(self.settings.read_text()), theirs)

    def test_an_update_replaces_its_own_files_and_keeps_the_snapshot_in_use(self):
        from xsm import host_install, install
        first = host_install.apply("agy", str(self.home))["runtime_root"]
        marker = self.source / "xsm" / "__init__.py"
        marker.write_text(marker.read_text() + "\n# a later version\n")
        second = host_install.apply("agy", str(self.home))["runtime_root"]
        self.assertNotEqual(first, second)
        self.assertIn(second + "/hooks/xsm-host-mcp", (self.plugin / "mcp_config.json").read_text())
        self.assertNotIn(first, (self.plugin / "hooks.json").read_text())
        self.assertIn(Path(second).name, install._configured_for())

    def test_a_missing_customization_root_is_made_and_the_install_is_listed_for_every_backend(self):
        from xsm import component_leases, host_install
        fresh = Path(os.path.realpath(self.user_home), "fresh", ".gemini", "config")
        self.assertEqual(host_install.apply("agy", str(fresh))["status"], "installed")
        self.assertTrue((fresh / "plugins" / "xsm" / "plugin.json").exists())
        self.assertEqual(set(host_install.BACKENDS) & set(host_install.BINDINGS), set(host_install.BACKENDS))
        self.assertTrue({"agy-host", "devin-host"} <= set(component_leases.COMPONENTS))
