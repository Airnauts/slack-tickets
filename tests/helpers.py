"""Shared pieces for the tests. Nothing here can reach Slack.

In-process tests stub the one function that talks to Slack (tickets.call), the one that uploads a file's bytes
(tickets.open_upload) and the token lookup (tickets.token), and make every way into the network raise, so a path that
was missed fails loudly. Command line tests run the script in a
process whose PATH is an empty folder, with no token, so it stops before any network call.
"""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import types
import unittest
import urllib.error
import urllib.request
from collections import namedtuple
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, 'skills', 'ticket', 'scripts', 'tickets.py')

CHANNEL = 'C0000000000'
OTHER_CHANNEL = 'C1111111111'
THIRD_CHANNEL = 'C2222222222'
ARABIC_INDIC_TS = '\u0661\u0667\u0660\u0660\u0660\u0660\u0660\u0660\u0660\u0660.\u0660\u0660\u0660\u0661\u0660\u0660'

PLEASE = "_Please answer in this message's thread, so the answer stays with the question._"
UPLOAD_URL = 'https://files.slack.com/upload/v1/TESTONLY'
FILE_ID = 'F0000000001'

Call = namedtuple('Call', 'method tok read payload form', defaults=(False,))
Sent = namedtuple('Sent', 'url method headers data')
Result = namedtuple('Result', 'code out')


class Hung(BaseException):
    """Not an Exception: the script's own broad handlers must not swallow it."""


