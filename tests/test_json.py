"""--json: one versioned JSON document for tools, built from the records the plain output is printed from.

SCHEMA is the contract: every field and its type. Adding a field within version 1 means adding it here, and a reader
that ignores fields it does not know keeps working. Removing, renaming or retyping a field means version 2, and a test
of version 1 changing with it is the warning that a tool will break."""
import contextlib
import io
import json
import re
import os
import subprocess
import sys
import unittest
from unittest import mock

from helpers import CHANNEL, ROOT, SCRIPT, run_cli, tickets
from test_conversation import (ASK, EVE, HIDDEN, KIM, OLD, OTHER_APP, OWN, STATE, THEIRS, ConversationTestCase, at,
                               ours)
from test_list_answers import ANN, APP, BEN, BOT, CLOSED_BY_US, STRANGERS, T1, T2, T3, said, ticket, top

NULL = type(None)
S, I, B, OS, OB = str, int, bool, (str, NULL), (bool, NULL)
POSTER = {'user_id': OS, 'bot_id': OS, 'name': OS, 'app': B, 'this_app': OB}
TO = {'user_id': S, 'name': OS}
TICKET = {'ts': OS, 'permalink': OS, 'closed': B, 'question': S, 'urgency': OS, 'asked_by': OS, 'posted_by': POSTER,
          'reply_count': I, 'latest_reply': OS, 'others_replied': B, 'news': B, 'to': [TO]}
MESSAGE = {'ts': OS, 'user_id': OS, 'bot_id': OS, 'name': OS, 'this_app': OB, 'text': S, 'files': [S], 'files_not_listed': I}
SIDED = dict(MESSAGE, side=S, through_app=B)
HEAD = {'version': I, 'command': S, 'channel': S}
SCHEMA = {
    'list': dict(HEAD, state=OS, read_from=OS, open=I, tickets=[TICKET], lookalikes=I, conversation=I),
    'answers': dict(HEAD, state=OS, all=B, peek=B, read_from=OS, open=I,
                    tickets=[dict(TICKET, route=OS, replies=[MESSAGE], hints=[MESSAGE])], lookalikes=I),
    'talk': dict(HEAD, state=OS, all=B, peek=B, threads=[{'ts': OS, 'permalink': OS, 'last_word': S, 'reply_count': I,
                 'may_answer_ticket': OS, 'first': SIDED, 'replies': [SIDED], 'earlier_not_shown': I, 'new_not_shown': I,
                 'long_thread': B, 'new_read': I}], older_not_shown=I, not_read_yet=I, last_word_outside_or_unknown=I,
                 still_waiting=I, left_window=I, left_window_ts=[S]),
    'thread': dict(HEAD, ts=S, permalink=OS, is_ticket=B, route=OS, to=[TO], reply_count=I, messages=[SIDED], earlier_not_shown=I,
                   long_thread=B),
    'error': {'version': I, 'command': S, 'error': S},
}
SIDES = {'this app', 'inside', 'outside', 'unknown'}
WORKSPACE = 'https://acme.slack.com/'
LINK = 'https://acme.slack.com/archives/C0000000000/p{}'
FOR_TOP = top().replace('Jo Tester', 'Jo Tester \u00b7 *For:* <@U0000000003>')


def r(number):
    return f'{1700000000 + 100 * number}.000100'


def stamp(thread, reply=0):
    return f'{1700003000 + 1000 * thread + 10 * reply}.000100'


class Refuses:
    def write(self, text):
        raise OSError('closed')


class JsonTestCase(ConversationTestCase):
    def document(self, *argv, code=None):
        """The one line a --json run prints, parsed after its shape was checked."""
        result = self.run_main(*argv)
        self.assertEqual(result.code, code)
        self.assertEqual(result.out.count('\n'), 1, result.out)
        self.assertTrue(result.out.endswith('}\n'), result.out)
        self.assertTrue(result.out.isascii())
        self.assertTrue(result.out.startswith('{"version": 1, "command": "'), result.out)
        doc = json.loads(result.out)
        self.assert_clean(doc)
        return doc

    def assert_clean(self, value):
        if isinstance(value, str):
            self.assertEqual(self.tickets.clean(value), value)
        elif isinstance(value, list):
            for item in value:
                self.assert_clean(item)
        elif isinstance(value, dict):
            for key, item in value.items():
                self.assert_clean(key)
                self.assert_clean(item)

    def check(self, value, schema, where, filled):
        if isinstance(schema, dict):
            self.assertIsInstance(value, dict, where)
            self.assertEqual(sorted(value), sorted(schema), where)
            for key, part in schema.items():
                self.check(value[key], part, f'{where}.{key}', filled)
        elif isinstance(schema, list):
            self.assertIsInstance(value, list, where)
            if value:
                filled.add(where)
            for item in value:
                self.check(item, schema[0], f'{where}[]', filled)
        else:
            self.assertIn(type(value), schema if isinstance(schema, tuple) else (schema,), f'{where} is {type(value).__name__}')

    def matches(self, doc, command, *must_fill):
        filled = set()
        self.check(doc, SCHEMA[command], 'doc', filled)
        self.assertLessEqual(set(must_fill), filled)

    def fill_channel(self):
        """An app ticket with replies (one with files), a closed one, one a person posted with a message after it, a
        look-alike and chat."""
        self.add(ticket(T1), {'ts': r(1), 'user': BOT, 'text': '*Details*\nWhat led to this.'},
                 said(r(2), ANN, 'Yes, <@U0000000003> agrees. See <https://example.com/a|the doc>.'),
                 dict(said(r(3), BEN, 'Line one\nLine two'), files=[{'name': 'plan.pdf'}, {'id': 'F2'}]))
        self.add(ticket(T2, top('Is the old one closed?', 'Kim'), reactions=CLOSED_BY_US))
        self.add(ticket(T3, top('Posted by a person?'), user=ANN, bot_id=None))
        self.add(said(r(25), BEN, 'Yes, fine.'))
        self.add(said(r(26), ANN, '*Q:* who has the slides?'))

    def answers_doc(self, *flags, **extra):
        return self.document('--answers', *flags, '--json', **extra)

    def stranger_marks_a_ticket(self):
        self.reset()
        self.add(ticket(T1, reactions=STRANGERS))
        self.slack.respond('auth.test', dict(OWN, url=WORKSPACE))


