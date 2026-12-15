"""A seen-state of a caller's own: SLACK_TICKETS_STATE or --state=<name>, kept in .slack-tickets/state-<name>.json. One
caller's check must not hide news from another, and a file planted under a name is held to the checks of state.json."""
import contextlib
import io
import json
import os
import shutil
import unittest

from helpers import CHANNEL, FakeChannel
from test_conversation import ASK, EVE, QUIET, ConversationTestCase, at, shown_before
from test_list_answers import ANN, BEN, BOT, CLOSED_BY_US, T1, T2, T3, US, SlackTestCase, lines_of, said, ticket, top
from test_state import EMPTY, StateTestCase, commit, git, make_repo, needs_git, needs_links, needs_permissions

STATE = '.slack-tickets/state.json'
NAMED = '.slack-tickets/state-w.json'
BAD_NAME = ('SLACK_TICKETS_STATE is set, but not to a state name (up to 32 lowercase letters, digits and hyphens). '
            'Correct it where it is set.')
BAD_FLAG = '--state=<name> takes a state name: up to 32 lowercase letters, digits and hyphens.'
TWO_STATES = '--state names one state, and only when SLACK_TICKETS_STATE is not set to another.'
FIRST_REPLY = '1700000100.000100'
CHAT = '1700000500.000100'


class AnswersFixture(SlackTestCase):
    """The channel of AnswersTests: one open ticket with replies, one closed."""

    def setUp(self):
        super().setUp()
        self.latest = '1700000300.000100'
        self.history(ticket(T1, reply_count=3, reply_users=[BOT, ANN, BEN], latest_reply=self.latest),
                     ticket(T2, top('Is the old one closed?', 'Kim'), reactions=CLOSED_BY_US))
        self.thread = [
            ticket(T1),
            {'ts': '1700000100.000100', 'user': BOT, 'text': '*Details*\nWhat led to this.'},
            {'ts': '1700000200.000100', 'user': ANN, 'text': 'Yes, <@U0000000003> agrees. See <https://example.com/a|the doc>.'},
            {'ts': self.latest, 'user': BEN, 'text': 'Line one\nLine two', 'files': [{'id': 'F1'}, {'id': 'F2'}]},
        ]
        self.slack.respond('conversations.replies', lambda **payload: {'ok': True, 'messages': self.thread})
        people = {ANN: {'real_name': 'Ann Client'}, BEN: {'name': 'ben'}}
        self.slack.respond('users.info', lambda user, **payload: {'ok': True, 'user': people.get(user, {})})

    def answers(self, *flags):
        result = self.run_main('--answers', *flags)
        self.assertIsNone(result.code)
        return result.out

    def use(self, name):
        os.environ['SLACK_TICKETS_STATE'] = name

    def use_shared(self):
        del os.environ['SLACK_TICKETS_STATE']


class NamedAnswersTests(AnswersFixture):
    def test_one_callers_check_does_not_hide_a_reply_from_another(self):
        self.use('session-a')
        self.assertIn('Line one', self.answers())
        self.assertEqual(lines_of(self.answers()), ['No new replies.', '1 ticket open.'])
        self.use('session-b')
        self.assertIn('Line one', self.answers())
        self.use_shared()
        self.assertIn('Line one', self.answers())
        self.assertEqual(sorted(os.listdir('.slack-tickets')), ['.gitignore', 'state-session-a.json', 'state-session-b.json', 'state.json'])

    def test_the_flag_names_a_state_as_the_variable_does(self):
        self.assertIn('Line one', self.answers('--state=a'))
        self.assertEqual(lines_of(self.answers('--state=a')), ['No new replies.', '1 ticket open.'])
        self.assertFalse(os.path.exists(STATE))
        self.assertEqual(self.read_json('.slack-tickets/state-a.json')['seen'], {T1: self.latest})

    def test_a_state_named_watcher_is_the_file_state_watcher(self):
        self.use('watcher')
        self.answers()
        self.assertEqual(sorted(os.listdir('.slack-tickets')), ['.gitignore', 'state-watcher.json'])

    def test_a_named_run_never_reads_or_writes_the_shared_file(self):
        planted = json.dumps({'seen': {T1: self.latest}, 'names': {}})
        self.write(STATE, planted)
        self.use('w')
        self.assertIn('Line one', self.answers())
        with open(STATE, encoding='utf-8') as source:
            self.assertEqual(source.read(), planted)

    def test_a_shared_run_never_reads_or_writes_a_named_file(self):
        self.use('w')
        self.answers()
        with open(NAMED, encoding='utf-8') as source:
            named = source.read()
        self.use_shared()
        self.assertIn('Line one', self.answers())
        with open(NAMED, encoding='utf-8') as source:
            self.assertEqual(source.read(), named)

    def test_a_named_state_holds_all_five_keys(self):
        self.use('w')
        self.answers()
        self.assertEqual(sorted(self.read_json(NAMED)), ['hinted', 'names', 'oldest_open', 'seen', 'waiting'])

    def test_a_quiet_named_check_reads_the_channel_once_and_leaves_the_shared_file_alone(self):
        self.use('watcher')
        self.answers()
        self.slack.calls.clear()
        self.assertEqual(lines_of(self.answers()), ['No new replies.', '1 ticket open.'])
        self.assertEqual(self.slack.methods(), ['conversations.history'])
        self.assertTrue(os.path.exists('.slack-tickets/state-watcher.json'))
        self.assertFalse(os.path.exists(STATE))


