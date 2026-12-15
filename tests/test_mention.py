"""Mentions in tickets and replies: a person is mentioned only through "to" (a batch) or --to= (a reply), by member id, after Slack
confirms who that is. Fake Slack only; the clock is fixed, so the two-week window holds every message of the channel."""
import itertools
import os
import re
import unittest
from unittest import mock

from helpers import CHANNEL, OTHER_CHANNEL, PLEASE, run_cli
from test_attach import UNNEEDED_CODE, WRONG_CODE, ImageBytes
from test_conversation import ASK, EVE, HIDDEN, KIM, OLD, OURS, PROFILES, STATE, THEIRS, ConversationTestCase, at, ours
from test_list_answers import ANN, BEN, BOT, LABEL_REFUSAL, OLD_TOP, T1, T2, lines_of, said, ticket, top
from test_setup import NO_TOKEN

FOR_TOP = top().replace('Jo Tester', 'Jo Tester \u00b7 *For:* <@U0000000003>')
BLOCK = '  [mentioned in the top-level message, each one is notified]'
STRANGER = ('this person is not in any channel this app shares with them, so Slack would notify nobody. '
            'Add them to the channel first, or tag them by hand')
TO_REFUSAL = ('Not posted: --to= takes 1 to 3 different member ids of people, separated by commas, like --to=U0123ABCD; '
              'never Slackbot, a channel or a group.')
NOTE = '*Reply* (Jo Tester): XLSX only.'
BUILDER = 'U0000000006'
PEOPLE_END = 'Anyone else: ask for their member id (in Slack: their profile, then "Copy member ID").'
TO_MESSAGE = 'ship: "to" lists 1 to 3 different member ids of people, like ["U0123ABCD"]; never Slackbot, a channel or a group'


def entry(id='ship', **extra):
    return dict({'id': id, 'top': top(), 'details': '*Details*\nWhy.'}, **extra)


class MentionTestCase(ConversationTestCase):
    def setUp(self):
        super().setUp()
        self.add(said(ASK, ANN, 'Which export formats?'), said(at(1), BEN, 'XLSX.'))
        counter = itertools.count(1)
        self.slack.respond('chat.postMessage', lambda **payload: {
            'ok': True, 'ts': f'{1700000000 + next(counter)}.000100', 'channel': CHANNEL})
        self.slack.respond('chat.getPermalink', lambda channel, message_ts, **payload: {
            'ok': True, 'permalink': f'https://example.com/{channel}/p{message_ts}'})
        self.result_path = os.path.join(self.tmp, 'batch.result.json')

    def batch(self, *tickets):
        return self.write_json('batch.json', {'tickets': list(tickets)})

    def methods(self):
        return self.slack.methods()

    def made(self, method):
        return self.slack.made(method)

    def profile_of(self, **fields):
        """Every user Slack is asked about is one person with these fields (a member of the app's workspace unless told otherwise)."""
        self.slack.respond('users.info', lambda user, **payload: {'ok': True, 'user': dict({'id': user, 'real_name': 'Zed', 'team_id': OURS}, **fields)})

    def reply(self, *flags, text=NOTE, ts=ASK):
        return self.run_main('--reply', ts, self.write('note.txt', text), *flags)

    def code_for(self, *argv):
        """The post code of a dry run made without a token. It checks nobody, so it has a code for a post that the checks refuse."""
        with mock.patch.object(self.tickets, 'token', side_effect=SystemExit('No Slack token: set it')):
            return code_of(self.run_main(*argv).out)

    def reply_code(self, *flags, text=NOTE, ts=ASK):
        return self.code_for('--reply', ts, self.write('note.txt', text), *flags)

    def shot(self):
        path = os.path.join(self.tmp, 'shot.png')
        with open(path, 'wb') as out:
            out.write(ImageBytes.png()[0])
        return path

    def assert_nothing_went_out(self):
        self.assertNotIn('chat.postMessage', self.methods())
        self.assertFalse([method for method in self.methods() if method.startswith('files.')])
        self.assertFalse(os.path.exists(self.result_path))


class MemberIdTests(MentionTestCase):
    def test_the_member_id_rule(self):
        good = ['U0123ABCD', 'W0123ABCD', 'U00', 'U' + 'A' * 20]
        bad = ['', 'U', 'U1', 'u0123abcd', 'U0123abcd', 'C0000000000', 'G0000000000', 'B0000000001', 'S0123ABCD', 'T0000000001',
               'D0123ABCD', '<@U0123ABCD>', '<!subteam^S0123ABCD>', '<!channel>', '@channel', 'here', ' U0123ABCD', 'U0123ABCD ',
               'U0123ABCD\n', 'U0123-ABCD', 'U0123ABCD,U0123ABCE', 'U' + 'A' * 21, 'U\uff10\uff11\uff12', 'U0123ABCD\u200b']
        for value in good:
            with self.subTest(good=value):
                self.assertTrue(self.tickets.MEMBER_ID(value))
        for value in bad:
            with self.subTest(bad=value):
                self.assertFalse(self.tickets.MEMBER_ID(value))

    def test_to_takes_one_to_three_different_ids(self):
        for value in ([BEN], [BEN, ANN, KIM]):
            with self.subTest(good=value):
                self.assertEqual(self.tickets.member_ids(value), value)
        for value in ([BEN, ANN, KIM, EVE], [BEN, BEN], [], BEN, [BEN, 5], ['USLACKBOT'], [[BEN]], {BEN: 1}, None, 5):
            with self.subTest(bad=value):
                self.assertIsNone(self.tickets.member_ids(value))


class BatchProblemTests(MentionTestCase):
    def test_a_bad_to_is_refused_without_its_value(self):
        self.assertEqual(self.tickets.problems([entry(to='<!channel>')]), [TO_MESSAGE])
        path = self.batch(entry(to='<!channel>'))
        for flags in ((), ('--post',)):
            with self.subTest(flags=flags):
                result = self.run_main(path, *flags)
                self.assertTrue(result.code.startswith('Not posted:\n  ship: "to" lists'), result.code)
                self.assertNotIn('<!channel>', result.code)
                self.assertEqual(self.slack.calls, [])

    def test_mentions_in_the_text_are_still_refused_beside_to(self):
        refused = {'a mention in the top': entry(to=[BEN], top=top() + ' <@U0000000003>'),
                   'a user group in the details': entry(to=[BEN], details='*Details*\n<!subteam^S0123ABCD>'),
                   'a broadcast in the details': entry(to=[BEN], details='*Details*\n<!here>')}
        for why, bad in refused.items():
            with self.subTest(why=why):
                found = self.tickets.problems([bad])
                self.assertEqual(len(found), 1, found)
                self.assertIn('nobody is mentioned in a ticket', found[0])

    def test_a_top_with_a_for_field_of_its_own_is_refused_beside_to(self):
        message = 'ship: the "For" field comes from "to"; take it out of the top-level message'
        own = [top() + '\n*For:* Ben', top() + '\nFor: Ben', top().replace('Jo Tester', 'Jo Tester \u00b7 *For:* Ben'),
               top() + '\n_For:_ Ben', top() + '\n*for:* Ben']
        for text in own:
            with self.subTest(text=text):
                self.assertEqual(self.tickets.problems([entry(to=[BEN], top=text)]), [message])
                self.assertEqual(self.tickets.problems([entry(top=text)]), [])
        waiting = top().replace('Why it matters.', 'Waiting for: legal.')
        self.assertEqual(self.tickets.problems([entry(to=[BEN], top=waiting)]), [])

    def test_the_for_field_counts_toward_the_length(self):
        top_text = '*Q: Which?*\n*Asked by:* Jo\n' + 'x' * 3458
        self.assertEqual(self.tickets.problems([entry(top=top_text, to=[BEN, ANN, KIM])]), ['ship: too long for one message'])
        self.assertEqual(self.tickets.problems([entry(top=top_text)]), [])


class TopTextTests(MentionTestCase):
    def test_the_top_as_posted(self):
        text = self.tickets.top_text
        self.assertEqual(text({'top': top(), 'to': [BEN]}), FOR_TOP)
        self.assertEqual(text({'top': top(), 'to': [BEN, ANN, KIM]}),
                         top().replace('Jo Tester', 'Jo Tester \u00b7 *For:* <@U0000000003>, <@U0000000002>, <@U0000000004>'))
        self.assertEqual(text({'top': '\n  ' + top(), 'to': [BEN]}), '\n  ' + FOR_TOP)
        self.assertEqual(text({'top': '*Q: X?*\n*Urgency:* No rush\n*Asked by:* Jo', 'to': [BEN]}),
                         '*Q: X?*\n*Urgency:* No rush \u00b7 *For:* <@U0000000003>\n*Asked by:* Jo')
        self.assertEqual(text({'top': OLD_TOP.format(question='X?'), 'to': [BEN]}),
                         OLD_TOP.format(question='X?').replace('Blocking', 'Blocking \u00b7 *For:* <@U0000000003>'))
        self.assertEqual(text({'top': top() + '\n' + PLEASE, 'to': [BEN]}), FOR_TOP + '\n' + PLEASE)

    def test_a_top_without_to_or_that_is_not_a_ticket_is_as_it_is(self):
        text = self.tickets.top_text
        self.assertEqual(text({'top': top()}), top())
        self.assertEqual(text({'top': top(), 'to': None}), top())
        self.assertEqual(text({'top': top(), 'to': []}), top())
        self.assertEqual(text({'top': 'Which formats?', 'to': [BEN]}), 'Which formats?')
        self.assertEqual(text({'top': '*Q: Which?* *Asked by:* Jo', 'to': [BEN]}), '*Q: Which?* *Asked by:* Jo')


