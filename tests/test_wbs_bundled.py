"""xsm's bundled copy of jstack's dag-manager (xsm/vendor/dag-manager): unmodified, listed with its
hashes, not a package and not a skill of the xsm plugin, and it runs end to end on every Python
xsm supports."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VENDOR = ROOT / 'xsm' / 'vendor' / 'dag-manager'
FILES = ['SKILL.md', 'NOTICE', 'scripts/wbs.py', 'scripts/render_views.py', 'scripts/test_wbs.py',
         'references/schema-and-cli.md', 'references/cases-and-limits.md', 'guide/README.md', 'guide/WBS.md',
         'guide/wbs.json', 'LICENSE']
# the exact ones the system Python (3.9.6 here) and the current python3 are
INTERPRETERS = [sys.executable] + [p for p in ('/usr/bin/python3',) if os.path.exists(p) and
                                   os.path.realpath(p) != os.path.realpath(sys.executable)]


def listed():
    """{file: sha256} from the table in VENDORED.md."""
    text = (VENDOR / 'VENDORED.md').read_text(encoding='utf-8')
    return dict(re.findall(r'^\| `([^`]+)` \| `([0-9a-f]{64})` \|$', text, re.M))


class BundledIntegrityTest(unittest.TestCase):
    def test_every_vendored_file_matches_its_listed_hash(self):
        table = listed()
        self.assertEqual(sorted(table), sorted(FILES))
        for name, digest in table.items():
            with self.subTest(file=name):
                self.assertEqual(hashlib.sha256((VENDOR / name).read_bytes()).hexdigest(), digest)

    def test_nothing_else_is_vendored(self):
        found = sorted(str(p.relative_to(VENDOR)) for p in VENDOR.rglob('*')
                       if p.is_file() and '__pycache__' not in p.parts)
        self.assertEqual(found, sorted(FILES + ['VENDORED.md']))

    def test_the_provenance_is_recorded(self):
        text = (VENDOR / 'VENDORED.md').read_text(encoding='utf-8')
        for needle in ('https://github.com/ysys143/jstack', '`v0.0.8`', '5dbfcf8af847a39fb15c062cc815d3de6bcaf610',
                       '2026-12-03', 'MIT', 'Modified:** no', 'Refreshing'):
            self.assertIn(needle, text)
        self.assertIn('Copyright (c) 2026 Jaesol Shin', (VENDOR / 'LICENSE').read_text(encoding='utf-8'))
        from xsm import wbs_status
        self.assertEqual(wbs_status.BUNDLED_VERSION, 'v0.0.8')

    def test_it_is_not_a_package_and_not_a_skill_of_the_plugin(self):
        self.assertEqual([str(p) for p in (ROOT / 'xsm' / 'vendor').rglob('__init__.py')], [])
        self.assertFalse(str(VENDOR).startswith(str(ROOT / 'skills')))
        plugin = json.loads((ROOT / '.claude-plugin' / 'plugin.json').read_text())
        self.assertEqual(plugin['skills'], './skills/')               # skills are read from there only
        self.assertEqual([str(p) for p in (ROOT / 'skills').rglob('SKILL.md') if 'dag-manager' in str(p)], [])

    def test_the_runtime_snapshot_carries_it(self):
        """A runtime copy (install.RUNTIME_FILES) must include the bundled files, or a copied xsm has no fallback."""
        from xsm import install
        names = {os.path.relpath(p, str(ROOT)) for p in install.runtime_files(str(ROOT), install.RUNTIME_FILES)}
        for name in FILES + ['VENDORED.md']:
            self.assertIn(os.path.join('xsm', 'vendor', 'dag-manager', name), names)

    def test_a_changed_byte_is_noticed(self):
        """The check itself: the same comparison on a copy with one byte changed fails."""
        table = listed()
        data = bytearray((VENDOR / 'scripts' / 'wbs.py').read_bytes())
        data[100] ^= 1
        self.assertNotEqual(hashlib.sha256(bytes(data)).hexdigest(), table['scripts/wbs.py'])


class BundledRunsTest(unittest.TestCase):
    """The vendored wbs.py end to end, as xsm hands it to an agent, on each interpreter."""

    def run_cli(self, python, *args, cwd):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
        return subprocess.run([python, '-B', str(VENDOR / 'scripts' / 'wbs.py')] + list(args),
                              capture_output=True, text=True, cwd=cwd, env=env)

    def test_init_add_update_owner_render_and_validate(self):
        for python in INTERPRETERS:
            with self.subTest(python=python), tempfile.TemporaryDirectory(prefix='xsm-bundled-') as folder:
                version = subprocess.run([python, '-c', 'import sys;print(sys.version.split()[0])'],
                                         capture_output=True, text=True).stdout.strip()
                wbs, md, html = (os.path.join(folder, n) for n in ('wbs.json', 'WBS.md', 'WBS.html'))
                render = ['--render', md, '--render-html', html]
                steps = [['init', wbs, '--title', 't', '--goal', 'g'] + render,
                         ['add', wbs, '--id', '1', '--title', 'Phase', '--kind', 'group'],
                         ['add', wbs, '--id', '1.1', '--title', 'done work', '--kind', 'task', '--owner', 'A'],
                         ['add', wbs, '--id', '1.2', '--title', 'open work', '--kind', 'task', '--owner', 'A'],
                         ['update', wbs, '--id', '1.1', '--status', 'done', '--evidence', 'ok 3/3'] + render,
                         ['update', wbs, '--id', '1.2', '--status', 'wip'] + render,
                         ['update', wbs, '--id', '1.2', '--owner', 'B'] + render,
                         ['validate', wbs]]
                for args in steps:
                    done = self.run_cli(python, *args, cwd=folder)
                    self.assertEqual(done.returncode, 0, '%s %s: %s%s' % (version, args[0], done.stdout, done.stderr))
                nodes = {n['id']: n for n in json.load(open(wbs, encoding='utf-8'))['nodes']}
                self.assertEqual((nodes['1.1']['owner'], nodes['1.2']['owner']), ('A', 'B'))
                self.assertIn('| B |', open(md, encoding='utf-8').read())
                self.assertIn('B', open(html, encoding='utf-8').read())
        self.assertEqual([str(p) for p in VENDOR.rglob('__pycache__')], [], 'running it must not write into the vendor folder')


if __name__ == '__main__':
    unittest.main()