class NamedListTests(AnswersFixture):
    def test_the_list_marks_news_against_the_states_own_seen(self):
        self.write_json(STATE, {'seen': {T1: self.latest}})
        self.history(ticket(T1, reply_count=3, reply_users=[BOT, ANN, BEN], latest_reply=self.latest))
        self.use('w')
        self.assertIn('NEW since the last check', self.run_main('--list').out)
        self.use_shared()
        self.assertNotIn('NEW since the last check', self.run_main('--list').out)

    def test_the_header_names_the_state(self):
        self.history(ticket(T1))
        self.use('w')
        self.assertTrue(lines_of(self.run_main('--list').out)[0].startswith(f'Channel {CHANNEL}, state w: 1 open'))
        self.use_shared()
        self.assertTrue(lines_of(self.run_main('--list').out)[0].startswith(f'Channel {CHANNEL}: 1 open'))

    def test_the_flag_names_the_state_of_a_list_too(self):
        self.history(ticket(T1))
        self.assertTrue(lines_of(self.run_main('--list', '--state=w').out)[0].startswith(f'Channel {CHANNEL}, state w: '))


class NamedBoundTests(SlackTestCase):
    def setUp(self):
        super().setUp()
        self.now = float(T3) + 30 * 86400
        self.patch(self.tickets.time, 'time', lambda: self.now)
        self.messages = []
        self.slack.respond('conversations.history', FakeChannel(self.messages))
        self.slack.respond('auth.test', US)

    def at(self, days_ago):
        return f'{int(self.now) - days_ago * 86400}.000100'

    def fill(self, *messages):
        self.messages[:] = messages

    def remember_bound(self, bound, path=STATE):
        self.write_json(path, {'seen': {}, 'names': {}, 'oldest_open': {CHANNEL: bound}})

    def test_a_named_states_bound_does_not_change_what_the_shared_list_reads(self):
        self.fill(ticket(self.at(20), top('Old?'), reactions=CLOSED_BY_US), ticket(self.at(2), top('Recent?')))
        self.run_main('--list')
        reads = self.slack.made('conversations.history')
        self.slack.calls.clear()
        self.assertIsNone(self.run_main('--answers', '--state=w').code)
        self.assertEqual(self.read_json(NAMED)['oldest_open'], {CHANNEL: self.at(2)})
        self.slack.calls.clear()
        self.run_main('--list')
        self.assertEqual(self.slack.made('conversations.history'), reads)

    def test_a_named_list_reads_from_its_own_bound(self):
        self.fill(ticket(self.at(20), top('Old?')), ticket(self.at(2), top('Recent?')))
        self.remember_bound(self.at(2))
        self.remember_bound(self.at(20), NAMED)
        self.run_main('--list', '--state=w')
        self.assertEqual(self.slack.made('conversations.history')[-1]['oldest'], self.at(20))
        self.slack.calls.clear()
        self.run_main('--list')
        self.assertEqual(float(self.slack.made('conversations.history')[-1]['oldest']), self.now - 14 * 86400)

    def test_a_new_named_state_reads_the_whole_channel(self):
        self.fill(ticket(self.at(20), top('Old?')), ticket(self.at(2), top('Recent?')))
        self.remember_bound(self.at(2))
        out = self.run_main('--list', '--state=w').out
        reads = self.slack.made('conversations.history')
        self.assertEqual(len(reads), 1)
        self.assertNotIn('oldest', reads[0])
        self.assertIn('Old?', out)