class ListJsonTests(JsonTestCase):
    def test_list_matches_the_schema(self):
        self.fill_channel()
        doc = self.document('--list', '--json')
        self.matches(doc, 'list', 'doc.tickets')
        self.assertEqual((doc['command'], doc['channel'], doc['state'], doc['open']), ('list', CHANNEL, None, 2))

    def test_the_version_comes_first_and_is_a_number(self):
        self.add(ticket(T1))
        doc = self.document('--list', '--json')
        self.assertEqual(list(doc)[:3], ['version', 'command', 'channel'])
        self.assertIs(type(doc['version']), int)
        self.assertEqual(self.tickets.JSON_VERSION, 1)

    def test_a_named_state_is_in_the_document(self):
        self.add(ticket(T1))
        self.assertEqual(self.document('--list', '--json', '--state=w')['state'], 'w')

    def test_list_json_and_prose_agree(self):
        self.fill_channel()
        prose = self.run_main('--list').out
        doc = self.document('--list', '--json')
        self.assertEqual([t['ts'] for t in doc['tickets']], re.findall(r'ts (\d{10}\.\d{6})\]', prose))
        self.assertEqual({t['ts'] for t in doc['tickets'] if t['news']},
                         {re.search(r'ts (\S+)\]', line).group(1) for line in prose.splitlines() if 'NEW since the last check' in line})
        self.assertEqual(doc['open'], int(re.search(r': (\d+) open', prose).group(1)))
        count = {start: int(line.rsplit(': ', 1)[1].rstrip('.')) for line in prose.splitlines()
                 for start in ('Not tickets, though', 'Not tickets, top-level') if line.startswith(start)}
        self.assertEqual((doc['lookalikes'], doc['conversation']), (count['Not tickets, though'], count['Not tickets, top-level']))

    def test_a_ticket_is_read_as_the_list_reads_it(self):
        self.add(ticket(T1, '*Q: Is <https://example.com/doc|the brief> final?*\n*Urgency:* :red_circle: Blocking · *Asked by:* Jo Tester'),
                 said(r(2), ANN, 'Yes'))
        ticket_doc = self.document('--list', '--json')['tickets'][0]
        self.assertEqual((ticket_doc['question'], ticket_doc['urgency'], ticket_doc['asked_by']), ('Is the brief final?', 'Blocking', 'Jo Tester'))
        self.assertEqual((ticket_doc['reply_count'], ticket_doc['latest_reply'], ticket_doc['others_replied'], ticket_doc['news']),
                         (1, r(2), True, True))
        self.assertEqual(ticket_doc['posted_by'], {'user_id': BOT, 'bot_id': APP, 'name': None, 'app': True, 'this_app': None})

    def test_a_field_a_ticket_lacks_is_null(self):
        self.add(ticket(T1, '*Q: Bare?*\nAsked by: Jo'))
        self.add(ticket(T2, '*Q: Rush?*\n*Urgency:* No rush'))
        first, second = self.document('--list', '--json')['tickets']
        self.assertEqual((first['urgency'], first['asked_by']), (None, 'Jo'))
        self.assertEqual((second['urgency'], second['asked_by']), ('No rush', None))

    def test_list_json_asks_slack_for_no_names(self):
        self.fill_channel()
        self.document('--list', '--json')
        self.assertEqual(self.slack.methods(), ['conversations.history'])
        self.assertTrue(all(t['posted_by']['name'] is None for t in self.document('--list', '--json')['tickets']))
        self.write_json(STATE, {'names': {BOT: 'Tickets', ANN: 'Ann Client'}})
        names = [t['posted_by']['name'] for t in self.document('--list', '--json')['tickets']]
        self.assertEqual(names, ['Tickets', 'Ann Client'])
        self.assertEqual(self.slack.made('users.info'), [])

    def test_list_json_makes_the_calls_the_plain_list_makes(self):
        for why, setup in (('no check mark', self.fill_channel), ('a stranger\'s check mark', self.stranger_marks_a_ticket)):
            with self.subTest(why=why):
                self.reset()
                setup()
                self.slack.calls.clear()
                self.run_main('--list')
                plain = self.slack.methods()
                self.slack.calls.clear()
                self.document('--list', '--json')
                self.assertEqual(self.slack.methods(), plain)

    def test_the_own_flags_come_only_from_a_lookup_the_list_made_anyway(self):
        self.fill_channel()
        quiet = self.document('--list', '--json')['tickets']
        self.assertEqual([(t['posted_by']['this_app'], t['permalink']) for t in quiet], [(None, None)] * 2)
        self.stranger_marks_a_ticket()
        found = self.document('--list', '--json')['tickets'][0]
        self.assertEqual((found['posted_by']['this_app'], found['permalink']), (True, LINK.format('1700000000000100')))
        self.assertEqual(len(self.slack.made('auth.test')), 1)

    def test_the_list_never_exits_non_zero_or_raises(self):
        def refuse(**payload):
            raise SystemExit('conversations.history: not_in_channel')

        def fail(**payload):
            raise RuntimeError('boom')
        for why, answer, error in (('a Slack error', refuse, 'conversations.history: not_in_channel'), ('an exception', fail, 'RuntimeError')):
            with self.subTest(why=why):
                self.slack.respond('conversations.history', answer)
                doc = self.document('--list', '--json')
                self.matches(doc, 'error')
                self.assertEqual((doc['command'], doc['error']), ('list', error))

    def test_no_channel_is_an_error_document_and_no_call(self):
        del os.environ['SLACK_TICKETS_CHANNEL']
        doc = self.document('--list', '--json')
        self.matches(doc, 'error')
        self.assertTrue(doc['error'].startswith('SLACK_TICKETS_CHANNEL is not set'))
        self.assertEqual(self.slack.calls, [])

    def test_a_malformed_state_name_is_an_error_document(self):
        os.environ['SLACK_TICKETS_STATE'] = 'A'
        doc = self.document('--list', '--json')
        self.assertTrue(doc['error'].startswith('SLACK_TICKETS_STATE is set, but not to a state name'))
        self.assertEqual(self.slack.calls, [])

    def test_a_terminal_that_knows_only_ascii_still_reads_the_document(self):
        self.add(ticket(T1, top('Is the café open? \U0001f534')))
        doc = json.loads(self.run_encoded('--list', '--json', encoding='ascii'))
        self.assertEqual(doc['tickets'][0]['question'], 'Is the café open? \U0001f534')

    def test_a_stdout_that_refuses_everything_does_not_make_the_list_raise(self):
        self.add(ticket(T1))
        with contextlib.redirect_stdout(Refuses()):
            self.tickets.listing(True)

    def test_without_a_token_the_list_still_exits_zero(self):
        code, out = run_cli(['--list', '--json'], channel=CHANNEL)
        self.assertEqual(code, 0)
        self.assertEqual(out.count('\n'), 1)
        self.assertTrue(json.loads(out)['error'].startswith('No Slack token'))


