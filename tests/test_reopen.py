"""--reopen: takes this token's check mark off a ticket, and moves every state's read bound back to the ticket when it
ends open. A token can remove only its own reaction, so its author's check mark stays."""
import contextlib
import io
import os
import shutil
import sys
import unittest
from unittest import mock

from helpers import ARABIC_INDIC_TS, CHANNEL, OTHER_CHANNEL, FakeChannel, within
from test_list_answers import ANN, BOT, CLOSED_BY_US, STRANGERS, T1, T2, T3, US, SlackTestCase, said, ticket, top
from test_state import commit, git, make_repo, needs_git, needs_links

STATE = '.slack-tickets/state.json'
NAMED = '.slack-tickets/state-w.json'
OTHER_NAMED = '.slack-tickets/state-v.json'
WITH_AUTHOR = [{'name': 'white_check_mark', 'users': [ANN, BOT], 'count': 2}]
AUTHOR_ONLY = [{'name': 'white_check_mark', 'users': [ANN], 'count': 1}]
NO_REACTION = 'reactions.remove: no_reaction'
STILL_CLOSED = "Still closed by its author's check mark: only its author can take it off, in Slack."
UNKNOWN_AUTHOR = ("Whether its author's check mark is still on it could not be checked: "
                  'tickets.py --list shows whether it is open.')
MALFORMED = "Not reopened: the argument is the ticket's timestamp, as printed by --answers (like 1700000000.000100)."
NOT_A_TICKET = 'Not reopened: that timestamp is not a ticket in this channel.'


class Flushing(io.StringIO):
    """A stdout that remembers what it held at each flush."""
    def __init__(self):
        super().__init__()
        self.flushed = []

    def flush(self):
        self.flushed.append(self.getvalue())
        super().flush()


def refuse(code):
    def fail(**payload):
        raise SystemExit(code)
    return fail