@contextlib.contextmanager
def within(seconds):
    """Ends a block that waits for ever, such as an open() on a named pipe nobody writes to, with Hung, not a hung suite."""
    if not hasattr(signal, 'setitimer'):
        yield
        return

    def stop(number, frame):
        raise Hung(f'still waiting after {seconds} seconds')
    previous = signal.signal(signal.SIGALRM, stop)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def load_script():
    """The script as a module, without leaving bytecode in the skill's folder."""
    spec = importlib.util.spec_from_file_location('tickets', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    keep, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = keep
    return module


tickets = load_script()
REAL_CALL, REAL_OPEN_UPLOAD, REAL_OPENER_OPEN = tickets.call, tickets.open_upload, urllib.request.OpenerDirector.open
REAL_URLOPEN = urllib.request.urlopen


def clean_git_environment(ceiling):
    """Makes git in this process independent of the machine. Removes every inherited GIT_* variable (git exports
    GIT_DIR to a hook run from a linked worktree), stops git from looking for a repository at or above ceiling, and
    turns off the global and system configuration (hooks, templates, signing), so the tests' own git commands and
    the script's state_path() never act on a real repository."""
    for name in [n for n in os.environ if n.startswith('GIT_')]:
        del os.environ[name]
    os.environ['GIT_CEILING_DIRECTORIES'] = ceiling
    os.environ['GIT_CONFIG_GLOBAL'] = os.devnull
    os.environ['GIT_CONFIG_NOSYSTEM'] = '1'
    # GIT_CONFIG_GLOBAL does not turn off git's default global ignore file, so name an empty one.
    os.environ['XDG_CONFIG_HOME'] = os.path.join(ceiling, 'xdg-config')
    os.environ['GIT_CONFIG_COUNT'] = '1'
    os.environ['GIT_CONFIG_KEY_0'] = 'core.excludesFile'
    os.environ['GIT_CONFIG_VALUE_0'] = os.devnull


def run_cli(args, channel=None):
    """Runs the script as a command, with nothing on PATH, no token and no GIT_* variables. Returns (exit code,
    output). Never posts: with no token the script stops before it could call Slack."""
    assert '--post' not in args, 'command line tests never post'
    with tempfile.TemporaryDirectory(prefix='tickets-path-') as empty:
        env = {k: v for k, v in os.environ.items() if not k.startswith(('SLACK_TICKETS_', 'GIT_'))}
        if channel is not None:
            env['SLACK_TICKETS_CHANNEL'] = channel
        env['PATH'] = empty
        done = subprocess.run([sys.executable, SCRIPT, *args], env=env, cwd=empty,
                              capture_output=True, text=True, timeout=60)
    return done.returncode, done.stdout + done.stderr


class FakeSlack:
    """Stands in for tickets.call. Records every call and answers with canned payloads per method name.

    respond(method, answer) takes a dict, a function of the call's arguments, or several of them in turn
    (the last one repeats). A function may raise. A method nobody gave an answer for fails the test."""

    def __init__(self):
        self.calls = []
        self.answers = {}
        self.headers = {}

    def respond(self, method, *answers):
        self.answers[method] = list(answers)

    def refuse(self, method, error):
        """Slack answering ok: false with this error."""
        def refused(**payload):
            raise tickets.Refused(f'{method}: {error}', error)
        self.respond(method, refused)

    def uploads(self, file_id=FILE_ID, url=UPLOAD_URL):
        """Slack giving an upload address and a file id, and taking the share of any file."""
        self.respond('files.getUploadURLExternal', {'ok': True, 'upload_url': url, 'file_id': file_id})
        self.respond('files.completeUploadExternal',
                     lambda files, **p: {'ok': True, 'files': [{'id': f['id'], 'title': f['title']} for f in json.loads(files)]})

    def __call__(self, method, tok, read=False, form=False, headers=None, **payload):
        self.calls.append(Call(method, tok, read, payload, form))
        if headers is not None:
            headers.update(self.headers.get(method, {}))
        if method not in self.answers:
            raise AssertionError(f'unexpected Slack call: {method} {payload}')
        answers = self.answers[method]
        answer = answers[min(len(self.made(method)) - 1, len(answers) - 1)]
        return answer(**payload) if callable(answer) else answer

    def made(self, method):
        """The payloads of every call to one method, in order."""
        return [c.payload for c in self.calls if c.method == method]

    def methods(self):
        return [c.method for c in self.calls]


class FakeUpload:
    """Stands in for tickets.open_upload: records each request (the lower-cased headers) and answers with status, or raises error."""

    def __init__(self):
        self.sent, self.status, self.error = [], 200, None

    def __call__(self, request):
        self.sent.append(Sent(request.full_url, request.get_method(), {k.lower(): v for k, v in request.header_items()}, request.data))
        if self.error is not None:
            raise self.error
        if not 200 <= self.status < 300:
            raise urllib.error.HTTPError(request.full_url, self.status, 'refused', {}, io.BytesIO())
        return contextlib.nullcontext(types.SimpleNamespace(status=self.status))


class FakeChannel:
    """conversations.history over a list of top-level messages: newest first, limit at a time, after oldest
    (and at it only with inclusive), with a cursor."""
    def __init__(self, messages):
        self.messages = messages

    def __call__(self, limit, cursor=None, oldest=None, inclusive=None, **payload):
        kept = sorted((m for m in self.messages
                       if not oldest or float(m['ts']) > float(oldest) or (inclusive == 'true' and m['ts'] == oldest)),
                      key=lambda m: -float(m['ts']))
        start = int(cursor or 0)
        more = start + limit < len(kept)
        return {'ok': True, 'messages': kept[start:start + limit],
                'response_metadata': {'next_cursor': str(start + limit) if more else ''}}


class TicketsTestCase(unittest.TestCase):
    """A scratch folder as the current folder, no Slack variables, and Slack out of reach."""

    def setUp(self):
        self.tickets = tickets
        self.start = os.getcwd()
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='tickets-test-'))
        self.addCleanup(self.remove_tmp)
        os.chdir(self.tmp)

        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop('SLACK_TICKETS_CHANNEL', None)
        os.environ.pop('SLACK_TICKETS_TOKEN', None)
        os.environ.pop('SLACK_TICKETS_STATE', None)
        # A scratch folder is never part of a repository that happens to hold the temporary folder.
        self.git_ceiling = os.path.dirname(self.tmp)
        clean_git_environment(self.git_ceiling)

        self.slack = FakeSlack()
        self.patch(tickets, 'call', self.slack)
        self.patch(tickets, 'token', lambda: 'xoxb-test')
        self.upload = FakeUpload()
        self.patch(tickets, 'open_upload', self.upload)
        self.patch(urllib.request, 'urlopen', side_effect=AssertionError('a test tried to reach the network'))
        self.patch(urllib.request.OpenerDirector, 'open', side_effect=AssertionError('a test tried to reach the network'))
        self.patch(socket, 'create_connection', side_effect=AssertionError('a test tried to reach the network'))
        self.patch(sys, 'argv', ['tickets.py'])
        self.sleeps = self.patch(tickets.time, 'sleep')

    def patch(self, target, name, *args, **kwargs):
        patcher = mock.patch.object(target, name, *args, **kwargs)
        started = patcher.start()
        self.addCleanup(patcher.stop)
        return started

    def remove_tmp(self):
        os.chdir(self.start)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def set_channel(self, channel=CHANNEL):
        os.environ['SLACK_TICKETS_CHANNEL'] = channel

    def run_main(self, *argv):
        """tickets.main() with these arguments. Returns (code, output): code is None when main returned,
        otherwise what it exited with (a message, for a refusal)."""
        sys.argv = ['tickets.py', *argv]
        out = io.StringIO()
        code = None
        with contextlib.redirect_stdout(out):
            try:
                tickets.main()
            except SystemExit as stop:
                code = stop.code
        return Result(code, out.getvalue())

    def write(self, name, text):
        """A file in the scratch folder; returns its path."""
        path = os.path.join(self.tmp, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as out:
            out.write(text)
        return path

    def write_json(self, name, value):
        return self.write(name, json.dumps(value))

    def read_json(self, name):
        with open(os.path.join(self.tmp, name), encoding='utf-8') as source:
            return json.load(source)

