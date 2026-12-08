"""A hook-and-MCP host gets an xsm skill of its own: written, upgraded and removed as owned."""
import json
import os
import re
from pathlib import Path

from tests.test_devin_install import Checkout

SOURCE = Path(__file__).resolve().parents[1] / "integrations" / "host-skill" / "SKILL.md"


class HostSkillTest(Checkout):
    def setUp(self):
        super().setUp()
        base = Path(os.path.realpath(self.user_home))
        self.homes = {"agy": base / ".gemini" / "config", "devin": base / ".config" / "devin"}
        self.skills = {"agy": self.homes["agy"] / "plugins" / "xsm" / "skills" / "xsm" / "SKILL.md",
                       "devin": self.homes["devin"] / "skills" / "xsm" / "SKILL.md"}
        for home in self.homes.values():
            home.mkdir(parents=True)
        (self.homes["devin"] / "skills" / "someone").mkdir(parents=True)

    def test_install_writes_the_skill_and_uninstall_takes_only_it(self):
        from xsm import host_install
        for runtime, home in self.homes.items():
            result = host_install.apply(runtime, str(home))
            self.assertEqual(result["skill"], "managed", runtime)
            self.assertEqual(self.skills[runtime].read_bytes(), SOURCE.read_bytes(), runtime)
            self.assertFalse(host_install.apply(runtime, str(home))["changed"], runtime)
            host_install.remove(runtime, str(home))
            self.assertFalse(self.skills[runtime].parent.exists(), runtime)
        self.assertEqual(os.listdir(self.homes["devin"] / "skills"), ["someone"])
        self.assertFalse((self.homes["agy"] / "plugins" / "xsm").exists())

    def test_an_install_made_before_the_skill_gains_it(self):
        from xsm import host_install
        for runtime, home in self.homes.items():
            host_install.apply(runtime, str(home))
            record = Path(host_install.record_path(runtime, str(home)))
            value = json.loads(record.read_text())
            del value["skill"], value["skill_dirs"]
            record.write_text(json.dumps(value))
            self.skills[runtime].unlink()
            self.skills[runtime].parent.rmdir()
            self.assertEqual(host_install.inspect(runtime, str(home))["skill"], "absent", runtime)
            result = host_install.apply(runtime, str(home))
            self.assertEqual((result["changed"], result["skill"]), (True, "managed"), runtime)

    def test_someone_elses_or_an_edited_skill_is_preserved(self):
        from xsm import host_install, install
        devin, skill = self.homes["devin"], self.skills["devin"]
        skill.parent.mkdir(parents=True)
        skill.write_text("mine\n")
        with self.assertRaises(install.InstallConflictError):
            host_install.apply("devin", str(devin))
        self.assertEqual(skill.read_text(), "mine\n")
        self.assertFalse((devin / "mcp_config.json").exists())
        skill.unlink()
        for runtime, home in self.homes.items():
            host_install.apply(runtime, str(home))
            self.skills[runtime].write_text("edited\n")
            with self.assertRaises(install.InstallConflictError):
                host_install.apply(runtime, str(home))
            host_install.remove(runtime, str(home))
            self.assertEqual(self.skills[runtime].read_text(), "edited\n", runtime)

    def test_the_skill_names_only_tools_the_bindings_serve(self):
        from xsm.operation_schema import TOOLS
        named = set(re.findall(r"`(xsm_[a-z_]+)`", SOURCE.read_text()))
        self.assertTrue(named)
        self.assertEqual(sorted(named - {tool["name"] for tool in TOOLS}), [])
