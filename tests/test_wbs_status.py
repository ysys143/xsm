"""`xsm wbs status`: jstack detection for the calling session, the team's recorded decision,
the caller's running workers, and the recommendation. Fake homes and a temporary XSM_HOME."""
import io
import json
import os
import shutil
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace
from unittest import mock

from tests import test_xsm

ITEM = 'decision: project-management'


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write(text)


def jstack_payload(root, skill=True, cli=True):
    base = os.path.join(root, 'payload', 'skills', 'dag-manager')
    if skill:
        _write(os.path.join(base, 'SKILL.md'), '# dag-manager\n')
    if cli:
        _write(os.path.join(base, 'scripts', 'wbs.py'), '# cli\n')
    return root


def claude_home(path, enabled=True, install=True, payload=True, key='jstack@jstack'):
    """A Claude home; `enabled` is what enabledPlugins holds (True, False, or None for no key)."""
    root = os.path.join(path, 'plugins', 'cache', 'jstack', 'jstack', '0.0.8')
    settings = {} if enabled is None else {'enabledPlugins': {key: enabled}}
    _write(os.path.join(path, 'settings.json'), json.dumps(settings))
    entry = {'scope': 'user', 'version': '0.0.8'}
    if install:
        entry['installPath'] = root
    _write(os.path.join(path, 'plugins', 'installed_plugins.json'),
           json.dumps({'version': 2, 'plugins': {'jstack@jstack': [entry]}}))
    if payload:
        jstack_payload(root)
    return root


def codex_home(path, config='[plugins."jstack@jstack"]\nenabled = true\n', versions=('0.0.8',),
               plugin_dir=True, payload=True):
    _write(os.path.join(path, 'config.toml'), config)
    root = None
    for version in versions:
        root = os.path.join(path, 'plugins', 'cache', 'jstack', 'jstack', version)
        os.makedirs(root, exist_ok=True)
        if plugin_dir:
            os.makedirs(os.path.join(root, '.codex-plugin'), exist_ok=True)
        if payload:
            jstack_payload(root)
    return root


class WbsBase(test_xsm.TempState):
    def setUp(self):
        super().setUp()
        from xsm import registry
        self.chome = os.path.join(self.tmp, 'claude-a')
        self.cx = os.path.join(self.tmp, 'codex-a')
        os.makedirs(self.chome)
        os.makedirs(self.cx)
        self.me = self.session('claude', self.chome, 'me1', 'lead')

    def session(self, runtime, home, sid, name):
        from xsm import registry
        registry.upsert(runtime, home, sid, os.getpid(), self.tmp, name=name)
        return registry.by_session(runtime, sid)

    def team(self, name='core', me=None):
        from xsm import teams
        teams.create(me or self.me, name)
        return name

    def age(self, name, seconds=7200):
        """Make a team older than the 'just formed' window."""
        from xsm import paths, teams
        rec = teams.load(name)
        rec['created_at'] -= seconds
        paths.write_json(teams._file(name), rec)

    def status(self, team=None, me=None):
        from xsm import wbs_status
        return wbs_status.status(me or self.me, team)


