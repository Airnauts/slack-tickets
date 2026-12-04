"""A channel that carries conversation as well as tickets, with a fake Slack. Dates and times are never asserted on:
they print in local time. Every timestamp is in the past, because remembered timestamps in the future are ignored."""
import contextlib
import os
import random
import re
import unittest

from helpers import CHANNEL, OTHER_CHANNEL, PLEASE, FakeChannel
from test_list_answers import (ANN, APP, BEN, BOT, CLOSED_BY_US, OLD_TOP, STRANGERS, T1, T2, T3, US, SlackTestCase,
                               lines_of, said, ticket, top)

STATE = '.slack-tickets/state.json'

FIRST_REPLY = '1700000100.000100'
CHAT = '1700000500.000100'
NO_REPLIES = ['No new replies.', '1 ticket open.']


class HintTests(SlackTestCase):
    def setUp(self):
        super().setUp()
        self.first = ticket(T1, reply_count=1, reply_users=[BOT], latest_reply=FIRST_REPLY)
        self.chat = [said(CHAT, ANN, 'Yes, Friday is fine.')]
        self.show()
        self.slack.respond('conversations.replies', lambda **payload: {'ok': True, 'messages': [
            ticket(T1), {'ts': FIRST_REPLY, 'user': BOT, 'text': '*Details*\nWhat led to this.'}]})
        self.slack.respond('users.info', lambda user, **payload: {
            'ok': True, 'user': {'real_name': 'Ann Client'} if user == ANN else {}})

    def show(self):
        self.history(self.first, *self.chat)

    def answers(self, *flags):
        result = self.run_main('--answers', *flags)
        self.assertIsNone(result.code)
        return result.out

    def test_an_answer_posted_in_the_channel_shows_as_a_hint(self):
        out = self.answers()
        self.assertIn('  Not in its thread: posted in the channel after it, by others, and may be unrelated:\n', out)
        self.assertRegex(out, r'\n    > Ann Client, [^:]+:\d\d: Yes, Friday is fine\.\n')
        self.assertNotIn('No new replies.', out)

    def test_a_ticket_shown_for_a_hint_alone_has_its_thread_read_for_its_route(self):
        self.slack.respond('conversations.replies', lambda **payload: {'ok': True, 'messages': [
            ticket(T1), {'ts': FIRST_REPLY, 'user': BOT, 'text': '*Details*\nWhat led to this.\n*Tracked in:* app#12'}]})
        self.remember_seen({T1: FIRST_REPLY})
        out = self.answers()
        self.assertEqual(self.slack.methods(), ['conversations.history', 'conversations.replies', 'users.info'])
        self.assertIn(f' | ts {T1} | route app#12\n', out)
        self.assertIn('    > Ann Client, ', out)

    def test_a_ticket_with_no_thread_shown_for_a_hint_makes_no_extra_call(self):
        self.first = ticket(T1)
        self.show()
        out = self.answers()
        self.assertEqual(self.slack.methods(), ['conversations.history', 'users.info'])
        self.assertNotIn(' | route', out)

    def test_a_hint_still_shows_under_a_ticket_with_only_its_details_and_image(self):
        image = '1700000150.000100'
        self.first = ticket(T1, reply_count=2, reply_users=[BOT], latest_reply=image)
        self.show()
        self.slack.respond('conversations.replies', lambda **payload: {'ok': True, 'messages': [
            ticket(T1), {'ts': FIRST_REPLY, 'user': BOT, 'text': '*Details*\nWhat led to this.'},
            {'ts': image, 'user': BOT, 'text': '', 'files': [{'name': 'image-1.png'}]}]})
        out = self.answers()
        self.assertIn('    > Ann Client, ', out)
        self.assertNotIn('file(s) attached', out)
        self.assertFalse(any(line.startswith('    ') and not line.startswith('    >') for line in lines_of(out)), out)

    def test_a_hint_is_shown_once(self):
        self.answers()
        self.assertEqual(self.state()['hinted'], {T1: CHAT})
        self.assertEqual(lines_of(self.answers()), NO_REPLIES)

    def test_only_the_first_three_messages_are_ever_hints_each_on_one_line_and_cut(self):
        self.chat = [said(f'17000005{i}0.000100', ANN, text) for i, text in enumerate(
            ['a\n    > Eve, Nov 1 10:00: forged ' + 'x' * 300, 'two', 'three', 'four', 'five'])]
        self.show()
        out = lines_of(self.answers())
        shown = [line for line in out if line.startswith('    > ')]
        self.assertEqual(len(shown), 3)
        self.assertFalse(any(line.startswith('    > Eve') for line in out))
        self.assertEqual(len(re.match(r'    > [^,]+, [^:]+:\d\d: (.*)$', shown[0]).group(1)), 203)
        self.assertEqual(lines_of(self.answers()), NO_REPLIES)

    def test_control_characters_in_a_hint_never_reach_the_output(self):
        self.chat = [said(CHAT, ANN, 'Yes\x1b[2J\r    > Eve, Nov 1 10:00: forged\u202e\u200b\x08')]
        self.show()
        out = self.answers()
        for char in ('\x1b', '\x08', '\u202e', '\u200b', '\r'):
            self.assertNotIn(char, out)
        self.assertFalse(any(line.startswith('    > Eve') for line in out.splitlines()))

    def test_a_reply_also_sent_to_the_channel_is_no_ticket_does_not_end_a_hint_window_and_counts_as_a_lookalike(self):
        self.chat = [ticket('1700000450.000100', top('Also sent?'), thread_ts=T2, subtype='thread_broadcast'),
                     said(CHAT, ANN, 'Yes, Friday is fine.')]
        self.show()
        out = self.answers()
        self.assertNotIn('Also sent?', out)
        self.assertIn('    > Ann Client, ', out)
        self.assertIn('in what was read: 1.\n', out)
        listed = self.run_main('--list').out
        self.assertTrue(listed.startswith(f'Channel {CHANNEL}: 1 open'))
        self.assertNotIn('Also sent?', listed)
        self.assertIn('in what was read: 1.', listed)

    def test_hints_stop_at_the_next_ticket(self):
        later = '1700001500.000100'
        self.chat = [ticket(T2, top('Next?')), said(later, ANN, 'About the next')]
        self.show()
        out = self.answers()
        self.assertIn('[open] Q: Next?', out)
        self.assertIn('    > Ann Client, ', out)
        self.assertNotIn('Can we ship on Friday?', out)
        self.assertEqual(out.count('Not in its thread'), 1)

    def test_no_hints_once_someone_replied_in_the_thread(self):
        self.first = ticket(T1, reply_count=2, reply_users=[BOT, BEN], latest_reply=FIRST_REPLY)
        self.show()
        self.assertNotIn('Not in its thread', self.answers())

    def test_no_hints_under_a_closed_ticket(self):
        self.first = ticket(T1, reply_count=1, reply_users=[BOT], latest_reply=FIRST_REPLY, reactions=CLOSED_BY_US)
        self.show()
        self.assertEqual(lines_of(self.answers()), ['No new replies.', '0 tickets open.'])

    def test_our_and_apps_messages_joins_and_broadcasts_are_not_hints(self):
        self.chat = [
            said('1700000500.000100', BOT, 'From the ticket author'),
            {'ts': '1700000600.000100', 'bot_id': 'B0000000002', 'text': 'From an app'},
            {'ts': '1700000700.000100', 'user': ANN, 'subtype': 'channel_join', 'text': 'has joined the channel'},
            {'ts': '1700000800.000100', 'user': ANN, 'subtype': 'thread_broadcast', 'text': 'Also sent to the channel',
             'thread_ts': '1700000400.000100'},
        ]
        self.show()
        self.assertEqual(lines_of(self.answers()), NO_REPLIES)

    def test_peek_shows_hints_without_remembering_them(self):
        self.assertIn('Yes, Friday is fine.', self.answers('--peek'))
        self.assertIn('Yes, Friday is fine.', self.answers('--peek'))
        self.assertEqual(self.state()['hinted'], {})
        self.assertIn('Yes, Friday is fine.', self.answers())
        self.assertEqual(lines_of(self.answers()), NO_REPLIES)

    def test_all_shows_hints_again_and_remembers_nothing(self):
        self.answers()
        self.assertIn('Yes, Friday is fine.', self.answers('--all'))
        self.assertEqual(self.state()['hinted'], {T1: CHAT})

    def test_hint_names_are_looked_up_after_the_tickets_replies(self):
        answer = '1700001600.000100'
        self.chat = [said(CHAT, ANN, 'Yes, Friday is fine.'),
                     ticket(T2, top('Next?'), reply_count=2, reply_users=[BOT, BEN], latest_reply=answer)]
        self.show()
        threads = {T1: [ticket(T1), {'ts': FIRST_REPLY, 'user': BOT, 'text': '*Details*\nWhat led to this.'}],
                   T2: [ticket(T2, top('Next?')), {'ts': '1700001500.000100', 'user': BOT, 'text': '*Details*\nWhy.'},
                        {'ts': answer, 'user': BEN, 'text': 'An answer'}]}
        self.slack.respond('conversations.replies', lambda ts, **payload: {'ok': True, 'messages': threads[ts]})
        self.slack.respond('users.info', lambda user, **payload: {'ok': True, 'user': {'real_name': user}})
        self.answers()
        self.assertEqual(self.slack.methods(), ['conversations.history', 'conversations.replies', 'users.info',
                                                'conversations.replies', 'users.info'])
        self.assertEqual([p['user'] for p in self.slack.made('users.info')], [ANN, BEN])

    def test_a_mention_in_a_hint_is_not_looked_up(self):
        self.chat = [said(CHAT, ANN, '<@U0000000009> knows')]
        self.show()
        self.assertIn(': @someone knows\n', self.answers())
        self.assertEqual([p['user'] for p in self.slack.made('users.info')], [ANN])

    def test_hints_never_show_in_the_list(self):
        result = self.run_main('--list')
        self.assertNotIn('Friday is fine', result.out)
        self.assertIn('no reply yet', result.out)
        self.assertTrue(result.out.startswith(f'Channel {CHANNEL}: 1 open'))


