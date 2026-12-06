"""The xsm_wbs result schema is wired into response validation: a result with a missing or
foreign field, or one action's result under the other action, fails. Needs jsonschema (the
protocol development dependency): without it these tests skip, and the protocol gate under
Python 3.14 (scripts/check-protocol-schema.py, wbs_contract) holds the same refusals."""
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
try:
    import jsonschema    # noqa: F401
    from jsonschema import ValidationError
    spec = importlib.util.spec_from_file_location('check_protocol_schema', ROOT / 'scripts/check-protocol-schema.py')
    checker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checker)
except ImportError:
    checker = ValidationError = None


def observation(action, result, operation='xsm_wbs'):
    return {'method': 'operation.call', 'operation': operation, 'action': action,
            'frame': {'jsonrpc': '2.0', 'id': 1, 'result': result}}


@unittest.skipIf(checker is None, 'jsonschema is not installed')
class WbsProtocolTest(unittest.TestCase):
    def setUp(self):
        self.examples = json.loads((ROOT / 'docs/protocol/wbs-result-examples.json').read_text())
        self.status = next(e['result'] for e in self.examples if e['action'] == 'status')
        self.check = next(e['result'] for e in self.examples if e['action'] == 'check' and e['result']['proposals'])

    def observe(self, *observations):
        with tempfile.TemporaryDirectory(prefix='xsm-wbs-trace-') as folder:
            path = Path(folder) / 'trace.json'
            path.write_text(json.dumps({'observations': list(observations)}))
            return checker.output_contract(path)

    def test_every_published_example_is_accepted_as_an_observation(self):
        got = self.observe(*[observation(e['action'], e['result']) for e in self.examples])
        self.assertEqual(got['observed'], len(self.examples))

    def test_a_status_result_with_foreign_content_is_refused(self):
        with self.assertRaises(ValidationError):
            self.observe(observation('status', {'unrelated': True}))

    def test_a_missing_field_is_refused(self):
        for action, value, field in (('status', self.status, 'recommend'), ('status', self.status, 'wbs'),
                                     ('check', self.check, 'proposals'), ('check', self.check, 'exists')):
            bad = {k: v for k, v in value.items() if k != field}
            with self.subTest(action=action, field=field), self.assertRaises(ValidationError):
                self.observe(observation(action, bad))

    def test_a_proposal_without_its_command_is_refused(self):
        import copy
        for field in ('command', 'reassign_to', 'update'):
            bad = copy.deepcopy(self.check)
            del bad['proposals'][0][field]
            with self.subTest(field=field), self.assertRaises(ValidationError):
                self.observe(observation('check', bad))

    def test_status_and_check_swapped_are_refused(self):
        with self.assertRaises(ValidationError):
            self.observe(observation('status', self.check))
        with self.assertRaises(ValidationError):
            self.observe(observation('check', self.status))

    def test_an_observation_without_a_declared_action_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'lacks declared action'):
            self.observe(observation('invented', self.status))

    def test_the_schema_contract_function_refuses_the_same_faults(self):
        got = checker.wbs_contract()
        self.assertGreaterEqual(got['rejected'], 20)
        self.assertEqual(got['actions'], 2)

    def test_what_the_code_returns_validates(self):
        """Real status and check results, not only the hand-written examples."""
        from tests import test_xsm
        from tests.test_wbs_status import claude_home

        class Case(test_xsm.TempState):
            def runTest(self):
                pass

        case = Case()
        case.setUp()
        try:
            from xsm import registry, teams, wbs_status
            home = os.path.join(case.tmp, 'claude-home')
            os.makedirs(home)
            claude_home(home)
            me = registry.upsert('claude', home, 's1', os.getpid(), case.tmp, name='lead')
            me = registry.by_session('claude', 's1')
            teams.create(me, 'core')
            status = wbs_status.status(me, 'core')
            check = wbs_status.check(me, 'core')
            self.observe(observation('status', status), observation('check', check))
            self.assertEqual(status['recommend'], 'yes')
        finally:
            case.tearDown()


if __name__ == '__main__':
    unittest.main()