class DetectionTest(WbsBase):
    def detect(self, me=None):
        from xsm import wbs_status
        return wbs_status.detect_jstack(me or self.me)      # jstack's own, read strictly

    def test_claude_enabled_and_installed_returns_both_paths(self):
        root = claude_home(self.chome)
        found = self.detect()
        self.assertTrue(found['available'], found)
        self.assertEqual(found['skill'], os.path.join(root, 'payload/skills/dag-manager/SKILL.md'))
        self.assertEqual(found['cli'], os.path.join(root, 'payload/skills/dag-manager/scripts/wbs.py'))

    def test_claude_enabled_false_is_off(self):
        claude_home(self.chome, enabled=False)
        self.assertFalse(self.detect()['available'])

    def test_claude_enabled_must_be_the_boolean_true(self):
        for value in ('true', 1, [True], {'x': 1}):
            claude_home(self.chome, enabled=value)
            self.assertFalse(self.detect()['available'], value)

    def test_claude_key_absent_or_another_name_is_off(self):
        claude_home(self.chome, enabled=None)
        self.assertFalse(self.detect()['available'])
        claude_home(self.chome, enabled=True, key='jstack@other')
        self.assertFalse(self.detect()['available'])

    def test_claude_without_install_path_is_off(self):
        claude_home(self.chome, install=False)
        found = self.detect()
        self.assertFalse(found['available'])
        self.assertIn('installPath', found['why'])

    def test_claude_unreadable_settings_fail_open(self):
        claude_home(self.chome)
        _write(os.path.join(self.chome, 'settings.json'), '{not json')
        self.assertFalse(self.detect()['available'])

    def test_payload_files_are_required(self):
        import shutil
        root = claude_home(self.chome)
        os.remove(os.path.join(root, 'payload/skills/dag-manager/scripts/wbs.py'))
        self.assertFalse(self.detect()['available'])
        jstack_payload(root)
        os.remove(os.path.join(root, 'payload/skills/dag-manager/SKILL.md'))
        self.assertFalse(self.detect()['available'])
        shutil.rmtree(os.path.join(root, 'payload'))
        self.assertFalse(self.detect()['available'])

    def test_codex_explicit_true_with_cache_is_on(self):
        me = self.session('codex', self.cx, 'cx1', 'cx')
        root = os.path.realpath(codex_home(self.cx))
        found = self.detect(me)
        self.assertTrue(found['available'], found)
        self.assertEqual(found['cli'], os.path.join(root, 'payload/skills/dag-manager/scripts/wbs.py'))

    def test_codex_enabled_omitted_or_string_is_off(self):
        me = self.session('codex', self.cx, 'cx1', 'cx')
        for config in ('[plugins."jstack@jstack"]\n',
                       '[plugins."jstack@jstack"]\nenabled = "false"\n',
                       '[plugins."jstack@jstack"]\nenabled = "true"\n',
                       '[plugins."jstack@jstack"]\nenabled = false\n',
                       '[plugins."jstack@other"]\nenabled = true\n',
                       '[plugins."jstack@jstack"]\nname = "x"\n\n[tui]\nenabled = true\n'):
            codex_home(self.cx, config=config)
            self.assertFalse(self.detect(me)['available'], config)

    def test_codex_strict_reader_without_tomllib_agrees(self):
        from xsm import wbs_status
        cases = {
            '[plugins."jstack@jstack"]\nenabled = true\n': True,
            '[plugins."jstack@jstack"]\nenabled = true # on\n[tui]\nx = 1\n': True,
            '[plugins."jstack@jstack"]\n': False,
            '[plugins."jstack@jstack"]\nenabled = "true"\n': False,
            '[plugins."jstack@jstack"]\nenabled = false\n': False,
            '[plugins."jstack@jstack"]\nenabled = true\nenabled = true\n': False,
            '[plugins."jstack@jstack"]\nname = 1\n[tui]\nenabled = true\n': False,
        }
        for text, want in cases.items():
            self.assertEqual(wbs_status.codex_enabled(text, use_tomllib=False), want, text)
            try:
                import tomllib       # noqa: F401
            except ImportError:
                continue
            if want or 'enabled = true\nenabled' not in text:
                self.assertEqual(wbs_status.codex_enabled(text, use_tomllib=True), want, text)

    def test_the_reader_is_not_fooled_by_strings_comments_or_arrays(self):
        """Both readers (tomllib where there is one, the 3.9 scan always) must agree."""
        from xsm import wbs_status
        header = '[plugins."jstack@jstack"]\n'
        cases = {
            'x = """\n' + header + 'enabled = true\n"""\n': False,              # the reviewer's sample
            "x = \'\'\'\n" + header + "enabled = true\n\'\'\'\n": False,
            '# ' + header + '# enabled = true\n': False,
            header + 'enabled = true\n': True,
            header + 'note = """\nenabled = false\n[tui]\n"""\nenabled = true\n': True,
            header + 'note = """\nenabled = true\n"""\n': False,
            'a = [\n  [1, 2],\n  [3],\n]\n' + header + 'enabled = true # on\n': True,
            'a = [\n  "x",\n  "[plugins.\\"jstack@jstack\\"]",\n]\n': False,
            header.rstrip() + ' # trailing\nenabled = true\n': True,
            's = "a \\" # not a comment"\n' + header + 'enabled = true\n': True,
            # the reviewer's second sample: an array of tables, then an indented header. tomllib refuses
            # the file; the 3.9 reader must not accept it either.
            '[[plugins]]\n [plugins."jstack@jstack"]\nenabled = true\n': False,
            '[[plugins."jstack@jstack"]]\nenabled = true\n' + header + 'enabled = true\n': False,
            'x = """a ""\\"\n' + header + 'enabled = true\n"""\n': False,
            header + 'enabled = "true"\n': False,
        }
        for text, want in cases.items():
            self.assertEqual(wbs_status.codex_enabled(text, use_tomllib=False), want, text)
            self.assertEqual(wbs_status.codex_enabled(text, use_tomllib=True), want, text)

    def test_only_a_header_at_column_zero_counts_in_the_fallback_reader(self):
        """The fallback may refuse what tomllib accepts, never the reverse."""
        from xsm import wbs_status
        for text in (' [plugins."jstack@jstack"]\nenabled = true\n', "[plugins.'jstack@jstack']\nenabled = true\n",
                     '[plugins]\n"jstack@jstack" = { enabled = true }\n'):
            self.assertFalse(wbs_status.codex_enabled(text, use_tomllib=False), text)

    def test_codex_without_cache_or_plugin_dir_is_off(self):
        me = self.session('codex', self.cx, 'cx1', 'cx')
        codex_home(self.cx, versions=())
        self.assertFalse(self.detect(me)['available'])
        codex_home(self.cx, plugin_dir=False)
        self.assertFalse(self.detect(me)['available'])

    def test_codex_uses_the_newest_version_by_version_key(self):
        me = self.session('codex', self.cx, 'cx1', 'cx')
        root = codex_home(self.cx, versions=('0.0.9', '0.0.10'))
        self.assertTrue(root.endswith('0.0.10'))
        self.assertIn('/0.0.10/', self.detect(me)['cli'])

    def test_codex_newest_version_without_payload_is_off(self):
        me = self.session('codex', self.cx, 'cx1', 'cx')
        codex_home(self.cx, versions=('0.0.9',))
        codex_home(self.cx, versions=('0.0.10',), payload=False)
        self.assertFalse(self.detect(me)['available'])

    def test_other_runtimes_and_missing_caller_are_not_available(self):
        from xsm import wbs_status
        self.assertFalse(wbs_status.detect_jstack(None)['available'])
        self.assertFalse(wbs_status.detect_jstack({'runtime': 'claude'})['available'])
        self.assertFalse(wbs_status.detect_jstack({'runtime': 'hermes', 'home': self.tmp})['available'])
        # the bundled copy is still there for them
        for who in (None, {'runtime': 'claude'}, {'runtime': 'hermes', 'home': self.tmp}):
            self.assertEqual(wbs_status.detect(who)['source_kind'], 'bundled')

    def test_the_callers_recorded_home_decides_not_the_servers_environment(self):
        other = os.path.join(self.tmp, 'claude-env')
        claude_home(self.chome, enabled=False)
        claude_home(other, enabled=True)
        with mock.patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': other, 'XSM_HOME': self.tmp}):
            self.assertFalse(self.detect()['available'])
        claude_home(self.chome, enabled=True)
        claude_home(other, enabled=False)
        with mock.patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': other}):
            self.assertTrue(self.detect()['available'])

    def test_a_failure_never_raises(self):
        from xsm import wbs_status
        claude_home(self.chome)
        with mock.patch.object(wbs_status, '_claude_root', side_effect=RuntimeError('boom')):
            found = wbs_status.detect_jstack(self.me)
            both = wbs_status.detect(self.me)
        self.assertFalse(found['available'])
        self.assertIn('RuntimeError', found['why'])
        self.assertEqual(both['source_kind'], 'bundled')        # jstack failing is not a failure of the tool

    def test_status_without_a_caller_recommends_nothing(self):
        from xsm import wbs_status
        result = wbs_status.status(None)
        self.assertEqual(result['recommend'], 'no')
        self.assertIn('no calling session', result['reason'])
        self.assertEqual(result['source'], 'xsm bundled (dag-manager from jstack v0.0.8)')