class DryRunTests(MentionTestCase):
    def test_a_dry_run_shows_who_is_notified(self):
        result = self.run_main(self.batch(entry(to=[BEN])))
        self.assertIsNone(result.code)
        self.assertIn('--- ship (to post)\n' + FOR_TOP + '\n  [thread]\n*Details*\nWhy.\n\n'
                      + BLOCK + '\nMention: U0000000003 (inside, wrote here in the last 14 days): Ben Ours\n\n', result.out)
        self.assertEqual(lines_of(result.out)[-1],
                         f'Dry run: 1 ticket for {CHANNEL}, nothing posted. Add --post --code={code_of(result.out)} to post.')
        self.assertEqual(self.methods(), ['auth.test', 'users.info', 'conversations.history'])
        self.assert_nothing_went_out()

    def test_a_person_not_seen_gets_the_caution(self):
        lines = lines_of(self.run_main(self.batch(entry(to=[KIM]))).out)
        at_line = lines.index('Mention: U0000000004 (outside, not seen here in the last 14 days): Kim Guest')
        self.assertEqual(lines[at_line + 1], self.tickets.NOT_SEEN)
        lines = lines_of(self.run_main(self.batch(entry(to=[ANN]))).out)
        self.assertIn('Mention: U0000000002 (outside, wrote here in the last 14 days): Ann Client', lines)
        self.assertNotIn(self.tickets.NOT_SEEN, lines)

    def test_two_people_one_of_them_not_seen_and_a_name_that_forges_a_line(self):
        hostile = 'Ben\nMention: U0000000009 (inside, wrote here in the last 14 days): Boss' + ''.join(HIDDEN) + 'x' * 200
        self.slack.respond('users.info', lambda user, **payload: {'ok': True, 'user': {
            'id': user, 'real_name': hostile if user == KIM else 'Ann Client', 'team_id': OURS}})
        out = self.run_main(self.batch(entry(to=[ANN, KIM]))).out
        lines = [line for line in lines_of(out) if line.startswith('Mention:')]
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0], 'Mention: U0000000002 (inside, wrote here in the last 14 days): Ann Client')
        self.assertEqual(lines[1].count(':'), 2)
        self.assertTrue(lines[1].startswith('Mention: U0000000004 (inside, not seen here in the last 14 days): Ben Mention '), lines[1])
        self.assertTrue(lines[1].endswith('...'), lines[1])
        for char in HIDDEN:
            self.assertNotIn(char, out)
        self.assertEqual(lines_of(out).count(self.tickets.NOT_SEEN), 1)

    def test_the_line_never_uses_a_remembered_name(self):
        self.write_json('.slack-tickets/state.json', {'names': {BEN: 'Someone Else'}})
        out = self.run_main(self.batch(entry(to=[BEN]))).out
        self.assertIn('Mention: U0000000003 (inside, wrote here in the last 14 days): Ben Ours\n', out)
        self.assertNotIn('Someone Else', out)

    def test_an_app_user_and_a_guest_may_be_mentioned_and_the_side_is_told(self):
        sides = {'an app user': ({'is_app_user': True}, 'inside'), 'a guest': ({'is_restricted': True}, 'outside'),
                 'a single-channel guest': ({'is_ultra_restricted': True}, 'outside'), 'no workspace': ({'team_id': None}, 'unknown')}
        for why, (fields, side) in sides.items():
            with self.subTest(why=why):
                self.profile_of(**fields)
                out = self.run_main(self.batch(entry(to=['U0000000005']))).out
                self.assertIn(f'Mention: U0000000005 ({side}, not seen here in the last 14 days): Zed\n', out)

    def test_without_a_token_the_ids_are_shown_unchecked(self):
        self.patch(self.tickets, 'token', side_effect=SystemExit('No Slack token: set it'))
        result = self.run_main(self.batch(entry(to=[BEN])))
        self.assertIsNone(result.code)
        self.assertIn(BLOCK + '\nMention: U0000000003 (not checked)\n' + self.tickets.NOT_CHECKED + '\n', result.out)
        self.assertEqual(self.slack.calls, [])

    def test_a_batch_without_to_calls_nobody(self):
        result = self.run_main(self.batch(entry()))
        self.assertIsNone(result.code)
        self.assertEqual(self.slack.calls, [])
        self.assertNotIn('Mention', result.out)

    def test_a_top_already_posted_is_not_checked_again(self):
        self.write_json('batch.result.json', {'ship': {'ts': T1, 'channel': CHANNEL}})
        path = self.batch(entry(to=[EVE]))
        result = self.run_main(path)
        self.assertIsNone(result.code)
        self.assertIn(f'--- ship (top posted at {T1}; to post: Details)\n', result.out)
        self.assertNotIn('Mention', result.out)
        self.assertEqual(self.slack.calls, [])
        self.assertIsNone(self.run_main(path, '--post').code)
        self.assertEqual(self.methods(), ['chat.postMessage', 'chat.getPermalink'])
        self.assertEqual(self.made('chat.postMessage')[0]['text'], '*Details*\nWhy.')


class RefusalTests(MentionTestCase):
    def test_each_person_slack_will_not_let_us_notify_is_refused(self):
        deleted = {'ok': True, 'user': {'id': BEN, 'real_name': 'Zed', 'team_id': OURS, 'deleted': True}}
        a_bot = {'ok': True, 'user': {'id': BEN, 'real_name': 'Zed', 'team_id': OURS, 'is_bot': True}}
        a_stranger = {'ok': True, 'user': {'id': BEN, 'real_name': 'Zed', 'team_id': THEIRS, 'is_stranger': True}}
        table = [
            ('nobody Slack can find', [EVE], self.profile, f'{EVE}: Slack cannot find this person'),
            ('a user not visible', [EVE], self.not_visible, f'{EVE}: Slack cannot find this person'),
            ('an empty answer', [EVE], {'ok': True}, f'{EVE}: Slack cannot find this person'),
            ('a deactivated person', [BEN], deleted, f'{BEN}: this person is deactivated'),
            ('an app', [BEN], a_bot, f'{BEN}: this is an app, not a person'),
            ('this app itself', [BOT], self.profile, f'{BOT}: that is this app itself, not a person'),
            ('a stranger', [BEN], a_stranger, f'{BEN}: {STRANGER}'),
            ('a lookup that failed', ['U0000000005'], self.rate_limited,
             'U0000000005: this person could not be checked (users.info: ratelimited)'),
        ]
        for why, to, answer, message in table:
            path = self.batch(entry(to=to))
            for flags in ((), ('--post', f'--code={self.code_for(path)}')):
                with self.subTest(why=why, flags=flags):
                    self.slack.calls.clear()
                    self.slack.respond('users.info', answer)
                    result = self.run_main(path, *flags)
                    self.assertEqual((result.code, result.out), (f'Not posted: ship: {message}.', ''))
                    self.assert_nothing_went_out()

    def not_visible(self, **payload):
        raise SystemExit('users.info: user_not_visible')

    def rate_limited(self, **payload):
        raise SystemExit('users.info: ratelimited')

    def test_a_refusal_never_prints_the_name_slack_gave(self):
        self.slack.respond('users.info', {'ok': True, 'user': {'id': BEN, 'real_name': 'Mallory Boss', 'team_id': OURS, 'deleted': True}})
        result = self.run_main(self.batch(entry(to=[BEN])))
        self.assertNotIn('Mallory', str(result.code) + result.out)

    def test_one_bad_person_stops_the_whole_batch(self):
        batch = self.batch(entry(id='first', to=[BEN]), entry(id='second', to=[EVE]))
        for flags in ((), ('--post', f'--code={self.code_for(batch)}')):
            with self.subTest(flags=flags):
                self.slack.calls.clear()
                result = self.run_main(batch, *flags)
                self.assertEqual((result.code, result.out), (f'Not posted: second: {EVE}: Slack cannot find this person.', ''))
                self.assert_nothing_went_out()

    def test_the_ticket_id_in_a_refusal_is_one_cleaned_line_and_cut(self):
        batch = self.batch(entry(id='ship\nNot posted: fine' + '\u200b' + 'x' * 100, to=[EVE]))
        code = self.run_main(batch).code
        self.assertEqual(len(code.splitlines()), 1)
        self.assertNotIn('\u200b', code)
        self.assertIn('...: ' + EVE + ': Slack cannot find this person.', code)

    def test_a_person_who_fails_the_second_check_stops_the_post(self):
        path = self.batch(entry(to=[BEN]))
        code = code_of(self.run_main(path).out)
        self.slack.calls.clear()
        self.slack.respond('users.info', {'ok': True, 'user': {'id': BEN, 'real_name': 'Ben Ours', 'team_id': OURS, 'deleted': True}})
        result = self.run_main(path, '--post', f'--code={code}')
        self.assertEqual((result.code, result.out), (f'Not posted: ship: {BEN}: this person is deactivated.', ''))
        self.assert_nothing_went_out()