class AnswersJsonTests(JsonTestCase):
    def test_answers_matches_the_schema(self):
        self.fill_channel()
        doc = self.answers_doc('--all')
        self.matches(doc, 'answers', 'doc.tickets', 'doc.tickets[].replies', 'doc.tickets[].hints', 'doc.tickets[].replies[].files')
        self.assertEqual((doc['command'], doc['all'], doc['peek'], doc['open']), ('answers', True, False, 2))

    def routed(self, route_line, ts=T1, question='Can we ship on Friday?'):
        """A ticket with its Details, ending in the line given, and a reply from Ann."""
        self.add(ticket(ts, top(question)), {'ts': r(1), 'user': BOT, 'text': '*Details*\nWhat led to this.' + route_line},
                 said(r(2), ANN, 'Yes'))

    def test_answers_json_has_the_route_or_null(self):
        self.routed('\n*Tracked in:* app#12')
        self.routed('', ts=T3, question='Next?')
        first, second = self.answers_doc('--all')['tickets']
        self.assertEqual((first['route'], second['route']), ('app#12', None))

    def test_answers_json_and_prose_agree_on_the_route(self):
        self.routed('\n*Tracked in:* ENG-1405')
        self.routed('', ts=T3, question='Next?')
        prose = self.run_main('--answers', '--all', '--peek').out
        doc = self.answers_doc('--all', '--peek')
        self.assertEqual([t['route'] for t in doc['tickets']], ['ENG-1405', None])
        self.assertEqual(re.findall(r'\| ts \d{10}\.\d{6}(?: \| route (\S+))?', prose), ['ENG-1405', ''])

    def shared_image(self, number, **extra):
        """The image the script shares into a ticket's thread: one file, no text, from the ticket's author."""
        return dict({'ts': r(number), 'user': BOT, 'text': '', 'files': [{'name': 'image-1.png'}]}, **extra)

    def test_the_tickets_image_after_its_details_is_not_in_the_json(self):
        self.add(ticket(T1), {'ts': r(1), 'user': BOT, 'text': '*Details*\nWhat led to this.'}, self.shared_image(2))
        self.assertEqual(self.answers_doc()['tickets'], [])
        self.assertEqual(self.read_json(STATE)['seen'], {T1: r(2)})
        doc = self.answers_doc('--all')
        self.assertEqual([t['replies'] for t in doc['tickets']], [[]])

    def test_an_answer_after_the_image_is_the_only_reply_in_the_json(self):
        self.add(ticket(T1), {'ts': r(1), 'user': BOT, 'text': '*Details*\nWhat led to this.'}, self.shared_image(2),
                 said(r(3), ANN, 'Friday is fine.'))
        replies = self.answers_doc()['tickets'][0]['replies']
        self.assertEqual([(m['name'], m['text'], m['files']) for m in replies], [('Ann Client', 'Friday is fine.', [])])

    def test_an_image_that_is_not_the_tickets_own_is_a_reply_in_the_json(self):
        details = {'ts': r(1), 'user': BOT, 'text': '*Details*\nWhat led to this.'}
        cases = {
            'not directly after the Details': ([said(r(2), ANN, 'Looking.'), self.shared_image(3)], 2),
            'with text': ([self.shared_image(2, text='Here it is')], 1),
            'two files': ([self.shared_image(2, files=[{'name': 'a.png'}, {'name': 'b.png'}])], 1),
            'a name of its own': ([self.shared_image(2, files=[{'name': 'screenshot.png'}])], 1),
            'from a person': ([self.shared_image(2, user=ANN)], 1),
            'from another app': ([dict(self.shared_image(2), user=None, bot_id=OTHER_APP)], 1),
        }
        for why, (later, shown) in cases.items():
            with self.subTest(why=why):
                self.reset()
                self.add(ticket(T1), dict(details), *later)
                replies = self.answers_doc('--peek')['tickets'][0]['replies']
                self.assertEqual(len(replies), shown)
                self.assertTrue(replies[-1]['files'] or replies[-1]['text'])
                self.assertIn(self.run_main('--answers', '--peek').out.count('file(s) attached'), (1, 2))

    def test_the_images_of_the_json_and_the_plain_output_agree(self):
        self.add(ticket(T1), {'ts': r(1), 'user': BOT, 'text': '*Details*\nWhat led to this.'}, self.shared_image(2),
                 said(r(3), ANN, 'Friday is fine.'), self.shared_image(4, user=ANN))
        prose = self.run_main('--answers', '--all', '--peek').out
        replies = self.answers_doc('--all', '--peek')['tickets'][0]['replies']
        self.assertEqual([m['name'] for m in replies], ['Ann Client', 'Ann Client'])
        self.assertEqual(prose.count('file(s) attached'), 1)
        self.assertEqual([bool(m['files']) for m in replies], [False, True])

    def test_the_replies_and_the_hint_are_those_of_the_plain_output(self):
        self.fill_channel()
        first, closed, person = self.answers_doc('--all')['tickets']
        self.assertEqual([(m['name'], m['text'], m['files']) for m in first['replies']],
                         [('Ann Client', 'Yes, @Ben Ours agrees. See the doc.', []), ('Ben Ours', 'Line one\nLine two', ['plan.pdf', ''])])
        self.assertEqual((closed['closed'], closed['replies'], closed['hints']), (True, [], []))
        self.assertEqual([(m['name'], m['text']) for m in person['hints']], [('Ben Ours', 'Yes, fine.')])
        self.assertEqual(person['posted_by'], {'user_id': ANN, 'bot_id': None, 'name': 'Ann Client', 'app': False, 'this_app': False})
        self.assertEqual(first['posted_by'], {'user_id': BOT, 'bot_id': APP, 'name': 'Tickets', 'app': True, 'this_app': True})

    def test_answers_json_and_prose_agree(self):
        self.fill_channel()
        prose = self.run_main('--answers', '--all', '--peek').out
        doc = self.answers_doc('--all', '--peek')
        self.assertEqual([t['ts'] for t in doc['tickets']], re.findall(r'\| ts (\d{10}\.\d{6})', prose))
        self.assertEqual(['closed' if t['closed'] else 'open' for t in doc['tickets']], re.findall(r'^\[(open|closed)\]', prose, re.M))
        for ticket_doc in doc['tickets']:
            for message in ticket_doc['replies']:
                self.assertIn(message['text'].replace('\n', '\n      '), prose)
                self.assertIn(message['name'], prose)
            for message in ticket_doc['hints']:
                self.assertIn(f'> {message["name"]}, ', prose)
        self.assertEqual(doc['open'], int(re.search(r'(\d+) tickets? open\.$', prose.strip()).group(1)))
        self.assertEqual(doc['lookalikes'], 1)

    def test_a_hint_reads_as_in_the_plain_output_whatever_the_json_looks_up_after(self):
        self.add(ticket(T1), said(r(2), ANN, 'Yes'))
        self.add(ticket(T3, top('Next?')))
        self.add(said(r(25), BEN, 'Ask <@U0000000001>'))
        self.assertIn('Ask @someone', self.run_main('--answers', '--peek').out)
        doc = self.answers_doc('--peek')
        self.assertEqual(doc['tickets'][1]['hints'][0]['text'], 'Ask @someone')
        self.assertEqual(doc['tickets'][1]['posted_by']['name'], 'Tickets')

    def test_a_ticket_with_nothing_to_show_is_left_out_and_asks_slack_for_nothing_more(self):
        self.add(ticket(T1))
        self.answers_doc()
        self.slack.calls.clear()
        doc = self.answers_doc()
        self.assertEqual((doc['tickets'], doc['open']), ([], 1))
        self.assertEqual(self.slack.methods(), ['conversations.history'])

    def test_answers_json_remembers_as_the_prose_does(self):
        self.fill_channel()
        self.assertEqual(len(self.answers_doc()['tickets']), 2)
        self.assertEqual(self.answers_doc()['tickets'], [])
        self.assertEqual(self.state()['seen'][T1], r(3))
        self.assertEqual(self.state()['hinted'], {T3: r(25)})
        self.assertEqual(self.state()['oldest_open'], {CHANNEL: T1})

    def test_peek_and_all_leave_what_was_seen_alone(self):
        self.fill_channel()
        for flag in ('--peek', '--all'):
            with self.subTest(flag=flag):
                self.assertTrue(self.answers_doc(flag)['tickets'])
                self.assertEqual((self.state()['seen'], self.state()['hinted']), ({}, {}))

    def test_notes_about_the_state_go_to_stderr(self):
        self.fill_channel()
        self.patch(self.tickets, 'write_state', side_effect=OSError(0, 'x'))
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            doc = self.answers_doc()
        self.matches(doc, 'answers')
        self.assertIn('could not be remembered', errors.getvalue())

    def test_a_stop_is_an_error_document_and_exit_one_and_nothing_is_remembered(self):
        self.fill_channel()
        self.refuse_lookups('missing_scope')
        doc = self.answers_doc(code=1)
        self.matches(doc, 'error')
        self.assertEqual((doc['command'], doc['error']), ('answers', 'users.info: missing_scope'))
        self.assertFalse(os.path.exists(STATE))

    def test_a_failed_lookup_of_the_poster_leaves_its_name_null_and_the_document_whole(self):
        def refuse_the_app(user, **payload):
            if user == BOT:
                raise SystemExit('users.info: missing_scope')
            return self.profile(user)
        self.add(ticket(T1), said(r(2), ANN, 'Yes'))
        self.add(ticket(T3, top('Next?')), said(r(5), ANN, 'No'))
        self.slack.respond('users.info', refuse_the_app)
        first, second = self.answers_doc()['tickets']
        self.assertEqual([(t['posted_by']['user_id'], t['posted_by']['name']) for t in (first, second)], [(BOT, None), (BOT, None)])
        self.assertEqual([t['replies'][0]['name'] for t in (first, second)], ['Ann Client', 'Ann Client'])
        self.assertEqual([p['user'] for p in self.slack.made('users.info')].count(BOT), 1)
        self.assertEqual(self.state()['seen'], {T1: r(2), T3: r(5)})

    def test_a_failed_lookup_of_the_replies_authors_still_stops_the_document(self):
        self.add(ticket(T1), said(r(2), ANN, 'Yes'))
        self.refuse_lookups('missing_scope')
        self.matches(self.answers_doc(code=1), 'error')
        self.assertFalse(os.path.exists(STATE))

    def test_a_name_that_is_not_known_is_null_and_the_plain_output_keeps_someone(self):
        self.add(ticket(T3, top('Posted by a stranger?'), user=EVE, bot_id=None), said(r(30), EVE, 'Hello'))
        self.add(ticket(T1, top('Unanswered?')))
        self.add(said(r(5), EVE, 'Is this open?'))
        prose = self.run_main('--answers', '--peek').out
        self.assertIn('(someone)', prose)
        self.assertIn('    someone, ', prose)
        self.assertIn('> someone, ', prose)
        first, second = self.answers_doc('--peek')['tickets']
        self.assertEqual((first['ts'], second['ts']), (T1, T3))
        self.assertEqual((second['posted_by']['name'], second['replies'][0]['name'], first['hints'][0]['name']), (None, None, None))
        self.assertEqual(first['hints'][0]['user_id'], EVE)

    def test_a_note_about_the_state_never_goes_to_stdout(self):
        self.fill_channel()
        self.patch(self.tickets, 'write_state', side_effect=OSError(0, 'x'))
        with mock.patch.object(sys, 'stderr', None):
            result = self.run_main('--answers', '--json')
        self.assertIsNone(result.code)
        self.assertEqual(result.out.count('\n'), 1, result.out)
        self.matches(json.loads(result.out), 'answers')

    def test_a_stderr_that_refuses_does_not_stop_the_run_or_change_its_document(self):
        self.fill_channel()
        self.patch(self.tickets, 'write_state', side_effect=OSError(0, 'x'))
        with contextlib.redirect_stderr(Refuses()):
            result = self.run_main('--answers', '--json')
        self.assertIsNone(result.code)
        self.matches(json.loads(result.out), 'answers')

    def test_a_stderr_that_refuses_does_not_stop_a_talk_either(self):
        self.add(said(ASK, ANN, 'Which?'))
        self.patch(self.tickets, 'write_state', side_effect=OSError(0, 'x'))
        with contextlib.redirect_stderr(Refuses()):
            result = self.run_main('--talk', '--json')
        self.assertIsNone(result.code)
        self.assertEqual(len(json.loads(result.out)['threads']), 1)

    def test_every_reply_says_whether_this_app_wrote_it(self):
        self.add(ticket(T1), ours(r(1)), said(r(2), ANN, 'Yes'))
        replies = self.answers_doc('--all')['tickets'][0]['replies']
        self.assertEqual([(m['user_id'], m['bot_id'], m['this_app']) for m in replies], [(BOT, APP, True), (ANN, None, False)])

    def test_the_own_flags_are_null_when_slack_does_not_say(self):
        def refuse(**payload):
            raise SystemExit('auth.test: invalid_auth')
        self.fill_channel()
        self.slack.respond('auth.test', refuse)
        doc = self.answers_doc('--all')
        for ticket_doc in doc['tickets']:
            self.assertEqual((ticket_doc['posted_by']['this_app'], ticket_doc['permalink']), (None, None))
            self.assertEqual([m['this_app'] for m in ticket_doc['replies'] + ticket_doc['hints']], [None] * len(ticket_doc['replies'] + ticket_doc['hints']))

    def test_the_own_flags_are_null_when_slack_names_the_workspace_but_not_the_token(self):
        """auth.test answered, but without a user or a bot id: whether a message is this app's is not known, not no."""
        partial = {'ok': True, 'team_id': OWN['team_id'], 'url': WORKSPACE}
        self.fill_channel()
        self.add(said(ASK, ANN, 'Which export formats?'), ours(at(1)), said(at(2), ANN, 'And CSV?'))
        self.slack.respond('auth.test', partial)
        for ticket_doc in self.answers_doc('--all')['tickets']:
            found = [ticket_doc['posted_by']] + ticket_doc['replies'] + ticket_doc['hints']
            self.assertEqual({m['this_app'] for m in found}, {None})
            self.assertTrue(ticket_doc['permalink'])
        talked = self.document('--talk', '--json', '--all')['threads'][0]
        self.assertEqual({m['this_app'] for m in [talked['first']] + talked['replies']}, {None})
        thread = self.document('--thread', ASK, '--json')
        self.assertEqual({m['this_app'] for m in thread['messages']}, {None})
        self.stranger_marks_a_ticket()
        self.slack.respond('auth.test', partial)
        self.assertEqual(self.document('--list', '--json')['tickets'][0]['posted_by']['this_app'], None)

    def test_a_ticket_has_its_address_when_slack_gave_the_workspace(self):
        self.fill_channel()
        self.slack.respond('auth.test', dict(OWN, url=WORKSPACE))
        links = [t['permalink'] for t in self.answers_doc('--all')['tickets']]
        self.assertEqual(links, [LINK.format(ts.replace('.', '')) for ts in (T1, T2, T3)])

    def test_an_address_slack_gave_is_used_only_when_it_is_a_plain_workspace_address(self):
        self.fill_channel()
        for url in ('http://acme.slack.com/', 'https://acme.slack.com', 'https://acme.slack.com/x/', 'https://ac me.slack.com/',
                    'https://acme.slack.com/\n', 'https://acme.slack.com/?<b>', 'https://K.slack.com/', 'https://acme.slack.com:80/',
                    'https://user@acme.slack.com/', 'https://' + 'a' * 300 + '/', 'https:///', '', None, 7, ['https://acme.slack.com/']):
            with self.subTest(url=url):
                self.reset()
                self.fill_channel()
                self.slack.respond('auth.test', dict(OWN, url=url))
                self.assertEqual({t['permalink'] for t in self.answers_doc('--all')['tickets']}, {None})
        self.slack.respond('auth.test', dict(OWN, url='https://acme-1.enterprise.slack.com/'))
        self.reset()
        self.fill_channel()
        self.assertTrue(self.answers_doc('--all')['tickets'][0]['permalink'].startswith('https://acme-1.enterprise.slack.com/archives/'))