class SourceTest(WbsBase):
    """jstack's dag-manager when it is enabled for the caller, xsm's bundled copy otherwise."""

    def detect(self, me=None):
        from xsm import wbs_status
        return wbs_status.detect(me or self.me)

    def bundled_paths(self):
        from xsm import wbs_status
        root = wbs_status.BUNDLED_ROOT
        return os.path.join(root, 'SKILL.md'), os.path.join(root, 'scripts', 'wbs.py')

    def test_jstack_is_preferred_when_it_is_enabled(self):
        root = claude_home(self.chome)
        found = self.detect()
        self.assertEqual((found['available'], found['source_kind'], found['source']), (True, 'jstack', 'jstack 0.0.8'))
        self.assertEqual(found['cli'], os.path.join(root, 'payload/skills/dag-manager/scripts/wbs.py'))
        self.assertIsNone(found['jstack_why'])

    def test_the_bundled_copy_is_used_when_jstack_is_off_or_absent(self):
        skill, cli = self.bundled_paths()
        for label, setup in (('false', lambda: claude_home(self.chome, enabled=False)),
                             ('no key', lambda: claude_home(self.chome, enabled=None)),
                             ('no install path', lambda: claude_home(self.chome, install=False)),
                             ('no payload', lambda: claude_home(self.chome, payload=False)),
                             ('absent', lambda: None)):
            shutil.rmtree(self.chome)
            os.makedirs(self.chome)
            setup()
            found = self.detect()
            self.assertEqual((found['available'], found['source_kind'], found['skill'], found['cli']),
                             (True, 'bundled', skill, cli), label)
            self.assertEqual(found['source'], 'xsm bundled (dag-manager from jstack v0.0.8)', label)
            self.assertTrue(found['jstack_why'], label)

    def test_a_codex_session_falls_back_too(self):
        me = self.session('codex', self.cx, 'cx1', 'cx')
        codex_home(self.cx, config='[plugins."jstack@jstack"]\n')            # enabled omitted: off
        self.assertEqual(self.detect(me)['source_kind'], 'bundled')
        codex_home(self.cx)
        self.assertEqual(self.detect(me)['source_kind'], 'jstack')

    def test_available_is_false_only_when_neither_exists(self):
        from xsm import wbs_status
        claude_home(self.chome, enabled=False)
        with mock.patch.object(wbs_status, 'BUNDLED_ROOT', os.path.join(self.tmp, 'no-such-vendor')):
            found = self.detect()
            self.assertEqual((found['available'], found['source'], found['skill'], found['cli']), (False, None, None, None))
            self.assertIn('jstack:', found['why'])
            self.assertIn('bundled:', found['why'])
            got = wbs_status.status(self.me)
            self.assertEqual((got['available'], got['recommend']), (False, 'no'))
            self.assertIn('no dag-manager is available', got['reason'])
            self.assertIn('not available', wbs_status.render_status(got))
            claude_home(self.chome)                                 # jstack on, the bundled copy gone: still available
            self.assertEqual(self.detect()['source_kind'], 'jstack')

    def test_status_reports_the_source_and_the_paths_of_the_one_used(self):
        from xsm import wbs_status
        self.team()
        claude_home(self.chome)
        on = self.status()
        self.assertEqual((on['source'], on['jstack_note']), ('jstack 0.0.8', None))
        self.assertIn('from jstack 0.0.8', wbs_status.render_status(on))
        claude_home(self.chome, enabled=False)
        off = self.status()
        skill, cli = self.bundled_paths()
        self.assertEqual((off['available'], off['source'], off['skill'], off['cli']),
                         (True, 'xsm bundled (dag-manager from jstack v0.0.8)', skill, cli))
        self.assertIn('enabledPlugins', off['jstack_note'])
        text = wbs_status.render_status(off)
        self.assertIn('from xsm bundled (dag-manager from jstack v0.0.8)', text)
        self.assertIn("jstack's own is not used", text)

    def test_a_session_without_jstack_is_recommended_with_the_bundled_copy(self):
        self.team()
        got = self.status()
        self.assertEqual((got['available'], got['source'], got['recommend']),
                         (True, 'xsm bundled (dag-manager from jstack v0.0.8)', 'yes'))

    def test_the_command_check_prints_uses_the_chosen_source(self):
        from xsm import wbs_status
        self.team()
        claude_home(self.chome, enabled=False)
        self.assertEqual(wbs_status.detect(self.me)['cli'], self.bundled_paths()[1])
        claude_home(self.chome)
        self.assertIn('payload/skills/dag-manager/scripts/wbs.py', wbs_status.detect(self.me)['cli'])