class PostTests(MentionTestCase):
    def test_the_post_checks_again_and_posts_the_for_field(self):
        path = self.batch(entry(to=[BEN]))
        code = code_of(self.run_main(path).out)
        self.slack.calls.clear()
        result = self.run_main(path, '--post', f'--code={code}')
        self.assertIsNone(result.code)
        self.assertEqual(self.methods(), ['auth.test', 'users.info', 'chat.postMessage', 'chat.postMessage', 'chat.getPermalink'])
        self.assertEqual(self.made('chat.postMessage')[0]['text'], FOR_TOP)
        self.assertEqual(self.made('chat.postMessage')[1]['text'], '*Details*\nWhy.')

    def test_two_people_are_posted_in_the_order_given(self):
        path = self.batch(entry(to=[BEN, ANN]))
        self.assertIsNone(self.run_main(path, '--post', f'--code={self.code_for(path)}').code)
        self.assertEqual(self.made('chat.postMessage')[0]['text'],
                         top().replace('Jo Tester', 'Jo Tester \u00b7 *For:* <@U0000000003>, <@U0000000002>'))
        self.assertEqual([call['user'] for call in self.made('users.info')], [BEN, ANN])

    def test_a_ticket_without_to_is_posted_as_before(self):
        self.assertIsNone(self.run_main(self.batch(entry()), '--post').code)
        self.assertEqual(self.methods(), ['chat.postMessage', 'chat.postMessage', 'chat.getPermalink'])
        self.assertEqual(self.made('chat.postMessage')[0]['text'], top())


class ReplyMentionTests(MentionTestCase):
    def test_a_to_that_is_not_one_to_three_different_member_ids_is_refused(self):
        bad = ['--to=', '--to=u0000000003', '--to=U0000000003,', '--to=U0000000003, U0000000002',
               '--to=U0000000003,U0000000002,U0000000004,U0000000005', '--to=U0000000003,U0000000003', '--to=<@U0000000003>',
               '--to=USLACKBOT', '--to=C0000000000', '--to=<!channel>', '--to=S0123ABCD']
        for flag in bad:
            for flags in ((), ('--post',)):
                with self.subTest(flag=flag, flags=flags):
                    result = self.reply(flag, *flags)
                    self.assertEqual((result.code, result.out), (TO_REFUSAL, ''))
                    self.assertEqual(self.slack.calls, [])

    def test_a_dry_run_shows_the_for_line_and_who_is_notified(self):
        result = self.reply('--to=U0000000003')
        self.assertIsNone(result.code)
        lines = lines_of(result.out)
        self.assertEqual(lines[2], '  Which export formats?')
        self.assertEqual(lines[3:], ['--- the reply', NOTE, '*For:* <@U0000000003>', '--- mentioned in it, each one is notified',
                                     'Mention: U0000000003 (inside, wrote here in the last 14 days): Ben Ours',
                                     f'Post code: {code_of(result.out)}', '',
                                     f'Dry run for {CHANNEL}, nothing posted. Add --post --code={code_of(result.out)} to post.'])
        self.assertEqual(self.methods(), ['conversations.replies', 'auth.test', 'users.info', 'users.info', 'conversations.history'])
        self.assert_nothing_went_out()

    def test_two_people_and_one_not_seen(self):
        lines = lines_of(self.reply(f'--to={KIM},{BEN}').out)
        self.assertEqual(lines[5], '*For:* <@U0000000004>, <@U0000000003>')
        self.assertEqual(lines[7:10], ['Mention: U0000000004 (outside, not seen here in the last 14 days): Kim Guest',
                                      'Mention: U0000000003 (inside, wrote here in the last 14 days): Ben Ours', self.tickets.NOT_SEEN])

    def test_the_people_of_a_thread_in_the_window_count_as_seen_and_those_of_an_older_thread_do_not(self):
        lines = lines_of(self.reply('--to=U0000000003').out)
        self.assertIn('Mention: U0000000003 (inside, wrote here in the last 14 days): Ben Ours', lines)
        self.reset()
        self.add(said(OLD, ANN, 'Which export formats?'), said(at(1), BEN, 'XLSX.'))
        for person, line in ((BEN, 'Mention: U0000000003 (inside, not seen here in the last 14 days): Ben Ours'),
                             (ANN, 'Mention: U0000000002 (outside, not seen here in the last 14 days): Ann Client')):
            with self.subTest(person=person):
                lines = lines_of(self.reply(f'--to={person}', ts=OLD).out)
                self.assertIn(line, lines)
                self.assertIn(self.tickets.NOT_SEEN, lines)

    def test_the_length_that_counts_is_the_text_as_posted_with_its_for_line(self):
        refusal = 'Not posted: a reply needs some text, mentions nobody and fits one message.'
        added = len('\n' + self.tickets.for_field([BEN]))
        fits = NOTE + 'x' * (3500 - added - len(NOTE))
        self.assertEqual(len(fits) + added, 3500)
        self.assertIsNone(self.reply('--to=U0000000003', text=fits).code)
        for flags in ((), ('--post', f'--code={self.reply_code("--to=U0000000003", text=fits)}')):
            with self.subTest(flags=flags):
                self.slack.calls.clear()
                result = self.reply('--to=U0000000003', *flags, text=fits + 'x')
                self.assertEqual((result.code, result.out), (refusal, ''))
                self.assertEqual(self.slack.calls, [])
        self.assertIsNone(self.reply(text=fits + 'x' * added).code)
        self.assertEqual(self.reply(text=fits + 'x' * (added + 1)).code, refusal)

    def test_a_mention_in_the_text_is_still_refused_with_to(self):
        for text in ('<@U0000000003> ' + NOTE, NOTE + ' <!here>', NOTE + ' @channel'):
            with self.subTest(text=text):
                result = self.reply('--to=U0000000003', text=text)
                self.assertTrue(result.code.startswith('Not posted: a reply needs some text'), result.code)
                self.assertEqual(self.slack.calls, [])

    def test_the_post_sends_the_for_line_last(self):
        result = self.reply('--to=U0000000003', '--post', f'--code={self.reply_code("--to=U0000000003")}')
        self.assertIsNone(result.code)
        self.assertEqual(self.made('chat.postMessage')[0]['text'], NOTE + '\n*For:* <@U0000000003>')
        self.assertEqual(self.methods(), ['conversations.replies', 'auth.test', 'users.info', 'users.info', 'chat.postMessage'])

    def test_a_reply_to_a_ticket_needs_no_label_and_gets_the_for_line(self):
        self.add(ticket(T1))
        code = self.reply_code('--to=U0000000003', text='We went ahead.', ts=T1)
        self.assertIsNone(self.reply('--to=U0000000003', '--post', f'--code={code}', text='We went ahead.', ts=T1).code)
        self.assertEqual(self.made('chat.postMessage')[0]['text'], 'We went ahead.\n*For:* <@U0000000003>')

    def test_a_reply_without_to_is_as_before(self):
        self.assertIsNone(self.reply('--post').code)
        self.assertEqual(self.methods(), ['conversations.replies', 'auth.test', 'users.info', 'chat.postMessage'])
        self.assertEqual(self.made('chat.postMessage')[0]['text'], NOTE)

    def test_a_person_who_fails_the_check_posts_nothing(self):
        self.slack.respond('users.info', lambda user, **payload: {'ok': True, 'user': {
            'id': user, 'real_name': 'Zed', 'team_id': OURS, 'deleted': user == BEN}})
        for flags in ((), ('--post', f'--code={self.reply_code("--to=U0000000003")}')):
            with self.subTest(flags=flags):
                result = self.reply('--to=U0000000003', *flags)
                self.assertEqual((result.code, result.out), (f'Not posted: {BEN}: this person is deactivated.', ''))
                self.assert_nothing_went_out()

    def test_a_lookup_that_cannot_be_made_is_refused_in_the_words_of_the_others(self):
        def answer(user, **payload):
            if user == 'U0000000005':
                raise SystemExit('users.info: ratelimited')
            return {'ok': True, 'user': PROFILES[user]}
        self.slack.respond('users.info', answer)
        for flags in ((), ('--post', f'--code={self.reply_code("--to=U0000000005")}')):
            with self.subTest(flags=flags):
                result = self.reply('--to=U0000000005', *flags)
                self.assertEqual((result.code, result.out),
                                 ('Not posted: U0000000005: this person could not be checked (users.info: ratelimited).', ''))
                self.assert_nothing_went_out()

    def test_a_person_who_fails_the_check_uploads_and_posts_nothing_with_an_image_either(self):
        path = os.path.join(self.tmp, 'shot.png')
        with open(path, 'wb') as out:
            out.write(ImageBytes.png()[0])
        shown = self.reply('--to=U0000000003', f'--attach={path}').out
        code = re.search(r'^Post code: ([0-9a-f]{16})$', shown, re.M).group(1)
        self.slack.calls.clear()
        self.slack.respond('users.info', lambda user, **payload: {'ok': True, 'user': {
            'id': user, 'real_name': 'Zed', 'team_id': OURS, 'deleted': user == BEN}})
        result = self.reply('--to=U0000000003', f'--attach={path}', '--post', f'--code={code}')
        self.assertEqual((result.code, result.out), (f'Not posted: {BEN}: this person is deactivated.', ''))
        self.assert_nothing_went_out()
        self.assertEqual(self.upload.sent, [])

    def test_the_label_rule_holds_with_to(self):
        for flags in ((), ('--post', f'--code={self.reply_code("--to=U0000000003", text="Fine text")}')):
            with self.subTest(flags=flags):
                self.slack.calls.clear()
                result = self.reply('--to=U0000000003', *flags, text='Fine text')
                self.assertEqual(result.code, LABEL_REFUSAL)
                self.assertEqual(self.methods(), ['conversations.replies'])

    def test_without_a_token_the_dry_run_shows_the_ids_unchecked_and_the_post_stops(self):
        self.patch(self.tickets, 'token', side_effect=SystemExit('No Slack token: set it'))
        result = self.reply('--to=U0000000003')
        self.assertIsNone(result.code)
        self.assertIn('*For:* <@U0000000003>\n--- mentioned in it, each one is notified\nMention: U0000000003 (not checked)\n'
                      + self.tickets.NOT_CHECKED + '\n', result.out)
        code = self.reply_code('--to=U0000000003')
        self.assertEqual(self.reply('--to=U0000000003', '--post', f'--code={code}').code, 'No Slack token: set it')
        self.assertEqual(self.slack.calls, [])


