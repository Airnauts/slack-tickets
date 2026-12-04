"""Attaching an image, the part that sends it: the upload flow of --reply and of a batch, with a fake Slack and a fake upload
address. Nothing here reaches the network: the fake records what would have gone where, with which headers, and every way
into the network raises. A refusal before the text goes out makes no upload and posts nothing."""
import contextlib
import http.client
import io
import itertools
import json
import os
import sys
import types
import unittest
import urllib.error
import urllib.parse
import urllib.request
import urllib.response
from unittest import mock

from helpers import (CHANNEL, FILE_ID, OTHER_CHANNEL, REAL_CALL, REAL_OPEN_UPLOAD, REAL_OPENER_OPEN, REAL_URLOPEN, THIRD_CHANNEL,
                     UPLOAD_URL, Sent, TicketsTestCase)
from test_attach import WRONG_CODE, AttachTestCase, ImageBytes, chunk
from test_list_answers import LABEL_REFUSAL, T1, T2, US, lines_of, said, top

LINK = 'https://acme.slack.com/archives/C0000000000/p1700000000000100'
POSTED = '1700000900.000100'
TOKEN = 'xoxb-test'
NOTHING = 'This run posted nothing.'
AGAIN = 'Do not run this command again: it would post the reply a second time.'
BAD_ADDRESS = f'Not posted: Slack gave an upload address that is not https on slack.com, so the image was not sent. {NOTHING}'
NO_FILE_ID = f'Not posted: Slack gave no usable file id, so the image was not sent. {NOTHING}'
BLOCKED = ('slack_connect_file_upload_sharing_blocked: the channel is shared with another organization, '
           'which does not take files from apps')
MEANINGS = {
    'missing_scope': 'the app lacks files:write; tickets.py --setup says how to add it',
    'slack_connect_file_upload_sharing_blocked': 'the channel is shared with another organization, which does not take files from apps',
    'slack_connect_blocked_file_type': 'the channel is shared with another organization, which does not take this type of file',
    'file_type_not_allowed': 'the workspace does not take this type of file',
    'blocked_file_type': 'the workspace does not take this type of file',
    'file_uploads_disabled': 'the workspace does not allow uploads',
    'file_uploads_except_images_disabled': 'the workspace allows only images, and Slack did not take this one as one',
    'file_upload_size_restricted': 'the workspace limits the size of uploads',
    'storage_limit_reached': "the workspace's file storage is full",
    'not_in_channel': 'the app is not in the channel: /invite @<the app>',
    'channel_not_found': 'Slack cannot find the channel, or the app is not in it',
    'invalid_arguments': "Slack did not take the call's arguments; tell the script's maintainers",
}
NOT_WORDS = ['bad\nword', 'Upper', 'x' * 61, '', 'a b', 'caf\u00e9', 42, None, ['missing_scope']]
HOSTILE = [
    'http://files.slack.com/x', 'https://files.slack.com.evil.example/x', 'https://evil.example/files.slack.com',
    'https://files.slack.com@evil.example/x', 'https://evil.example\\@files.slack.com/', 'https://user:pw@files.slack.com/x',
    'https://files.slack.com:8443/x', 'https://files.slack.com:443/x', 'https://slack.com/x', 'https://files.slack.com/a b',
    'https://files.slack.com/x\n', 'https://files.slack.com/x\ny', 'https://FILES.SLACK.COM/x', 'https://files.slack.com',
    'https://files.slack.com/x#frag', 'https://files.sl\u0430ck.com/x', 'https://evilslack.com/x', 'https://files.evilslack.com/x',
    'https://files.slack.com./x', 'ftp://files.slack.com/x', 'https:///x', 'https://files.slack.com/x\u2028',
    'https://files.slack.com/' + 'x' * 2001, ' https://files.slack.com/x', 'https://files.slack.com/x ', '', None, 42,
    ['https://files.slack.com/x'], b'https://files.slack.com/x', {'url': UPLOAD_URL}]
ODD_IDS = [None, '', 42, 'f0000000001', 'F1', 'F' + 'A' * 32, 'F000\n0000001', 'F000 0000001', 'F000000000\u0661', ['F0000000001']]


def raising(error):
    def raised(**payload):
        raise error
    return raised


def fails_once(failure):
    """A share that raises failure the first time and takes the file after."""
    seen = []

    def answer(files, **payload):
        seen.append(files)
        if len(seen) == 1:
            raise failure
        return {'ok': True, 'files': [{'id': f['id']} for f in json.loads(files)]}
    return answer


def in_turn(*failures):
    """A share that raises the first failure the first time, the second the second time, and so on."""
    pending = iter(failures)

    def answer(files, **payload):
        raise next(pending)
    return answer


class Flushing(io.StringIO):
    """A stdout that notes what it held each time it was flushed, since a pipe orders it against stderr by its flushes."""

    def __init__(self):
        super().__init__()
        self.flushed = []

    def flush(self):
        self.flushed.append(self.getvalue())