class ReopenTests(SlackTestCase):
    def reopen(self, parent, removal=None, own=US):
        self.slack.respond('conversations.replies', {'ok': True, 'messages': [parent]})
        self.slack.respond('auth.test', own)
        self.slack.respond('reactions.remove', removal or {'ok': True})
        return self.run_main('--reopen', T1)

    def test_this_apps_check_mark_is_taken_off_a_ticket_the_app_posted(self):
        result = self.reopen(ticket(T1, reactions=CLOSED_BY_US))
        self.assertIsNone(result.code)
        self.assertEqual(result.out, f'Reopened {T1}.\n')
        self.assertEqual(self.slack.methods(), ['conversations.replies', 'reactions.remove', 'auth.test'])
        self.assertEqual(self.slack.made('reactions.remove'), [{'channel': CHANNEL, 'timestamp': T1, 'name': 'white_check_mark'}])

    def test_this_apps_check_mark_is_taken_off_a_ticket_a_person_posted(self):
        result = self.reopen(ticket(T1, user=ANN, bot_id=None, reactions=CLOSED_BY_US))
        self.assertIsNone(result.code)
        self.assertEqual(result.out, f'Reopened {T1}.\n')

    def test_the_authors_check_mark_stays_and_is_said(self):
        result = self.reopen(ticket(T1, user=ANN, bot_id=None, reactions=WITH_AUTHOR))
        self.assertIsNone(result.code)
        self.assertEqual(result.out, f"Took this app's check mark off {T1}.\n{STILL_CLOSED}\n")

    def test_a_missing_check_mark_of_ours_beside_the_authors_is_said_too(self):
        result = self.reopen(ticket(T1, user=ANN, bot_id=None, reactions=AUTHOR_ONLY), refuse(NO_REACTION))
        self.assertIsNone(result.code)
        self.assertEqual(result.out, f"This app's check mark was not on {T1}.\n{STILL_CLOSED}\n")

    def test_no_check_mark_at_all_reads_as_already_open(self):
        result = self.reopen(ticket(T1), refuse(NO_REACTION))
        self.assertIsNone(result.code)
        self.assertEqual(result.out, f'Already open {T1}.\n')

    def test_someone_elses_check_mark_leaves_the_ticket_open(self):
        result = self.reopen(ticket(T1, reactions=STRANGERS), refuse(NO_REACTION))
        self.assertIsNone(result.code)
        self.assertEqual(result.out, f'Already open {T1}.\n')

    def test_another_slack_error_is_the_exit_code(self):
        result = self.reopen(ticket(T1, reactions=CLOSED_BY_US), refuse('reactions.remove: missing_scope'))
        self.assertEqual(result.code, 'reactions.remove: missing_scope')
        self.assertEqual(result.out, '')

    def test_an_unknown_identity_is_said_and_the_bound_is_still_lowered(self):
        self.write_json(STATE, {'seen': {}, 'names': {}, 'oldest_open': {CHANNEL: T2}})
        result = self.reopen(ticket(T1, reactions=CLOSED_BY_US), own=refuse('auth.test: invalid_auth'))
        self.assertIsNone(result.code)
        self.assertEqual(result.out, f"Took this app's check mark off {T1}.\n{UNKNOWN_AUTHOR}\n")
        self.assertEqual(self.state()['oldest_open'], {CHANNEL: T1})

    def test_the_bound_is_not_moved_while_the_authors_check_mark_closes_it(self):
        self.write_json(STATE, {'seen': {}, 'names': {}, 'oldest_open': {CHANNEL: T2}})
        self.reopen(ticket(T1, user=ANN, bot_id=None, reactions=WITH_AUTHOR))
        self.assertEqual(self.state()['oldest_open'], {CHANNEL: T2})

    def test_a_malformed_timestamp_is_refused_before_any_call(self):
        for ts in ('123', '1700000000', 'abc.def', '1700000000.000100x', ARABIC_INDIC_TS):
            with self.subTest(ts=ts):
                result = self.run_main('--reopen', ts)
                self.assertEqual(result.code, MALFORMED)
                self.assertEqual(self.slack.calls, [])

    def test_a_message_that_is_not_a_ticket_is_refused_without_removing_anything(self):
        parents = {
            'chatter': {'ts': T1, 'text': 'Good morning'},
            'a reply inside a thread': {'ts': T2, 'text': '*Q: Something?*'},
            'a message that only starts like one': {'ts': T1, 'text': '*Q:* anyone?'},
            'a ticket-shaped reply': ticket(T1, thread_ts=T2),
        }
        for why, parent in parents.items():
            with self.subTest(why=why):
                self.slack.calls.clear()
                self.slack.respond('conversations.replies', {'ok': True, 'messages': [parent]})
                self.assertEqual(self.run_main('--reopen', T1).code, NOT_A_TICKET)
                self.assertEqual(self.slack.methods(), ['conversations.replies'])

    def test_an_empty_answer_is_refused(self):
        self.slack.respond('conversations.replies', {'ok': True, 'messages': []})
        self.assertEqual(self.run_main('--reopen', T1).code, NOT_A_TICKET)
        self.assertEqual(self.slack.methods(), ['conversations.replies'])

    def test_a_timestamp_of_another_channel_is_refused_as_a_message_that_is_not_a_ticket(self):
        self.slack.respond('conversations.replies', refuse('conversations.replies: thread_not_found'))
        self.assertEqual(self.run_main('--reopen', T1).code, NOT_A_TICKET)
        self.assertEqual(self.slack.methods(), ['conversations.replies'])

    def test_another_error_from_slack_is_still_the_exit_code(self):
        self.slack.respond('conversations.replies', refuse('conversations.replies: not_in_channel'))
        self.assertEqual(self.run_main('--reopen', T1).code, 'conversations.replies: not_in_channel')

    def test_a_close_still_says_slacks_own_error_for_a_timestamp_of_another_channel(self):
        self.slack.respond('conversations.replies', refuse('conversations.replies: thread_not_found'))
        self.assertEqual(self.run_main('--close', T1).code, 'conversations.replies: thread_not_found')

    def test_a_reopen_needs_the_channel(self):
        del os.environ['SLACK_TICKETS_CHANNEL']
        self.assertTrue(self.run_main('--reopen', T1).code.startswith('SLACK_TICKETS_CHANNEL is not set'))
        self.assertEqual(self.slack.calls, [])

    def test_the_wrong_number_of_arguments_prints_the_usage(self):
        for argv in (('--reopen',), ('--reopen', T1, T2)):
            with self.subTest(argv=argv):
                result = self.run_main(*argv)
                self.assertEqual(result.code, self.tickets.__doc__)
                self.assertEqual((result.out, self.slack.calls), ('', []))

    def test_json_and_a_state_name_are_not_accepted_with_it(self):
        for flag in ('--json', '--state=w'):
            with self.subTest(flag=flag):
                result = self.run_main('--reopen', T1, flag)
                self.assertEqual(result.code, self.tickets.__doc__)
                self.assertEqual((result.out, self.slack.calls), ('', []))

    def test_two_of_reply_close_and_reopen_in_one_call_print_the_usage(self):
        note = self.write('note.txt', '*Reply* (Jo Tester): XLSX only.')
        for argv in (('--reopen', T1, '--close'), ('--close', T1, '--reopen'), ('--reply', T1, note, '--reopen'),
                     ('--reply', T1, note, '--close'), ('--reply', T1, note, '--close', '--post'),
                     ('--reopen', T1, note, '--reply', '--post'), ('--reopen', T1, '--reply', '--close')):
            with self.subTest(argv=argv):
                result = self.run_main(*argv)
                self.assertEqual(result.code, self.tickets.__doc__)
                self.assertEqual((result.out, self.slack.calls), ('', []))

    def test_reactions_that_are_oddly_shaped_stop_the_run_before_anything_is_removed(self):
        marked = [{'name': 'white_check_mark', 'users': [BOT]}]
        for why, found in {'a number': {'reactions': 5}, 'a string': {'reactions': 'x'}, 'a dict': {'reactions': {'a': 1}},
                           'a list of numbers': {'reactions': [5]},
                           'users that are a number': {'reactions': [{'name': 'white_check_mark', 'users': 5}]},
                           'a user that is a list': {'reactions': [{'name': 'white_check_mark', 'users': [['U1']]}]},
                           'an author that is a list': {'reactions': marked, 'user': [ANN], 'bot_id': None}}.items():
            with self.subTest(why=why):
                self.slack.calls.clear()
                result = self.reopen(ticket(T1, **found))
                self.assertTrue(str(result.code).startswith('Not reopened: '), result.code)
                self.assertEqual((result.out, self.slack.methods()), ('', ['conversations.replies']))

    def test_what_happened_to_the_check_mark_is_printed_and_flushed_before_a_state_is_touched(self):
        seen = []
        for own, lines in ((US, f'Reopened {T1}.\n'),
                           (refuse('auth.test: invalid_auth'), f"Took this app's check mark off {T1}.\n{UNKNOWN_AUTHOR}\n")):
            with self.subTest(lines=lines):
                out = Flushing()
                seen.clear()
                self.patch(self.tickets, 'lower_bounds', lambda channel, ts: seen.append((out.getvalue(), list(out.flushed))) or ([], 0))
                self.slack.respond('conversations.replies', {'ok': True, 'messages': [ticket(T1, reactions=CLOSED_BY_US)]})
                self.slack.respond('auth.test', own)
                self.slack.respond('reactions.remove', {'ok': True})
                sys.argv = ['tickets.py', '--reopen', T1]
                with contextlib.redirect_stdout(out):
                    self.tickets.main()
                self.assertEqual(seen, [(lines, [lines])])

    def test_a_reading_command_given_with_it_removes_nothing(self):
        self.history()
        self.slack.respond('auth.test', US)
        self.slack.respond('conversations.replies', {'ok': True, 'messages': [said(T1, ANN, 'Hello')]})
        self.slack.respond('users.info', {'ok': True, 'user': {}})
        self.run_main('--talk', '--reopen', T1)
        self.run_main('--thread', T1, '--reopen')
        self.assertNotIn('reactions.remove', self.slack.methods())
        self.assertIn('conversations.history', self.slack.methods())
        self.assertIn('conversations.replies', self.slack.methods())