class PeopleTests(MentionTestCase):
    def profile(self, user, **payload):
        if user == BUILDER:
            return {'ok': True, 'user': {'id': user, 'real_name': 'Builder', 'team_id': OURS, 'is_bot': True}}
        return super().profile(user, **payload)

    def people(self, *flags):
        result = self.run_main('--people', *flags)
        self.assertIsNone(result.code)
        return lines_of(result.out)

    def header(self, number):
        return f'People who wrote in {CHANNEL} in the last 14 days, inside first, then newest first: {number}'

    def test_the_people_who_wrote_lately_are_listed_newest_first(self):
        self.add(said(at(5), KIM, 'Can I get access?'))
        self.add(said(at(6), BUILDER, 'Build passed'))
        self.add(ours(at(7)))
        self.add(said(at(8), EVE, 'Hello'))
        self.assertEqual(self.people(), [self.header(3), '- U0000000003 (inside): Ben Ours', '- U0000000004 (outside): Kim Guest',
                                         '- U0000000002 (outside): Ann Client', PEOPLE_END])
        self.assertEqual(self.methods(), ['auth.test', 'conversations.history'] + ['users.info'] * 5)
        self.assertEqual([call['user'] for call in self.made('users.info')], [EVE, BUILDER, KIM, BEN, ANN])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, '.slack-tickets')))

    def test_apps_this_app_slackbot_the_deactivated_strangers_and_unknown_ids_are_left_out(self):
        gone = 'U0000000005'
        table = (('a deactivated person', gone, {'real_name': 'Zed', 'team_id': OURS, 'deleted': True}),
                 ('a stranger', gone, {'real_name': 'Zed', 'team_id': THEIRS, 'is_stranger': True}),
                 ('an app', gone, {'real_name': 'Zed', 'team_id': OURS, 'is_bot': True}),
                 ('nobody Slack can find', EVE, None),
                 ('slackbot', 'USLACKBOT', {'real_name': 'Slackbot', 'team_id': OURS}),
                 ('this app', BOT, {'real_name': 'Tickets', 'team_id': OURS}))

        for why, who, fields in table:
            def answer(user, fields=fields, target=who, **payload):
                if user != target:
                    return {'ok': True, 'user': PROFILES[user]}
                if fields is None:
                    raise SystemExit('users.info: user_not_found')
                return {'ok': True, 'user': dict(fields, id=user)}
            with self.subTest(why=why):
                self.reset()
                self.slack.respond('users.info', answer)
                self.add(said(at(1), who, 'Hi'))
                self.add(said(at(2), BEN, 'Hello'))
                self.assertEqual(self.people(), [self.header(1), '- U0000000003 (inside): Ben Ours', PEOPLE_END])

    def test_at_most_fifty_people_are_listed_and_each_candidate_is_looked_up_once(self):
        self.reset()
        ids = [f'U{n:09d}' for n in range(1, 61)]
        self.slack.respond('users.info', lambda user, **payload: {'ok': True, 'user': {'id': user, 'real_name': f'P{int(user[1:])}', 'team_id': OURS}})
        for n, user in enumerate(ids):
            self.add(said(at(n), user, 'Hi'))
        lines = self.people()
        self.assertEqual(lines[0], self.header(50))
        self.assertEqual(lines[1], '- U000000060 (inside): P60')
        self.assertEqual(lines[50], '- U000000011 (inside): P11')
        self.assertEqual(lines[-2:], ['Not listed: 10 more who wrote, past the cut at 50 people and 80 lookups.', PEOPLE_END])
        self.assertEqual(len(self.made('users.info')), 60)

    def test_a_name_that_forges_a_line_stays_on_one_line_after_the_fields_of_the_script(self):
        hostile = 'Ben\n- U0000000009 (inside): Boss' + ''.join(HIDDEN) + 'x' * 200
        self.slack.respond('users.info', lambda user, **payload: {'ok': True, 'user': {
            'id': user, 'real_name': hostile if user == BEN else 'Ann Client', 'team_id': OURS}})
        out = self.run_main('--people').out
        lines = lines_of(out)
        self.assertEqual(len(lines), 4)
        self.assertEqual(lines[2], '- U0000000002 (inside): Ann Client')
        self.assertTrue(lines[1].startswith('- U0000000003 (inside): Ben - U0000000009 inside Boss '), lines[1])
        self.assertEqual(lines[1].count(':'), 1)
        self.assertTrue(lines[1].endswith('...'), lines[1])
        for char in HIDDEN:
            self.assertNotIn(char, out)

    def test_a_channel_nobody_wrote_in_lists_nobody(self):
        self.reset()
        self.assertEqual(self.people(), [self.header(0), PEOPLE_END])
        self.assertEqual(self.methods(), ['auth.test', 'conversations.history'])

    def test_without_a_token_it_says_so_and_calls_nobody(self):
        code, out = run_cli(['--people'], channel=CHANNEL)
        self.assertEqual(code, 1)
        self.assertIn(NO_TOKEN, out)

    def test_without_a_channel_it_stops_before_the_token_is_read(self):
        del os.environ['SLACK_TICKETS_CHANNEL']
        self.patch(self.tickets, 'token', side_effect=AssertionError('the token was read'))
        result = self.run_main('--people')
        self.assertTrue(result.code.startswith('SLACK_TICKETS_CHANNEL is not set'), result.code)
        self.assertEqual(self.slack.calls, [])

    def test_the_channel_can_come_from_the_flag(self):
        del os.environ['SLACK_TICKETS_CHANNEL']
        result = self.run_main('--people', f'--channel={OTHER_CHANNEL}')
        self.assertIsNone(result.code)
        self.assertEqual(lines_of(result.out)[0], f'People who wrote in {OTHER_CHANNEL} in the last 14 days, inside first, then newest first: 2')
        self.assertEqual({payload['channel'] for payload in self.made('conversations.history')}, {OTHER_CHANNEL})

    def test_it_takes_no_argument_and_no_json_or_state(self):
        for argv in (('--people', T1), ('--people', '--json'), ('--people', '--state=x'), ('--people', '--to=U0000000003'),
                     ('--people', f'--attach={T1}'), ('--people', '--reply', T1, T1)):
            with self.subTest(argv=argv):
                result = self.run_main(*argv)
                self.assertEqual((result.code, result.out), (self.tickets.__doc__, ''))
                self.assertEqual(self.slack.calls, [])