class AdoptionTest(WbsBase):
    def setUp(self):
        super().setUp()
        claude_home(self.chome)
        self.team()

    def decide(self, answer, item=ITEM, me=None):
        from xsm import board
        return board.record_decision(me or self.me, 'core', 'Track the work in a WBS?', answer,
                                     via='mcp-elicitation', options=['track in WBS', 'board only'], item=item)

    def adoption(self):
        from xsm import wbs_status
        return wbs_status.adoption('core')

    def test_no_record(self):
        a = self.adoption()
        self.assertEqual((a['state'], a['record'], a['versions']), ('unconfirmed', False, 0))

    def test_track_in_wbs_is_adopted(self):
        rec = self.decide('track in WBS')
        a = self.adoption()
        self.assertEqual((a['state'], a['decision'], a['record']), ('adopted', rec['id'], True))

    def test_board_only_is_declined(self):
        self.decide('board only')
        self.assertEqual(self.adoption()['state'], 'declined')

    def test_the_answer_must_match_exactly(self):
        for answer in ('Track in WBS', 'track in wbs', ' track in WBS', 'track in WBS.', 'Board only'):
            self.decide(answer)
            a = self.adoption()
            self.assertEqual(a['state'], 'unconfirmed', answer)
            self.assertTrue(a['record'], answer)

    def test_two_versions_at_once_are_unconfirmed(self):
        from xsm import board, doc
        who = {'kind': 'human', 'name': 'person', 'via': 'mcp-elicitation'}
        a = self.decide('track in WBS')
        doc.add(board.path('core'), who, 'board only', ['update'], [], item=ITEM, decision=a['id'])
        # a second head beside the first: two writers at once
        heads = board.current('core')[ITEM]
        self.assertEqual(len(heads), 2)
        got = self.adoption()
        self.assertEqual((got['state'], got['versions']), ('unconfirmed', 2))

    def test_a_node_without_a_decision_record_is_unconfirmed(self):
        from xsm import board
        board.set_item(self.me, 'core', ITEM, 'track in WBS')
        a = self.adoption()
        self.assertEqual((a['state'], a['record']), ('unconfirmed', False))

    def test_a_node_whose_record_is_missing_is_unconfirmed(self):
        rec = self.decide('track in WBS')
        from xsm import board
        os.remove(os.path.join(board.decisions_dir('core'), rec['id'] + '.json'))
        a = self.adoption()
        self.assertEqual((a['state'], a['record']), ('unconfirmed', False))

    def test_a_record_that_does_not_verify_is_unconfirmed(self):
        rec = self.decide('board only')
        from xsm import board, paths
        path = os.path.join(board.decisions_dir('core'), rec['id'] + '.json')
        forged = paths.read_json(path)
        forged['answer'] = 'track in WBS'
        paths.write_json(path, forged)
        a = self.adoption()
        self.assertEqual((a['state'], a['record']), ('unconfirmed', False))

    def test_a_decision_on_another_item_is_ignored(self):
        self.decide('track in WBS', item='decision: cache')
        a = self.adoption()
        self.assertEqual((a['state'], a['versions'], a['record']), ('unconfirmed', 0, False))

    def test_wbs_json_is_never_looked_at(self):
        from xsm import teams
        _write(os.path.join(teams.folder('core'), 'wbs.json'), json.dumps({'version': 2, 'nodes': []}))
        self.assertEqual(self.adoption()['state'], 'unconfirmed')
        self.decide('board only')
        os.remove(os.path.join(teams.folder('core'), 'wbs.json'))
        self.assertEqual(self.adoption()['state'], 'declined')