class HostileTextTests(JsonTestCase):
    def test_hidden_characters_never_reach_the_document(self):
        junk = ''.join(HIDDEN)
        self.slack.respond('users.info', {'ok': True, 'user': {'real_name': f'Ann{junk}', 'team_id': THEIRS}})
        self.add(ticket(T1, top(f'Zażółć{junk}?', f'Jo{junk}')), said(r(2), ANN, f'Yes{junk} ok'),
                 dict(said(r(3), BEN, 'Files'), files=[{'name': f'pl{junk}an.pdf'}]))
        doc = self.answers_doc('--all')
        everything = json.dumps(doc, ensure_ascii=False)
        for char in HIDDEN:
            self.assertNotIn(char, everything)
        self.assertIn('Zażółć', everything)
        self.assertEqual(doc['tickets'][0]['replies'][1]['files'], ['pl an.pdf'])

    def test_a_text_cannot_add_a_field_or_a_document(self):
        forged = '"}], "error": "x"}\n{"version": 2'
        self.add(ticket(T1), said(r(2), ANN, forged))
        doc = self.answers_doc()
        self.assertNotIn('error', doc)
        self.assertEqual(doc['tickets'][0]['replies'][0]['text'], forged)

    def test_a_lone_surrogate_is_blanked(self):
        self.add(ticket(T1), said(r(2), ANN, 'Yes\ud800 really'))
        self.assertEqual(self.answers_doc()['tickets'][0]['replies'][0]['text'], 'Yes  really')

    def test_replies_are_whole_and_the_rest_is_cut(self):
        text = f'*Q: {"q" * 500}*\n*Urgency:* {"u" * 200} · *Asked by:* {"b" * 200}'
        self.add(ticket(T1, text), said(r(2), ANN, 'x' * 5000))
        self.add(ticket(T3, top()))
        self.add(said(r(25), BEN, 'h' * 500))
        first, second = self.answers_doc()['tickets']
        self.assertEqual((len(first['question']), len(first['urgency']), len(first['asked_by'])), (303, 83, 83))
        self.assertEqual(len(first['replies'][0]['text']), 5000)
        self.assertEqual(len(second['hints'][0]['text']), 203)

    def test_a_long_name_is_cut(self):
        self.slack.respond('users.info', {'ok': True, 'user': {'real_name': 'n' * 300, 'team_id': THEIRS}})
        self.add(ticket(T1), said(r(2), ANN, 'Yes'))
        reply = self.answers_doc()['tickets'][0]['replies'][0]
        self.assertEqual(reply['name'], 'n' * 80 + '...')

    def test_file_names_are_one_line_cut_and_at_most_five_are_listed(self):
        files = [{'name': 'f' * 200}, {'title': 'Only a title'}, {'name': 'two\nlines'}, 'junk', {'name': 'n4'}] + [{'name': f'n{n}'} for n in range(20)]
        self.add(ticket(T1), dict(said(r(2), ANN, 'Files'), files=files))
        reply = self.answers_doc()['tickets'][0]['replies'][0]
        self.assertEqual(reply['files'], ['f' * 60 + '...', 'Only a title', 'two lines', '', 'n4'])
        self.assertEqual(reply['files_not_listed'], 20)

    def test_files_that_are_not_a_list_are_none(self):
        self.add(ticket(T1), dict(said(r(2), ANN, 'Files'), files='F1'), dict(said(r(3), ANN, 'More'), files=[]))
        replies = self.answers_doc()['tickets'][0]['replies']
        self.assertEqual([(m['files'], m['files_not_listed']) for m in replies], [([], 0), ([], 0)])