class ReplyUploadTests(AttachTestCase):
    def ready(self):
        super().ready()
        self.slack.respond('auth.test', dict(US, url='https://acme.slack.com/'))

    def prepared(self, name='shot.png', data=None):
        """A reply with an image, its dry run done, Slack ready to take the upload and the text. Returns the path and the code."""
        path = self.save(name, ImageBytes.png(extra=[chunk(b'tEXt', b'Comment\x00TOPSECRET')])[0] if data is None else data)
        self.ready()
        code = self.code_of(self.attach(path).out)
        self.slack.uploads()
        self.slack.respond('chat.postMessage', {'ok': True, 'ts': POSTED, 'channel': CHANNEL})
        self.upload.sent.clear()
        self.upload.status, self.upload.error = 200, None
        return path, code

    def post(self, path, code):
        self.slack.calls.clear()
        return self.attach(path, '--post', f'--code={code}')

    def stopped(self, path, code, message):
        """The post is refused before any text: the message, nothing on stdout, no text, no share."""
        result = self.post(path, code)
        self.assertEqual(result.code, message)
        self.assertEqual(result.out, '')
        self.assertNotIn('chat.postMessage', self.slack.methods())
        self.assertNotIn('files.completeUploadExternal', self.slack.methods())
        self.assertNotIn(TOKEN, str(result.code) + result.out + repr(self.upload.sent))
        return result

    def posted_without_the_image(self, path, code, message):
        """The text went out and the image did not: its line, the text on stdout, one text and one share attempt."""
        result = self.post(path, code)
        self.assertEqual(result.code, message)
        self.assertEqual(lines_of(result.out)[-1], f'Replied in the thread of {T1} ({POSTED}).')
        self.assertNotIn('Attached', result.out)
        self.assertEqual(len(self.slack.made('chat.postMessage')), 1)
        self.assertEqual(len(self.slack.made('files.completeUploadExternal')), 1)
        self.assertNotIn(TOKEN, str(result.code) + result.out + repr(self.upload.sent))

    def test_a_reply_with_an_image_uploads_first_then_posts_then_shares(self):
        path, code = self.prepared()
        order = {}
        for method in ('files.getUploadURLExternal', 'chat.postMessage', 'files.completeUploadExternal'):
            def watch(answer, method=method):
                def watching(**payload):
                    order[method] = len(self.upload.sent)
                    return answer(**payload) if callable(answer) else answer
                return watching
            self.slack.respond(method, watch(self.slack.answers[method][0]))
        with open(path, 'rb') as source:
            raw = source.read()
        stripped = self.tickets.load_image(path)['data']
        self.assertNotEqual(raw, stripped)
        result = self.post(path, code)
        self.assertIsNone(result.code)
        self.assertEqual(self.slack.methods(), ['conversations.replies', 'auth.test', 'users.info', 'files.getUploadURLExternal',
                                                'chat.postMessage', 'files.completeUploadExternal'])
        self.assertEqual(order, {'files.getUploadURLExternal': 0, 'chat.postMessage': 1, 'files.completeUploadExternal': 1})
        self.assertEqual([c.form for c in self.slack.calls], [False, False, False, True, False, True])
        self.assertEqual(self.slack.made('files.getUploadURLExternal'), [{'filename': 'image-1.png', 'length': len(stripped)}])
        self.assertEqual(self.upload.sent, [Sent(UPLOAD_URL, 'POST', {'content-type': 'application/octet-stream'}, stripped)])
        self.assertNotIn(b'TOPSECRET', self.upload.sent[0].data)
        self.assertEqual(self.slack.made('chat.postMessage'), [
            {'channel': CHANNEL, 'thread_ts': T1, 'text': 'Fine text', 'unfurl_links': False, 'unfurl_media': False}])
        self.assertEqual(self.slack.made('files.completeUploadExternal'), [
            {'files': '[{"id": "F0000000001", "title": "image-1.png"}]', 'channel_id': CHANNEL, 'thread_ts': T1}])
        self.assertEqual(lines_of(result.out)[-2:], [
            f'Replied in the thread of {T1} ({POSTED}).',
            f'Attached image-1.png to the thread of {T1} (Slack shows it once it has processed it: {LINK}).'])
        self.assertNotIn(TOKEN, repr(self.upload.sent) + result.out)

    def test_a_jpeg_goes_out_as_image_1_jpg(self):
        path, code = self.prepared('shot.JPG', ImageBytes.jpeg())
        self.assertIsNone(self.post(path, code).code)
        self.assertEqual(self.slack.made('files.getUploadURLExternal')[0]['filename'], 'image-1.jpg')
        self.assertEqual(json.loads(self.slack.made('files.completeUploadExternal')[0]['files']), [{'id': FILE_ID, 'title': 'image-1.jpg'}])
        self.assertEqual(self.upload.sent[0].data, self.tickets.load_image(path)['data'])

    def test_without_the_workspace_address_the_share_is_told_by_the_threads_timestamp(self):
        path, code = self.prepared()
        self.slack.respond('auth.test', US)
        self.assertEqual(lines_of(self.post(path, code).out)[-1],
                         f'Attached image-1.png to the thread of {T1} (Slack shows it once it has processed it: the thread of {T1}).')

    def test_a_dry_run_and_a_wrong_or_missing_code_upload_nothing(self):
        path, code = self.prepared()
        for why, argv in (('a dry run', ()), ('a missing code', ('--post',)), ('a wrong code', ('--post', '--code=' + '0' * 16))):
            with self.subTest(why=why):
                self.slack.calls.clear()
                self.attach(path, *argv)
                self.assertEqual(self.upload.sent, [])
                self.assertFalse([m for m in self.slack.methods() if m.startswith('files.') or m == 'chat.postMessage'])

    def test_a_reply_that_is_refused_before_it_posts_uploads_nothing(self):
        path, code = self.prepared()
        self.slack.respond('conversations.replies', {'ok': True, 'messages': [said(T1, 'U0000000002', 'Just a message')]})
        result = self.post(path, code)
        self.assertEqual(result.code, LABEL_REFUSAL)
        self.slack.respond('conversations.replies', {'ok': True, 'messages': []})
        result = self.post(path, code)
        self.assertEqual(result.code, 'Not posted: that timestamp is not a message in this channel.')
        self.assertEqual(self.upload.sent, [])
        self.assertFalse([m for m in self.slack.methods() if m.startswith('files.') or m == 'chat.postMessage'])

    def test_a_text_only_reply_makes_the_calls_it_always_made(self):
        self.ready()
        self.slack.respond('chat.postMessage', {'ok': True, 'ts': POSTED, 'channel': CHANNEL})
        result = self.run_main('--reply', T1, self.note, '--post')
        self.assertIsNone(result.code)
        self.assertEqual(self.slack.methods(), ['conversations.replies', 'auth.test', 'users.info', 'chat.postMessage'])
        self.assertEqual([c.form for c in self.slack.calls], [False] * 4)
        self.assertEqual(self.upload.sent, [])
        self.assertEqual(lines_of(result.out)[-1], f'Replied in the thread of {T1} ({POSTED}).')

    def test_slack_refusing_the_upload_address_stops_before_any_text(self):
        path, code = self.prepared()
        self.slack.refuse('files.getUploadURLExternal', 'missing_scope')
        self.stopped(path, code, f'Not posted: Slack would not take the image (missing_scope: {MEANINGS["missing_scope"]}). {NOTHING}')
        self.assertEqual(self.upload.sent, [])

    def test_each_file_refusal_has_its_meaning_and_any_other_word_is_printed_as_it_is(self):
        for word, meaning in {**MEANINGS, 'some_new_word': None}.items():
            with self.subTest(word=word):
                path, code = self.prepared()
                self.slack.refuse('files.getUploadURLExternal', word)
                shown = f'{word}: {meaning}' if meaning else word
                self.stopped(path, code, f'Not posted: Slack would not take the image ({shown}). {NOTHING}')
        self.assertEqual(set(self.tickets.FILE_REFUSALS), set(MEANINGS))

    def test_a_slack_error_that_is_not_a_plain_word_is_never_printed(self):
        for error in NOT_WORDS:
            with self.subTest(error=error):
                path, code = self.prepared()
                self.slack.refuse('files.getUploadURLExternal', error)
                self.stopped(path, code, f'Not posted: Slack would not take the image (unknown_error). {NOTHING}')

    def test_a_failure_to_reach_slack_for_the_address_stops_before_any_text(self):
        failures = {'HTTP 500': (SystemExit('files.getUploadURLExternal: HTTP 500'), 'files.getUploadURLExternal: HTTP 500'),
                    'unreachable': (SystemExit('files.getUploadURLExternal: Slack could not be reached (URLError)'),
                                    'files.getUploadURLExternal: Slack could not be reached (URLError)'),
                    'a reset': (ConnectionResetError(), 'ConnectionResetError'),
                    'a short answer': (http.client.IncompleteRead(b''), 'IncompleteRead')}
        for why, (error, shown) in failures.items():
            with self.subTest(why=why):
                path, code = self.prepared()
                self.slack.respond('files.getUploadURLExternal', raising(error))
                self.stopped(path, code, f'Not posted: the image could not be uploaded ({shown}). {NOTHING}')
                self.assertEqual(self.upload.sent, [])

    def test_an_upload_address_answering_anything_but_200_stops_before_any_text(self):
        for status in (403, 302, 204, 500, 301, 100):
            with self.subTest(status=status):
                path, code = self.prepared()
                self.upload.status = status
                self.stopped(path, code, f'Not posted: the upload address answered HTTP {status}, not 200. {NOTHING}')
                self.assertEqual(len(self.upload.sent), 1)

    def test_an_upload_that_cannot_be_sent_names_the_host_and_stops_before_any_text(self):
        for error in (urllib.error.URLError('no route'), TimeoutError(), ConnectionResetError(), OSError('closed'), ValueError('bad'),
                      http.client.BadStatusLine('garbled'), http.client.IncompleteRead(b'')):
            with self.subTest(error=type(error).__name__):
                path, code = self.prepared()
                self.upload.error = error
                self.stopped(path, code, f'Not posted: the image could not be sent to files.slack.com ({type(error).__name__}). '
                                         f"An agent's sandbox must allow that host. {NOTHING}")

    def test_an_address_that_is_not_https_on_slack_com_gets_no_byte_and_posts_nothing(self):
        for address in HOSTILE:
            with self.subTest(address=repr(address)[:70]):
                path, code = self.prepared()
                self.slack.uploads(url=address)
                self.stopped(path, code, BAD_ADDRESS)
                self.assertEqual(self.upload.sent, [])
                self.assertEqual(self.slack.methods().count('files.getUploadURLExternal'), 1)

    def test_an_address_on_a_slack_subdomain_is_sent_to(self):
        for address in (UPLOAD_URL, 'https://files.slack.com/upload/v1/AbC-1_2.3~%2F+=:,;@?a=1&b=2', 'https://a.b-c.slack.com/x',
                        'https://files.slack.com/', 'https://files.slack.com/' + 'x' * 2000):
            with self.subTest(address=address[:70]):
                path, code = self.prepared()
                self.slack.uploads(url=address)
                self.assertIsNone(self.post(path, code).code)
                self.assertEqual([sent.url for sent in self.upload.sent], [address])

    def test_a_file_id_that_is_not_one_gets_no_byte_and_posts_nothing(self):
        for file_id in ODD_IDS:
            with self.subTest(file_id=file_id):
                path, code = self.prepared()
                self.slack.uploads(file_id=file_id)
                self.stopped(path, code, NO_FILE_ID)
                self.assertEqual(self.upload.sent, [])

    def test_a_share_slack_refuses_says_the_text_went_out_and_the_image_did_not(self):
        path, code = self.prepared()
        self.slack.refuse('files.completeUploadExternal', 'slack_connect_file_upload_sharing_blocked')
        self.posted_without_the_image(
            path, code, f'Not attached: Slack refused to share the image ({BLOCKED}). The reply was posted, the image was not. '
                        f'Drag the file into the thread by hand: {LINK}. {AGAIN}')

    def test_a_refused_share_without_the_workspace_address_names_the_thread_by_its_timestamp(self):
        path, code = self.prepared()
        self.slack.respond('auth.test', US)
        self.slack.refuse('files.completeUploadExternal', 'missing_scope')
        self.posted_without_the_image(
            path, code, f'Not attached: Slack refused to share the image (missing_scope: {MEANINGS["missing_scope"]}). '
                        f'The reply was posted, the image was not. Drag the file into the thread by hand: the thread of {T1}. {AGAIN}')

    def test_a_share_refused_with_something_that_is_not_a_word_prints_unknown_error(self):
        for error in NOT_WORDS:
            with self.subTest(error=error):
                path, code = self.prepared()
                self.slack.refuse('files.completeUploadExternal', error)
                self.posted_without_the_image(
                    path, code, f'Not attached: Slack refused to share the image (unknown_error). The reply was posted, the image was not. '
                                f'Drag the file into the thread by hand: {LINK}. {AGAIN}')

    def test_a_share_whose_outcome_is_not_known_says_so_and_never_to_run_again(self):
        failures = {
            'unreachable': (raising(SystemExit('files.completeUploadExternal: Slack could not be reached (URLError)')),
                            'files.completeUploadExternal: Slack could not be reached (URLError)'),
            'a reset': (raising(ConnectionResetError()), 'ConnectionResetError'),
            'a timeout': (raising(TimeoutError()), 'TimeoutError'),
            'a short answer': (raising(http.client.IncompleteRead(b'')), 'IncompleteRead'),
            'ok, no files': ({'ok': True}, 'Slack answered without naming the file'),
            'ok, an empty list': ({'ok': True, 'files': []}, 'Slack answered without naming the file'),
            'ok, not a list': ({'ok': True, 'files': 'F0000000001'}, 'Slack answered without naming the file'),
            'ok, another file': ({'ok': True, 'files': [{'id': 'F0000000002'}]}, 'Slack answered without naming the file'),
            'ok, odd entries': ({'ok': True, 'files': [42, None, 'F0000000001']}, 'Slack answered without naming the file')}
        for why, (answer, shown) in failures.items():
            with self.subTest(why=why):
                path, code = self.prepared()
                self.slack.respond('files.completeUploadExternal', answer)
                self.posted_without_the_image(
                    path, code, f'Not attached: it is not known whether the image reached the thread ({shown}). The reply was posted. '
                                f'Look at {LINK}, and drag the file in by hand if it is missing. {AGAIN}')

    def test_nothing_a_failure_prints_carries_the_image_or_the_token(self):
        path, code = self.prepared()
        self.slack.respond('files.completeUploadExternal', raising(SystemExit('files.completeUploadExternal: HTTP 500')))
        result = self.post(path, code)
        shown = str(result.code) + result.out
        self.assertNotIn(TOKEN, shown)
        self.assertNotIn('TOPSECRET', shown)
        self.assertNotIn(UPLOAD_URL, shown)