class WorkerCountTest(WbsBase):
    def setUp(self):
        super().setUp()
        self.other = self.session('claude', self.chome, 'other1', 'other')

    def worker(self, name, parent, alive=True, **extra):
        from xsm import identity, workers
        rec = {'name': name, 'parent_ref': parent['ref'], 'created': 1.0, 'mode': 'background',
               'pid': os.getpid() if alive else 0,
               'lstart': identity.lstart(os.getpid()) if alive else None}
        rec.update(extra)
        workers.save(rec)
        return rec

    def owned(self, name, parent):
        from xsm import workers
        with mock.patch.object(workers, '_check_installed'), \
                mock.patch.dict(os.environ, {k: '' for _, keys in workers.FRAMEWORKS for k in keys}):
            return workers.create_owned('claude', caller=parent, name=name, home=self.tmp + '/owned-' + name)

    def count(self, me=None):
        from xsm import wbs_status
        return sorted(wbs_status.running_workers(me or self.me))

    def test_own_running_workers_count(self):
        self.worker('a', self.me)
        self.worker('b', self.me)
        self.assertEqual(self.count(), ['a', 'b'])

    def test_another_sessions_workers_do_not(self):
        self.worker('a', self.me)
        self.worker('theirs', self.other)
        self.assertEqual(self.count(), ['a'])
        self.assertEqual(self.count(self.other), ['theirs'])

    def test_a_finished_worker_does_not_count(self):
        self.worker('a', self.me)
        self.worker('done', self.me, alive=False)
        self.assertEqual(self.count(), ['a'])

    def test_parent_native_identifies_the_parent_before_the_ref(self):
        from xsm import handoff
        mine, theirs = handoff._identity(self.me), handoff._identity(self.other)
        self.worker('mine', self.other, parent_native=mine)         # a stale ref, the native parent is me
        self.worker('theirs', self.me, parent_native=theirs)        # my ref, but another native parent
        self.assertEqual(self.count(), ['mine'])

    def journal(self, worker, controller, ident, phase='running'):
        from xsm import owned_requests
        with owned_requests._locked(self.me) as state:
            state['contexts']['ctx-' + ident] = {}
            state['requests'][ident] = {'id': ident, 'worker': {'id': worker['id']}, 'state': phase,
                                        'context_id': 'ctx-' + ident, 'events': [],
                                        'reservation': {'controller': controller}}

    def test_owned_idle_and_busy_count(self):
        from xsm import identity
        idle = self.owned('svc-idle', self.me)
        busy = self.owned('svc-busy', self.me)
        stuck = self.owned('svc-stuck', self.me)
        self.assertEqual(self.count(), ['svc-busy', 'svc-idle', 'svc-stuck'])
        self.journal(busy, {'pid': os.getpid(), 'lstart': identity.process_start(os.getpid())}, 'r-busy')
        self.assertEqual(self.count(), ['svc-busy', 'svc-idle', 'svc-stuck'])
        # a running request whose controller died is `unknown`: neither busy nor idle
        self.journal(stuck, {'pid': 999999, 'lstart': 'Thu Jan  1 00:00:00 2026'}, 'r-stuck')
        self.assertEqual(self.count(), ['svc-busy', 'svc-idle'])
        self.assertEqual(idle['mode'], 'owned')

    def test_another_sessions_owned_worker_does_not_count(self):
        self.owned('svc-theirs', self.other)
        self.assertEqual(self.count(), [])

    def test_a_mixed_set(self):
        self.worker('a', self.me)
        self.worker('gone', self.me, alive=False)
        self.worker('theirs', self.other)
        self.owned('svc', self.me)
        self.owned('svc-theirs', self.other)
        self.assertEqual(self.count(), ['a', 'svc'])