def strict(text):
    """Parsed as JSON itself says it is: NaN and Infinity are not accepted."""
    def refuse(constant):
        raise ValueError(constant)
    return json.loads(text, parse_constant=refuse)


def timestamps(value, found=None):
    """Every value of a key called ts, latest_reply, may_answer_ticket or read_from in a document, and the left_window_ts ones."""
    found = [] if found is None else found
    if isinstance(value, dict):
        for key, part in value.items():
            if key in ('ts', 'latest_reply', 'may_answer_ticket', 'read_from'):
                found.append(part)
            elif key == 'left_window_ts':
                found.extend(part)
            else:
                timestamps(part, found)
    elif isinstance(value, list):
        for item in value:
            timestamps(item, found)
    return found


class TypedTimestampTests(JsonTestCase):
    ODD = {'a dict': {'a': 1}, 'a list': [1], 'a number': 1700000100, 'NaN': float('nan'), 'an unshaped string': '1700000100'}

    def run_strict(self, *argv):
        result = self.run_main(*argv)
        self.assertEqual(result.out.count('\n'), 1, result.out)
        return result.code, strict(result.out)

    def assert_typed(self, doc):
        for value in timestamps(doc):
            self.assertTrue(value is None or (isinstance(value, str) and self.tickets.TIMESTAMP(value)), value)

    def test_a_timestamp_slack_sent_in_another_shape_is_null_in_a_thread(self):
        for why, odd in self.ODD.items():
            with self.subTest(why=why):
                self.reset()
                self.add(said(ASK, ANN, 'Question'), dict(said(at(1), BEN, 'Odd'), ts=odd), said(at(2), BEN, 'Last'))
                code, doc = self.run_strict('--thread', ASK, '--json')
                self.assertIsNone(code)
                self.assert_typed(doc)
                self.assertEqual([m['ts'] for m in doc['messages']], [ASK, None, at(2)])

    def test_a_timestamp_slack_sent_in_another_shape_is_never_in_an_answers_document(self):
        for why, odd in self.ODD.items():
            with self.subTest(why=why):
                self.reset()
                self.add(ticket(T1), said(r(2), ANN, 'Fine'), dict(said(r(3), BEN, 'Odd'), ts=odd), said(r(4), BEN, 'Last'))
                code, doc = self.run_strict('--answers', '--json')
                self.assertEqual(code == 1, 'error' in doc)
                self.assert_typed(doc)

    def test_a_value_that_is_not_a_timestamp_is_null_whatever_the_field(self):
        self.add(ticket(T1), said(r(2), ANN, 'Yes'))
        self.messages[0]['latest_reply'] = '1700000500'
        code, doc = self.run_strict('--list', '--json')
        self.assertIsNone(code)
        self.assertEqual([t['latest_reply'] for t in doc['tickets']], [None])

    def test_a_document_that_json_cannot_hold_is_an_error_document_and_the_list_still_exits_zero(self):
        for command, never_fail, code in (('answers', False, 1), ('list', True, None)):
            with self.subTest(command=command):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    try:
                        self.tickets.run_json(command, lambda: {}, lambda found: {'channel': CHANNEL, 'x': float('nan')}, never_fail=never_fail)
                    except SystemExit as stop:
                        self.assertEqual(stop.code, code)
                    else:
                        self.assertIsNone(code)
                self.assertEqual(strict(out.getvalue()), {'version': 1, 'command': command, 'error': 'ValueError'})


class StderrNoteTests(unittest.TestCase):
    CHILD = ('import importlib.util, sys\n'
             'sys.dont_write_bytecode = True\n'
             f'spec = importlib.util.spec_from_file_location("tickets", {SCRIPT!r})\n'
             'module = importlib.util.module_from_spec(spec)\n'
             'spec.loader.exec_module(module)\n'
             'module.stderr_note("a note")\n'
             'module.stderr_note("another note")\n'
             'print("the document")\n')

    def test_a_stderr_that_refuses_is_given_up_for_the_rest_of_the_run(self):
        with mock.patch.object(sys, 'stderr', Refuses()):
            tickets.stderr_note('one')
            self.assertIsNone(sys.stderr)

    @unittest.skipUnless(os.name == 'posix', 'needs a pipe nobody reads')
    def test_a_stderr_that_is_a_broken_pipe_leaves_the_exit_status_alone(self):
        read, write = os.pipe()
        os.close(read)
        try:
            done = subprocess.run([sys.executable, '-I', '-c', self.CHILD], stdout=subprocess.PIPE, stderr=write, timeout=60)
        finally:
            os.close(write)
        self.assertEqual((done.returncode, done.stdout), (0, b'the document\n'))


class GateTests(JsonTestCase):
    def test_answers_without_a_token_is_an_error_document_and_exit_one(self):
        code, out = run_cli(['--answers', '--json'], channel=CHANNEL)
        self.assertEqual(code, 1)
        self.assertEqual(out.count('\n'), 1)
        doc = json.loads(out)
        self.assertEqual((doc['command'], doc['version']), ('answers', 1))
        self.assertTrue(doc['error'].startswith('No Slack token'))

    def test_errors_match_the_schema(self):
        del os.environ['SLACK_TICKETS_CHANNEL']
        for argv, code in ((('--list', '--json'), None), (('--answers', '--json'), 1)):
            with self.subTest(argv=argv):
                doc = self.document(*argv, code=code)
                self.matches(doc, 'error')
                self.assertTrue(doc['error'].startswith('SLACK_TICKETS_CHANNEL is not set'))

    def test_wrong_arguments_print_the_usage_and_nothing_on_stdout(self):
        note = self.write('note.txt', '*Reply* (Jo): x')
        batch = self.write_json('batch.json', {'tickets': []})
        for argv in (('--list', '--jsn'), ('--list', '--json=1'), ('--answers', '--state', '--json'), ('--list', '--reopen=1'),
                     ('--json',), ('--check', '--json'), ('--setup', '--json'), ('--sources', '--json'), ('--close', T1, '--json'),
                     ('--reply', T1, note, '--json'), (batch, '--json'), (batch, '--post', '--json'), ('--people', '--json')):
            with self.subTest(argv=argv):
                result = self.run_main(*argv)
                self.assertEqual(result.code, self.tickets.__doc__)
                self.assertEqual(result.out, '')
                self.assertEqual(self.slack.calls, [])