class ReadingTests(MentionTestCase):
    def setUp(self):
        super().setUp()
        self.reset()

    def remember(self, names):
        self.write_json(STATE, {'names': names})

    def listed(self):
        result = self.run_main('--list')
        self.assertIsNone(result.code)
        return lines_of(result.out)

    def answered(self, *flags):
        result = self.run_main('--answers', '--all', '--peek', *flags)
        self.assertIsNone(result.code)
        return lines_of(result.out)

    def test_addressed_reads_the_ids_of_the_for_field_only(self):
        table = {
            'one person': (FOR_TOP, [BEN]),
            'a label beside the id': (FOR_TOP.replace('<@U0000000003>', '<@U0000000003|The Boss>'), [BEN]),
            'three people in order': (top().replace('Jo Tester', 'Jo Tester \u00b7 *For:* <@U0000000003>, <@U0000000002>, <@U0000000004>'),
                                      [BEN, ANN, KIM]),
            'a fourth is left out': (top().replace('Jo Tester', 'Jo Tester \u00b7 *For:* <@U0000000003> <@U0000000002> '
                                                   '<@U0000000004> <@U0000000005>'), [BEN, ANN, KIM]),
            'each once': (top().replace('Jo Tester', 'Jo Tester \u00b7 *For:* <@U0000000003> <@U0000000003|Ben> <@U0000000002>'), [BEN, ANN]),
            'a field of its own line': (top() + '\nFor: <@U0000000003>', [BEN]),
            'plain words': (top().replace('Jo Tester', 'Jo Tester \u00b7 *For:* Ben'), []),
            'a channel mention': (top().replace('Jo Tester', 'Jo Tester \u00b7 *For:* <!channel>'), []),
            'a mention in another field': (top().replace('Why it matters.', 'Ask <@U0000000003>.'), []),
            'a mention in the question': (top('Is <@U0000000003> there?'), []),
            'a label that is not an id': (FOR_TOP.replace('<@U0000000003>', '<@Ben>'), []),
            'the old format': (OLD_TOP.format(question='Which?'), []),
            'no field': (top(), []),
        }
        for why, (text, expected) in table.items():
            with self.subTest(why=why):
                self.assertEqual(self.tickets.addressed(ticket(T1, text)), expected)

    def test_the_list_says_who_a_ticket_is_for_and_makes_no_new_call(self):
        self.add(ticket(T1, FOR_TOP))
        self.remember({BEN: 'Ben Ours'})
        line = self.listed()[1]
        self.assertTrue(line.endswith(f' by Jo Tester; for Ben Ours; thread 0, no reply yet; ts {T1}]'), line)
        self.assertEqual(self.methods(), ['conversations.history'])

    def test_the_list_shows_the_id_while_the_name_is_not_remembered(self):
        self.add(ticket(T1, FOR_TOP.replace('<@U0000000003>', '<@U0000000003|The Boss>, <@U0000000002>')))
        line = self.listed()[1]
        self.assertIn('; for U0000000003, U0000000002; thread 0', line)
        self.assertNotIn('The Boss', line)
        self.assertEqual(self.methods(), ['conversations.history'])

    def test_a_ticket_without_a_for_field_is_listed_as_before(self):
        self.add(ticket(T1))
        self.add(ticket(T2, OLD_TOP.format(question='Which?')))
        for line in self.listed()[1:3]:
            self.assertNotIn('; for', line)
            self.assertRegex(line, r'; thread 0, no reply yet; ts \d{10}\.\d{6}\]$')

    def test_answers_shows_who_a_ticket_is_for_after_the_route(self):
        self.add(ticket(T1, FOR_TOP), {'ts': at(1), 'user': BOT, 'text': '*Details*\nWhy.\n*Tracked in:* app#12'}, said(at(2), ANN, 'Fine.'))
        lines = self.answered()
        self.assertEqual(lines[0], '[open] Q: Can we ship on Friday?')
        self.assertTrue(lines[1].endswith(f' | ts {T1} | route app#12 | for Ben Ours'), lines[1])
        self.assertEqual('\n'.join(lines).count('Ben Ours'), 1)
        self.assertEqual([call['user'] for call in self.made('users.info')], [BEN, ANN])

    def test_answers_without_a_route_or_a_for_field_prints_as_before(self):
        self.add(ticket(T1, FOR_TOP), said(at(1), ANN, 'Fine.'))
        self.add(ticket(T2, top('Next?')), said(at(3), ANN, 'Fine.'))
        first, second = [line for line in self.answered() if ' | ts ' in line]
        self.assertTrue(first.endswith(f' | ts {T1} | for Ben Ours'), first)
        self.assertTrue(second.endswith(f' | ts {T2}'), second)

    def test_the_for_field_comes_before_the_poster_mark(self):
        self.add(ticket(T1, FOR_TOP, user=ANN, bot_id=None), said(at(1), ANN, 'Fine.'))
        line = self.answered()[1]
        self.assertTrue(line.endswith(f" | ts {T1} | for Ben Ours | posted from a person's account (Ann Client)"), line)

    def test_a_hand_written_field_is_read_but_never_trusted(self):
        junk = ''.join(HIDDEN)
        text = (f'*Q: Who?*\n*Asked by:* Ann \u00b7 *For:* <@U0000000003|The{junk}Boss> <@U0000000002> <@U0000000003> '
                '<@U0000000004> <@U0000000005>')
        self.add(ticket(T1, text, user=ANN, bot_id=None), said(at(1), ANN, 'Fine.'))
        out = '\n'.join(self.answered())
        self.assertIn('| for Ben Ours, Ann Client, Kim Guest', out)
        self.assertNotIn('Boss', out)
        for char in HIDDEN:
            self.assertNotIn(char, out)
        self.assertEqual(self.made('users.info')[0]['user'], BEN)

    def test_a_mention_of_everyone_is_no_person(self):
        self.add(ticket(T1, top().replace('Jo Tester', 'Jo Tester \u00b7 *For:* <!channel> <!subteam^S0123ABCD>')), said(at(1), ANN, 'Fine.'))
        self.assertNotIn(' | for', self.answered()[1])
        self.assertNotIn('; for', self.listed()[1])

    def test_the_thread_prints_the_mention_once_through_the_text(self):
        self.add(ticket(T1, FOR_TOP), said(at(1), ANN, 'Fine.'))
        self.remember({BEN: 'Ben Ours'})
        out = self.run_main('--thread', T1).out
        self.assertEqual(out.count('*For:* @Ben Ours'), 1)
        self.assertNotIn('; for', out)
        self.assertNotIn('| for', out)


class MainTests(MentionTestCase):
    def test_main_refuses_to_with_a_batch(self):
        path = self.batch(entry())
        for argv in ((path, '--to=U0000000003'), (path, '--post', '--to=U0000000003')):
            with self.subTest(argv=argv):
                result = self.run_main(*argv)
                self.assertEqual((result.code, result.out), (self.tickets.__doc__, ''))
                self.assertEqual(self.slack.calls, [])

    def test_main_refuses_to_where_it_makes_no_sense(self):
        note, to = self.write('note.txt', NOTE), '--to=U0000000003'
        path = self.batch(entry())
        for argv in (('--list', to), ('--answers', to), ('--answers', '--all', to), ('--talk', to), ('--thread', T1, to),
                     ('--close', T1, to), ('--reopen', T1, to), ('--check', to), ('--setup', to), ('--sources', to),
                     ('--sources-template', to), (path, to), (path, '--post', to), ('--list', '--json', to),
                     ('--answers', '--state=watcher', to), ('--people', to), ('--reply', T1, note, '--close', T1, to),
                     ('--reply', T1, note, to, '--to=U0000000002'), ('--reply', T1, note, to, '--json')):
            with self.subTest(argv=argv):
                result = self.run_main(*argv)
                self.assertEqual((result.code, result.out), (self.tickets.__doc__, ''))
                self.assertEqual(self.slack.calls, [])


CODE_LINE = re.compile(r'^Post code: ([0-9a-f]{16})$', re.M)
MISSING_BATCH_CODE = 'Not posted: this batch carries a mention, so --post needs --code=<code>, the post code its dry run printed.'
MISSING_REPLY_CODE = 'Not posted: this reply carries a mention, so --post needs --code=<code>, the post code its dry run printed.'
LINK = 'https://example.com/C0000000000/p{}'
TOO_MANY = 'Not posted: this batch would mention {} different people; at most 10 in one batch. Post it in parts.'


def code_of(out):
    return CODE_LINE.search(out).group(1)


def crowd(first, last):
    """Member ids that no fixture knows, one per number."""
    return [f'U{n:09d}' for n in range(first, last)]