class RecommendationTest(WbsBase):
    def setUp(self):
        super().setUp()
        claude_home(self.chome)
        self.other = self.session('claude', self.chome, 'other1', 'other')

    def worker(self, name, parent=None):
        from xsm import identity, workers
        workers.save({'name': name, 'parent_ref': (parent or self.me)['ref'], 'created': 1.0,
                      'mode': 'background', 'pid': os.getpid(), 'lstart': identity.lstart(os.getpid())})

    def decide(self, answer='board only', item=ITEM):
        from xsm import board
        board.record_decision(self.me, 'core', 'q', answer, via='mcp-elicitation',
                              options=['track in WBS', 'board only'], item=item)

    def test_a_team_just_formed_is_recommended(self):
        self.team()
        got = self.status()
        self.assertEqual((got['recommend'], got['team'], got['founder']), ('yes', 'core', True))
        self.assertIn('xsm_decide', got['reason'])
        self.assertIn(ITEM, got['reason'])
        self.assertIsNone(got['lead'])

    def test_a_founder_is_recommended_whenever_the_team_has_no_decision_there_is_no_clock(self):
        self.team()
        self.age('core', 86400)                      # a day later, or a minute later: the same answer
        self.assertEqual(self.status()['recommend'], 'yes')
        self.decide('board only')
        self.assertEqual(self.status()['recommend'], 'no')

    def test_a_member_who_did_not_make_the_team_needs_two_workers(self):
        from xsm import teams
        self.team('core', me=self.other)
        teams.add(self.other, 'core', self.me, 'x')
        self.worker('a')
        got = self.status()
        self.assertEqual((got['founder'], got['recommend'], got['running_workers']), (False, 'no', 1))
        self.assertIn('did not make the team', got['reason'])
        self.worker('b')
        got = self.status()
        self.assertEqual((got['recommend'], got['running_workers']), ('yes', 2))

    def test_the_lead_is_reported(self):
        from xsm import teams
        self.team()
        teams.set_lead(self.me, 'core', teams.member_of(self.me), 'x')
        self.assertEqual(self.status()['lead'], teams.label(teams.member_of(self.me)))

    def test_an_unattended_session_is_not_asked(self):
        from xsm import consent
        self.team()
        self.assertEqual(self.status()['recommend'], 'yes')
        with mock.patch.object(consent, 'unattended', return_value={'name': 'w', 'mode': 'background'}):
            got = self.status()
        self.assertEqual((got['recommend'], got['unattended']), ('no', True))
        self.assertIn('no person', got['reason'])

    def test_an_unknown_attendance_recommends_nothing(self):
        from xsm import consent
        self.team()
        with mock.patch.object(consent, 'unattended', side_effect=OSError('lookup failed')):
            got = self.status()
        self.assertEqual((got['recommend'], got['unattended']), ('no', None))
        self.assertIn('unknown', got['reason'])

    def test_a_decision_record_ends_the_recommendation(self):
        self.team()
        self.decide('board only')
        got = self.status()
        self.assertEqual((got['recommend'], got['adoption']['state']), ('no', 'declined'))
        self.decide('track in WBS')
        self.assertEqual(self.status()['adoption']['state'], 'adopted')
        self.assertEqual(self.status()['recommend'], 'no')

    def test_an_unconfirmed_answer_still_has_a_record_so_no_second_ask(self):
        self.team()
        self.decide('Track in WBS')
        got = self.status()
        self.assertEqual((got['adoption']['state'], got['recommend']), ('unconfirmed', 'no'))

    def test_a_node_without_a_record_is_recommended_again(self):
        from xsm import board
        self.team()
        board.set_item(self.me, 'core', ITEM, 'track in WBS')
        got = self.status()
        self.assertEqual((got['adoption']['state'], got['recommend']), ('unconfirmed', 'yes'))

    def test_no_dag_manager_at_all_is_never_recommended(self):
        from xsm import wbs_status
        claude_home(self.chome, enabled=False)
        self.team()
        with mock.patch.object(wbs_status, 'BUNDLED_ROOT', os.path.join(self.tmp, 'no-such-vendor')):
            got = self.status()
        self.assertEqual((got['available'], got['recommend']), (False, 'no'))
        self.assertIn('no dag-manager is available', got['reason'])

    def test_jstack_off_falls_back_to_the_bundled_copy_and_is_still_recommended(self):
        claude_home(self.chome, enabled=False)
        self.team()
        got = self.status()
        self.assertEqual((got['available'], got['recommend'], got['source']),
                         (True, 'yes', 'xsm bundled (dag-manager from jstack v0.0.8)'))

    def test_several_teams_need_a_name(self):
        self.team('core')
        self.team('docs')
        got = self.status()
        self.assertEqual((got['team'], got['choose_team'], got['recommend']), (None, ['core', 'docs'], 'no'))
        self.assertIn('--team', got['reason'])
        named = self.status('docs')
        self.assertEqual((named['team'], named['choose_team'], named['recommend']), ('docs', [], 'yes'))

    def test_a_pair_team_counts_as_a_team_so_the_caller_must_choose(self):
        from xsm import paths, teams
        self.team('core')
        self.team('pair-abc')
        rec = teams.load('pair-abc')
        rec['pair'] = {'collaboration': 'abc'}
        paths.write_json(teams._file('pair-abc'), rec)
        got = self.status()
        self.assertEqual((got['team'], got['choose_team'], got['recommend']), (None, ['core', 'pair-abc'], 'no'))
        self.assertEqual(self.status('core')['recommend'], 'yes')

    def test_a_team_the_caller_is_not_in_is_refused(self):
        from xsm import wbs_status
        self.team('core', me=self.other)
        with self.assertRaises(wbs_status.WbsError):
            self.status('core')
        with self.assertRaises(wbs_status.WbsError):
            self.status('nope')

    def test_no_team_with_two_workers_says_to_form_one(self):
        self.worker('a')
        self.worker('b')
        got = self.status()
        self.assertEqual((got['team'], got['recommend'], got['running_workers']), (None, 'no', 2))
        self.assertIn('form a team', got['reason'])

    def test_no_team_and_few_workers(self):
        got = self.status()
        self.assertEqual((got['team'], got['recommend']), (None, 'no'))
        self.assertNotIn('form a team', got['reason'])

    def test_another_session_reusing_the_founders_name_and_home_is_not_the_founder(self):
        from xsm import registry
        self.team()
        self.assertTrue(self.status()['founder'])
        again = registry.upsert('claude', self.chome, 'me2', os.getpid(), self.tmp, name='lead')
        again = registry.by_session('claude', 'me2')
        got = self.status(me=again)          # a member by name (D26), but not the session that made the team
        self.assertEqual((got['founder'], got['recommend']), (False, 'no'))

    def test_a_team_record_without_the_creators_identity_has_no_founder(self):
        from xsm import paths, teams
        self.team()
        rec = teams.load('core')
        rec.pop('creator')
        paths.write_json(teams._file('core'), rec)
        got = self.status()
        self.assertEqual((got['founder'], got['recommend']), (False, 'no'))

    def test_the_machine_is_named_the_way_xsm_names_it(self):
        from xsm import teams
        self.team()
        with mock.patch.dict(os.environ, {'XSM_HOSTNAME': 'desk'}):
            got = self.status()
            self.assertEqual(got['machine'], 'desk')
            teams.set_lead(self.me, 'core', teams.member_of(self.me), 'x')
            self.assertEqual(self.status()['canonical_machine'], 'this machine (desk)')

    def test_a_remote_lead_gets_its_full_endpoint_id_and_the_path_is_called_local(self):
        from xsm import paths, teams, wbs_status
        self.team()
        rec = teams.load('core')
        machine = 'ab' * 32
        rec['lead'] = {'machine': machine, 'runtime': 'claude', 'home_id': 'cd' * 32, 'session_id': 's1', 'name': 'far'}
        paths.write_json(teams._file('core'), rec)
        got = self.status()
        self.assertIn(machine, got['canonical_machine'])
        text = wbs_status.render_status(got)
        self.assertIn('a local path on this machine', text)

    def test_a_team_created_by_someone_else_has_no_founder_here(self):
        from xsm import teams
        self.team('core', me=self.other)
        teams.add(self.other, 'core', self.me, 'x')
        got = self.status()
        self.assertEqual((got['founder'], got['recommend']), (False, 'no'))

    def test_status_says_where_the_wbs_lives_and_which_machine_is_canonical(self):
        from xsm import remote, teams
        self.team()
        got = self.status()
        self.assertEqual(got['team_folder'], teams.folder('core'))
        self.assertEqual(got['wbs'], os.path.join(teams.folder('core'), 'wbs.json'))
        self.assertEqual(got['machine'], remote.this_host())
        self.assertEqual((got['canonical_machine'], got['canonical_here']), (None, None))     # no lead yet
        teams.set_lead(self.me, 'core', teams.member_of(self.me), 'x')
        got = self.status()
        self.assertTrue(got['canonical_here'])
        self.assertIn(remote.this_host(), got['canonical_machine'])
        from xsm import wbs_status
        text = wbs_status.render_status(got)
        self.assertIn(got['wbs'], text)
        self.assertIn('canonical machine', text)

    def test_a_remote_lead_makes_its_machine_the_canonical_one(self):
        from xsm import paths, teams
        self.team()
        rec = teams.load('core')
        rec['lead'] = {'machine': 'ab' * 32, 'runtime': 'claude', 'home_id': 'cd' * 32, 'session_id': 's1', 'name': 'far'}
        paths.write_json(teams._file('core'), rec)
        got = self.status()
        self.assertEqual(got['canonical_here'], False)
        self.assertIn('machine abababab', got['canonical_machine'])