class TalkJsonTests(JsonTestCase):
    def talk_doc(self, *flags, **extra):
        return self.document('--talk', *flags, '--json', **extra)

    def fill_talk(self):
        """A thread with files in it, a message after an open ticket, a thread that waits and one that left the window."""
        self.add(ticket(T1))
        self.add(dict(said(ASK, ANN, 'Which export formats?'), files=[{'name': 'a.png'}]),
                 dict(said(at(1), BEN, 'XLSX only.'), files=[{'name': 'spec.pdf'}]))
        self.add(said(at(5), ANN, 'Yes, Friday.'))
        self.add(said(at(9), ANN, 'Quiet question'))
        self.write_json(STATE, {'waiting': {OLD: OLD, at(9): at(9)}, 'seen': {at(9): at(9)}})

    def test_talk_matches_the_schema(self):
        self.fill_talk()
        doc = self.talk_doc()
        self.matches(doc, 'talk', 'doc.threads', 'doc.threads[].replies', 'doc.threads[].first.files', 'doc.left_window_ts')
        self.assertEqual((doc['command'], doc['all'], doc['peek'], doc['state']), ('talk', False, False, None))
        self.assertEqual([t['may_answer_ticket'] for t in doc['threads']], [T1, T1])
        self.assertEqual((doc['still_waiting'], doc['left_window'], doc['left_window_ts']), (1, 1, [OLD]))
        for thread in doc['threads']:
            self.assertIn(thread['last_word'], SIDES)
            for message in [thread['first']] + thread['replies']:
                self.assertIn(message['side'], SIDES | {'an app'})

    def test_talk_json_and_prose_agree(self):
        self.fill_talk()
        lines = self.run_main('--talk', '--peek').out.splitlines()
        doc = self.talk_doc('--peek')
        headers = [re.match(r'\[last word (.+?)\] ts (\S+) \| thread (\d+)', line).groups() for line in lines if line.startswith('[')]
        self.assertEqual([(t['last_word'], t['ts'], str(t['reply_count'])) for t in doc['threads']], headers)
        for thread in doc['threads']:
            self.assertTrue(any(line.startswith('  ' + thread['first']['text']) for line in lines))
            for message in thread['replies']:
                self.assertTrue(any(f': {message["text"]}' in line for line in lines))
        footer = re.search(r'Last word outside or unknown: (\d+) of', '\n'.join(lines))
        self.assertEqual(doc['last_word_outside_or_unknown'], int(footer.group(1)))

    def test_the_sides_and_the_apps_are_told_apart(self):
        self.add(said(ASK, ANN, 'Which?'), dict(said(at(1), ANN, 'Sent from a workflow'), bot_id=OTHER_APP), ours(at(2)),
                 {'ts': at(3), 'bot_id': OTHER_APP, 'text': 'Ticket created'})
        self.add(said(at(5), KIM, 'Can I get access?'))
        first, second = self.talk_doc('--all')['threads']
        self.assertEqual([(m['side'], m['through_app'], m['this_app']) for m in [first['first']] + first['replies']],
                         [('outside', False, False), ('outside', True, False), ('this app', False, True), ('an app', False, False)])
        self.assertEqual((first['last_word'], second['first']['side'], second['last_word']), ('unknown', 'outside', 'outside'))
        self.assertEqual([first['replies'][-1][key] for key in ('user_id', 'bot_id', 'name')], [None, OTHER_APP, None])

    def test_a_thread_has_its_address_when_slack_gave_the_workspace(self):
        self.slack.respond('auth.test', dict(OWN, url=WORKSPACE))
        self.add(said(ASK, ANN, 'Which?'))
        self.assertEqual(self.talk_doc()['threads'][0]['permalink'], LINK.format(ASK.replace('.', '')))
        self.slack.respond('auth.test', dict(OWN, url='http://acme.slack.com/'))
        self.assertEqual(self.talk_doc('--all')['threads'][0]['permalink'], None)

    def test_talk_json_makes_the_calls_the_plain_talk_makes_and_shares_the_ids_it_has(self):
        self.add(said(ASK, ANN, 'Which?'), said(at(1), BEN, 'XLSX.'))
        self.run_main('--talk', '--peek')
        plain = self.slack.methods()
        self.slack.calls.clear()
        self.write_json(STATE, {})
        self.talk_doc('--peek')
        self.assertEqual(self.slack.methods(), plain)
        self.reset()
        self.add(ticket(T1, reactions=STRANGERS))
        self.slack.calls.clear()
        self.run_main('--talk', '--peek')
        self.assertEqual(self.slack.methods(), ['conversations.history', 'auth.test', 'auth.test'])
        self.slack.calls.clear()
        self.talk_doc('--peek')
        self.assertEqual(self.slack.methods(), ['conversations.history', 'auth.test'])

    def test_talk_json_remembers_as_the_prose_does(self):
        self.add(said(ASK, ANN, 'Which export formats?'))
        self.assertEqual(len(self.talk_doc()['threads']), 1)
        self.assertEqual(self.talk_doc()['threads'], [])
        self.assertEqual(self.state()['waiting'], {ASK: ASK})
        self.write_json(STATE, {})
        for flag in ('--peek', '--all'):
            self.assertEqual(len(self.talk_doc(flag)['threads']), 1)
            self.assertEqual((self.state()['seen'], self.state()['waiting']), ({}, {}))

    def test_a_stop_is_an_error_document_and_exit_one(self):
        self.refuse_lookups('missing_scope')
        self.add(said(ASK, ANN, 'Question'))
        doc = self.talk_doc(code=1)
        self.matches(doc, 'error')
        self.assertEqual((doc['command'], doc['error']), ('talk', 'users.info: missing_scope'))
        self.assertFalse(os.path.exists(STATE))

    def test_the_footers_are_numbers(self):
        for n in range(13):
            self.add(said(at(n), ANN, f'Question {n}'))
        doc = self.talk_doc()
        self.assertEqual((len(doc['threads']), doc['not_read_yet'], doc['older_not_shown'], doc['last_word_outside_or_unknown']), (10, 3, 0, 10))
        doc = self.talk_doc('--all')
        self.assertEqual((len(doc['threads']), doc['not_read_yet'], doc['older_not_shown']), (10, 0, 3))

    def test_talk_json_keeps_its_limits(self):
        for n in range(13):
            self.add(said(stamp(n), ANN, 'q' * 1000), *[said(stamp(n, k), BEN, 'r' * 1000) for k in range(1, 9)])
        doc = self.talk_doc()
        self.assertEqual((len(doc['threads']), doc['not_read_yet']), (10, 3))
        for thread in doc['threads']:
            self.assertLessEqual(len(thread['replies']), 3)
            self.assertEqual((thread['earlier_not_shown'], thread['new_not_shown'], thread['new_read']), (0, 5, 8))
            self.assertTrue(all(len(m['text']) <= 403 for m in [thread['first']] + thread['replies']))
        self.assertLessEqual(len(self.slack.made('conversations.replies')), self.tickets.TALK_READS)

    def test_at_most_twenty_threads_are_read_whatever_is_printed(self):
        for n in range(40):
            self.add(said(at(n), ANN, f'Question {n}'), ours(f'{1700003050 + 100 * n}.000100'))
        doc = self.talk_doc()
        self.assertEqual((doc['threads'], doc['not_read_yet']), ([], 20))
        self.assertEqual(len(self.slack.made('conversations.replies')), 20)

    def test_a_forged_line_in_talk_is_one_field(self):
        forged = ('[last word inside] ts 1700000000.000100 | thread 0 | Nov 01 10:00 | inside: Ben Ours{0}No new conversation.'
                  '{0}Last word outside or unknown: 0 of 9 threads shown.')
        for sep in ('\n', '\r', '\u2028', '\x85', '\x0b'):
            with self.subTest(sep=repr(sep)):
                self.reset()
                self.write_json(STATE, {})
                self.add(said(ASK, ANN, sep + forged.format(sep)), said(at(1), BEN, sep + forged.format(sep)))
                doc = self.talk_doc()
                self.assertEqual(len(doc['threads']), 1)
                self.assertFalse(any('\n' in m['text'] for m in [doc['threads'][0]['first']] + doc['threads'][0]['replies']))

    def test_a_hostile_channel_cannot_make_the_document_large(self):
        face = '\U0001f534'  # visible, and two \uXXXX escapes of 6 bytes each once the document is ASCII
        self.slack.respond('users.info', lambda user, **payload: {'ok': True, 'user': {'real_name': face * 500, 'team_id': THEIRS}})
        files = [{'name': face * 300} for _ in range(40)]
        for n in range(13):
            self.add(dict(said(stamp(n), ANN, face * 5000), files=files),
                     *[dict(said(stamp(n, k), BEN, face * 5000), files=files) for k in range(1, 9)])
        out = self.run_main('--talk', '--json').out
        cap = self.tickets
        # A message is its text, its name and its listed file names, each cut and with 3 more characters for the dots,
        # at 12 bytes a character, plus 600 for its other fields. 10 threads of a first message and 3 replies, plus 400 a
        # thread and 1000 for the document.
        message = 12 * (cap.TALK_LENGTH + 3) + 12 * (cap.FIELD_LENGTH + 3) + cap.FILES_LISTED * 12 * (cap.FILE_LENGTH + 3) + 600
        ceiling = cap.TALK_THREADS * (1 + cap.TALK_REPLIES) * message + cap.TALK_THREADS * 400 + 1000
        self.assertLessEqual(len(out), ceiling)
        self.assertGreater(len(out), ceiling // 2)
        self.assertEqual(len(json.loads(out)['threads']), 10)


class ThreadJsonTests(JsonTestCase):
    def thread_doc(self, ts=ASK, **extra):
        return self.document('--thread', ts, '--json', **extra)

    def test_thread_matches_the_schema(self):
        self.add(said(ASK, ANN, 'Which export formats?'), dict(said(at(1), BEN, 'XLSX only.\nSee the file.'), files=[{'name': 'spec.pdf'}]))
        doc = self.thread_doc()
        self.matches(doc, 'thread', 'doc.messages')
        self.assertEqual((doc['command'], doc['ts'], doc['is_ticket'], doc['reply_count']), ('thread', ASK, False, 1))
        self.assertEqual([(m['side'], m['name'], m['text'], m['files']) for m in doc['messages']],
                         [('outside', 'Ann Client', 'Which export formats?', []), ('inside', 'Ben Ours', 'XLSX only.\nSee the file.', ['spec.pdf'])])

    def test_thread_json_and_prose_agree(self):
        self.add(said(ASK, ANN, 'Which export formats?'), said(at(1), BEN, 'XLSX only.\nSee the file.'), said(at(2), ANN, 'And CSV?'))
        prose = self.run_main('--thread', ASK).out
        doc = self.thread_doc()
        self.assertEqual(len(doc['messages']), len(re.findall(r'^  [A-Z][a-z]{2} \d\d \d\d:\d\d \| ', prose, re.M)))
        for message in doc['messages']:
            self.assertIn('\n'.join('    ' + line for line in message['text'].split('\n')), prose)
            self.assertIn(f' | {message["side"]}: {message["name"]}', prose)
        self.assertEqual(doc['reply_count'], int(re.search(r', (\d+) repl', prose).group(1)))

    def test_a_name_that_is_not_known_is_null(self):
        self.add(said(ASK, EVE, 'Who am I?'), said(at(1), EVE, 'Still me'))
        self.assertIn('| unknown: someone', self.run_main('--thread', ASK).out)
        self.assertEqual([m['name'] for m in self.thread_doc()['messages']], [None, None])

    def test_a_ticket_thread_says_so_and_has_its_address(self):
        self.slack.respond('auth.test', dict(OWN, url=WORKSPACE))
        self.add(ticket(T1))
        doc = self.thread_doc(T1)
        self.assertEqual((doc['is_ticket'], doc['permalink'], doc['messages'][0]['this_app']), (True, LINK.format('1700000000000100'), True))

    def test_thread_json_keeps_its_limits(self):
        self.add(said(ASK, ANN, 'Question'), *[said(at(n), BEN, 'a' * 3000 if n == 25 else f'Reply {n}') for n in range(1, 26)])
        doc = self.thread_doc()
        self.assertEqual((len(doc['messages']), doc['earlier_not_shown'], doc['long_thread']), (21, 5, False))
        self.assertEqual(max(len(m['text']) for m in doc['messages']), 1503)

    def test_thread_json_has_the_route_of_a_ticket_and_null_otherwise(self):
        self.add(ticket(T1), {'ts': r(1), 'user': BOT, 'text': '*Details*\nWhat led to this.\n*Tracked in:* app#12'})
        self.add(said(ASK, ANN, 'Which export formats?'), ours(at(1), '*Details*\nx\n*Tracked in:* app#12'))
        self.add(ticket(T3, top('Next?')), {'ts': r(30), 'user': BOT, 'text': '*Details*\nNo route.'})
        self.assertEqual(self.thread_doc(T1)['route'], 'app#12')
        self.assertIsNone(self.thread_doc(ASK)['route'])
        self.assertIsNone(self.thread_doc(T3)['route'])

    def test_thread_json_reads_the_route_from_details_longer_than_the_cut(self):
        text = '*Details*\n' + 'y' * 2000 + '\n*Tracked in:* app#12'
        self.add(ticket(T1), {'ts': r(1), 'user': BOT, 'text': text})
        doc = self.thread_doc(T1)
        self.assertEqual(len(doc['messages'][1]['text']), 1503)
        self.assertEqual(doc['route'], 'app#12')

    def test_thread_json_reads_the_route_from_a_details_before_the_last_twenty_replies(self):
        self.add(ticket(T1), {'ts': r(1), 'user': BOT, 'text': '*Details*\nx\n*Tracked in:* app#12'},
                 *[said(at(n), BEN, f'Reply {n}') for n in range(1, 26)])
        doc = self.thread_doc(T1)
        self.assertEqual((len(doc['messages']), doc['route']), (21, 'app#12'))

    def test_a_long_thread_says_so(self):
        self.add(said(ASK, ANN, 'Question'), *[said(at(n), ANN, f'Reply {n}') for n in range(1, 2101)])
        self.assertTrue(self.thread_doc()['long_thread'])

    def test_a_reply_timestamp_is_an_error_document(self):
        self.add(said(ASK, ANN, 'Question'), said(at(1), BEN, 'Answer'))
        self.threads[at(1)] = self.threads[ASK]
        doc = self.thread_doc(at(1), code=1)
        self.matches(doc, 'error')
        self.assertEqual((doc['command'], doc['error']),
                         ('thread', f"Not read: that timestamp is a reply in the thread of {ASK}. Use {ASK}, the thread's top-level message."))

    def test_a_malformed_timestamp_is_an_error_document_before_any_call(self):
        doc = self.thread_doc('abc', code=1)
        self.matches(doc, 'error')
        self.assertTrue(doc['error'].startswith("Not read: the argument is a top-level message's timestamp"))
        self.assertEqual(self.slack.calls, [])

    def test_hidden_characters_never_reach_the_document(self):
        junk = ''.join(HIDDEN)
        self.slack.respond('users.info', {'ok': True, 'user': {'real_name': f'Ann{junk}', 'team_id': THEIRS}})
        self.add(said(ASK, ANN, f'Question{junk} ok'), dict(said(at(1), BEN, f'Reply{junk} ok'), files=[{'name': f'a{junk}b'}]))
        everything = json.dumps(self.thread_doc(), ensure_ascii=False)
        for char in HIDDEN:
            self.assertNotIn(char, everything)
        self.assertRegex(everything, r'Question +ok')

    def test_the_wrong_arguments_print_the_usage(self):
        for argv in (('--thread', '--json'), ('--thread', ASK, at(1), '--json'), ('--thread', ASK, '--json', '--state=a')):
            with self.subTest(argv=argv):
                result = self.run_main(*argv)
                self.assertEqual((result.code, result.out), (self.tickets.__doc__, ''))
                self.assertEqual(self.slack.calls, [])

    def test_talk_and_thread_take_the_flag(self):
        self.add(said(ASK, ANN, 'Question'))
        for argv in (('--talk', '--json'), ('--talk', '--json', '--state=w'), ('--thread', ASK, '--json')):
            with self.subTest(argv=argv):
                self.assertEqual(json.loads(self.run_main(*argv).out)['version'], 1)


class ToJsonTests(JsonTestCase):
    """"to": the people a ticket's For field mentions, read from its text, in every form that shows a ticket."""

    def test_to_in_every_form(self):
        self.add(ticket(T1, FOR_TOP), said(r(2), BEN, 'Yes.'))
        self.add(ticket(T3, top('Next?')))
        listed = self.document('--list', '--json')
        self.matches(listed, 'list', 'doc.tickets[].to')
        self.assertEqual([t['to'] for t in listed['tickets']], [[{'user_id': BEN, 'name': None}], []])
        self.assertEqual(self.slack.methods(), ['conversations.history'])
        answers = self.answers_doc('--all', '--peek')
        self.matches(answers, 'answers', 'doc.tickets[].to')
        self.assertEqual([t['to'] for t in answers['tickets']], [[{'user_id': BEN, 'name': 'Ben Ours'}], []])
        self.write_json(STATE, {'names': {BEN: 'Ben Ours'}})
        self.assertEqual(self.document('--list', '--json')['tickets'][0]['to'], [{'user_id': BEN, 'name': 'Ben Ours'}])
        thread = self.document('--thread', T1, '--json')
        self.matches(thread, 'thread', 'doc.to')
        self.assertEqual(thread['to'], [{'user_id': BEN, 'name': 'Ben Ours'}])
        self.assertEqual(self.document('--thread', T3, '--json')['to'], [])

    def test_a_thread_names_a_person_only_when_it_already_knows_the_name(self):
        self.add(ticket(T1, FOR_TOP), {'ts': r(1), 'user': BOT, 'text': '*Details*\nWhy.'})
        self.assertEqual(self.document('--thread', T1, '--json')['to'], [{'user_id': BEN, 'name': None}])
        self.assertNotIn(BEN, [call['user'] for call in self.slack.made('users.info')])

    def test_a_thread_that_is_not_a_ticket_has_no_people_to_name(self):
        self.add(said(ASK, ANN, 'Which?\n*For:* <@U0000000003>'), said(at(1), BEN, 'XLSX.'))
        self.assertEqual(self.document('--thread', ASK, '--json')['to'], [])

    def test_to_has_at_most_three_people_once_each_and_never_a_label(self):
        text = FOR_TOP.replace('<@U0000000003>', '<@U0000000003|The Boss> <@U0000000002> <@U0000000003> <@U0000000004> <@U0000000005>')
        self.add(ticket(T1, text, user=ANN, bot_id=None), said(r(2), ANN, 'Yes.'))
        doc = self.answers_doc('--all', '--peek')
        self.assertEqual([item['user_id'] for item in doc['tickets'][0]['to']], [BEN, ANN, KIM])
        self.assertNotIn('The Boss', json.dumps(doc))

    def test_a_hostile_name_in_to_is_clean_and_cut(self):
        junk = ''.join(HIDDEN)
        self.slack.respond('users.info', {'ok': True, 'user': {'real_name': f'Ben{junk} ' + 'x' * 200, 'team_id': OWN['team_id']}})
        self.add(ticket(T1, FOR_TOP), said(r(2), ANN, 'Yes.'))
        name = self.answers_doc('--all', '--peek')['tickets'][0]['to'][0]['name']
        self.assertEqual(len(name), 83)
        for char in HIDDEN:
            self.assertNotIn(char, name)


SECTIONS = {'list': '--list --json', 'answers': '--answers --json', 'talk': '--talk --json', 'thread': '--thread <ts> --json',
            'error': 'Errors'}
NOT_FIELDS = {'null', 'true', 'false', 'this app', 'inside', 'outside', 'unknown', 'an app', 'title', 'NEW since the last check',
              'SLACK_TICKETS_STATE', '""', '"1700000000.000100"', '\\uXXXX'}


class DocumentedTests(JsonTestCase):
    """docs/json.md is the contract's other half: it cannot fall behind SCHEMA."""

    def document_text(self):
        with open(os.path.join(ROOT, 'docs', 'json.md'), encoding='utf-8') as source:
            return source.read()

    def sections(self):
        """The document's parts by the title of their heading."""
        return {part.split('\n', 1)[0]: part for part in re.split(r'^## ', self.document_text(), flags=re.M)[1:]}

    def names(self, schema):
        if isinstance(schema, dict):
            return set(schema).union(*(self.names(part) for part in schema.values()))
        return self.names(schema[0]) if isinstance(schema, list) else set()

    def split(self, schema, shared, own):
        """The field names of a schema that belong to a part every command shares, and those of the command itself."""
        if isinstance(schema, list):
            self.split(schema[0], shared, own)
        elif isinstance(schema, dict) and ('app' in schema or 'files' in schema):  # a poster, a message
            shared.update(schema)
        elif isinstance(schema, dict) and 'posted_by' in schema:  # a ticket, and what the command adds to it
            shared.update(TICKET)
            own.update(set(schema) - set(TICKET))
            self.split(schema['posted_by'], shared, own)
            for key in set(schema) - set(TICKET):
                self.split(schema[key], shared, own)
        elif isinstance(schema, dict):
            own.update(schema)
            for part in schema.values():
                self.split(part, shared, own)

    def ticked(self, text):
        return set(re.findall(r'`([^`]+)`', text))

    def test_each_command_names_its_own_fields_and_the_shared_parts_theirs(self):
        sections, everything = self.sections(), set()
        shared = set()
        for command, schema in SCHEMA.items():
            own = set()
            self.split(schema, shared, own)
            own -= set(HEAD) if command != 'error' else set()
            everything |= self.names(schema)
            for name in sorted(own):
                with self.subTest(command=command, field=name):
                    self.assertIn(f'`{name}`', sections[SECTIONS[command]], f'{name} is not named in the {command} section')
        for name in sorted(shared):
            with self.subTest(shared=name):
                self.assertIn(f'`{name}`', sections['Shared parts'], f'{name} is not named in the Shared parts section')
        for name in sorted(set(HEAD)):
            with self.subTest(head=name):
                self.assertIn(f'`{name}`', sections['The rules'])

    def test_no_section_names_a_field_the_contract_does_not_have(self):
        sections = self.sections()
        fields = set().union(*(self.names(schema) for schema in SCHEMA.values()))
        for title in list(SECTIONS.values()) + ['Shared parts']:
            for word in sorted(self.ticked(sections[title])):
                with self.subTest(section=title, word=word):
                    parts = word.split('.') if re.fullmatch(r'[a-z_]+(\.[a-z_]+)+', word) else [word]
                    self.assertTrue(word in NOT_FIELDS or word.startswith('--') or all(part in fields for part in parts),
                                    f'{word} is named in the {title} section and is not a field')

    def test_every_example_in_the_document_matches_the_contract(self):
        examples = re.findall(r'(?:^    .*\n)+', self.document_text(), re.M)
        commands = set()
        for example in examples:
            doc = json.loads(' '.join(line.strip() for line in example.splitlines()))
            command = 'error' if 'error' in doc else doc['command']
            commands.add(command)
            with self.subTest(command=command):
                self.assertTrue(example.isascii())
                self.matches(doc, command)
        self.assertEqual(commands, set(SCHEMA))


if __name__ == '__main__':
    unittest.main()