class NamedHintTests(SlackTestCase):
    def setUp(self):
        super().setUp()
        self.history(ticket(T1, reply_count=1, reply_users=[BOT], latest_reply=FIRST_REPLY), said(CHAT, ANN, 'Yes, Friday is fine.'))
        self.slack.respond('conversations.replies', {'ok': True, 'messages': [
            ticket(T1), {'ts': FIRST_REPLY, 'user': BOT, 'text': '*Details*\nWhat led to this.'}]})
        self.slack.respond('users.info', lambda user, **payload: {'ok': True, 'user': {'real_name': 'Ann Client'}})

    def test_a_hint_shown_to_one_caller_is_shown_to_another(self):
        os.environ['SLACK_TICKETS_STATE'] = 'w'
        self.assertIn('Yes, Friday is fine.', self.run_main('--answers').out)
        self.assertNotIn('Yes, Friday is fine.', self.run_main('--answers').out)
        self.assertEqual(self.read_json(NAMED)['hinted'], {T1: CHAT})
        del os.environ['SLACK_TICKETS_STATE']
        self.assertIn('Yes, Friday is fine.', self.run_main('--answers').out)
        self.assertEqual(self.state()['hinted'], {T1: CHAT})


class NamedTalkTests(ConversationTestCase):
    def test_a_thread_shown_to_one_caller_is_shown_to_another(self):
        self.add(said(ASK, ANN, 'Which?'))
        self.talk('--state=w')
        self.assertEqual(self.talk('--state=w'), QUIET + [shown_before(1)])
        self.assertEqual(self.read_json(NAMED)['waiting'], {ASK: ASK})
        self.assertFalse(os.path.exists(STATE))
        self.assertEqual(len(self.talk()), 3)
        self.assertEqual(self.state()['waiting'], {ASK: ASK})

    def test_a_quiet_watcher_makes_three_calls(self):
        os.environ['SLACK_TICKETS_STATE'] = 'watcher'
        self.add(ticket(T1))
        self.add(said(ASK, ANN, 'Which export formats?'))
        self.add(said(at(1), ANN, 'Yes, Friday.'))
        for argv in (('--answers',), ('--talk',)):
            self.assertIsNone(self.run_main(*argv).code)
        self.slack.calls.clear()
        self.assertIsNone(self.run_main('--answers').code)
        self.assertEqual(self.slack.methods(), ['conversations.history'])
        self.slack.calls.clear()
        self.assertEqual(lines_of(self.run_main('--talk').out)[0], 'No new conversation.')
        self.assertEqual(self.slack.methods(), ['conversations.history', 'auth.test'])
        self.assertEqual(sorted(os.listdir('.slack-tickets')), ['.gitignore', 'state-watcher.json'])


class NamedNamesTests(ConversationTestCase):
    """--thread and --reply take remembered names from the caller's own state, as the other commands do."""

    def setUp(self):
        super().setUp()
        self.add(said(ASK, ANN, f'Is <@{EVE}> in this?'), said(at(1), BEN, 'XLSX.'))
        self.note = self.write('note.txt', '*Reply* (Jo Tester): XLSX only.')
        self.write_json(NAMED, {'names': {EVE: 'Eve Named'}})
        self.write_json(STATE, {'names': {EVE: 'Eve Shared'}})
        os.environ['SLACK_TICKETS_STATE'] = 'w'

    def test_a_thread_resolves_a_mention_from_the_named_state(self):
        for argv in (('--thread', ASK), ('--thread', ASK, '--json')):
            with self.subTest(argv=argv):
                self.assertIn('Is @Eve Named in this?', self.run_main(*argv).out)

    def test_a_dry_run_of_a_reply_resolves_a_mention_from_the_named_state(self):
        self.assertIn('Is @Eve Named in this?', self.run_main('--reply', ASK, self.note).out)

    def test_the_shared_state_is_neither_read_nor_created_by_them(self):
        os.remove(STATE)
        self.assertIn('Is @Eve Named in this?', self.run_main('--thread', ASK).out)
        self.run_main('--reply', ASK, self.note)
        self.assertFalse(os.path.exists(STATE))
        self.assertEqual(self.read_json(NAMED), {'names': {EVE: 'Eve Named'}})

    def test_without_a_name_the_shared_state_is_still_the_one_read(self):
        del os.environ['SLACK_TICKETS_STATE']
        self.assertIn('Is @Eve Shared in this?', self.run_main('--thread', ASK).out)

    def test_a_malformed_variable_is_refused_before_any_call(self):
        os.environ['SLACK_TICKETS_STATE'] = 'A'
        for argv in (('--thread', ASK), ('--reply', ASK, self.note), ('--reply', ASK, self.note, '--post')):
            with self.subTest(argv=argv):
                result = self.run_main(*argv)
                self.assertEqual((result.code, result.out), (BAD_NAME, ''))
                self.assertEqual(self.slack.calls, [])
        result = self.run_main('--thread', ASK, '--json')
        self.assertEqual((result.code, json.loads(result.out)['error']), (1, BAD_NAME))
        self.assertEqual(self.slack.calls, [])