class ReadOnlyTest(WbsBase):
    """status asks; it must not change the ledger it reads (owned_requests.recover repairs and
    saves a journal whose controller died, and workers.state() runs it)."""

    def setUp(self):
        super().setUp()
        claude_home(self.chome)
        self.team()

    def owned(self, name):
        from xsm import workers
        with mock.patch.object(workers, '_check_installed'), \
                mock.patch.dict(os.environ, {k: '' for _, keys in workers.FRAMEWORKS for k in keys}):
            return workers.create_owned('claude', caller=self.me, name=name, home=self.tmp + '/owned-' + name)

    def request(self, state, worker, controller, ident):
        state['contexts']['ctx-' + ident] = {}
        state['requests'][ident] = {'id': ident, 'worker': {'id': worker['id']}, 'state': 'running', 'context_id': 'ctx-' + ident,
                                    'reservation': {'controller': controller}, 'events': []}

    def snapshot(self):
        found = {}
        for folder, _, names in os.walk(self.tmp):
            for name in names:
                path = os.path.join(folder, name)
                with open(path, 'rb') as fh:
                    found[os.path.relpath(path, self.tmp)] = fh.read()
        return found

    def test_status_leaves_the_worker_ledger_and_requests_byte_for_byte_alone(self):
        from xsm import identity, owned_requests
        idle, live, dead = self.owned('svc-idle'), self.owned('svc-live'), self.owned('svc-dead')
        with owned_requests._locked(self.me) as state:
            self.request(state, live, {'pid': os.getpid(), 'lstart': identity.process_start(os.getpid())}, 'r-live')
            self.request(state, dead, {'pid': 999999, 'lstart': 'Thu Jan  1 00:00:00 2026'}, 'r-dead')
        before = self.snapshot()
        self.assertTrue(any(name.startswith('owned') for name in before), sorted(before))
        got = self.status()
        after = self.snapshot()
        self.assertEqual(sorted(after), sorted(before))
        self.assertEqual([n for n in before if before[n] != after[n]], [])
        # the dead controller's request is `unknown`, which neither counts as busy nor idle
        self.assertEqual(sorted(got['workers']), ['svc-idle', 'svc-live'])
        self.assertEqual(got['running_workers'], 2)
        self.assertEqual(idle['mode'], 'owned')

    def test_status_does_not_repair_the_journal_a_recovery_would(self):
        """The contrast: recover() DOES change this journal, so the byte test above can fail."""
        from xsm import owned_requests
        dead = self.owned('svc-dead')
        with owned_requests._locked(self.me) as state:
            self.request(state, dead, {'pid': 999999, 'lstart': 'Thu Jan  1 00:00:00 2026'}, 'r-dead')
        before = self.snapshot()
        self.status()
        self.assertEqual(self.snapshot(), before)
        owned_requests.recover(self.me)
        self.assertNotEqual(self.snapshot(), before)

    def test_a_journal_missing_its_contexts_is_unknown_not_idle(self):
        from xsm import owned_requests, paths
        self.owned('svc-a')
        with owned_requests._locked(self.me):
            pass                                                   # write the journal
        path = owned_requests._path(self.me)
        state = paths.read_json(path)
        state.pop('contexts')
        paths.write_json(path, state)
        got = self.status()
        self.assertEqual(got['workers'], [])                       # not counted: recover() would refuse it too
        with self.assertRaises(owned_requests.OwnedError):
            owned_requests.recover(self.me)

    def test_each_owners_journal_is_read_once(self):
        from xsm import owned_requests
        for name in ('svc-a', 'svc-b', 'svc-c'):
            self.owned(name)
        with mock.patch.object(owned_requests, '_load', wraps=owned_requests._load) as load:
            got = self.status()
        self.assertEqual(sorted(got['workers']), ['svc-a', 'svc-b', 'svc-c'])
        self.assertEqual(load.call_count, 1)

    def test_a_plain_worker_listing_is_read_only_too(self):
        from xsm import identity, workers
        workers.save({'name': 'a', 'parent_ref': self.me['ref'], 'created': 1.0, 'mode': 'background',
                      'pid': os.getpid(), 'lstart': identity.lstart(os.getpid())})
        before = self.snapshot()
        got = self.status()
        self.assertEqual((got['workers'], self.snapshot()), (['a'], before))