class BoundFixture(SlackTestCase):
    """A channel whose messages the fake Slack changes when a check mark is taken off."""

    def setUp(self):
        super().setUp()
        self.now = float(T3) + 30 * 86400
        self.patch(self.tickets.time, 'time', lambda: self.now)
        self.messages = []
        self.slack.respond('conversations.history', FakeChannel(self.messages))
        self.slack.respond('auth.test', US)
        self.slack.respond('conversations.replies', lambda ts, **payload: {'ok': True, 'messages': [
            next(m for m in self.messages if m['ts'] == ts)]})
        self.slack.respond('reactions.remove', self.remove)

    def remove(self, channel, timestamp, name):
        message = next(m for m in self.messages if m['ts'] == timestamp)
        found = [r for r in message.get('reactions', []) if r['name'] == name and BOT in r['users']]
        if not found:
            raise SystemExit(NO_REACTION)
        message['reactions'] = [dict(r, users=[u for u in r['users'] if u != BOT]) for r in message['reactions']]
        message['reactions'] = [r for r in message['reactions'] if r['users']]
        return {'ok': True}

    def at(self, days_ago):
        return f'{int(self.now) - days_ago * 86400}.000100'

    def fill(self, *messages):
        self.messages[:] = messages

    def remember_bound(self, bound, path=STATE, channel=CHANNEL):
        self.write_json(path, {'seen': {}, 'names': {}, 'oldest_open': {channel: bound}})

    def bound(self, path=STATE):
        return self.read_json(path)['oldest_open']

    def old_ticket(self):
        old = self.at(20)
        self.fill(ticket(old, top('Old one?'), reactions=CLOSED_BY_US), ticket(self.at(2), top('Still open?')))
        return old