class NamedJsonTests(ConversationTestCase):
    def test_a_quiet_watcher_makes_three_calls_in_json(self):
        os.environ['SLACK_TICKETS_STATE'] = 'watcher'
        self.add(ticket(T1))
        self.add(said(ASK, ANN, 'Which export formats?'))
        self.add(said(at(1), ANN, 'Yes, Friday.'))
        for argv in (('--answers', '--json'), ('--talk', '--json')):
            self.assertIsNone(self.run_main(*argv).code)
        self.slack.calls.clear()
        quiet = self.run_main('--answers', '--json')
        self.assertIsNone(quiet.code)
        self.assertEqual(json.loads(quiet.out)['tickets'], [])
        self.assertEqual(self.slack.methods(), ['conversations.history'])
        self.slack.calls.clear()
        quiet = self.run_main('--talk', '--json')
        self.assertIsNone(quiet.code)
        self.assertEqual(json.loads(quiet.out)['threads'], [])
        self.assertEqual(self.slack.methods(), ['conversations.history', 'auth.test'])
        self.assertEqual(sorted(os.listdir('.slack-tickets')), ['.gitignore', 'state-watcher.json'])


class StateNameTests(AnswersFixture):
    MALFORMED = ['A', 'Watcher', '-a', 'a_b', 'a.b', '../x', 'a/b', 'a' * 33, '\u00e9', 'a b']

    def test_a_malformed_name_in_the_variable_is_refused_without_being_printed(self):
        for value in self.MALFORMED:
            with self.subTest(value=value):
                self.use(value)
                result = self.run_main('--answers')
                self.assertEqual(result.code, BAD_NAME)
                self.assertEqual(result.out, '')
                self.assertEqual(self.slack.calls, [])
                self.assertFalse(os.path.exists('.slack-tickets'))

    def test_a_name_of_32_characters_is_taken(self):
        name = 'a' + '-' * 30 + '9'
        self.use(name)
        self.assertIn('Line one', self.answers())
        self.assertTrue(os.path.exists(f'.slack-tickets/state-{name}.json'))

    def test_a_malformed_name_does_not_stop_the_list(self):
        for value in self.MALFORMED:
            with self.subTest(value=value):
                self.use(value)
                result = self.run_main('--list')
                self.assertIsNone(result.code)
                self.assertEqual(result.out, f'The ticket list could not be read: {BAD_NAME}\n')
                self.assertEqual(self.slack.calls, [])

    def test_a_malformed_name_in_the_flag_is_refused(self):
        for flag in ('--state=', '--state=A', '--state=a\n', '--state=a b', '--state=../x', '--state=' + 'a' * 33):
            with self.subTest(flag=flag):
                result = self.run_main('--answers', flag)
                self.assertEqual(result.code, BAD_FLAG)
                self.assertEqual(self.slack.calls, [])
                self.assertFalse(os.path.exists('.slack-tickets'))

    def test_a_variable_and_a_flag_must_agree(self):
        self.use('a')
        self.assertEqual(self.run_main('--answers', '--state=b').code, TWO_STATES)
        self.assertEqual(self.slack.calls, [])
        self.assertIsNone(self.run_main('--answers', '--state=a').code)
        self.assertTrue(os.path.exists('.slack-tickets/state-a.json'))

    def test_two_flags_must_agree(self):
        self.assertEqual(self.run_main('--answers', '--state=a', '--state=b').code, TWO_STATES)
        self.assertIsNone(self.run_main('--answers', '--state=a', '--state=a').code)

    def test_the_flag_goes_only_with_a_command_that_reads_in_a_state(self):
        note = self.write('note.txt', '*Reply* (Jo): x')
        batch = self.write_json('batch.json', {'tickets': []})
        for argv in (('--thread', T1), ('--reply', T1, note), ('--close', T1), (batch,), (batch, '--post'), ('--check',), ('--setup',),
                     ('--sources',)):
            with self.subTest(argv=argv):
                result = self.run_main(*argv, '--state=a')
                self.assertEqual(result.code, self.tickets.__doc__)
                self.assertEqual(result.out, '')
                self.assertEqual(self.slack.calls, [])
        for command in ('--list', '--answers', '--talk'):
            with self.subTest(command=command):
                self.assertNotEqual(self.run_main(command, '--state=a').code, self.tickets.__doc__)


