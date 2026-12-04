"""Attaching an image, the part that sends it: the upload flow of --reply, with a fake Slack and a fake upload address. Nothing
here reaches the network: the fake records what would have gone where, with which headers, and every way into the network
raises. A refusal before the text goes out makes no upload and posts nothing."""
import contextlib
import http.client
import io
import json
import types
import unittest
import urllib.error
import urllib.parse
import urllib.request
import urllib.response
from unittest import mock

from helpers import (CHANNEL, FILE_ID, REAL_CALL, REAL_OPEN_UPLOAD, REAL_OPENER_OPEN, UPLOAD_URL, Sent, TicketsTestCase)
from test_attach import AttachTestCase, ImageBytes, chunk
from test_list_answers import LABEL_REFUSAL, T1, US, lines_of, said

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
    'http://files.slack.com/x', 'https://files.slack.com.evil.com/x', 'https://evil.com/files.slack.com',
    'https://files.slack.com@evil.com/x', 'https://evil.com\\@files.slack.com/', 'https://user:pw@files.slack.com/x',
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
        for error in (urllib.error.URLError('no route'), TimeoutError(), ConnectionResetError(), OSError('closed'), ValueError('bad')):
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
