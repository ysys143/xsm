"""A native host profile is recorded as a home, but `xsm install`, `uninstall` and `doctor` leave it alone.

Found 2026-12-06: with a Devin and an agy profile recorded, `xsm install --refresh` planned a Codex
`hooks.json` in each. In agy's configuration root that file is the person's own hook file.
"""
import contextlib
import io
import json
import os
from pathlib import Path

from tests.test_xsm import TempState

USER_HOOKS = '{"another-tool": {"Stop": []}}\n'


class HostHomesTest(TempState):
    def setUp(self):
        super().setUp()
        from xsm import config
        self.profiles = {}
        for runtime, name in (("pi", "pi"), ("opencode", "opencode"), ("hermes", "hermes"), ("openclaw", "openclaw"),
                              ("devin", "devin"), ("agy", ".gemini/config")):
            folder = Path(self.tmp, runtime, name)
            folder.mkdir(parents=True)
            self.profiles[runtime] = folder
            config.add_home(str(folder), runtime)
        (self.profiles["agy"] / "hooks.json").write_text(USER_HOOKS)
        (self.profiles["devin"] / "config.json").write_text('{"version": 1}\n')
        self.claude = Path(self.tmp, "claude")
        self.claude.mkdir()
        config.add_home(str(self.claude), "claude")

    def run_cli(self, *argv):
        from xsm import cli
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(list(argv))
        return code, out.getvalue()

    def test_refresh_plans_only_the_homes_xsm_installs_into(self):
        code, text = self.run_cli("install", "--refresh", "--dry-run")
        self.assertIn(str(self.claude), text)
        for runtime, folder in self.profiles.items():
            self.assertNotIn(str(folder), text, runtime)
        self.assertNotIn("hooks.json (will be created)", text)

    def test_a_real_refresh_writes_into_the_claude_home_and_into_no_host_profile(self):
        before = {runtime: sorted(os.listdir(folder)) for runtime, folder in self.profiles.items()}
        code, _ = self.run_cli("install", "--refresh", "--no-mcp")
        self.assertEqual(code, 0)
        self.assertTrue((self.claude / "settings.json").exists())
        self.assertEqual({runtime: sorted(os.listdir(folder)) for runtime, folder in self.profiles.items()}, before)
        self.assertEqual((self.profiles["agy"] / "hooks.json").read_text(), USER_HOOKS)
        self.run_cli("uninstall")
        self.assertEqual((self.profiles["agy"] / "hooks.json").read_text(), USER_HOOKS)

    def test_uninstall_and_a_refresh_with_no_such_home_leave_every_host_profile_untouched(self):
        from xsm import config
        before = {runtime: sorted(os.listdir(folder)) for runtime, folder in self.profiles.items()}
        config.remove_home(str(self.claude))
        code, _ = self.run_cli("install", "--refresh", "--dry-run")
        self.assertNotEqual(code, 0, "nothing installed by xsm: there is no home to refresh")
        self.run_cli("uninstall")
        self.assertEqual({runtime: sorted(os.listdir(folder)) for runtime, folder in self.profiles.items()}, before)
        self.assertEqual((self.profiles["agy"] / "hooks.json").read_text(), USER_HOOKS)

    def test_doctor_reports_installs_only_for_those_homes(self):
        from xsm import install
        report = install.doctor()
        self.assertEqual([os.path.realpath(plan["file"]) for plan in report["installs"]],
                         [os.path.realpath(os.path.join(self.claude, "settings.json"))])
        self.assertEqual([home["runtime"] for home in report["homes"]], ["claude"])

    def test_the_recorded_list_still_names_every_profile(self):
        from xsm import config
        self.assertEqual(sorted(home["runtime"] for home in config.homes()),
                         sorted(list(self.profiles) + ["claude"]))
        self.assertEqual([home["runtime"] for home in config.installable_homes()], ["claude"])


class HostCliReportTest(TempState):
    def test_doctor_names_a_host_cli_that_has_no_binding_and_the_command_that_adds_it(self):
        import stat
        from unittest import mock
        from xsm import cli, install
        bin_dir = Path(self.tmp, "bin")
        bin_dir.mkdir()
        for name in ("devin", "agy"):
            (bin_dir / name).write_text("#!/bin/sh\n")
            (bin_dir / name).chmod(stat.S_IRWXU)
        config_root = Path(self.tmp, "xdg")
        with mock.patch.dict(os.environ, {"PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                                          "XDG_CONFIG_HOME": str(config_root)}):
            report = install.doctor()
            rows = dict(cli._doctor_rows(dict(report, policy=None)))
        found = {item["runtime"]: item for item in report["host_clis"]}
        self.assertEqual(sorted(found), ["agy", "devin"])
        self.assertEqual((found["devin"]["binding"], found["devin"]["home"]), ("absent", str(config_root / "devin")))
        self.assertIn("xsm protocol install devin --home", rows["devin"])
        self.assertIn("xsm protocol install agy --home", rows["agy"])
        with mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}):
            self.assertEqual(install.doctor()["host_clis"], [])