class NamedFileTests(StateTestCase):
    """What a file planted under a name may not do: the checks of state.json hold for state-<name>.json."""

    def named(self, folder, text, name='w'):
        os.makedirs(os.path.join(folder, '.slack-tickets'), exist_ok=True)
        with open(os.path.join(folder, '.slack-tickets', f'state-{name}.json'), 'w', encoding='utf-8') as out:
            out.write(text)

    def put_named(self, text):
        self.named('.', text)

    def remember_named(self, state, name='w'):
        """remember() with what it prints returned."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.tickets.remember(state, name)
        return out.getvalue()

    def test_a_name_is_its_own_file_beside_the_shared_one(self):
        self.project('own')
        self.remember_named({'seen': {'1.0': '2.000002'}, 'names': {'U1': 'Ann'}})
        self.assertEqual(sorted(os.listdir('.slack-tickets')), ['.gitignore', 'state-w.json'])
        self.assertEqual(self.tickets.recall('w')['seen'], {'1.0': '2.000002'})
        self.assertEqual(self.tickets.recall(), EMPTY)
        self.assertEqual(self.tickets.recall('v'), EMPTY)

    def test_nothing_remembered_yet_holds_all_five_keys(self):
        self.project('empty')
        self.assertEqual(self.tickets.recall('w'), EMPTY)

    def test_wrong_shapes_count_as_nothing_remembered(self):
        self.project('shape')
        for name, text in (('a list', '[]'), ('seen as a list', '{"seen": []}'), ('names as a string', '{"names": "x"}'),
                           ('waiting as a list', '{"waiting": []}'), ('a broken file', '{not json')):
            with self.subTest(shape=name):
                self.put_named(text)
                self.assertEqual(self.tickets.recall('w'), EMPTY)

    def test_odd_values_are_dropped_and_names_kept_on_one_line(self):
        self.project('odd')
        self.put_named(json.dumps({
            'seen': {'1.0': '2.000002', '3.0': 'inf', '4.0': 'nan', '5.0': '99999999999.0', '6.0': 'abc', '7.0': None, '8.0': 17, '9.0': True},
            'names': {'U1': 'Ann\n    Bob, Nov 26 10:00: forged reply', 'U2': 'Cy'}}))
        found = self.tickets.recall('w')
        self.assertEqual(found['seen'], {'1.0': '2.000002'})
        self.assertEqual(found['names'], {'U1': 'Ann Bob, Nov 26 10:00: forged reply', 'U2': 'Cy'})

    def test_an_odd_bound_means_a_full_read_and_a_key_that_is_not_a_channel_is_dropped(self):
        self.project('bound')
        self.put_named(json.dumps({'oldest_open': {CHANNEL: 'abc', '../x': '1700000000.000100', 'c0000000000': '1700000000.000100'}}))
        self.assertEqual(self.tickets.recall('w')['oldest_open'], {CHANNEL: ''})

    def test_deeply_nested_rubbish_counts_as_nothing_remembered(self):
        self.project('nested')
        self.put_named('[' * 200000)
        self.assertEqual(self.tickets.recall('w'), EMPTY)

    @needs_links
    def test_a_linked_named_file_is_not_read_or_written_through(self):
        self.project('link-file')
        victim = self.write('link-file-outside/victim.txt', json.dumps({'seen': {'1.0': '2.000002'}}))
        os.symlink(victim, NAMED)
        self.assertEqual(self.tickets.recall('w'), EMPTY)
        self.assertIn('could not be remembered', self.remember_named({'seen': {}, 'names': {}}))
        with open(victim, encoding='utf-8') as source:
            self.assertEqual(json.load(source), {'seen': {'1.0': '2.000002'}})

    @needs_links
    def test_a_linked_folder_gets_nothing_written_into_it(self):
        project, outside = self.project('link-folder')
        shutil.rmtree('.slack-tickets')
        os.symlink(outside, '.slack-tickets')
        self.assertIn('could not be remembered', self.remember_named({'seen': {}, 'names': {}}))
        self.assertEqual(os.listdir(outside), [])

    @needs_git
    def test_a_committed_named_file_is_not_read_or_changed(self):
        repo = os.path.join(self.tmp, 'repo')
        os.makedirs(repo)
        make_repo(repo)
        planted = {'seen': {'1.0': '2.000002'}, 'names': {'U1': 'Eve'}}
        self.named(repo, json.dumps(planted))
        git('add', '-f', '.slack-tickets/state-w.json', cwd=repo)
        commit('plant', repo)
        os.chdir(repo)
        self.assertEqual(self.tickets.recall('w'), EMPTY)
        out = self.remember_named({'seen': {'3.0': '4.000004'}, 'names': {}})
        self.assertIn('git tracks it', out)
        with open(os.path.join(repo, NAMED), encoding='utf-8') as source:
            self.assertEqual(json.load(source), planted)

    @needs_git
    def test_an_ignore_file_that_ignores_only_the_shared_file_gets_no_named_file_written(self):
        repo = os.path.join(self.tmp, 'repo')
        os.makedirs(os.path.join(repo, '.slack-tickets'))
        make_repo(repo)
        with open(os.path.join(repo, '.slack-tickets', '.gitignore'), 'w', encoding='utf-8') as out:
            out.write('state.json\n')
        git('add', '-f', '.slack-tickets/.gitignore', cwd=repo)
        commit('plant', repo)
        os.chdir(repo)
        self.assertIn('git would not ignore it', self.remember_named({'seen': {}, 'names': {}}))
        self.assertFalse(os.path.exists(os.path.join(repo, NAMED)))
        self.assertEqual(self.remember_named({'seen': {}, 'names': {}}, ''), '')
        self.assertTrue(os.path.exists(os.path.join(repo, STATE)))

    @needs_git
    def test_a_worktree_shares_the_main_checkouts_named_file(self):
        repo, tree = os.path.join(self.tmp, 'repo'), os.path.join(self.tmp, 'tree')
        os.makedirs(repo)
        make_repo(repo)
        git('worktree', 'add', '-q', tree, cwd=repo)
        os.chdir(tree)
        self.remember_named({'seen': {'1.0': '2.000002'}, 'names': {}})
        self.assertTrue(os.path.exists(os.path.join(repo, NAMED)))
        self.assertFalse(os.path.exists(os.path.join(tree, NAMED)))
        os.chdir(repo)
        self.assertEqual(self.tickets.recall('w')['seen'], {'1.0': '2.000002'})

    @needs_git
    @needs_permissions
    def test_a_main_checkout_that_cannot_be_written_leaves_the_named_file_in_the_worktree(self):
        repo, tree = os.path.join(self.tmp, 'repo'), os.path.join(self.tmp, 'tree')
        os.makedirs(repo)
        make_repo(repo)
        git('worktree', 'add', '-q', tree, cwd=repo)
        os.chmod(repo, 0o555)
        self.addCleanup(os.chmod, repo, 0o755)
        os.chdir(tree)
        out = self.remember_named({'seen': {'1.0': '2.000002'}, 'names': {}})
        self.assertIn('Remembered in this checkout only', out)
        self.assertEqual(sorted(os.listdir(os.path.join(tree, '.slack-tickets'))), ['.gitignore', 'state-w.json'])
        self.assertEqual(self.tickets.recall('w')['seen'], {'1.0': '2.000002'})


if __name__ == '__main__':
    unittest.main()