class BoundToTheDryRunTests(MentionTestCase):
    def test_a_dry_run_that_mentions_prints_the_post_code_and_names_it_in_the_closing_line(self):
        out = self.run_main(self.batch(entry(to=[BEN]))).out
        code = code_of(out)
        self.assertEqual(lines_of(out)[-1], f'Dry run: 1 ticket for {CHANNEL}, nothing posted. Add --post --code={code} to post.')
        self.assertEqual(code_of(self.run_main(self.batch(entry(to=[BEN]))).out), code)
        self.assertNotEqual(code_of(self.run_main(self.batch(entry(to=[ANN]))).out), code)

    def test_a_batch_that_mentions_posts_nothing_without_the_right_code(self):
        path = self.batch(entry(to=[BEN]))
        code = code_of(self.run_main(path).out)
        self.slack.calls.clear()
        for flags, message in (((), MISSING_BATCH_CODE), (('--code=' + '0' * 16,), WRONG_CODE)):
            with self.subTest(flags=flags):
                result = self.run_main(path, '--post', *flags)
                self.assertEqual((result.code, result.out), (message, ''))
                self.assertNotIn(code, str(result.code))
                self.assertEqual(self.slack.calls, [])
                self.assert_nothing_went_out()

    def test_a_to_changed_after_the_dry_run_makes_its_code_stale(self):
        code = code_of(self.run_main(self.batch(entry(to=[BEN]))).out)
        self.slack.calls.clear()
        result = self.run_main(self.batch(entry(to=[ANN])), '--post', f'--code={code}')
        self.assertEqual((result.code, result.out), (WRONG_CODE, ''))
        self.assertEqual(self.slack.calls, [])
        self.assert_nothing_went_out()

    def test_the_dry_runs_code_posts_it_and_the_post_says_who_was_mentioned_under_each_link(self):
        path = self.batch(entry(id='ship', to=[BEN, ANN]), entry(id='plain', top=top('Next?')), entry(id='last', top=top('Last?'), to=[KIM]))
        code = code_of(self.run_main(path).out)
        self.slack.calls.clear()
        result = self.run_main(path, '--post', f'--code={code}')
        self.assertIsNone(result.code)
        self.assertEqual(lines_of(result.out), [
            'Mentioned: U0000000003 (inside): Ben Ours', 'Mentioned: U0000000002 (outside): Ann Client',
            'ship: ' + LINK.format('1700000001.000100'),
            'plain: ' + LINK.format('1700000003.000100'),
            'Mentioned: U0000000004 (outside): Kim Guest', 'last: ' + LINK.format('1700000005.000100'),
            f'Posted 3 tickets. Results: {self.result_path}'])

    def test_who_was_mentioned_is_said_as_soon_as_the_top_is_posted_even_when_the_details_are_refused(self):
        path = self.batch(entry(to=[BEN, ANN]))
        code = code_of(self.run_main(path).out)
        self.slack.calls.clear()
        self.slack.respond('chat.postMessage', {'ok': True, 'ts': T1, 'channel': CHANNEL},
                           self.refused_post)
        result = self.run_main(path, '--post', f'--code={code}')
        self.assertEqual(result.code, 'chat.postMessage: is_archived')
        self.assertEqual(lines_of(result.out), ['Mentioned: U0000000003 (inside): Ben Ours', 'Mentioned: U0000000002 (outside): Ann Client'])
        self.assertEqual(self.read_json('batch.result.json'), {'ship': {'ts': T1, 'channel': CHANNEL}})
        self.assertNotIn('Mentioned:', self.run_main(path).out)

    def refused_post(self, **payload):
        raise self.tickets.Refused('chat.postMessage: is_archived', 'is_archived')

    def test_a_ticket_whose_top_is_posted_needs_no_code_and_a_code_is_still_refused_there(self):
        self.write_json('batch.result.json', {'ship': {'ts': T1, 'channel': CHANNEL}})
        path = self.batch(entry(to=[EVE]))
        out = self.run_main(path).out
        self.assertNotIn('Post code:', out)
        self.assertEqual(lines_of(out)[-1], f'Dry run: 1 ticket for {CHANNEL}, nothing posted. Add --post to post.')
        self.assertEqual(self.run_main(path, '--post', '--code=' + '0' * 16).code, UNNEEDED_CODE)
        result = self.run_main(path, '--post')
        self.assertIsNone(result.code)
        self.assertNotIn('Mentioned:', result.out)

    def test_a_batch_without_to_needs_no_code_and_takes_none(self):
        path = self.batch(entry())
        self.assertNotIn('Post code:', self.run_main(path).out)
        self.assertEqual(self.run_main(path, '--post', '--code=' + '0' * 16).code, UNNEEDED_CODE)
        self.assertEqual(self.slack.calls, [])
        result = self.run_main(path, '--post')
        self.assertIsNone(result.code)
        self.assertNotIn('Mentioned:', result.out)

    def test_an_image_and_a_mention_are_both_named_when_the_code_is_missing(self):
        shot = self.shot()
        path = self.batch(entry(to=[BEN], attach=shot))
        code_of(self.run_main(path).out)
        self.assertEqual(self.run_main(path, '--post').code,
                         'Not posted: this batch carries an image and a mention, so --post needs --code=<code>, the post code its dry run printed.')
        self.slack.calls.clear()
        self.assertEqual(self.run_main(self.batch(entry(attach=shot)), '--post').code,
                         'Not posted: this batch carries an image, so --post needs --code=<code>, the post code its dry run printed.')

    def test_a_reply_that_mentions_prints_the_post_code_and_names_it_in_the_closing_line(self):
        result = self.reply('--to=U0000000003')
        code = code_of(result.out)
        lines = lines_of(result.out)
        self.assertEqual(lines[-3:], [f'Post code: {code}', '', f'Dry run for {CHANNEL}, nothing posted. Add --post --code={code} to post.'])
        self.assertEqual(code_of(self.reply('--to=U0000000003').out), code)
        self.assertNotEqual(code_of(self.reply('--to=U0000000002').out), code)

    def test_a_reply_that_mentions_posts_nothing_without_the_right_code(self):
        reply = self.reply
        code = code_of(reply('--to=U0000000003').out)
        self.slack.calls.clear()
        for flags, message in (((), MISSING_REPLY_CODE), (('--code=' + '0' * 16,), WRONG_CODE)):
            with self.subTest(flags=flags):
                result = reply('--to=U0000000003', '--post', *flags)
                self.assertEqual((result.code, result.out), (message, ''))
                self.assertEqual(self.slack.calls, [])
        for changed in (dict(flag='--to=U0000000002'), dict(flag='--to=U0000000003', text=NOTE + ' More.')):
            with self.subTest(changed=changed):
                result = reply(changed['flag'], '--post', f'--code={code}', **({'text': changed['text']} if 'text' in changed else {}))
                self.assertEqual((result.code, result.out), (WRONG_CODE, ''))
                self.assertEqual(self.slack.calls, [])

    def test_a_reply_with_the_dry_runs_code_posts_and_says_who_was_mentioned_first(self):
        reply = self.reply
        code = code_of(reply('--to=U0000000003,U0000000004').out)
        self.slack.calls.clear()
        result = reply('--to=U0000000003,U0000000004', '--post', f'--code={code}')
        self.assertIsNone(result.code)
        lines = lines_of(result.out)
        self.assertEqual(lines[:2], ['Mentioned: U0000000003 (inside): Ben Ours', 'Mentioned: U0000000004 (outside): Kim Guest'])
        self.assertTrue(lines[2].startswith('It starts with: '), lines[2])
        self.assertTrue(lines[-1].startswith(f'Replied in the thread of {ASK} ('), lines[-1])
        self.assertEqual(self.made('chat.postMessage')[0]['text'], NOTE + '\n*For:* <@U0000000003>, <@U0000000004>')

    def test_a_reply_without_to_needs_no_code_and_takes_none(self):
        reply = self.reply
        self.assertNotIn('Post code:', reply().out)
        self.assertEqual(reply('--post', '--code=' + '0' * 16).code, UNNEEDED_CODE)
        result = reply('--post')
        self.assertIsNone(result.code)
        self.assertNotIn('Mentioned:', result.out)
        self.assertEqual(self.made('chat.postMessage')[0]['text'], NOTE)

    def test_a_reply_with_an_image_prints_one_post_code_line(self):
        out = self.reply(f'--attach={self.shot()}').out
        self.assertEqual(out.count('Post code:'), 1)
        self.assertEqual(lines_of(out)[-1], f'Dry run for {CHANNEL}, nothing posted. Add --post --code={code_of(out)} to post.')


class BatchLimitTests(MentionTestCase):
    def setUp(self):
        super().setUp()
        self.profile_of()

    def test_a_person_named_in_several_tickets_is_looked_up_once_per_run(self):
        path = self.batch(entry(id='a', to=[BEN, ANN]), entry(id='b', top=top('Next?'), to=[ANN, BEN]), entry(id='c', top=top('Last?'), to=[BEN]))
        code = code_of(self.run_main(path).out)
        self.assertEqual([call['user'] for call in self.made('users.info')], [BEN, ANN])
        self.slack.calls.clear()
        self.assertIsNone(self.run_main(path, '--post', f'--code={code}').code)
        self.assertEqual([call['user'] for call in self.made('users.info')], [BEN, ANN])
        self.assertEqual(self.methods().count('auth.test'), 1)

    def test_more_than_ten_different_people_are_refused_before_any_lookup(self):
        people = crowd(100, 111)
        path = self.batch(*[entry(id=f't{n}', top=top(f'Q{n}?'), to=people[3 * n:3 * n + 3]) for n in range(4)])
        for flags in ((), ('--post',), ('--post', '--code=' + '0' * 16)):
            with self.subTest(flags=flags):
                result = self.run_main(path, *flags)
                self.assertEqual((result.code, result.out), (TOO_MANY.format(11), ''))
                self.assertEqual(self.slack.calls, [])
                self.assertFalse(os.path.exists(self.result_path))

    def test_ten_different_people_are_allowed_and_a_repeat_counts_once(self):
        people = crowd(100, 110)
        path = self.batch(*[entry(id=f't{n}', top=top(f'Q{n}?'), to=people[3 * n:3 * n + 3] or [people[0]]) for n in range(5)])
        result = self.run_main(path)
        self.assertIsNone(result.code)
        self.assertIn('Mentions: 11 in 5 tickets, 10 different people.', lines_of(result.out))

    def test_only_the_tickets_this_run_would_post_count(self):
        people = crowd(100, 111)
        self.write_json('batch.result.json', {'t3': {'ts': T1, 'channel': CHANNEL}})
        path = self.batch(*[entry(id=f't{n}', top=top(f'Q{n}?'), to=people[3 * n:3 * n + 3]) for n in range(4)])
        result = self.run_main(path)
        self.assertIsNone(result.code)
        self.assertIn('Mentions: 9 in 3 tickets, 9 different people.', lines_of(result.out))

    def test_the_dry_run_totals_the_mentions_right_before_its_last_line(self):
        path = self.batch(entry(id='a', to=[BEN, ANN]), entry(id='b', top=top('Next?'), to=[BEN]), entry(id='c', top=top('Last?')))
        lines = lines_of(self.run_main(path).out)
        code = code_of('\n'.join(lines))
        self.assertEqual(lines[-3:], [f'Post code: {code}', 'Mentions: 3 in 2 tickets, 2 different people.',
                                      f'Dry run: 3 tickets for {CHANNEL}, nothing posted. Add --post --code={code} to post.'])
        one = lines_of(self.run_main(self.batch(entry(to=[BEN]))).out)
        self.assertIn('Mentions: 1 in 1 ticket, 1 different person.', one)

    def test_the_totals_are_left_out_when_nobody_would_be_mentioned(self):
        self.assertNotIn('Mentions:', self.run_main(self.batch(entry())).out)
        self.write_json('batch.result.json', {'ship': {'ts': T1, 'channel': CHANNEL}})
        self.assertNotIn('Mentions:', self.run_main(self.batch(entry(to=[BEN]))).out)