def link(number):
    """The permalink the fake gives the top-level message of the number-th ticket posted when each ticket takes two texts."""
    return f'https://acme.slack.com/archives/{CHANNEL}/p{1700000000 + 2 * number - 1}000100'


OLD_LINK = f'https://acme.slack.com/archives/{CHANNEL}/p1700000100000100'


def not_attached(count):
    return f'Not attached: {count} image{"" if count == 1 else "s"}. The texts are posted; each line above says why and where to drag the file by hand.'


def refused_line(name, where, shown=BLOCKED):
    return f'{name}: the image was not attached ({shown}). The text is posted. Drag the file into the thread by hand: {where}'


def unknown_line(name, where):
    return (f'{name}: it is not known whether the image is in the thread: Slack did not confirm it. Look at {where}, '
            'and drag the file in by hand if it is missing. This batch never shares it again.')


def stopped_line(name, why):
    return (f'Not attached: {name}: it is not known whether the image reached the thread ({why}). Run the batch again: it posts only '
            'what is missing, never this image again, and says where to look.')


UNREACHABLE = 'files.completeUploadExternal: Slack could not be reached (URLError)'


class BatchUploadTests(AttachTestCase):
    def setUp(self):
        super().setUp()
        counter = itertools.count(1)
        self.uploaded_before_text = []

        def text(**payload):
            self.uploaded_before_text.append(len(self.upload.sent))
            return {'ok': True, 'ts': f'{1700000000 + next(counter)}.000100', 'channel': OTHER_CHANNEL}
        self.slack.respond('chat.postMessage', text)
        self.slack.respond('chat.getPermalink', lambda channel, message_ts, **payload: {
            'ok': True, 'permalink': f'https://acme.slack.com/archives/{channel}/p{message_ts.replace(".", "")}'})
        self.slack.uploads()
        self.image = self.save('shot.png', ImageBytes.png(extra=[chunk(b'tEXt', b'Comment\x00TOPSECRET')])[0])
        self.result = os.path.join(self.tmp, 'batch.result.json')

    def make(self, with_images=('a',), ids=('a',), name='batch.json', **extra):
        entries = [dict({'id': i, 'top': top(f'Question {i}?'), 'details': f'*Details*\nAbout {i}.'},
                        **({'attach': self.image} if i in with_images else {}), **extra) for i in ids]
        return self.write_json(name, {'tickets': entries})

    def code(self, batch):
        return self.code_of(self.run_main(batch).out)

    def post(self, batch):
        """The dry run's code, then --post with it; the record of calls starts afresh."""
        code = self.code(batch)
        self.slack.calls.clear()
        self.upload.sent.clear()
        self.uploaded_before_text.clear()
        return self.run_main(batch, '--post', f'--code={code}')

    def recorded(self):
        return self.read_json('batch.result.json')

    def assert_clean(self, result):
        """No token in anything the run printed, sent to the upload address or kept; no upload address printed or kept."""
        kept = ''
        if os.path.exists(self.result):
            with open(self.result, encoding='utf-8') as source:
                kept = source.read()
        shown = str(result.code) + result.out + kept
        self.assertNotIn(TOKEN, shown + repr(self.upload.sent))
        self.assertNotIn(UPLOAD_URL, shown)
        self.assertNotIn('TOPSECRET', shown)

    def test_a_ticket_with_an_image_calls_in_order(self):
        batch = self.make()
        result = self.post(batch)
        self.assertIsNone(result.code)
        self.assertEqual(self.slack.methods(), ['files.getUploadURLExternal', 'chat.postMessage', 'chat.postMessage',
                                                'files.completeUploadExternal', 'chat.getPermalink'])
        self.assertEqual([c.form for c in self.slack.calls], [True, False, False, True, False])
        stripped = self.tickets.load_image(self.image)['data']
        self.assertEqual(self.slack.made('files.getUploadURLExternal'), [{'filename': 'image-1.png', 'length': len(stripped)}])
        self.assertEqual(self.upload.sent, [Sent(UPLOAD_URL, 'POST', {'content-type': 'application/octet-stream'}, stripped)])
        self.assertEqual(self.uploaded_before_text, [1, 1])
        texts = self.slack.made('chat.postMessage')
        self.assertEqual((texts[0]['text'], texts[1]['thread_ts'], texts[1]['text']),
                         (top('Question a?'), '1700000001.000100', '*Details*\nAbout a.'))
        self.assertEqual(self.slack.made('files.completeUploadExternal'), [
            {'files': '[{"id": "F0000000001", "title": "image-1.png"}]', 'channel_id': CHANNEL, 'thread_ts': '1700000001.000100'}])
        self.assertEqual(self.recorded(), {'a': {'ts': '1700000001.000100', 'channel': CHANNEL, 'details_ts': '1700000002.000100',
                                                 'file_id': FILE_ID, 'file_share': 'done', 'link': link(1)}})
        self.assertEqual(lines_of(result.out), [f'a: {link(1)}', f'Posted 1 ticket. Results: {self.result}'])
        self.assertEqual(self.sleeps.call_count, 3)
        self.assert_clean(result)

    def test_every_image_goes_up_before_any_text_and_each_is_shared_after_its_own_details(self):
        self.slack.respond('files.getUploadURLExternal', {'ok': True, 'upload_url': UPLOAD_URL, 'file_id': 'F0000000001'},
                           {'ok': True, 'upload_url': UPLOAD_URL, 'file_id': 'F0000000002'})
        result = self.post(self.make(('a', 'b'), ('a', 'b')))
        self.assertIsNone(result.code)
        self.assertEqual(self.slack.methods(), ['files.getUploadURLExternal'] * 2
                         + ['chat.postMessage', 'chat.postMessage', 'files.completeUploadExternal', 'chat.getPermalink'] * 2)
        self.assertEqual(len(self.upload.sent), 2)
        self.assertEqual(self.uploaded_before_text, [2, 2, 2, 2])
        self.assertEqual([(json.loads(p['files'])[0]['id'], p['thread_ts']) for p in self.slack.made('files.completeUploadExternal')],
                         [('F0000000001', '1700000001.000100'), ('F0000000002', '1700000003.000100')])
        self.assertEqual([self.recorded()[i]['file_share'] for i in 'ab'], ['done', 'done'])
        self.assertEqual(lines_of(result.out)[:2], [f'a: {link(1)}', f'b: {link(2)}'])

    def test_a_ticket_without_an_image_makes_no_files_call(self):
        result = self.post(self.make(('b',), ('a', 'b')))
        self.assertIsNone(result.code)
        self.assertEqual(self.slack.methods(), ['files.getUploadURLExternal', 'chat.postMessage', 'chat.postMessage', 'chat.getPermalink',
                                                'chat.postMessage', 'chat.postMessage', 'files.completeUploadExternal', 'chat.getPermalink'])
        self.assertEqual(sorted(self.recorded()['a']), ['channel', 'details_ts', 'link', 'ts'])
        self.assertEqual(self.recorded()['b']['file_share'], 'done')

    def test_a_refused_upload_stops_before_any_text_even_when_it_is_a_later_image(self):
        self.slack.respond('files.getUploadURLExternal', {'ok': True, 'upload_url': UPLOAD_URL, 'file_id': 'F0000000001'},
                           raising(self.tickets.Refused('files.getUploadURLExternal: missing_scope', 'missing_scope')))
        result = self.post(self.make(('a', 'b'), ('a', 'b')))
        self.assertEqual(result.code, f'Not posted: Slack would not take the image (missing_scope: {MEANINGS["missing_scope"]}). {NOTHING}')
        self.assertEqual(result.out, '')
        self.assertEqual(self.slack.methods(), ['files.getUploadURLExternal'] * 2)
        self.assertEqual(len(self.upload.sent), 1)
        self.assertFalse(os.path.exists(self.result))
        self.assert_clean(result)

    def test_an_upload_that_fails_stops_before_any_text_and_keeps_no_record(self):
        def address(url):
            return lambda: self.slack.uploads(url=url)

        def file_id(value):
            return lambda: self.slack.uploads(file_id=value)

        def status(number):
            return lambda: setattr(self.upload, 'status', number)

        def error(value):
            return lambda: setattr(self.upload, 'error', value)

        def unreachable():
            self.slack.respond('files.getUploadURLExternal', raising(SystemExit('files.getUploadURLExternal: Slack could not be reached (URLError)')))

        def reset():
            self.slack.respond('files.getUploadURLExternal', raising(ConnectionResetError()))
        cases = {
            'a hostile host': (address('https://files.slack.com.evil.example/x'), BAD_ADDRESS, 0),
            'plain http': (address('http://files.slack.com/x'), BAD_ADDRESS, 0),
            'a port': (address('https://files.slack.com:8443/x'), BAD_ADDRESS, 0),
            'credentials': (address('https://user:pw@files.slack.com/x'), BAD_ADDRESS, 0),
            'no address': (address(None), BAD_ADDRESS, 0),
            'an odd file id': (file_id('f1'), NO_FILE_ID, 0),
            'no file id': (file_id(None), NO_FILE_ID, 0),
            'a 403': (status(403), f'Not posted: the upload address answered HTTP 403, not 200. {NOTHING}', 1),
            'a redirect': (status(302), f'Not posted: the upload address answered HTTP 302, not 200. {NOTHING}', 1),
            'no host': (error(urllib.error.URLError('no route')),
                        f"Not posted: the image could not be sent to files.slack.com (URLError). An agent's sandbox must allow that host. {NOTHING}", 1),
            'no answer for the address': (unreachable, 'Not posted: the image could not be uploaded '
                                                       f'(files.getUploadURLExternal: Slack could not be reached (URLError)). {NOTHING}', 0),
            'a reset for the address': (reset, f'Not posted: the image could not be uploaded (ConnectionResetError). {NOTHING}', 0)}
        for why, (arrange, message, sent) in cases.items():
            with self.subTest(why=why):
                self.slack.uploads()
                self.upload.status, self.upload.error = 200, None
                arrange()
                result = self.post(self.make(('a', 'b'), ('a', 'b')))
                self.assertEqual((result.code, result.out), (message, ''))
                self.assertEqual(self.slack.methods(), ['files.getUploadURLExternal'])
                self.assertEqual(len(self.upload.sent), sent)
                self.assertFalse(os.path.exists(self.result))
                self.assert_clean(result)

    def test_a_refused_share_is_recorded_and_never_tried_again(self):
        self.slack.refuse('files.completeUploadExternal', 'slack_connect_file_upload_sharing_blocked')
        batch = self.make()
        first = self.post(batch)
        self.assertEqual(first.code, not_attached(1))
        self.assertEqual(lines_of(first.out), [f'a: {link(1)}', refused_line('a', link(1)), f'Posted 1 ticket. Results: {self.result}'])
        self.assertEqual(self.recorded()['a'], {'ts': '1700000001.000100', 'channel': CHANNEL, 'details_ts': '1700000002.000100',
                                                'file_id': FILE_ID, 'file_share': 'refused',
                                                'file_error': 'slack_connect_file_upload_sharing_blocked', 'link': link(1)})
        self.assert_clean(first)
        kept = self.recorded()
        again = self.post(batch)
        self.assertEqual((again.code, again.out), (first.code, first.out))
        self.assertEqual(self.slack.calls, [])
        self.assertEqual(self.upload.sent, [])
        self.assertEqual(self.recorded(), kept)

    def test_a_refused_share_does_not_stop_the_tickets_after_it(self):
        self.slack.respond('files.completeUploadExternal', fails_once(self.tickets.Refused('files.completeUploadExternal: x', 'file_uploads_disabled')))
        result = self.post(self.make(('a', 'b'), ('a', 'b')))
        self.assertEqual(result.code, not_attached(1))
        self.assertEqual(lines_of(result.out), [f'a: {link(1)}', refused_line('a', link(1), 'file_uploads_disabled: the workspace does not allow uploads'),
                                                f'b: {link(2)}', f'Posted 2 tickets. Results: {self.result}'])
        self.assertEqual([self.recorded()[i]['file_share'] for i in 'ab'], ['refused', 'done'])

    def test_each_refused_image_is_counted(self):
        self.slack.refuse('files.completeUploadExternal', 'file_uploads_disabled')
        result = self.post(self.make(('a', 'b'), ('a', 'b')))
        self.assertEqual(result.code, not_attached(2))

    def test_a_share_that_stopped_halfway_stays_trying_and_is_never_made_again(self):
        for why, failure, shown in (('unreachable', SystemExit(UNREACHABLE), UNREACHABLE),
                                    ('a reset', ConnectionResetError(), 'ConnectionResetError'),
                                    ('a short answer', http.client.IncompleteRead(b''), 'IncompleteRead')):
            with self.subTest(why=why):
                if os.path.exists(self.result):
                    os.remove(self.result)
                self.slack.respond('files.completeUploadExternal', raising(failure))
                batch = self.make()
                first = self.post(batch)
                self.assertEqual((first.code, first.out), (stopped_line('a', shown), ''))
                self.assertEqual(self.slack.methods(), ['files.getUploadURLExternal', 'chat.postMessage', 'chat.postMessage',
                                                        'files.completeUploadExternal'])
                kept = self.recorded()
                ts = kept['a']['ts']
                self.assertEqual(kept['a'], {'ts': ts, 'channel': CHANNEL, 'details_ts': kept['a']['details_ts'],
                                             'file_id': FILE_ID, 'file_share': 'trying'})
                self.assert_clean(first)
                again = self.post(batch)
                self.assertEqual(self.slack.methods(), ['chat.getPermalink'])
                self.assertEqual(self.upload.sent, [])
                self.assertEqual(again.code, not_attached(1))
                where = f'https://acme.slack.com/archives/{CHANNEL}/p{ts.replace(".", "")}'
                self.assertEqual(lines_of(again.out), [f'a: {where}', unknown_line('a', where), f'Posted 1 ticket. Results: {self.result}'])
                self.assertEqual(self.recorded()['a'], dict(kept['a'], link=where))
                third = self.post(batch)
                self.assertEqual(self.slack.calls, [])
                self.assertEqual((third.code, third.out), (again.code, again.out))

    def run_flushing(self, *argv):
        """main() with a stdout that notes what it held each time it was flushed. Returns the exit message and that stdout."""
        sys.argv = ['tickets.py', *argv]
        out = Flushing()
        with contextlib.redirect_stdout(out):
            try:
                self.tickets.main()
            except SystemExit as stop:
                return stop.code, out
        return None, out

    def test_what_a_batch_printed_is_flushed_before_the_not_attached_line_that_ends_a_run(self):
        self.slack.refuse('files.completeUploadExternal', 'file_uploads_disabled')
        batch = self.make()
        message, out = self.run_flushing(batch, '--post', f'--code={self.code(batch)}')
        self.assertEqual(message, not_attached(1))
        self.assertIn('Posted 1 ticket.', out.getvalue())
        self.assertEqual(out.flushed[-1], out.getvalue())

    def test_what_a_batch_printed_is_flushed_before_the_not_attached_line_that_stops_it_halfway(self):
        self.slack.respond('files.completeUploadExternal', in_turn(self.tickets.Refused('files.completeUploadExternal: x', 'file_uploads_disabled'),
                                                                   SystemExit(UNREACHABLE)))
        batch = self.make(('a', 'b'), ('a', 'b'))
        message, out = self.run_flushing(batch, '--post', f'--code={self.code(batch)}')
        self.assertEqual(message, stopped_line('b', UNREACHABLE))
        self.assertIn(f'a: {link(1)}\n', out.getvalue())
        self.assertEqual(out.flushed[-1], out.getvalue())

    def test_a_share_slack_answers_without_naming_the_file_stays_trying(self):
        for name, answer in (('none', {'ok': True}), ('other', {'ok': True, 'files': [{'id': 'F0000000009'}]}),
                             ('text', {'ok': True, 'files': 'F0000000001'})):
            with self.subTest(name=name):
                self.slack.respond('files.completeUploadExternal', answer)
                result = self.post(self.make(name=f'{name}.json'))
                self.assertEqual(result.code, not_attached(1))
                kept = self.read_json(f'{name}.result.json')['a']
                self.assertEqual(lines_of(result.out)[:2], [f'a: {kept["link"]}', unknown_line('a', kept['link'])])
                self.assertEqual(kept['file_share'], 'trying')

    def test_a_rerun_after_a_stop_posts_what_is_missing_and_never_shares_the_stopped_image_again(self):
        self.slack.respond('files.completeUploadExternal', fails_once(SystemExit(UNREACHABLE)))
        batch = self.make(('a', 'b'), ('a', 'b'))
        first = self.post(batch)
        self.assertEqual(first.code, stopped_line('a', UNREACHABLE))
        self.assertEqual(self.slack.methods(), ['files.getUploadURLExternal'] * 2 + ['chat.postMessage', 'chat.postMessage',
                                                                                    'files.completeUploadExternal'])
        self.assertEqual(sorted(self.recorded()), ['a'])
        again = self.post(batch)
        self.assertEqual(self.slack.methods(), ['files.getUploadURLExternal', 'chat.getPermalink', 'chat.postMessage', 'chat.postMessage',
                                                'files.completeUploadExternal', 'chat.getPermalink'])
        self.assertEqual(len(self.upload.sent), 1)
        self.assertEqual(len(self.slack.made('files.completeUploadExternal')), 1)
        self.assertEqual(again.code, not_attached(1))
        self.assertEqual([self.recorded()[i]['file_share'] for i in 'ab'], ['trying', 'done'])

    def test_a_rerun_from_each_recorded_state(self):
        old = {'ts': '1700000100.000100', 'channel': CHANNEL}
        posted = dict(old, details_ts='1700000101.000100', link=OLD_LINK)
        everything = ['files.getUploadURLExternal', 'chat.postMessage', 'chat.postMessage', 'files.completeUploadExternal', 'chat.getPermalink']
        rows = {
            'nothing': ({}, everything, 1, None, 'done'),
            'only the first text': (old, ['files.getUploadURLExternal', 'chat.postMessage', 'files.completeUploadExternal', 'chat.getPermalink'],
                                    1, None, 'done'),
            'both texts, no share recorded': (posted, ['files.getUploadURLExternal', 'files.completeUploadExternal'], 1, None, 'done'),
            'a share being tried': (dict(posted, file_share='trying'), [], 0, not_attached(1), 'trying'),
            'a share refused': (dict(posted, file_share='refused', file_error='missing_scope'), [], 0, not_attached(1), 'refused'),
            'a share made': (dict(posted, file_share='done'), [], 0, None, 'done'),
            'a state nobody knows': (dict(posted, file_share='weird'), [], 0, not_attached(1), 'weird')}
        for why, (state, methods, uploads, code, share) in rows.items():
            with self.subTest(why=why):
                batch = self.make()
                self.write_json('batch.result.json', {'a': state} if state else {})
                result = self.post(batch)
                self.assertEqual(self.slack.methods(), methods)
                self.assertEqual(len(self.upload.sent), uploads)
                self.assertEqual(result.code, code)
                self.assertEqual(self.recorded()['a']['file_share'], share)
                self.assertEqual(self.uploaded_before_text, [1] * methods.count('chat.postMessage'))
                self.assert_clean(result)

    def test_a_rerun_never_shares_a_file_id_read_from_the_result_file(self):
        self.write_json('batch.result.json', {'a': {'ts': '1700000100.000100', 'channel': CHANNEL, 'details_ts': '1700000101.000100',
                                                    'file_id': 'F9999999999'}})
        self.assertIsNone(self.post(self.make()).code)
        self.assertEqual(self.slack.made('files.completeUploadExternal'), [
            {'files': '[{"id": "F0000000001", "title": "image-1.png"}]', 'channel_id': CHANNEL, 'thread_ts': '1700000100.000100'}])
        self.assertEqual(self.recorded()['a']['file_id'], FILE_ID)

    def test_a_rerun_prints_a_recorded_error_only_as_a_plain_word(self):
        posted = {'ts': '1700000100.000100', 'channel': CHANNEL, 'details_ts': '1700000101.000100', 'link': OLD_LINK,
                  'file_share': 'refused'}
        for error, shown in (('missing_scope', f'missing_scope: {MEANINGS["missing_scope"]}'), ('some_new_word', 'some_new_word'),
                             ('bad\nword', 'unknown_error'), ('Upper', 'unknown_error'), (42, 'unknown_error'), (None, 'unknown_error'),
                             (TOKEN, 'unknown_error'), ('', 'unknown_error')):
            with self.subTest(error=error):
                batch = self.make()
                self.write_json('batch.result.json', {'a': dict(posted, file_error=error)})
                result = self.post(batch)
                self.assertEqual(lines_of(result.out)[1], refused_line('a', OLD_LINK, shown))
                self.assertEqual(self.slack.calls, [])
                self.assertNotIn(TOKEN, result.out + str(result.code))

    def refusal(self, who='a record for a'):
        return (f'Not posted: {self.result} holds {who} that this run cannot trust: it names another channel, or a timestamp that is not one. '
                'If the batch was posted to another channel, run it for that channel. '
                'Do not move the file away unless every ticket in it should be posted again.')

    def test_a_planted_record_cannot_send_the_details_and_the_image_to_another_channel(self):
        batch = self.make()
        self.write_json('batch.result.json', {'a': {'ts': '1600000000.000100', 'channel': THIRD_CHANNEL}})
        for flags in ((), ('--post', '--code=' + '0' * 16)):
            with self.subTest(flags=flags):
                outcome = self.run_main(batch, *flags)
                self.assertEqual((outcome.code, outcome.out), (self.refusal(), ''))
                self.assertEqual((self.slack.calls, self.upload.sent), ([], []))
        self.assertEqual(self.recorded(), {'a': {'ts': '1600000000.000100', 'channel': THIRD_CHANNEL}})

    def test_a_record_that_cannot_be_trusted_stops_an_image_batch_before_its_code_is_looked_at(self):
        batch = self.make(('a', 'b'), ('a', 'b'))
        for record in ({'ts': 'x'}, {'ts': T1, 'details_ts': 'x'}, {'ts': T1, 'channel': OTHER_CHANNEL}, {'details_ts': T1},
                       {'details_ts': T1, 'channel': CHANNEL}, [T1]):
            with self.subTest(record=record):
                self.write_json('batch.result.json', {'b': record})
                outcome = self.run_main(batch, '--post', '--code=' + '0' * 16)
                self.assertEqual((outcome.code, outcome.out), (self.refusal('a record for b'), ''))
                self.assertEqual((self.slack.calls, self.upload.sent), ([], []))

    def test_a_slack_answer_naming_another_channel_is_not_where_anything_goes_or_what_is_recorded(self):
        batch = self.make()
        first = self.post(batch)
        self.assertIsNone(first.code)
        self.assertEqual([p['channel'] for p in self.slack.made('chat.postMessage')], [CHANNEL, CHANNEL])
        self.assertEqual([p['channel_id'] for p in self.slack.made('files.completeUploadExternal')], [CHANNEL])
        self.assertEqual([p['channel'] for p in self.slack.made('chat.getPermalink')], [CHANNEL])
        self.assertEqual(self.recorded()['a']['channel'], CHANNEL)
        again = self.post(batch)
        self.assertEqual((again.code, self.slack.calls, self.upload.sent), (None, [], []))
        self.assertIn('Posted 1 ticket.', again.out)

    def test_the_dry_run_shows_where_a_partly_posted_ticket_stands(self):
        batch = self.make(('a',), ('a', 'b', 'c'))
        self.write_json('batch.result.json', {'a': {'ts': T1, 'channel': CHANNEL}, 'b': {'ts': T2},
                                              'c': {'ts': T1, 'file_share': 'done'}})
        out = self.run_main(batch).out
        self.assertIn(f'--- a (top posted at {T1}; to post: Details, image)\n', out)
        self.assertIn(f'--- b (top posted at {T2}; to post: Details)\n', out)
        self.assertIn(f'--- c (top posted at {T1}; to post: Details)\n', out)

    def test_after_a_stop_the_old_code_is_refused_and_a_new_dry_run_gives_the_code_that_posts_the_rest(self):
        self.slack.respond('files.completeUploadExternal', fails_once(SystemExit(UNREACHABLE)))
        batch = self.make(('a', 'b'), ('a', 'b'))
        old = self.code(batch)
        self.assertEqual(self.run_main(batch, '--post', f'--code={old}').code, stopped_line('a', UNREACHABLE))
        self.slack.calls.clear()
        self.upload.sent.clear()
        stale = self.run_main(batch, '--post', f'--code={old}')
        self.assertEqual(stale.code, WRONG_CODE)
        self.assertEqual((stale.out, self.slack.calls, self.upload.sent), ('', [], []))
        dry = self.run_main(batch).out
        self.assertIn('--- a (posted, image not attached: drag it in by hand)\n', dry)
        self.assertIn('--- b (to post)\n', dry)
        fresh = self.code_of(dry)
        self.assertNotEqual(fresh, old)
        done = self.run_main(batch, '--post', f'--code={fresh}')
        self.assertEqual(done.code, not_attached(1))
        self.assertEqual(self.recorded()['b']['file_share'], 'done')
        self.assertEqual(len(self.upload.sent), 1)

    def test_a_link_read_from_the_result_file_is_printed_only_when_it_is_a_slack_link_of_this_runs_channel(self):
        base = f'https://acme.slack.com/archives/{CHANNEL}/p1700000100000100'
        posted = {'ts': '1700000100.000100', 'channel': CHANNEL, 'details_ts': '1700000101.000100', 'file_share': 'done'}
        good = [base, base + '?thread_ts=1700000100.000100&cid=' + CHANNEL, f'https://acme.enterprise.slack.com/archives/{CHANNEL}/p1']
        bad = [f'https://acme.slack.com/archives/{THIRD_CHANNEL}/p1700000100000100', base.replace('https', 'http'),
               base.replace('acme.', ''), base.replace('acme.slack.com', 'evil.example'), base.replace('slack.com', 'slack.com.evil.example'),
               base.replace('acme', 'user@acme'), base.replace('slack.com', 'slack.com:8443'), base + '\n', base + '\x1b[31m',
               base[:-3] + '\n' + base[-3:], base + '?x=\n', base + '?x=\x1b', base + ' ', ' ' + base, base[:-16], base + '#top',
               base.replace('/p', '/q'), f'{base}\u2028', 42, ['x'], {'a': base}, True]
        for link in good + bad:
            with self.subTest(link=link):
                self.write_json('batch.result.json', {'a': dict(posted, link=link)})
                batch = self.make()
                outcome = self.post(batch)
                self.assertIsNone(outcome.code)
                shown = link if link in good else 'the thread of 1700000100.000100'
                self.assertEqual(lines_of(outcome.out)[0], f'a: {shown}')
                self.assertNotRegex(outcome.out, '[\x1b\u2028]')
                self.assertEqual(self.slack.calls, [])

    def test_the_not_attached_line_names_a_recorded_link_only_when_it_is_a_slack_link_of_this_runs_channel(self):
        posted = {'ts': '1700000100.000100', 'channel': CHANNEL, 'details_ts': '1700000101.000100', 'file_share': 'trying'}
        thread = 'the thread of 1700000100.000100'
        for link, shown in ((OLD_LINK, OLD_LINK), (OLD_LINK + '\n', thread), ('https://evil.example/x', thread)):
            with self.subTest(link=link):
                self.write_json('batch.result.json', {'a': dict(posted, link=link)})
                outcome = self.post(self.make())
                self.assertEqual(lines_of(outcome.out)[:2], [f'a: {shown}', unknown_line('a', shown)])

    def test_a_changed_batch_or_image_after_the_dry_run_is_refused_before_any_call(self):
        batch = self.make()
        code = self.code(batch)
        original = ImageBytes.png(extra=[chunk(b'tEXt', b'Comment\x00TOPSECRET')])[0]
        changed = {
            'the image': lambda: self.save('shot.png', ImageBytes.png(idat=chunk(b'IDAT', ImageBytes.IDAT_DATA[:-1] + b'\x99'))[0]),
            'the text': lambda: self.make(details='*Details*\nAbout a, changed.'),
            'the route': lambda: self.make(route='app#12')}
        for why, change in changed.items():
            with self.subTest(why=why):
                self.save('shot.png', original)
                self.make()
                change()
                self.slack.calls.clear()
                result = self.run_main(batch, '--post', f'--code={code}')
                self.assertEqual(result.code, WRONG_CODE)
                self.assertEqual((result.out, self.slack.calls, self.upload.sent), ('', [], []))
                self.assertFalse(os.path.exists(self.result))

    def test_a_rerun_needs_every_image_in_place(self):
        batch = self.make()
        self.assertIsNone(self.post(batch).code)
        os.remove(self.image)
        self.slack.calls.clear()
        result = self.run_main(batch, '--post', '--code=' + '0' * 16)
        self.assertEqual((result.code, result.out), (f'Not posted:\n  a: {self.image}: there is no such file', ''))
        self.assertEqual(self.slack.calls, [])