class ReopenBoundTests(BoundFixture):
    def test_a_reopened_ticket_older_than_the_bound_is_listed_at_once(self):
        old = self.old_ticket()
        self.remember_bound(self.at(2))
        self.assertNotIn('Old one?', self.run_main('--list').out)
        self.assertEqual(self.run_main('--reopen', old).out, f'Reopened {old}.\n')
        self.assertEqual(self.bound(), {CHANNEL: old})
        self.assertIn('Old one?', self.run_main('--list').out)

    def test_every_named_state_is_moved_back_with_the_shared_one(self):
        old = self.old_ticket()
        for path in (STATE, NAMED, OTHER_NAMED):
            self.remember_bound(self.at(2), path)
        self.run_main('--reopen', old)
        for path in (STATE, NAMED, OTHER_NAMED):
            self.assertEqual(self.bound(path), {CHANNEL: old})
        os.environ['SLACK_TICKETS_STATE'] = 'w'
        self.assertIn('Old one?', self.run_main('--list').out)

    def test_a_bound_is_never_moved_forward(self):
        old = self.old_ticket()
        self.remember_bound(self.at(30))
        self.remember_bound('', NAMED)
        self.remember_bound('not a time', OTHER_NAMED)
        self.write_json('.slack-tickets/state-x.json', {'seen': {}, 'names': {}})
        self.run_main('--reopen', old)
        self.assertEqual(self.read_json('.slack-tickets/state-x.json'), {'seen': {}, 'names': {}})
        self.assertEqual(self.bound(), {CHANNEL: self.at(30)})
        self.assertEqual(self.bound(NAMED), {CHANNEL: ''})
        self.assertEqual(self.bound(OTHER_NAMED), {CHANNEL: 'not a time'})

    def test_the_bound_of_another_channel_is_left_alone(self):
        old = self.old_ticket()
        self.remember_bound(self.at(2), STATE, 'C1111111111')
        self.assertEqual(self.run_main('--reopen', old).out, f'Reopened {old}.\n')
        self.assertEqual(self.bound(), {'C1111111111': self.at(2)})

    def test_a_reopened_ticket_that_was_already_open_still_moves_the_bound_back(self):
        old = self.at(20)
        self.fill(ticket(old, top('Old one?')))
        self.remember_bound(self.at(2))
        self.assertEqual(self.run_main('--reopen', old).out, f'Already open {old}.\n')
        self.assertEqual(self.bound(), {CHANNEL: old})

    def test_names_that_are_not_state_names_are_ignored(self):
        old = self.old_ticket()
        for name in ('state-..json', 'state-.json', 'state-a_b.json', 'state-x.txt'):
            self.remember_bound(self.at(2), f'.slack-tickets/{name}')
        self.run_main('--reopen', old)
        for name in ('state-..json', 'state-.json', 'state-a_b.json', 'state-x.txt'):
            self.assertEqual(self.bound(f'.slack-tickets/{name}'), {CHANNEL: self.at(2)})

    def test_a_linked_state_file_is_not_written_through(self):
        old = self.old_ticket()
        other = self.write_json('elsewhere.json', {'seen': {}, 'names': {}, 'oldest_open': {CHANNEL: self.at(2)}})
        os.makedirs('.slack-tickets')
        try:
            os.symlink(other, '.slack-tickets/state-x.json')
        except (OSError, NotImplementedError):
            self.skipTest('symlinks are not available here')
        self.assertEqual(self.run_main('--reopen', old).out, f'Reopened {old}.\n')
        self.assertEqual(self.read_json('elsewhere.json')['oldest_open'], {CHANNEL: self.at(2)})

    def test_a_linked_state_folder_is_not_written_into(self):
        old = self.old_ticket()
        self.remember_bound(self.at(2), 'elsewhere/state.json')
        self.remember_bound(self.at(2), 'elsewhere/state-w.json')
        try:
            os.symlink(os.path.join(self.tmp, 'elsewhere'), '.slack-tickets', target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks are not available here')
        self.assertEqual(self.run_main('--reopen', old).out, f'Reopened {old}.\n')
        for name in ('state.json', 'state-w.json'):
            self.assertEqual(self.bound(f'elsewhere/{name}'), {CHANNEL: self.at(2)})

    def test_a_state_that_cannot_be_written_is_named(self):
        old = self.old_ticket()
        self.remember_bound(self.at(2))
        self.remember_bound(self.at(2), NAMED)
        self.patch(self.tickets, 'write_state', side_effect=OSError(0, 'read-only'))
        result = self.run_main('--reopen', old)
        self.assertIsNone(result.code)
        self.assertEqual(result.out, f'Reopened {old}.\nThe read bound could not be moved back for: shared, w. '
                                     'There the ticket may stay off the list until tickets.py --answers --all runs.\n')

    def test_only_the_first_fifty_named_states_are_moved(self):
        old = self.old_ticket()
        names = [f's{number:02d}' for number in range(53)]
        self.patch(self.tickets, 'state_paths', lambda: [os.path.join(self.tmp, STATE)])  # a hundred git calls take a minute
        self.patch(self.tickets, 'tracked', return_value=False)
        self.patch(self.tickets, 'git_exit', return_value=0)
        for name in names:
            self.remember_bound(self.at(2), f'.slack-tickets/state-{name}.json')
        result = self.run_main('--reopen', old)
        self.assertEqual(result.out, f'Reopened {old}.\nThe read bound was not moved back for 3 more named states: s50, s51, s52.\n')
        for name in names[:50]:
            self.assertEqual(self.bound(f'.slack-tickets/state-{name}.json'), {CHANNEL: old})
        for name in names[50:]:
            self.assertEqual(self.bound(f'.slack-tickets/state-{name}.json'), {CHANNEL: self.at(2)})

    def test_a_reopen_changes_one_value_of_a_state_and_no_other(self):
        old = self.old_ticket()
        planted = {'seen': {T1: '99999999999.000100', T2: T3}, 'names': {'U1': 'Ann'}, 'unknown': [1, 2],
                   'oldest_open': {CHANNEL: self.at(2), OTHER_CHANNEL: 'abc'}}
        for path in (STATE, NAMED):
            self.write_json(path, planted)
        self.run_main('--reopen', old)
        for path in (STATE, NAMED):
            self.assertEqual(self.read_json(path), dict(planted, oldest_open={CHANNEL: old, OTHER_CHANNEL: 'abc'}))

    def test_the_bound_of_another_channel_stays_as_it_was_when_this_ones_moves(self):
        old = self.old_ticket()
        self.write_json(STATE, {'seen': {}, 'names': {}, 'oldest_open': {CHANNEL: self.at(2), OTHER_CHANNEL: self.at(5)}})
        self.run_main('--reopen', old)
        self.assertEqual(self.bound(), {CHANNEL: old, OTHER_CHANNEL: self.at(5)})

    @contextlib.contextmanager
    def another_command_saves(self, path, content):
        """Another command saves content in the file at path when the first write's last check, the ignore check, runs."""
        real, done = self.tickets.git_exit, []

        def git_exit(folder, *args):
            found = real(folder, *args)
            if 'check-ignore' in args and not done:
                done.append(True)
                self.write(path, content) if isinstance(content, str) else self.write_json(path, content)
            return found
        with mock.patch.object(self.tickets, 'git_exit', git_exit):
            yield

    def test_what_a_check_saved_while_a_reopen_ran_is_kept(self):
        old = self.old_ticket()
        for path in (STATE, NAMED):
            with self.subTest(path=path):
                self.fill(ticket(old, top('Old one?'), reactions=CLOSED_BY_US), ticket(self.at(2), top('Still open?')))
                self.remember_bound(self.at(2), path)
                saved = {'seen': {T1: T2}, 'names': {'U1': 'Ann'}, 'hinted': {T1: T3}, 'waiting': {T2: T3},
                         'oldest_open': {CHANNEL: self.at(2)}}
                with self.another_command_saves(path, saved):
                    self.assertEqual(self.run_main('--reopen', old).out, f'Reopened {old}.\n')
                self.assertEqual(self.read_json(path), dict(saved, oldest_open={CHANNEL: old}))

    def test_a_bound_another_command_moved_further_back_meanwhile_is_not_raised(self):
        old = self.old_ticket()
        self.remember_bound(self.at(2))
        with self.another_command_saves(STATE, {'seen': {}, 'names': {}, 'oldest_open': {CHANNEL: self.at(30)}}):
            self.run_main('--reopen', old)
        self.assertEqual(self.bound(), {CHANNEL: self.at(30)})

    def test_a_state_that_cannot_be_read_at_the_write_is_named_and_left_alone(self):
        old = self.old_ticket()
        self.remember_bound(self.at(2))
        with self.another_command_saves(STATE, '{not json'):
            result = self.run_main('--reopen', old)
        self.assertEqual(result.out, f'Reopened {old}.\nThe read bound could not be moved back for: shared. '
                                     'There the ticket may stay off the list until tickets.py --answers --all runs.\n')
        with open(STATE, encoding='utf-8') as source:
            self.assertEqual(source.read(), '{not json')


class HostileStateTests(BoundFixture):
    """A state file is untrusted. Whatever one holds, --reopen has said what it did to the check mark, leaves the file as
    it found it when it cannot move its bound, names the state and goes on to the next."""
    NOT_MOVED = ('The read bound could not be moved back for: {}. There the ticket may stay off the list until '
                 'tickets.py --answers --all runs.\n')

    def planted(self, name, **content):
        return self.write_json(f'.slack-tickets/state-{name}.json', dict({'seen': {}, 'names': {}}, **content))

    def two_states(self):
        """The old ticket, and the shared state and one called bbb, both ready to be moved."""
        old = self.old_ticket()
        self.remember_bound(self.at(2))
        self.remember_bound(self.at(2), '.slack-tickets/state-bbb.json')
        return old

    def assert_moved(self, old):
        for path in (STATE, '.slack-tickets/state-bbb.json'):
            self.assertEqual(self.bound(path), {CHANNEL: old})

    def test_a_state_nested_too_deep_to_write_is_left_alone_and_named_and_the_next_one_is_moved(self):
        old = self.two_states()
        deep = '{"junk": ' + '[' * 5000 + ']' * 5000 + ', "oldest_open": {"' + CHANNEL + '": "' + self.at(2) + '"}}'
        path = self.write('.slack-tickets/state-aaa.json', deep)
        result = self.run_main('--reopen', old)
        self.assertIsNone(result.code)
        self.assertEqual(result.out, f'Reopened {old}.\n' + self.NOT_MOVED.format('aaa'))
        with open(path, encoding='utf-8') as source:
            self.assertEqual(source.read(), deep)
        self.assert_moved(old)

    def test_a_state_over_one_megabyte_is_left_alone_and_named(self):
        old = self.two_states()
        path = self.planted('aaa', names={'U1': 'x' * 2_000_000}, oldest_open={CHANNEL: self.at(2)})
        with open(path, encoding='utf-8') as source:
            before = source.read()
        result = self.run_main('--reopen', old)
        self.assertEqual(result.out, f'Reopened {old}.\n' + self.NOT_MOVED.format('aaa'))
        with open(path, encoding='utf-8') as source:
            self.assertEqual(source.read(), before)
        self.assert_moved(old)

    def test_states_that_are_not_objects_or_not_json_are_named_and_the_rest_moved(self):
        old = self.two_states()
        self.write('.slack-tickets/state-aaa.json', '[1, 2]')
        self.write('.slack-tickets/state-aab.json', '{not json')
        self.write('.slack-tickets/state-aac.json', '{"oldest_open": []}')
        result = self.run_main('--reopen', old)
        self.assertEqual(result.out, f'Reopened {old}.\n' + self.NOT_MOVED.format('aaa, aab'))
        self.assert_moved(old)

    def test_a_named_pipe_among_the_states_is_never_waited_for(self):
        if not hasattr(os, 'mkfifo'):
            self.skipTest('named pipes are not available here')
        old = self.two_states()
        os.mkfifo('.slack-tickets/state-aaa.json')
        with within(15):
            result = self.run_main('--reopen', old)
        self.assertEqual(result.out, f'Reopened {old}.\n')
        self.assert_moved(old)

    def test_a_named_pipe_in_the_place_of_the_shared_state_is_never_waited_for(self):
        if not hasattr(os, 'mkfifo'):
            self.skipTest('named pipes are not available here')
        old = self.old_ticket()
        self.remember_bound(self.at(2), '.slack-tickets/state-bbb.json')
        os.mkfifo(STATE)
        with within(15):
            result = self.run_main('--reopen', old)
        self.assertEqual(result.out, f'Reopened {old}.\n' + self.NOT_MOVED.format('shared'))
        self.assertEqual(self.bound('.slack-tickets/state-bbb.json'), {CHANNEL: old})

    def test_a_state_that_cannot_be_written_does_not_stop_the_next(self):
        old = self.two_states()
        real = self.tickets.write_state

        def write_state(path, state):
            if path.endswith('state.json'):
                raise PermissionError(13, 'read-only')
            return real(path, state)
        self.patch(self.tickets, 'write_state', write_state)
        result = self.run_main('--reopen', old)
        self.assertEqual(result.out, f'Reopened {old}.\n' + self.NOT_MOVED.format('shared'))
        self.assertEqual(self.bound('.slack-tickets/state-bbb.json'), {CHANNEL: old})

    def test_a_state_that_cannot_be_serialised_is_named_and_the_next_one_is_moved(self):
        old = self.two_states()
        real = self.tickets.lowered

        def lowered(path, channel, ts):
            found = real(path, channel, ts)
            if path.endswith('state.json'):
                found['junk'] = {1, 2}
            return found
        self.patch(self.tickets, 'lowered', lowered)
        with open(STATE, encoding='utf-8') as source:
            before = source.read()
        result = self.run_main('--reopen', old)
        self.assertEqual(result.out, f'Reopened {old}.\n' + self.NOT_MOVED.format('shared'))
        with open(STATE, encoding='utf-8') as source:
            self.assertEqual(source.read(), before)
        self.assertEqual(self.bound('.slack-tickets/state-bbb.json'), {CHANNEL: old})


@needs_git
class StatePlacesTests(BoundFixture):
    """A state may be kept in the main checkout and in a worktree's own folder. Every place that holds a later bound
    is moved back, so the ticket stays listed when one of them is lost."""

    def setUp(self):
        super().setUp()
        self.repo, self.tree = os.path.join(self.tmp, 'repo'), os.path.join(self.tmp, 'tree')
        os.makedirs(self.repo)
        make_repo(self.repo)
        git('worktree', 'add', '-q', self.tree, cwd=self.repo)
        os.chdir(self.tree)

    def place(self, folder, name, bound):
        return self.write_json(os.path.join(folder, '.slack-tickets', name),
                               {'seen': {}, 'names': {}, 'oldest_open': {CHANNEL: bound}})

    def held(self, folder, name):
        return self.read_json(os.path.join(folder, '.slack-tickets', name))['oldest_open']

    def test_the_shared_state_and_a_named_one_are_moved_in_both_places(self):
        old = self.old_ticket()
        for folder in (self.repo, self.tree):
            for name in ('state.json', 'state-w.json'):
                self.place(folder, name, self.at(2))
        self.assertEqual(self.run_main('--reopen', old).out, f'Reopened {old}.\n')
        for folder in (self.repo, self.tree):
            for name in ('state.json', 'state-w.json'):
                self.assertEqual(self.held(folder, name), {CHANNEL: old})

    def test_a_place_without_a_later_bound_is_left_alone(self):
        old = self.old_ticket()
        self.place(self.repo, 'state.json', self.at(2))
        self.place(self.tree, 'state.json', self.at(30))
        self.assertEqual(self.run_main('--reopen', old).out, f'Reopened {old}.\n')
        self.assertEqual(self.held(self.repo, 'state.json'), {CHANNEL: old})
        self.assertEqual(self.held(self.tree, 'state.json'), {CHANNEL: self.at(30)})
        self.assertFalse(os.path.exists(os.path.join(self.tree, '.slack-tickets', 'state-w.json')))

    # A sandbox may not write to the main checkout: the worktree's own copy then takes the lowered bound, and the merged
    # read picks it since the earlier bound wins.
    WORDS = 'The read bound was moved back in this checkout only for: {}.\n'

    def main_unwritable(self):
        real, main = self.tickets.write_state, os.path.realpath(self.repo) + os.sep

        def write_state(path, state):
            if os.path.realpath(path).startswith(main):
                raise PermissionError(13, 'read-only')
            return real(path, state)
        self.patch(self.tickets, 'write_state', write_state)

    def nothing_writable(self):
        self.patch(self.tickets, 'write_state', side_effect=PermissionError(13, 'read-only'))

    def own(self, name):
        return os.path.join(self.tree, '.slack-tickets', name)

    def test_a_copy_is_made_in_this_checkout_when_the_shared_state_cannot_be_written(self):
        old = self.old_ticket()
        self.place(self.repo, 'state.json', self.at(2))
        self.main_unwritable()
        self.assertNotIn('Old one?', self.run_main('--list').out)
        self.assertEqual(self.run_main('--reopen', old).out, f'Reopened {old}.\n' + self.WORDS.format('shared'))
        self.assertEqual(self.held(self.repo, 'state.json'), {CHANNEL: self.at(2)})
        self.assertEqual(self.read_json(self.own('state.json')), {'oldest_open': {CHANNEL: old}})
        self.assertIn('Old one?', self.run_main('--list').out)

    def test_a_named_state_and_the_shared_one_are_each_given_a_copy(self):
        old = self.old_ticket()
        for name in ('state.json', 'state-w.json'):
            self.place(self.repo, name, self.at(2))
        self.main_unwritable()
        self.assertEqual(self.run_main('--reopen', old).out, f'Reopened {old}.\n' + self.WORDS.format('shared, w'))
        for name in ('state.json', 'state-w.json'):
            self.assertEqual(self.held(self.tree, name), {CHANNEL: old})
        os.environ['SLACK_TICKETS_STATE'] = 'w'
        self.assertIn('Old one?', self.run_main('--list').out)

    def test_a_copy_that_holds_a_later_bound_is_lowered_and_nothing_else_in_it_changes(self):
        old = self.old_ticket()
        self.place(self.repo, 'state.json', self.at(2))
        planted = {'seen': {T1: T2}, 'names': {'U1': 'Ann'}, 'oldest_open': {CHANNEL: self.at(5), OTHER_CHANNEL: self.at(3)}}
        self.write_json(os.path.join(self.tree, '.slack-tickets', 'state.json'), planted)
        self.main_unwritable()
        self.assertEqual(self.run_main('--reopen', old).out, f'Reopened {old}.\n' + self.WORDS.format('shared'))
        self.assertEqual(self.read_json(self.own('state.json')), dict(planted, oldest_open={CHANNEL: old, OTHER_CHANNEL: self.at(3)}))

    def test_a_copy_that_holds_no_bound_for_the_channel_is_given_one(self):
        old = self.old_ticket()
        self.place(self.repo, 'state.json', self.at(2))
        self.write_json(os.path.join(self.tree, '.slack-tickets', 'state.json'), {'seen': {}, 'names': {}, 'oldest_open': {OTHER_CHANNEL: self.at(3)}})
        self.main_unwritable()
        self.assertEqual(self.run_main('--reopen', old).out, f'Reopened {old}.\n' + self.WORDS.format('shared'))
        self.assertEqual(self.held(self.tree, 'state.json'), {CHANNEL: old, OTHER_CHANNEL: self.at(3)})

    def test_a_copy_that_already_holds_an_earlier_bound_is_left_alone_and_nothing_is_said(self):
        old = self.old_ticket()
        self.place(self.repo, 'state.json', self.at(2))
        self.place(self.tree, 'state.json', self.at(30))
        self.main_unwritable()
        self.assertEqual(self.run_main('--reopen', old).out, f'Reopened {old}.\n')
        self.assertEqual(self.held(self.tree, 'state.json'), {CHANNEL: self.at(30)})

    def test_a_state_is_named_when_neither_place_can_be_written(self):
        old = self.old_ticket()
        self.place(self.repo, 'state.json', self.at(2))
        self.nothing_writable()
        self.assertEqual(self.run_main('--reopen', old).out, f'Reopened {old}.\nThe read bound could not be moved back for: shared. '
                                                              'There the ticket may stay off the list until tickets.py --answers --all runs.\n')
        self.assertFalse(os.path.exists(self.own('state.json')))

    def test_a_state_is_named_when_the_copy_cannot_be_written_either(self):
        old = self.old_ticket()
        self.place(self.repo, 'state.json', self.at(2))
        self.place(self.repo, 'state-w.json', self.at(2))
        os.makedirs(self.own('state-w.json'))
        self.main_unwritable()
        self.assertEqual(self.run_main('--reopen', old).out,
                         f'Reopened {old}.\n' + self.WORDS.format('shared') + 'The read bound could not be moved back for: w. '
                         'There the ticket may stay off the list until tickets.py --answers --all runs.\n')

    def test_a_writable_shared_state_gets_no_copy_in_this_checkout(self):
        old = self.old_ticket()
        for name in ('state.json', 'state-w.json'):
            self.place(self.repo, name, self.at(2))
        self.assertEqual(self.run_main('--reopen', old).out, f'Reopened {old}.\n')
        self.assertFalse(os.path.exists(os.path.join(self.tree, '.slack-tickets')))
        self.assertEqual(self.held(self.repo, 'state.json'), {CHANNEL: old})

    def test_a_shared_state_lowered_and_a_copy_that_cannot_be_is_not_said_to_be_here_only(self):
        old = self.old_ticket()
        self.place(self.repo, 'state.json', self.at(2))
        self.place(self.tree, 'state.json', self.at(2))
        real = self.tickets.write_state

        def write_state(path, state):
            if os.path.realpath(path).startswith(os.path.realpath(self.tree) + os.sep):
                raise PermissionError(13, 'read-only')
            return real(path, state)
        self.patch(self.tickets, 'write_state', write_state)
        self.assertEqual(self.run_main('--reopen', old).out, f'Reopened {old}.\n')
        self.assertEqual(self.held(self.repo, 'state.json'), {CHANNEL: old})


class StateNamesTests(BoundFixture):
    """Which named states --reopen looks at, and what it says about the ones it does not."""
    LEFT = 'The read bound was not moved back for {}\n'

    def states(self, names, folder=''):
        for name in names:
            self.remember_bound(self.at(2), os.path.join(folder, '.slack-tickets', f'state-{name}.json'))

    def reopen_with_a_cap_of(self, cap):
        old = self.old_ticket()
        self.patch(self.tickets, 'NAMED_STATES', cap)
        return old, self.run_main('--reopen', old).out

    def test_the_line_names_up_to_five_of_the_states_it_left_and_counts_the_rest(self):
        for names, line in (('n1 n2 n3', '3 more named states: n1, n2, n3.'), ('n1', '1 more named state: n1.'),
                            ('n1 n2 n3 n4 n5', '5 more named states: n1, n2, n3, n4, n5.'),
                            ('n1 n2 n3 n4 n5 n6', '6 more named states: n1, n2, n3, n4, n5 (and 1 more).'),
                            ('n1 n2 n3 n4 n5 n6 n7 n8', '8 more named states: n1, n2, n3, n4, n5 (and 3 more).')):
            with self.subTest(names=names):
                shutil.rmtree('.slack-tickets', ignore_errors=True)
                self.states(['n0'] + names.split())
                old, out = self.reopen_with_a_cap_of(1)
                self.assertEqual(out, f'Reopened {old}.\n' + self.LEFT.format(line))
                self.assertEqual(self.bound('.slack-tickets/state-n0.json'), {CHANNEL: old})

    def test_states_that_are_tracked_linked_or_not_files_use_up_none_of_the_cap(self):
        repo = os.path.join(self.tmp, 'repo')
        os.makedirs(repo)
        make_repo(repo)
        os.chdir(repo)
        tracked = ['a00', 'a01']
        self.states(tracked, repo)
        git('add', '-f', '.slack-tickets/state-a00.json', '.slack-tickets/state-a01.json', cwd=repo)
        commit('plant', repo)
        os.makedirs('.slack-tickets/state-a02.json')
        if hasattr(os, 'mkfifo'):
            os.mkfifo('.slack-tickets/state-a03.json')
        if hasattr(os, 'symlink'):
            os.symlink(os.path.join(repo, '.slack-tickets', 'state-a00.json'), '.slack-tickets/state-a04.json')
        self.states(['b00', 'b01'], repo)
        old, out = self.reopen_with_a_cap_of(2)
        self.assertEqual(out, f'Reopened {old}.\n')
        for name in ('b00', 'b01'):
            self.assertEqual(self.bound(os.path.join(repo, '.slack-tickets', f'state-{name}.json')), {CHANNEL: old})
        for name in tracked:
            self.assertEqual(self.bound(os.path.join(repo, '.slack-tickets', f'state-{name}.json')), {CHANNEL: self.at(2)})

    def test_the_cap_still_holds_for_the_states_that_are_written(self):
        self.states(['a00', 'a01', 'a02'])
        old, out = self.reopen_with_a_cap_of(2)
        self.assertEqual(out, f'Reopened {old}.\n' + self.LEFT.format('1 more named state: a02.'))

    def test_a_file_in_other_letter_case_is_the_state_of_the_name_a_caller_gives_it(self):
        old = self.old_ticket()
        self.remember_bound(self.at(2), '.slack-tickets/state-Watcher.json')
        blind = os.path.exists('.slack-tickets/state-watcher.json')
        self.run_main('--reopen', old)
        self.assertEqual(self.bound('.slack-tickets/state-Watcher.json'), {CHANNEL: old if blind else self.at(2)})

    def test_one_name_is_looked_at_once(self):
        self.states(['w'])
        self.write('.slack-tickets/state-W.json', '{}')
        if len(os.listdir('.slack-tickets')) == 1:
            self.skipTest('this file system does not tell letter cases apart')
        self.assertEqual(self.tickets.state_names(), ['w'])


class CheckAndReopenTests(BoundFixture):
    """A reading command that began before --reopen and saves after it must not undo what --reopen did."""

    def during(self, name, old, *argv):
        """Runs argv; a reopen of old runs after the function called name has built its answer and before it saves."""
        real = getattr(self.tickets, name)

        def then_a_reopen(found):
            made = real(found)
            self.assertEqual(self.run_main('--reopen', old).out, f'Reopened {old}.\n')
            return made
        with mock.patch.object(self.tickets, name, then_a_reopen):
            result = self.run_main(*argv)
        self.assertIsNone(result.code)

    def test_a_check_keeps_the_bound_a_reopen_moved_back_meanwhile(self):
        for name, argv in (('answers_prose', ('--answers',)), ('answers_json', ('--answers', '--json')),
                           ('answers_prose', ('--answers', '--peek')), ('answers_prose', ('--answers', '--all')),
                           ('talk_prose', ('--talk',)), ('talk_json', ('--talk', '--json')), ('talk_prose', ('--talk', '--peek'))):
            for state, path in (((), STATE), (('--state=w',), NAMED)):
                with self.subTest(argv=argv + state):
                    old = self.old_ticket()
                    self.remember_bound(self.at(2), path)
                    self.during(name, old, *argv, *state)
                    self.assertEqual(self.bound(path), {CHANNEL: old})

    def test_the_ticket_is_listed_again_after_such_a_check(self):
        old = self.old_ticket()
        self.remember_bound(self.at(2))
        self.during('answers_prose', old, '--answers')
        self.assertIn('Old one?', self.run_main('--list').out)

    def test_a_check_that_ran_after_a_reopen_moves_the_bound_on_as_before(self):
        old = self.old_ticket()
        self.remember_bound(old)
        self.assertIsNone(self.run_main('--answers').code)
        self.assertEqual(self.bound(), {CHANNEL: self.at(2)})


if __name__ == '__main__':
    unittest.main()