class WroteHereTests(MentionTestCase):
    def leave(self, ts, user=KIM, subtype='channel_leave'):
        return {'ts': ts, 'user': user, 'subtype': subtype, 'text': f'<@{user}> has left the channel'}

    def mention(self, user=KIM):
        return self.run_main(self.batch(entry(to=[user]))).out

    def wrote(self, user=KIM):
        return f'Mention: {user} (outside, wrote here in the last 14 days): Kim Guest' in lines_of(self.mention(user))

    def test_a_person_who_only_joined_did_not_write(self):
        self.add({'ts': at(5), 'user': KIM, 'subtype': 'channel_join', 'text': '<@U0000000004> has joined the channel'})
        self.assertIn('Mention: U0000000004 (outside, not seen here in the last 14 days): Kim Guest', lines_of(self.mention()))
        self.assertEqual(self.run_main('--people').out.count(KIM), 0)

    def test_the_subtypes_that_are_not_a_person_writing_do_not_count_and_these_do(self):
        for subtype, counts in (('channel_topic', False), ('channel_name', False), ('bot_message', False), ('me_message', False),
                                ('file_share', True), ('thread_broadcast', True), (None, True)):
            with self.subTest(subtype=subtype):
                self.reset()
                self.add(said(ASK, ANN, 'Which export formats?'))
                self.add(dict(said(at(5), KIM, 'x'), **({'subtype': subtype} if subtype else {})))
                self.assertEqual(self.wrote(), counts)
                self.assertEqual(f'- {KIM} (outside): Kim Guest' in lines_of(self.run_main('--people').out), counts)

    def test_a_person_who_left_after_writing_is_not_seen_and_is_not_listed(self):
        self.add(said(at(5), KIM, 'Can I get access?'))
        self.assertTrue(self.wrote())
        self.add(self.leave(at(6)))
        self.assertIn('Mention: U0000000004 (outside, not seen here in the last 14 days): Kim Guest', lines_of(self.mention()))
        people = lines_of(self.run_main('--people').out)
        self.assertNotIn(KIM, ' '.join(people))
        self.assertEqual(people[0].rsplit(': ', 1)[1], '2')

    def test_a_private_channel_leave_counts_too(self):
        self.add(said(at(5), KIM, 'Hi'))
        self.add(self.leave(at(6), subtype='group_leave'))
        self.assertFalse(self.wrote())

    def test_a_person_who_wrote_after_leaving_is_seen_again(self):
        self.add(said(at(5), KIM, 'Hi'))
        self.add(self.leave(at(6)))
        self.add(said(at(7), KIM, 'I am back'))
        self.assertTrue(self.wrote())
        self.assertIn(f'- {KIM} (outside): Kim Guest', lines_of(self.run_main('--people').out))

    def test_a_leave_newer_than_what_can_be_proved_of_their_writing_counts_even_when_someone_else_replied_later(self):
        for why, thread in (('a replier', (said(at(5), ANN, 'Q'), said(at(6), KIM, 'A'), said(at(8), BEN, 'B'))),
                            ('the author', (said(at(5), KIM, 'Q'), said(at(6), ANN, 'A'), said(at(8), BEN, 'B')))):
            with self.subTest(why=why):
                self.reset()
                self.add(said(ASK, ANN, 'Which export formats?'))
                self.add(*thread)
                self.add(self.leave(at(7)))
                self.assertFalse(self.wrote())
                self.assertEqual(self.run_main('--people').out.count(KIM), 0)

    def test_someone_who_left_does_not_count_as_seen_for_a_reply_in_their_old_thread(self):
        self.reset()
        self.add(said(OLD, KIM, 'Which export formats?'))
        self.add(self.leave(at(2)))
        lines = lines_of(self.reply('--to=U0000000004', ts=OLD).out)
        self.assertIn('Mention: U0000000004 (outside, not seen here in the last 14 days): Kim Guest', lines)


class PeopleOrderTests(MentionTestCase):
    """--people in the order that puts a stranger who copied a name last, and with the failures and flags that follow."""
    UNKNOWN_ID = 'U0000000005'

    def setUp(self):
        super().setUp()
        self.reset()

    def named(self, names, **by_user):
        def answer(user, **payload):
            if user in by_user and isinstance(by_user[user], BaseException):
                raise by_user[user]
            fields = {'team_id': OURS, 'real_name': names.get(user, 'Zed')}
            fields.update(by_user.get(user, {}))
            return {'ok': True, 'user': dict(fields, id=user)}
        self.slack.respond('users.info', answer)

    def people(self, *flags):
        result = self.run_main('--people', *flags)
        self.assertIsNone(result.code)
        return lines_of(result.out)

    def test_inside_comes_first_then_outside_then_unknown_and_newest_first_within_each(self):
        self.named({ANN: 'Ann Client', BEN: 'Ben Ours', KIM: 'Kim Guest', 'U0000000006': 'Cy Ours'},
                   **{ANN: {'team_id': THEIRS}, KIM: {'is_restricted': True}, self.UNKNOWN_ID: {'team_id': None}})
        for n, user in enumerate((BEN, 'U0000000006', ANN, self.UNKNOWN_ID, KIM)):
            self.add(said(at(n), user, 'Hi'))
        rows = self.people()[1:-1]
        self.assertEqual(rows, ['- U0000000006 (inside): Cy Ours', '- U0000000003 (inside): Ben Ours', '- U0000000004 (outside): Kim Guest',
                                '- U0000000002 (outside): Ann Client', '- U0000000005 (unknown): Zed'])

    def test_the_author_of_a_thread_is_ranked_by_their_own_message_and_a_replier_by_the_last_reply(self):
        self.named({ANN: 'Ann Client', BEN: 'Ben Ours', 'U0000000006': 'Cy Ours'}, **{ANN: {'team_id': OURS}})
        self.add(said(at(1), ANN, 'Which formats?'), said(at(9), BEN, 'XLSX.'))
        self.add(said(at(5), 'U0000000006', 'Hello'))
        self.assertEqual(self.people()[1:-1], ['- U0000000003 (inside): Ben Ours', '- U0000000006 (inside): Cy Ours',
                                               '- U0000000002 (inside): Ann Client'])

    def test_people_who_show_the_same_name_are_marked_and_the_others_are_not(self):
        self.named({BEN: 'Ben Ours', KIM: 'Ben Ours', ANN: 'Ann Client', 'U0000000006': '\uff22en  OURS'}, **{KIM: {'is_restricted': True}})
        for n, user in enumerate((BEN, KIM, ANN, 'U0000000006')):
            self.add(said(at(n), user, 'Hi'))
        lines = self.people()
        self.assertEqual(lines[1:-1], ['- U0000000006 (inside, 3 people show this name): Ben OURS',
                                       '- U0000000002 (inside): Ann Client',
                                       '- U0000000003 (inside, 3 people show this name): Ben Ours',
                                       '- U0000000004 (outside, 3 people show this name): Ben Ours'])

    def test_one_person_whose_lookup_fails_is_left_out_and_counted(self):
        self.named({BEN: 'Ben Ours', KIM: 'Kim Guest'}, **{ANN: SystemExit('users.info: ratelimited')})
        for n, user in enumerate((BEN, ANN, KIM)):
            self.add(said(at(n), user, 'Hi'))
        lines = self.people()
        self.assertEqual(lines, [f'People who wrote in {CHANNEL} in the last 14 days, inside first, then newest first: 2',
                                 '- U0000000004 (inside): Kim Guest', '- U0000000003 (inside): Ben Ours',
                                 'Not checked: 1 person (Slack did not answer for them).', PEOPLE_END])
        self.slack.calls.clear()
        self.named({}, **{ANN: SystemExit('users.info: ratelimited'), BEN: OSError('down')})
        self.assertIn('Not checked: 2 people (Slack did not answer for them).', self.people())

    def test_a_refusal_by_slack_stops_the_command_with_its_message_and_a_failure_to_reach_it_is_counted(self):
        for n, user in enumerate((BEN, ANN)):
            self.add(said(at(n), user, 'Hi'))
        self.slack.refuse('users.info', 'missing_scope')
        result = self.run_main('--people')
        self.assertEqual((result.code, result.out), ('users.info: missing_scope', ''))
        self.named({BEN: 'Ben Ours'}, **{ANN: self.tickets.Refused('users.info: user_not_found', 'user_not_found')})
        self.assertEqual(self.people()[1:-1], ['- U0000000003 (inside): Ben Ours'])
        self.named({BEN: 'Ben Ours'}, **{ANN: SystemExit('users.info: HTTP 500')})
        self.assertIn('Not checked: 1 person (Slack did not answer for them).', self.people())

    def test_the_cap_counts_the_rows_that_are_printed_and_not_the_apps_and_the_deactivated(self):
        self.named({}, **{f'U{n:09d}': {'is_bot': True} for n in range(100, 115)})
        for n in range(60):
            self.add(said(at(n), f'U{n + 100:09d}', 'Hi'))
        lines = self.people()
        self.assertEqual(lines[0].rsplit(': ', 1)[1], '45')
        self.assertEqual(len(lines), 1 + 45 + 1)
        self.assertEqual(len(self.made('users.info')), 60)

    def test_at_most_eighty_lookups_and_the_not_listed_line_counts_what_was_left_out(self):
        self.named({})
        for n in range(120):
            self.add(said(at(n), f'U{n + 100:09d}', 'Hi'))
        lines = self.people()
        self.assertEqual(len(self.made('users.info')), 80)
        self.assertEqual(lines[0].rsplit(': ', 1)[1], '50')
        self.assertEqual(lines[-2], 'Not listed: 70 more who wrote, past the cut at 50 people and 80 lookups.')

    def test_the_rows_that_are_cut_are_the_last_in_the_order_and_not_necessarily_the_oldest(self):
        self.named({}, **{f'U{n:09d}': {'team_id': THEIRS} for n in range(200, 205)})
        for n in range(55):
            self.add(said(at(n), f'U{n + 100:09d}', 'Hi'))
        for n in range(5):
            self.add(said(at(100 + n), f'U{n + 200:09d}', 'Hi'))
        lines = self.people()
        self.assertEqual(lines[0].rsplit(': ', 1)[1], '50')
        self.assertEqual(len([line for line in lines if '(outside)' in line]), 0)
        self.assertEqual(lines[-2], 'Not listed: 10 more who wrote, past the cut at 50 people and 80 lookups.')

    def test_slackbot_is_not_looked_up(self):
        self.named({})
        self.add(said(at(1), 'USLACKBOT', 'Reminder'))
        self.add(said(at(2), BEN, 'Hi'))
        self.people()
        self.assertEqual([call['user'] for call in self.made('users.info')], [BEN])

    def test_a_lookup_answer_about_someone_else_is_left_out(self):
        self.slack.respond('users.info', lambda user, **payload: {'ok': True, 'user': {
            'id': BEN if user == ANN else user, 'real_name': 'Ben Ours', 'team_id': OURS}})
        self.add(said(at(1), ANN, 'Hi'))
        self.add(said(at(2), KIM, 'Hi'))
        rows = self.people()[1:-1]
        self.assertEqual(rows, ['- U0000000004 (inside): Ben Ours'])

    def test_a_name_that_is_not_text_is_no_name(self):
        for name in (5, ['Ben'], {'a': 1}, None, True):
            with self.subTest(name=name):
                self.reset()
                self.slack.respond('users.info', lambda user, name=name, **payload: {'ok': True, 'user': {
                    'id': user, 'real_name': name, 'name': name, 'team_id': OURS}})
                self.add(said(at(1), BEN, 'Hi'))
                self.assertEqual(self.people()[1:-1], [f'- {BEN} (inside): {BEN}'])

    def test_people_takes_no_other_command_or_option(self):
        every = (('--post',), ('--all',), ('--peek',), ('--reply',), ('--close',), ('--reopen',), ('--json',), ('--state=x',),
                 ('--attach=shot.png',), ('--to=U0000000003',), ('--post', '--code=' + '0' * 16), ('--code=' + '0' * 16,),
                 ('--list',), ('--check',), ('--answers',), ('--talk',), ('--thread', T1), ('--setup',), ('--sources',),
                 ('--sources-template',))
        for extra in every:
            with self.subTest(extra=extra):
                result = self.run_main('--people', *extra)
                self.assertEqual((result.code, result.out), (self.tickets.__doc__, ''))
                self.assertEqual(self.slack.calls, [])
        self.add(said(at(1), BEN, 'Hi'))
        self.assertIsNone(self.run_main('--people', f'--channel={CHANNEL}').code)