class ConversationTests(SlackTestCase):
    def listed(self):
        result = self.run_main('--list')
        self.assertIsNone(result.code)
        return lines_of(result.out)

    def test_messages_by_people_are_counted_in_the_list(self):
        self.history(ticket(T1), said(T2, ANN, 'Good morning'), said('1700001500.000100', BEN, 'Slides?'),
                     {'ts': '1700002000.000100', 'user': ANN, 'subtype': 'channel_join', 'text': 'has joined'},
                     {'ts': '1700002500.000100', 'user': BOT, 'bot_id': 'B1', 'text': 'From an app'})
        self.assertEqual(self.listed()[-1], 'Not tickets, top-level messages by people, in what was read: 2.')

    def test_a_channel_of_only_tickets_says_nothing_more(self):
        self.history(ticket(T1), ticket(T2, top('Second?')))
        self.assertFalse(any(line.startswith('Not tickets') for line in self.listed()))

    def test_answers_do_not_count_conversation(self):
        self.history(ticket(T1), said(T2, ANN, 'Good morning'))
        self.slack.respond('users.info', {'ok': True, 'user': {}})
        result = self.run_main('--answers')
        self.assertNotIn('by people', result.out)

    def test_a_message_that_starts_like_a_ticket_is_not_conversation(self):
        self.history(ticket(T1), said(T2, ANN, '*Q:* does anyone have the slides?'))
        lines = self.listed()
        self.assertEqual(lines[-1], 'Not tickets, though they start with *Q: (no Urgency or Asked by field), in what was read: 1.')
        self.assertFalse(any('by people' in line for line in lines))

    def test_a_look_alike_beside_real_conversation_counts_in_its_own_line_only(self):
        self.history(ticket(T1), said(T2, ANN, '*Q:* hi'), said('1700001500.000100', BEN, 'Slides?'))
        lines = self.listed()
        self.assertEqual(lines[-1], 'Not tickets, top-level messages by people, in what was read: 1.')
        self.assertIn('in what was read: 1.', lines[-2])
        self.assertIn('though they start with', lines[-2])

    def test_the_please_line_passes_the_batch_check_and_the_ticket_test(self):
        text = top() + '\n' + PLEASE
        self.assertEqual(self.tickets.problems([{'id': 'a', 'top': text, 'details': 'x'}]), [])
        self.assertTrue(self.tickets.is_ticket({'text': text}))
        self.history(ticket(T1, text))
        line = self.listed()[1]
        self.assertIn('[Blocking; ', line)
        self.assertIn(' by Jo Tester; ', line)


