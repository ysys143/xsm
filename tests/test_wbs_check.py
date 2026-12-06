"""`xsm wbs check`: owners of unfinished WBS nodes against the team as it is now, after real
handovers (tests.test_handover.HandoverTest builds the sessions and the team)."""
import json
import os
from unittest import mock

from tests import test_handover


def node(ident, owner, status='wip', title=None, **extra):
    row = {'id': ident, 'title': title or 'node %s' % ident, 'kind': 'task', 'status': status,
           'owner': owner, 'after': []}
    row.update(extra)
    return row


class WbsCheckTest(test_handover.HandoverTest):
    def put_wbs(self, team, nodes):
        from xsm import teams
        os.makedirs(teams.folder(team), exist_ok=True)
        path = os.path.join(teams.folder(team), 'wbs.json')
        with open(path, 'w', encoding='utf-8') as fh:
            json.dump({'version': 2, 'meta': {'title': 't'},
                       'nodes': [{'id': '1', 'title': 'Phase', 'kind': 'group'}] + nodes}, fh)
        return path

    def check(self, team='core', me=None):
        from xsm import wbs_status
        return wbs_status.check(me or self.bee, team)

    def proposals(self, result):
        return {p['node']: p['reassign_to'] for p in result['proposals']}

    def asks(self, result):
        return sorted((a['node'], a['kind']) for a in result['ask'])

    def side_team(self, name):
        """A second team the lead is in, with bee."""
        from xsm import teams
        teams.create(self.lead, name)
        teams.add(self.lead, name, self.bee, 'x')
        return name

    # -- after a real handover -----------------------------------------------------------------

    def test_only_unfinished_nodes_of_the_old_owner_get_a_proposal(self):
        self.put_wbs('core', [
            node('1.1', 'lead', 'wip'), node('1.2', 'lead', 'open'), node('1.3', 'lead', 'in_progress'),
            node('1.4', 'lead', 'done', evidence=['x']), node('1.5', 'lead', 'cancelled'),
            node('1.6', 'lead', 'closed'), node('1.7', 'bee', 'wip')])
        self.assertEqual(self.check()['proposals'], [])          # lead is still a member
        self._hand_over()
        result = self.check()
        self.assertEqual(self.proposals(result), {'1.1': 'next', '1.2': 'next', '1.3': 'next'})
        self.assertEqual(result['ask'], [])
        self.assertEqual(result['unfinished'], 4)                # 1.1 1.2 1.3 and bee's 1.7

    def test_the_proposal_carries_the_update_arguments(self):
        self.put_wbs('core', [node('1.1', 'lead')])
        self._hand_over()
        proposal = self.check()['proposals'][0]
        self.assertEqual(proposal['update'], ['--id', '1.1', '--owner', 'next'])
        self.assertEqual((proposal['owner'], proposal['reassign_to']), ('lead', 'next'))

    def test_check_writes_nothing(self):
        from xsm import board, teams
        path = self.put_wbs('core', [node('1.1', 'lead')])
        self._hand_over()
        before = (open(path, 'rb').read(), sorted(os.listdir(teams.folder('core'))),
                  json.dumps(teams.load('core'), sort_keys=True),
                  json.dumps(board.current('core'), sort_keys=True, default=str))
        self.check()
        self.check()
        after = (open(path, 'rb').read(), sorted(os.listdir(teams.folder('core'))),
                 json.dumps(teams.load('core'), sort_keys=True),
                 json.dumps(board.current('core'), sort_keys=True, default=str))
        self.assertEqual(before, after)

    def test_a_chain_of_handovers_leads_to_the_last_successor(self):
        from xsm import handover
        self.put_wbs('core', [node('1.1', 'lead')])
        self._hand_over()
        handover.hand_over(self.new, self.out, 'goal: carry on', 'x')
        result = self.check()
        self.assertEqual(self.proposals(result), {'1.1': 'out'})

    def test_a_missing_wbs_is_reported_not_raised(self):
        result = self.check()
        self.assertEqual((result['exists'], result['proposals'], result['ask']), (False, [], []))

    # -- the actual seat, not the announcement ---------------------------------------------------

    def test_a_handover_cancelled_by_leaving_the_team_gives_no_proposal(self):
        from xsm import handover, teams
        side = self.side_team('side')
        self.put_wbs(side, [node('2.1', 'lead')])
        original = handover._board_team

        def leaves_after_announcing(me, target, team, moved, left=None):
            original(me, target, team, moved, left)
            if team['name'] == side:
                teams.remove(me, side, teams.member_of(me), None)

        with mock.patch.object(handover, '_board_team', leaves_after_announcing):
            self._hand_over()
        from xsm import board
        announced = board.current(side).get('handover/lead')
        self.assertTrue(announced and 'handed its place in this team over to next' in announced[0]['body'])
        self.assertFalse(teams.is_member(teams.load(side), self.new))        # the seat did not move
        result = self.check(side)
        self.assertEqual(result['proposals'], [])
        self.assertEqual(self.asks(result), [('2.1', 'successor_not_member')])

    def test_a_team_joined_late_is_moved_without_an_announcement_and_still_gets_a_proposal(self):
        from xsm import board, handover, teams
        late = self.side_team('late')
        self.put_wbs(late, [node('3.1', 'lead')])
        with mock.patch.object(handover, '_places', return_value=['core']):
            self._hand_over()
        self.assertTrue(teams.is_member(teams.load(late), self.new))         # moved by the late sweep
        self.assertNotIn('handover/lead', board.current(late))               # and never announced there
        result = self.check(late)
        self.assertEqual(self.proposals(result), {'3.1': 'next'})
        self.assertEqual(result['ask'], [])

    def test_the_board_announcement_alone_does_not_make_a_proposal(self):
        from xsm import board
        board.set_item(self.lead, 'core', 'handover/lead',
                       'lead handed its place in this team over to next on 2026-12-06 10:00.')
        self.put_wbs('core', [node('1.1', 'lead')])
        self.assertEqual(self.check()['proposals'], [])                      # lead still sits in core

    # -- what is put to the user -------------------------------------------------------------------

    def test_a_successor_who_is_the_verifier_is_flagged(self):
        self.put_wbs('core', [node('1.1', 'lead', cross_verify=True, verifier='next'),
                              node('1.2', 'lead', cross_verify=True, verifier='bee')])
        self._hand_over()
        result = self.check()
        self.assertEqual(self.proposals(result), {'1.1': 'next', '1.2': 'next'})
        flagged = {p['node']: p.get('verifier_conflict', False) for p in result['proposals']}
        self.assertEqual(flagged, {'1.1': True, '1.2': False})
        self.assertEqual(self.asks(result), [('1.1', 'verifier_conflict')])
        self.assertIn('another verifier', result['ask'][0]['detail'])

    def test_no_succession_record_is_put_to_the_user(self):
        self.put_wbs('core', [node('1.1', 'out')])                           # a session that never handed over
        result = self.check()
        self.assertEqual(result['proposals'], [])
        self.assertEqual(self.asks(result), [('1.1', 'no_succession')])

    def test_an_unknown_owner_name_is_ambiguous(self):
        self.put_wbs('core', [node('1.1', 'nobody-by-that-name'), node('1.2', 'codex:sol-high')])
        result = self.check()
        self.assertEqual(self.asks(result), [('1.1', 'ambiguous_owner'), ('1.2', 'ambiguous_owner')])

    def test_a_name_two_sessions_carried_is_ambiguous(self):
        from xsm import registry
        registry.upsert('codex', self.home, 'dup-1', os.getpid(), self.tmp, name='dup')
        registry.upsert('claude', self.tmp + '/claude', 'dup-2', os.getpid(), self.tmp, name='dup')
        self.put_wbs('core', [node('1.1', 'dup')])
        result = self.check()
        self.assertEqual(self.asks(result), [('1.1', 'ambiguous_owner')])
        self.assertIn('2 sessions', result['ask'][0]['detail'])

    def test_a_handover_that_did_not_finish_is_not_a_succession(self):
        from xsm import handover
        self.put_wbs('core', [node('1.1', 'lead')])
        self._hand_over()
        record = handover.load(self.lead)
        from xsm import paths
        paths.write_json(handover._file(record['from_identity']), dict(record, state='moving'))
        from xsm import teams
        teams.remove(self.lead, 'core', teams.member_of(self.new), 'x')      # and the seat is not held either
        result = self.check()
        self.assertEqual(result['proposals'], [])
        self.assertEqual(self.asks(result), [('1.1', 'no_succession')])

    def test_a_member_by_label_is_a_member(self):
        from xsm import teams
        label = teams.label(teams.member_of(self.bee))
        self.put_wbs('core', [node('1.1', label)])
        result = self.check()
        self.assertEqual((result['proposals'], result['ask']), ([], []))

    def test_check_needs_a_team_when_the_caller_is_in_several(self):
        from xsm import wbs_status
        self.side_team('side')
        with self.assertRaises(wbs_status.WbsError):
            wbs_status.check(self.bee)

    def test_an_unreadable_wbs_is_refused(self):
        from xsm import teams, wbs_status
        with open(os.path.join(teams.folder('core'), 'wbs.json'), 'w') as fh:
            fh.write('{broken')
        with self.assertRaises(wbs_status.WbsError):
            self.check()

    def test_the_text_names_proposals_and_questions(self):
        from xsm import wbs_status
        self.put_wbs('core', [node('1.1', 'lead'), node('1.2', 'out')])
        self._hand_over()
        text = wbs_status.render_check(self.check())
        self.assertIn('propose: node 1.1', text)
        self.assertIn('lead -> next', text)
        self.assertIn('ask your user: node 1.2 (owner out): no_succession', text)


# HandoverTest brings the sessions, the team and _hand_over; its own tests are not repeated here.
for _name in dir(test_handover.HandoverTest):
    if _name.startswith('test_') and _name not in WbsCheckTest.__dict__:
        setattr(WbsCheckTest, _name, None)