class InterfaceTest(WbsBase):
    """The CLI and the MCP tool answer from the same function."""

    def setUp(self):
        super().setUp()
        claude_home(self.chome)

    def cli(self, *argv):
        from xsm import cli
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(cli, '_unsure_caller', return_value=(self.me, None)), \
                mock.patch('xsm.registry.me', return_value=self.me), \
                mock.patch('xsm.team_sync.publish', return_value=[]), \
                redirect_stdout(out), redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def tool(self, name, **arguments):
        from xsm import mcp
        server = mcp.Server(io.StringIO(), io.StringIO())
        with mock.patch.object(server, 'session', return_value=self.me), \
                mock.patch('xsm.team_sync.publish', return_value=[]):
            return server.call(name, arguments)

    def test_cli_team_create_ends_with_the_wbs_line(self):
        code, out, _ = self.cli('team', 'create', 'core')
        self.assertEqual(code, 0)
        lines = out.strip().splitlines()
        self.assertIn('created team core', lines[0])
        self.assertIn('xsm wbs status --team core', lines[-1])

    def test_mcp_team_create_ends_with_the_wbs_line(self):
        text = self.tool('xsm_team', action='create', team='core')
        self.assertIn('created team core', text)
        self.assertIn('xsm_wbs(action="status", team="core")', text.splitlines()[-1])

    def test_spawn_output_gets_no_hint(self):
        from xsm import cli
        with open(cli.__file__, encoding='utf-8') as fh:
            source = fh.read()
        self.assertEqual(source.count('wbs_status.create_note'), 1)

    def test_cli_status_reports_a_recorded_decision_as_no_recommendation(self):
        from xsm import board
        self.team()
        code, out, _ = self.cli('wbs', 'status', '--team', 'core')
        self.assertEqual(code, 0)
        self.assertIn('recommend: yes', out)
        board.record_decision(self.me, 'core', 'q', 'track in WBS', via='mcp-elicitation',
                              options=['track in WBS', 'board only'], item=ITEM)
        code, out, _ = self.cli('wbs', 'status', '--team', 'core')
        self.assertIn('adoption: adopted', out)
        self.assertIn('recommend: no', out)

    def test_mcp_and_cli_give_the_same_result(self):
        self.team()
        code, out, _ = self.cli('wbs', 'status', '--team', 'core', '--json')
        self.assertEqual(code, 0)
        via_cli = json.loads(out)
        via_tool = json.loads(self.tool('xsm_wbs', action='status', team='core'))
        via_tool.pop('inbox_pending', None)
        self.assertEqual(via_cli, via_tool)
        self.assertEqual(via_tool['recommend'], 'yes')

    def test_mcp_check_and_refusal(self):
        from xsm import mcp
        self.team()
        got = json.loads(self.tool('xsm_wbs', action='check', team='core'))
        self.assertEqual((got['team'], got['exists'], got['proposals']), ('core', False, []))
        server = mcp.Server(io.StringIO(), io.StringIO())
        with mock.patch.object(server, 'session', return_value=self.me):
            with self.assertRaises(Exception) as caught:
                server.call('xsm_wbs', {'action': 'status', 'team': 'nope'})
        self.assertIn('no team nope', str(caught.exception))

    def test_cli_refuses_a_team_it_is_not_in(self):
        code, _, err = self.cli('wbs', 'status', '--team', 'nope')
        self.assertEqual(code, 2)
        self.assertIn('no team nope', err)

    def test_the_tool_is_read_only_and_allowed_like_the_board(self):
        from xsm import install, operation_schema
        tool = next(t for t in operation_schema.TOOLS if t['name'] == 'xsm_wbs')
        self.assertTrue(tool['annotations']['readOnlyHint'])
        self.assertIn('xsm_wbs', install.MESSAGING_TOOLS)
        self.assertIn('wbs', install.MESSAGING_COMMANDS)
        board = next(t for t in operation_schema.TOOLS if t['name'] == 'xsm_board')
        self.assertIn('wbs.json', board['description'])