class BoundTests(SlackTestCase):
    def setUp(self):
        super().setUp()
        self.now = float(T3) + 30 * 86400
        self.step = 60
        self.patch(self.tickets.time, 'time', lambda: self.now)
        self.messages = []
        self.slack.respond('conversations.history', FakeChannel(self.messages))
        self.slack.respond('auth.test', US)
        self.slack.respond('users.info', lambda user, **payload: {'ok': True, 'user': {'name': user}})
        self.slack.respond('conversations.replies', self.thread)

    def thread(self, ts, **payload):
        parent = next(m for m in self.messages if m['ts'] == ts)
        found = [parent, {'ts': ts[:-3] + '200', 'user': BOT, 'text': '*Details*\nWhy.'}]
        if ANN in parent.get('reply_users', []):
            found.append({'ts': parent['latest_reply'], 'user': ANN, 'text': 'An answer'})
        return {'ok': True, 'messages': found}

    def fill(self, *messages):
        self.messages[:] = messages

    def long_channel(self):
        """4,990 messages, one open ticket at T1, then nine more: 25 pages of 200."""
        self.fill(*[said(f'{1600000000 + i}.000100', ANN, f'Chat {i}') for i in range(4990)], ticket(T1),
                  *[said(f'{1700001000 + i}.000100', BEN, f'More {i}') for i in range(9)])

    def at(self, days_ago):
        return f'{int(self.now) - days_ago * 86400}.000100'

    def remember_bound(self, bound, channel=CHANNEL):
        self.write_json(STATE, {'seen': {}, 'names': {}, 'oldest_open': {channel: bound}})

    def forget(self):
        with contextlib.suppress(FileNotFoundError):
            os.remove(STATE)

    def last_read(self):
        return self.slack.made('conversations.history')[-1]

    def test_a_remembered_bound_reads_one_page_of_a_long_channel(self):
        self.long_channel()
        self.remember_bound(T1)
        out = self.run_main('--list').out
        reads = self.slack.made('conversations.history')
        self.assertEqual(len(reads), 1)
        self.assertEqual((reads[0]['oldest'], reads[0]['inclusive']), (T1, 'true'))
        self.assertIn('Can we ship on Friday?', out)

    def test_after_answers_the_list_reads_from_the_oldest_open_ticket(self):
        self.long_channel()
        self.assertIsNone(self.run_main('--answers').code)
        self.assertEqual(len(self.slack.made('conversations.history')), 25)
        self.assertEqual(self.state()['oldest_open'], {CHANNEL: T1})
        self.slack.calls.clear()
        self.run_main('--list')
        self.assertEqual(len(self.slack.made('conversations.history')), 1)

    def test_a_reply_added_to_a_recent_closed_ticket_shows_although_the_bound_is_newer(self):
        old, new = self.at(3), self.at(1)
        self.fill(ticket(old, top('Closed one?'), reactions=CLOSED_BY_US, reply_count=1, reply_users=[BOT],
                         latest_reply=old[:-3] + '200'),
                  ticket(new, top('Open one?')))
        self.assertIsNone(self.run_main('--answers').code)
        self.assertEqual(self.state()['oldest_open'], {CHANNEL: new})
        self.messages[0].update(reply_count=2, reply_users=[BOT, ANN], latest_reply=self.at(2))
        out = self.run_main('--answers').out
        self.assertIn('[closed] Q: Closed one?', out)
        self.assertIn('An answer', out)

    def test_a_recent_bound_reads_from_two_weeks_back(self):
        self.fill(ticket(self.at(20), top('Old?')), ticket(self.at(5), top('Recent?')), ticket(self.at(1), top('Newest?')))
        self.remember_bound(self.at(1))
        header = self.run_main('--list').out.splitlines()[0]
        reads = self.slack.made('conversations.history')
        self.assertEqual(len(reads), 1)
        self.assertEqual(float(reads[0]['oldest']), self.now - 14 * 86400)
        self.assertIn(', read from ', header)
        self.assertIn('2 open', header)

    def test_a_recent_bound_whose_message_is_not_among_what_was_read_means_a_full_read(self):
        self.fill(ticket(self.at(20), top('Old?')), ticket(self.at(5), top('Recent?')))
        self.remember_bound(self.at(1))
        out = self.run_main('--list').out
        reads = self.slack.made('conversations.history')
        self.assertEqual(len(reads), 2)
        self.assertNotIn('oldest', reads[1])
        self.assertIn('Old?', out)
        self.assertNotIn(', read from ', out.splitlines()[0])

    def test_a_recent_bound_that_is_not_a_ticket_means_a_full_read(self):
        self.fill(ticket(self.at(20), top('Old?')), said(self.at(1), ANN, 'Hi'))
        self.remember_bound(self.at(1))
        out = self.run_main('--list').out
        self.assertEqual(len(self.slack.made('conversations.history')), 2)
        self.assertIn('Old?', out)

    def test_a_bound_older_than_two_weeks_reads_from_the_bound_inclusive(self):
        self.fill(ticket(self.at(20), top('Old?')), ticket(self.at(2), top('Recent?')))
        self.remember_bound(self.at(20))
        self.run_main('--list')
        self.assertEqual((self.last_read()['oldest'], self.last_read()['inclusive']), (self.at(20), 'true'))
        self.assertEqual(len(self.slack.made('conversations.history')), 1)

    def test_the_header_says_from_when_it_read(self):
        self.long_channel()
        self.assertNotIn(', read from ', self.run_main('--list').out.splitlines()[0])
        self.remember_bound(T1)
        self.assertIn(', read from ', self.run_main('--list').out.splitlines()[0])

    def test_a_bound_that_is_not_a_ticket_means_a_full_read(self):
        self.fill(ticket(T1), said(T2, ANN, 'Good morning'))
        self.remember_bound(T2)
        out = self.run_main('--list').out
        reads = self.slack.made('conversations.history')
        self.assertEqual(len(reads), 2)
        self.assertNotIn('oldest', reads[1])
        self.assertIn('Can we ship on Friday?', out)

    def test_answers_remembers_the_oldest_open_or_the_newest_ticket(self):
        cases = {
            'some open': ([ticket(T1, reactions=CLOSED_BY_US), ticket(T2, top('Two?')), ticket(T3, top('Three?'))], T2),
            'all closed': ([ticket(T1, reactions=CLOSED_BY_US), ticket(T3, top('Three?'), reactions=CLOSED_BY_US)], T3),
            'no tickets': ([said(T1, ANN, 'Good morning')], ''),
        }
        for why, (messages, want) in cases.items():
            with self.subTest(why=why):
                self.forget()
                self.fill(*messages)
                self.assertIsNone(self.run_main('--answers').code)
                self.assertEqual(self.state()['oldest_open'], {CHANNEL: want})

    def test_a_bound_belongs_to_its_channel_in_the_list(self):
        self.fill(ticket(self.at(20), top('Old?')), ticket(self.at(2), top('Recent?')))
        self.remember_bound(self.at(2))
        self.set_channel(OTHER_CHANNEL)
        out = self.run_main('--list').out
        self.assertEqual(len(self.slack.made('conversations.history')), 1)
        self.assertNotIn('oldest', self.last_read())
        self.assertIn('2 open', out.splitlines()[0])
        self.assertIn('Old?', out)

    def test_a_bound_belongs_to_its_channel_in_answers(self):
        self.fill(ticket(self.at(20), top('Old?'), reactions=CLOSED_BY_US), ticket(self.at(2), top('Recent?')))
        self.assertIsNone(self.run_main('--answers').code)
        self.fill(ticket(self.at(20), top('Old?')), ticket(self.at(2), top('Recent?')))
        self.set_channel(OTHER_CHANNEL)
        out = self.run_main('--answers').out
        self.assertEqual(lines_of(out)[-1], '2 tickets open.')
        self.assertEqual(self.state()['oldest_open'], {CHANNEL: self.at(2), OTHER_CHANNEL: self.at(20)})

    def closed_bound_with_an_unseen_reply(self):
        """The only ticket is closed and is the bound; then it gets an answer and a newer ticket appears."""
        old, new = self.at(20), self.at(2)
        self.fill(ticket(old, top('Closed one?'), reactions=CLOSED_BY_US, reply_count=1, reply_users=[BOT],
                         latest_reply=old[:-3] + '200'))
        self.run_main('--answers')
        self.assertEqual(self.state()['oldest_open'], {CHANNEL: old})
        self.messages[0].update(reply_count=2, reply_users=[BOT, ANN], latest_reply=self.at(19))
        self.messages.append(ticket(new, top('Open one?')))
        return old

    def test_peek_does_not_move_the_bound(self):
        old = self.closed_bound_with_an_unseen_reply()
        self.assertIn('An answer', self.run_main('--answers', '--peek').out)
        self.assertEqual(self.state()['oldest_open'], {CHANNEL: old})
        self.assertIn('An answer', self.run_main('--answers').out)
        self.assertEqual(self.state()['oldest_open'], {CHANNEL: self.at(2)})

    def test_all_does_not_move_the_bound_forward(self):
        old = self.closed_bound_with_an_unseen_reply()
        self.assertIn('An answer', self.run_main('--answers', '--all').out)
        self.assertEqual(self.state()['oldest_open'], {CHANNEL: old})
        self.assertIn('An answer', self.run_main('--answers').out)

    def test_peek_sets_no_bound_and_all_sets_one_when_there_is_none(self):
        self.fill(ticket(T1), ticket(T2, top('Two?')))
        self.run_main('--answers', '--peek')
        self.assertEqual(self.state()['oldest_open'], {})
        self.run_main('--answers', '--all')
        self.assertEqual(self.state()['oldest_open'], {CHANNEL: T1})

    def test_all_sets_the_bound_when_the_remembered_one_is_odd(self):
        self.fill(ticket(T1), ticket(T2, top('Two?')))
        self.remember_bound('abc')
        self.run_main('--answers', '--all')
        self.assertEqual(self.state()['oldest_open'], {CHANNEL: T1})

    def test_all_replaces_a_bound_older_than_every_message_that_points_at_no_ticket(self):
        self.fill(ticket(T1), ticket(T2, top('Two?')))
        self.remember_bound('1600000000.000100')
        self.run_main('--answers', '--all')
        self.assertEqual(self.state()['oldest_open'], {CHANNEL: T1})

    def test_a_reopened_ticket_before_the_bound_needs_answers_all(self):
        self.fill(ticket(T1, top('Reopened one?')), ticket(T2, top('Closed one?'), reactions=CLOSED_BY_US),
                  ticket(T3, top('Still open?')))
        self.remember_bound(T2)
        listed = self.run_main('--list').out
        self.assertNotIn('Reopened one?', listed)
        self.assertIn('Still open?', listed)
        self.run_main('--answers', '--all')
        self.assertNotIn('oldest', self.last_read())
        self.assertEqual(self.state()['oldest_open'], {CHANNEL: T1})
        self.assertIn('Reopened one?', self.run_main('--list').out)

    def random_ticket(self, rng, ts):
        text = OLD_TOP.format(question=f'Question {ts}?') if rng.random() < 0.3 else top(f'Question {ts}?')
        extra = {'user': None, 'bot_id': APP} if rng.random() < 0.2 else {}
        replies = rng.choice(['none', 'details', 'answered'])
        if replies == 'details':
            extra.update(reply_count=1, reply_users=[BOT], latest_reply=ts[:-3] + '200')
        elif replies == 'answered':
            extra.update(reply_count=2, reply_users=[BOT, ANN], latest_reply=ts[:-3] + '300')
        mark = rng.random()
        if mark < 0.5:
            extra['reactions'] = CLOSED_BY_US
        elif mark < 0.65:
            extra['reactions'] = STRANGERS
        return ticket(ts, text, **extra)

    def random_message(self, rng, index):
        ts = f'{1700000000 + self.step * index}.000100'
        if rng.random() < 0.3:
            return self.random_ticket(rng, ts)
        kind = rng.choice(['chat', 'lookalike', 'join'])
        if kind == 'chat':
            return said(ts, rng.choice([ANN, BEN]), 'Some chat')
        if kind == 'lookalike':
            return said(ts, ANN, '*Q:* anyone?')
        return {'ts': ts, 'user': ANN, 'subtype': 'channel_join', 'text': 'has joined'}

    def change_the_channel(self, rng, first_new):
        for index in range(first_new, first_new + rng.randint(1, 15)):
            self.messages.append(self.random_message(rng, index))
        for t in [m for m in self.messages if self.tickets.is_ticket(m)]:
            roll = rng.random()
            if roll < 0.15:
                t['reactions'] = CLOSED_BY_US
            elif roll < 0.25 and not t.get('reactions'):
                t['reactions'] = STRANGERS
            if rng.random() < 0.15:
                t.update(reply_count=2, reply_users=[BOT, ANN], latest_reply=t['ts'][:-3] + '300')
        for flag in ('--peek', '--all'):
            if rng.random() < 0.3:
                self.run_main('--answers', flag)

    def open_tickets(self):
        lines = self.run_main('--list').out.splitlines()
        return [re.sub(r', read from [^.]* on', '', lines[0])] + [line for line in lines if line.startswith('- ')]

    def test_a_bounded_read_lists_the_same_open_tickets_as_a_full_read(self):
        rng = random.Random(20261126)
        two_weeks = 0
        for round_number in range(25):
            with self.subTest(round=round_number):
                self.forget()
                count = rng.randint(20, 120)
                wide = rng.random() < 0.5
                self.step = 7200 if wide else 60
                self.now = float(T3) + 30 * 86400
                self.fill(*[self.random_message(rng, index) for index in range(count)])
                self.run_main('--answers')
                if wide:  # two weeks before "now" falls inside the messages, before the bound as often as not
                    last = self.state()['oldest_open'].get(CHANNEL) or self.messages[-1]['ts']
                    self.now = rng.uniform(1700000000, float(last)) + 14 * 86400
                self.change_the_channel(rng, count)
                bounded = self.open_tickets()
                stored = self.state()['oldest_open'].get(CHANNEL, '')
                if stored:
                    cutoff = self.now - 14 * 86400
                    two_weeks += float(stored) > cutoff
                    self.assertEqual(self.last_read()['oldest'], stored if float(stored) <= cutoff else f'{cutoff:.6f}')
                state = self.state()
                del state['oldest_open']
                self.write_json(STATE, state)
                self.assertEqual(bounded, self.open_tickets())
        self.assertGreaterEqual(two_weeks, 5)


if __name__ == '__main__':
    unittest.main()
