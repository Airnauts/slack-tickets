"""--json: one versioned JSON document for tools, built from the records the plain output is printed from.

SCHEMA is the contract: every field and its type. Adding a field within version 1 means adding it here, and a reader
that ignores fields it does not know keeps working. Removing, renaming or retyping a field means version 2, and a test
of version 1 changing with it is the warning that a tool will break."""
import contextlib
import io
import json
import re
import os
import unittest

from helpers import CHANNEL, run_cli
from test_conversation import HIDDEN, OWN, STATE, THEIRS, ConversationTestCase, ours
from test_list_answers import ANN, APP, BEN, BOT, CLOSED_BY_US, STRANGERS, T1, T2, T3, said, ticket, top

NULL = type(None)
S, I, B, OS, OB = str, int, bool, (str, NULL), (bool, NULL)
POSTER = {'user_id': OS, 'bot_id': OS, 'name': OS, 'app': B, 'this_app': OB}
TICKET = {'ts': S, 'permalink': OS, 'closed': B, 'question': S, 'urgency': OS, 'asked_by': OS, 'posted_by': POSTER,
          'reply_count': I, 'latest_reply': OS, 'others_replied': B, 'news': B}
MESSAGE = {'ts': S, 'user_id': OS, 'bot_id': OS, 'name': S, 'this_app': OB, 'text': S, 'files': [S], 'files_not_listed': I}
HEAD = {'version': I, 'command': S, 'channel': S}
SCHEMA = {
    'list': dict(HEAD, state=OS, read_from=OS, open=I, tickets=[TICKET], lookalikes=I, conversation=I),
    'answers': dict(HEAD, state=OS, all=B, peek=B, read_from=OS, open=I,
                    tickets=[dict(TICKET, replies=[MESSAGE], hints=[MESSAGE])], lookalikes=I),
    'error': {'version': I, 'command': S, 'error': S},
}
WORKSPACE = 'https://acme.slack.com/'
LINK = 'https://acme.slack.com/archives/C0000000000/p{}'


def r(number):
    return f'{1700000000 + 100 * number}.000100'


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

    def test_file_names_are_one_line_cut_and_at_most_ten_are_listed(self):
        files = [{'name': 'f' * 200}, {'title': 'Only a title'}, {'name': 'two\nlines'}, 'junk'] + [{'name': f'n{n}'} for n in range(21)]
        self.add(ticket(T1), dict(said(r(2), ANN, 'Files'), files=files))
        reply = self.answers_doc()['tickets'][0]['replies'][0]
        self.assertEqual(reply['files'][:4], ['f' * 80 + '...', 'Only a title', 'two lines', ''])
        self.assertEqual((len(reply['files']), reply['files_not_listed']), (10, 15))

    def test_files_that_are_not_a_list_are_none(self):
        self.add(ticket(T1), dict(said(r(2), ANN, 'Files'), files='F1'), dict(said(r(3), ANN, 'More'), files=[]))
        replies = self.answers_doc()['tickets'][0]['replies']
        self.assertEqual([(m['files'], m['files_not_listed']) for m in replies], [([], 0), ([], 0)])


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
                     ('--reply', T1, note, '--json'), (batch, '--json'), (batch, '--post', '--json')):
            with self.subTest(argv=argv):
                result = self.run_main(*argv)
                self.assertEqual(result.code, self.tickets.__doc__)
                self.assertEqual(result.out, '')
                self.assertEqual(self.slack.calls, [])


if __name__ == '__main__':
    unittest.main()