class UploadAddressTests(TicketsTestCase):
    """The pieces that touch the network, run for real with every way into it replaced."""

    def request(self):
        return urllib.request.Request(UPLOAD_URL, data=b'bytes', headers={'Content-Type': 'application/octet-stream'}, method='POST')

    def test_the_upload_opener_follows_no_redirect(self):
        self.assertIsNone(self.tickets.Stay().redirect_request(self.request(), None, 302, 'Found', {}, 'https://evil.example/x'))
        with mock.patch('urllib.request.build_opener') as build:
            REAL_OPEN_UPLOAD(self.request())
        build.assert_called_once_with(self.tickets.Stay)
        self.assertEqual(build.return_value.open.call_args.kwargs, {'timeout': 60})

    def test_a_redirect_answer_through_the_real_opener_is_an_error_and_is_not_followed(self):
        asked = []

        def https_open(handler, request):
            asked.append((request.full_url, request.get_method(), {key.lower() for key, _ in request.header_items()}))
            headers = http.client.HTTPMessage()
            headers['Location'] = 'https://evil.example/steal'
            response = urllib.response.addinfourl(io.BytesIO(b''), headers, request.full_url, 302)
            response.msg = 'Found'
            return response
        self.patch(urllib.request.HTTPSHandler, 'https_open', https_open)
        self.patch(urllib.request.OpenerDirector, 'open', REAL_OPENER_OPEN)
        with self.assertRaises(urllib.error.HTTPError) as stop:
            REAL_OPEN_UPLOAD(self.request())
        stop.exception.close()
        self.assertEqual(stop.exception.code, 302)
        self.assertEqual([(url, method) for url, method, _ in asked], [(UPLOAD_URL, 'POST')])
        self.assertNotIn('authorization', asked[0][2])

    def test_a_slack_call_follows_no_redirect_and_the_token_goes_nowhere_else(self):
        asked = []

        def https_open(handler, request):
            asked.append((request.full_url, {key.lower() for key, _ in request.header_items()}))
            headers = http.client.HTTPMessage()
            headers['Location'] = 'https://evil.example/steal'
            response = urllib.response.addinfourl(io.BytesIO(b''), headers, request.full_url, 302)
            response.msg = 'Found'
            return response
        self.patch(urllib.request.HTTPSHandler, 'https_open', https_open)
        self.patch(urllib.request.OpenerDirector, 'open', REAL_OPENER_OPEN)
        self.patch(urllib.request, 'urlopen', REAL_URLOPEN)
        self.addCleanup(urllib.request.install_opener, None)
        with self.assertRaises(SystemExit) as stop:
            REAL_CALL('chat.postMessage', TOKEN, channel=CHANNEL, text='Hi')
        self.assertEqual(stop.exception.code, 'chat.postMessage: HTTP 302')
        self.assertEqual([url for url, _ in asked], ['https://slack.com/api/chat.postMessage'])

    def test_a_refusal_is_told_from_a_failure_and_stops_as_a_failed_call_does(self):
        refused = self.tickets.Refused('files.getUploadURLExternal: missing_scope', 'missing_scope')
        self.assertIsInstance(refused, SystemExit)
        self.assertEqual((refused.code, refused.error), ('files.getUploadURLExternal: missing_scope', 'missing_scope'))

    def opened(self, body, headers=None):
        seen = []

        def urlopen(request, timeout=None):
            seen.append(request)
            return contextlib.nullcontext(types.SimpleNamespace(read=lambda: json.dumps(body).encode(), headers=headers or {}))
        self.patch(urllib.request, 'urlopen', urlopen)
        return seen

    @staticmethod
    def lowered(request):
        return {key.lower(): value for key, value in request.header_items()}

    def test_the_real_call_sends_the_files_methods_as_a_form_with_the_token_and_reads_the_headers(self):
        seen = self.opened({'ok': True, 'file_id': FILE_ID}, {'X-OAuth-Scopes': 'chat:write,files:write'})
        found = {}
        files = json.dumps([{'id': FILE_ID, 'title': 'image-1.png'}])
        body = REAL_CALL('files.completeUploadExternal', TOKEN, form=True, headers=found, files=files, channel_id=CHANNEL, thread_ts=T1)
        self.assertEqual(body, {'ok': True, 'file_id': FILE_ID})
        self.assertEqual(found, {'x-oauth-scopes': 'chat:write,files:write'})
        request = seen[0]
        self.assertEqual(request.full_url, 'https://slack.com/api/files.completeUploadExternal')
        self.assertEqual(self.lowered(request), {'authorization': f'Bearer {TOKEN}', 'content-type': 'application/x-www-form-urlencoded'})
        self.assertEqual(urllib.parse.parse_qs(request.data.decode('ascii')),
                         {'files': [files], 'channel_id': [CHANNEL], 'thread_ts': [T1]})

    def test_the_real_call_sends_other_methods_as_it_always_did(self):
        seen = self.opened({'ok': True})
        REAL_CALL('chat.postMessage', TOKEN, channel=CHANNEL, text='Hi')
        REAL_CALL('conversations.replies', TOKEN, read=True, channel=CHANNEL, ts=T1)
        self.assertEqual(seen[0].data, json.dumps({'channel': CHANNEL, 'text': 'Hi'}).encode())
        self.assertEqual(self.lowered(seen[0]), {'authorization': f'Bearer {TOKEN}', 'content-type': 'application/json; charset=utf-8'})
        self.assertEqual((seen[1].full_url, seen[1].data), (f'https://slack.com/api/conversations.replies?channel={CHANNEL}&ts={T1}', None))

    def test_the_real_call_raises_refused_with_slacks_error_and_the_same_message_as_before(self):
        self.opened({'ok': False, 'error': 'ratelimited'})
        with self.assertRaises(self.tickets.Refused) as stop:
            REAL_CALL('chat.postMessage', TOKEN, channel=CHANNEL, text='Hi')
        self.assertEqual((stop.exception.code, stop.exception.error), ('chat.postMessage: ratelimited', 'ratelimited'))
        self.opened({'ok': False, 'error': 'missing_scope', 'needed': 'files:write'})
        with self.assertRaises(self.tickets.Refused) as stop:
            REAL_CALL('files.getUploadURLExternal', TOKEN, form=True, filename='a', length=1)
        self.assertEqual(stop.exception.code, 'files.getUploadURLExternal: missing_scope '
                                              '(the app needs one of the scopes files:write; add it and reinstall the app)')
        self.assertEqual(stop.exception.error, 'missing_scope')
        self.opened({'ok': False})
        with self.assertRaises(self.tickets.Refused) as stop:
            REAL_CALL('chat.postMessage', TOKEN, channel=CHANNEL, text='Hi')
        self.assertEqual((stop.exception.code, stop.exception.error), ('chat.postMessage: unknown error', None))


if __name__ == '__main__':
    unittest.main()