class PersonNameTests(MentionTestCase):
    def test_a_name_is_normalised_stripped_of_fillers_and_cut(self):
        shown = self.tickets.shown_name
        table = {
            'full-width marks': ('Ben\uff1a Ours\uff08Boss\uff09\uff0c x\uff1b y\uff5c z', 'Ben Ours Boss x y z'),
            'ascii marks': ('Ben: Ours (Boss), x; y | z [w]', 'Ben Ours Boss x y z w'),
            'fillers': ('Ben\u3164Ours\u2800\u034f\u115f\u1160', 'BenOurs'),
            'full-width letters': ('\uff22\uff45\uff4e', 'Ben'),
            'spaces': ('  Ben   \u00a0  Ours ', 'Ben Ours'),
            'nothing left': ('\uff1a\u3164\u2800 ', 'U0000000003'),
            'not text': (5, 'U0000000003'),
            'none': (None, 'U0000000003'),
        }
        for why, (name, expected) in table.items():
            with self.subTest(why=why):
                self.assertEqual(shown(name, BEN), expected)
        self.assertEqual(len(shown('x' * 200, BEN)), 63)

    def test_the_mention_line_the_people_row_and_the_mentioned_line_use_the_same_rule(self):
        name = 'Ben\uff1a Ours\uff08Boss\uff09\u3164'
        self.slack.respond('users.info', lambda user, **payload: {'ok': True, 'user': {
            'id': user, 'real_name': name if user == BEN else 'Ann Client', 'team_id': OURS}})
        path = self.batch(entry(to=[BEN]))
        out = self.run_main(path).out
        self.assertIn('Mention: U0000000003 (inside, wrote here in the last 14 days): Ben Ours Boss\n', out)
        self.assertIn('- U0000000003 (inside): Ben Ours Boss', lines_of(self.run_main('--people').out))
        self.slack.calls.clear()
        posted = self.run_main(path, '--post', f'--code={code_of(out)}').out
        self.assertIn('Mentioned: U0000000003 (inside): Ben Ours Boss\n', posted)


class RerunAndTextTests(MentionTestCase):
    def test_a_posted_top_is_shown_without_the_for_field_and_says_to_is_not_used(self):
        self.write_json('batch.result.json', {'ship': {'ts': T1, 'channel': CHANNEL}, 'next': {}})
        path = self.batch(entry(to=[BEN]), entry(id='next', top=top('Next?'), to=[ANN]))
        out = self.run_main(path).out
        self.assertIn(f'--- ship (top posted at {T1}; to post: Details)\n' + top() + '\n  [thread]\n*Details*\nWhy.\n\n'
                      + '"to" is not used here: the top-level message is already posted.\n\n', out)
        self.assertEqual(out.count('*For:*'), 1)
        self.assertEqual(out.count('"to" is not used here'), 1)
        self.assertEqual(self.methods(), ['auth.test', 'users.info', 'conversations.history'])
        self.assertEqual([call['user'] for call in self.made('users.info')], [ANN])

    def test_a_reply_that_holds_its_own_for_line_is_refused_beside_to(self):
        refusal = 'Not posted: the "For" line comes from --to=; take it out of the reply.'
        for line in ('For: Ben', '*For:* Ben', '_For:_ Ben', ' *for:* Ben', '**For**: Ben', 'FOR : Ben'):
            for flags in ((), ('--post',)):
                with self.subTest(line=line, flags=flags):
                    self.slack.calls.clear()
                    result = self.reply('--to=U0000000003', *flags, text=NOTE + '\n' + line)
                    self.assertEqual((result.code, result.out), (refusal, ''))
                    self.assertEqual(self.slack.calls, [])
        for text in (NOTE + ' Waiting for: legal.', NOTE + '\nForward: now', NOTE + '\nFormat: XLSX'):
            with self.subTest(text=text):
                self.assertIsNone(self.reply('--to=U0000000003', text=text).code)
        self.assertIsNone(self.reply(text=NOTE + '\nFor: Ben').code)

    def test_a_lookup_answer_must_be_about_the_person_asked(self):
        answers = {'no id': {'real_name': 'Zed', 'team_id': OURS}, 'another id': {'id': ANN, 'real_name': 'Zed', 'team_id': OURS},
                   'an id that is not text': {'id': 5, 'real_name': 'Zed', 'team_id': OURS}}
        for why, profile in answers.items():
            self.slack.respond('users.info', {'ok': True, 'user': profile})
            with self.subTest(why=why):
                result = self.run_main(self.batch(entry(to=[BEN])))
                self.assertEqual((result.code, result.out), (f'Not posted: ship: {BEN}: Slack cannot find this person.', ''))
                result = self.reply('--to=U0000000003')
                self.assertEqual((result.code, result.out), (f'Not posted: {BEN}: Slack cannot find this person.', ''))
        self.slack.respond('users.info', {'ok': True, 'user': {'id': BEN, 'real_name': 'Zed', 'team_id': OURS}})
        self.assertIsNone(self.run_main(self.batch(entry(to=[BEN]))).code)

    def test_the_broadcast_words_are_refused_in_a_tickets_text_like_a_mention(self):
        message = ['ship: nobody is mentioned in a ticket\'s text; a person to notify goes in "to", by member id']
        for word in ('@channel', '@here', '@everyone', '@group', 'Hi @Here, look', '_@here_'):
            for where, ticket_ in (('top', entry(top=top() + ' ' + word)), ('details', entry(details='*Details*\nWhy ' + word))):
                with self.subTest(word=word, where=where):
                    self.assertEqual(self.tickets.problems([ticket_]), message)
                    self.assertEqual(self.tickets.problems([dict(ticket_, to=[BEN])]), message)
        path = self.batch(entry(details='*Details*\nHello @everyone'))
        for flags in ((), ('--post',)):
            result = self.run_main(path, *flags)
            self.assertEqual((result.code, result.out), ('Not posted:\n  ' + message[0], ''))
            self.assertEqual(self.slack.calls, [])
        for text in ('ann@here.example', 'at here', '@herex', 'a@channel'):
            self.assertEqual(self.tickets.problems([entry(details='*Details*\n' + text)]), [], text)

    def test_the_field_line_loses_its_trailing_dot_and_spaces_and_keeps_its_line_end(self):
        text = self.tickets.top_text
        for tail in (' \u00b7', ' \u00b7 ', '  ', ' \u00b7 \u00b7 ', ''):
            with self.subTest(tail=tail):
                top_ = f'*Q: X?*\n*Urgency:* No rush \u00b7 *Asked by:* Jo{tail}\n*Context:* Y'
                self.assertEqual(text({'top': top_, 'to': [BEN]}),
                                 '*Q: X?*\n*Urgency:* No rush \u00b7 *Asked by:* Jo \u00b7 *For:* <@U0000000003>\n*Context:* Y')
        crlf = '*Q: X?*\r\n*Urgency:* No rush \u00b7 *Asked by:* Jo\r\n*Context:* Y\r\n'
        self.assertEqual(text({'top': crlf, 'to': [BEN]}),
                         '*Q: X?*\r\n*Urgency:* No rush \u00b7 *Asked by:* Jo \u00b7 *For:* <@U0000000003>\r\n*Context:* Y\r\n')
        crlf_dot = crlf.replace('Jo\r', 'Jo \u00b7\r')
        self.assertEqual(text({'top': crlf_dot, 'to': [BEN]}), text({'top': crlf, 'to': [BEN]}))


if __name__ == '__main__':
    unittest.main()
