#!/usr/bin/env python3
"""Tickets in a Slack channel through Slack's own API: post a reviewed batch, and check for replies.

  tickets.py batch.json            dry run: prints what would be posted, posts nothing
  tickets.py batch.json --post     posts; safe to run again, already posted tickets are skipped
  tickets.py --list                one line per open ticket (loaded with the skill, or run first; never fails)
  tickets.py --answers             replies that arrived since the last check, and how many tickets are open
  tickets.py --answers --all       every ticket with every reply (reads the whole channel)
  tickets.py --answers --peek      as --answers, without remembering what was shown
  tickets.py --talk                threads that are not tickets, with news since the last --talk, by where their last word came from
  tickets.py --talk --all          every such thread of the last 14 days (the newest 10)
  tickets.py --talk --peek         as --talk, without remembering what was shown
  tickets.py --thread <ts>         one thread in full: any top-level message of the channel
  tickets.py --people              who wrote in the channel in the last 14 days (the newest 50), with each member id, for a mention
  tickets.py --reply <ts> note.txt         dry run of a reply in a thread, a ticket's or any other: shows the message it starts with
  tickets.py --reply <ts> note.txt --post  posts it (a reply outside a ticket's thread starts with "*Reply* (<name>): ")
  tickets.py --reply <ts> note.txt --attach=<image>        dry run of a reply that also puts one PNG or JPEG in the thread
  tickets.py --reply <ts> note.txt --attach=<image> --post --code=<code>   posts it, when the code is the dry run's
  tickets.py --reply <ts> note.txt --to=<id>[,<id>...]   a reply that mentions 1 to 3 people; it ends with "*For:* <@id>"
  tickets.py --reply <ts> note.txt --to=<id> --post --code=<code>   posts it, when the code is the dry run's
  tickets.py --close <ts>          marks a ticket closed with a check mark (the top-level message's timestamp)
  tickets.py --reopen <ts>         takes this app's check mark off a ticket, so it is open again
  tickets.py --check               says which channel and whose token (never prints the token), and whether images can be attached
  tickets.py --setup               prints the setup steps and the Slack app manifest (needs nothing, calls nobody)
  tickets.py --sources-template    prints the template for the register of client documents
  tickets.py --sources             prints the register of client documents, if there is one
  tickets.py ... --channel=<id>    with any command: the channel for this run, when the project has none set
  tickets.py ... --json            with --list, --answers, --talk or --thread: one JSON document, the form for tools
  tickets.py ... --state=<name>    with --list, --answers or --talk: a state of the caller's own, see below
  tickets.py ...                   at most one of --reply, --close and --reopen in a call
  tickets.py ...                   --attach= and --to= only with --reply, --code= only with --post, each once
  tickets.py --people              takes no other option than --channel=

Configuration, two environment variables (in Claude Code: the project's .claude/settings.local.json, key "env"):
  SLACK_TICKETS_CHANNEL   the channel's id, for example C0123456789
  SLACK_TICKETS_TOKEN     the Slack app's bot token (xoxb-...)
Without SLACK_TICKETS_TOKEN the token is read from the macOS Keychain, service "slack-tickets"
(store it with: security add-generic-password -U -s slack-tickets -a slack -w).
A tool that checks the channel on its own may set a third, SLACK_TICKETS_STATE, to a name of up to 32 lowercase
letters, digits and hyphens: what it was shown is then kept in .slack-tickets/state-<name>.json, apart from the rest.

batch.json: {"tickets": [{"id": "refund-wording", "top": "...", "details": "...", "route": "app#12", "to": ["U0123ABCD"]}]}
Texts are Slack mrkdwn: *bold* with single asterisks (the question and each label), one line per field,
nobody mentioned in them (not even @channel, @here, @everyone or @group), and the top-level message says who asked ("*Asked by:* <name>").
"route" (optional) is the work item the question belongs to, <repo>#<number> or an issue key like ENG-1405; it is
posted as the Details' last line, "*Tracked in:* <route>".
"to" (optional) names 1 to 3 people to notify, by member id (U or W, then capitals and digits; never Slackbot). Each is
checked with Slack before a dry run shows it and before a post, and "*For:* <@id>" is added at the end of the field line.
"attach" (optional) is one PNG or JPEG of at most 10 MB, read from the batch file's folder when relative; its metadata
is removed and it goes into the thread after the Details as image-1.png or image-1.jpg. A post that carries an image, or a
mention that it would post, needs --code=<code>, the post code its dry run printed. A batch may mention 10 different people.
Results go to batch.result.json beside the batch. What --answers and --talk already showed, and where the oldest open ticket
was, is kept in .slack-tickets/state.json in the project (the main checkout, when run in a git worktree).
"""
import binascii
import datetime
import errno
import hashlib
import http.client
import io
import json
import os
import re
import stat
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

try:
    import fcntl
except ImportError:  # not a Unix system
    fcntl = None

KEYCHAIN = 'slack-tickets'
CLOSED = 'white_check_mark'
HINTS = 3
HINT_LENGTH = 200
QUESTION_LENGTH = 300
FIELD_LENGTH = 80
WINDOW_DAYS = 14
TALK_THREADS = 10  # threads printed per run
TALK_READS = 20  # threads read per run, printed or not
TALK_REPLIES = 3  # newest replies printed per thread
TALK_LENGTH = 400  # characters per message, one line
TALK_PAGES = 3  # conversations.replies pages per thread (600 messages)
THREAD_REPLIES = 20
THREAD_LENGTH = 1500
THREAD_PAGES = 10
THIS_APP, INSIDE, OUTSIDE, UNKNOWN, AN_APP = 'this app', 'inside', 'outside', 'unknown', 'an app'
LABEL = re.compile(r'\*[^*\n]+\* \([^()\n]*[^\s()][^()\n]*\):').match
# An underscore may stand beside the word (_@here_ is italic), a letter or digit before it makes an address.
BROADCAST = re.compile(r'(?<![^\W_])@(channel|here|everyone|group)(?![^\W_])', re.I).search
LINK = re.compile(r'<([a-z][a-z0-9+.-]*:[^|>\s]*)(?:\|[^>]*)?>|(https?://[^\s<>|]+)', re.I).finditer
STATE_NAME = re.compile(r'[a-z0-9][a-z0-9-]{0,31}').fullmatch
WORKSPACE = re.compile(r'https://[A-Za-z0-9.-]{1,253}/').fullmatch  # auth.test's url, which is printed: a plain host and nothing else
JSON_VERSION = 1
NAMED_STATES = 50  # the callers' own states whose read bound --reopen moves back, at most
NAMES_LISTED = 5  # of the states it leaves, named in the line that says so
FILES_LISTED = 5  # file names per message in JSON
FILE_LENGTH = 60
ORDER = ('--setup', '--sources-template', '--sources', '--check', '--list', '--answers', '--talk', '--thread', '--people', '--reply',
         '--close', '--reopen')  # the order main() runs them in
FLAGS = frozenset(('--list', '--answers', '--all', '--peek', '--talk', '--thread', '--people', '--reply', '--close', '--post', '--check',
                   '--setup', '--sources', '--sources-template', '--json', '--reopen'))
CONTROLS = re.compile(r'[\x00-\x08\x0b-\x1f\x7f-\x9f]')
LINE_BREAKS = re.compile(r'[\r\x0b\x0c\x1c-\x1e\x85\u2028\u2029]')
# Not Cn (unassigned): an old Python's tables would take a new emoji for one.
HIDDEN_CATEGORIES = frozenset(('Cf', 'Cc', 'Cs', 'Co'))
EMOJI_GLUE = {0xfe0e: None, 0xfe0f: None, 0x200d: None}  # what an emoji in a reply may hold; clean() still blanks them
FILLERS = re.compile('[\u3164\u115f\u1160\u2800\u034f]')  # draw nothing, and no category rule catches them
INVISIBLE = FILLERS.search
TIMESTAMP = re.compile(r'[0-9]{10}\.[0-9]{6}').fullmatch
CHANNEL_ID = re.compile(r'[CG][A-Z0-9]{6,}').fullmatch
# A work item: a repository's issue or pull request (app#12, .github#3), or an issue key (ENG-1405, MY_PROJ-12). ASCII only,
# never a path or a URL: a repository name starts with anything but a hyphen and holds a letter or a digit.
ROUTE = r'(?:(?=[._-]*[A-Za-z0-9])[A-Za-z0-9._][A-Za-z0-9._-]{0,63}#[1-9][0-9]{0,6}|[A-Z][A-Z0-9_]{1,9}-[1-9][0-9]{0,6})'
IS_ROUTE = re.compile(ROUTE).fullmatch
ROUTE_LINE = re.compile(r'(?:\*Tracked in:\*|Tracked in:) (' + ROUTE + ')').fullmatch
MEMBER = r'[UW][A-Z0-9]{2,20}'  # the script's own rule for a person's member id; Slack calls ids opaque
MEMBER_ID = re.compile(MEMBER).fullmatch
MENTIONS = 3  # people one ticket or reply may mention
MENTION = re.compile(r'<@(' + MEMBER + r')(?:\|[^<>]*)?>').findall
SLACKBOT = 'USLACKBOT'  # a member id by its shape, and no person
NOT_SEEN = (f'Not seen here in the last {WINDOW_DAYS} days: Slack notifies a mentioned person only when they are a member of '
            "this channel, and the app cannot read the channel's members.")
NOT_CHECKED = 'Not checked without a token: who these member ids are. With a token the dry run and the post check each one.'
TO_REFUSAL = ('Not posted: --to= takes 1 to 3 different member ids of people, separated by commas, like --to=U0123ABCD; '
              'never Slackbot, a channel or a group.')
REPLY_REFUSAL = 'Not posted: a reply needs some text, mentions nobody and fits one message.'
NAME_LENGTH = 60  # characters of a Slack name in a line of the script's own
PEOPLE = 50  # people --people lists
LOOKUPS = 80  # users.info calls --people makes, at most
SIDE_ORDER = {INSIDE: 0, OUTSIDE: 1, UNKNOWN: 2}  # the order of --people's rows, before newest first
BATCH_PEOPLE = 10  # different people one batch may mention
PEOPLE_END = 'Anyone else: ask for their member id (in Slack: their profile, then "Copy member ID").'
IMAGE_LIMIT = 10_000_000
PATH_REFUSAL = 'its path is empty or holds a control character'
DOT_REFUSAL = 'it is in a folder, or has a name, that starts with a dot'
IMAGE_PARTS = 100_000  # parts (chunks or segments) an image may hold
IMAGE_KINDS = {'.png': 'PNG', '.jpg': 'JPEG', '.jpeg': 'JPEG'}
IMAGE_NAMES = {'PNG': 'image-1.png', 'JPEG': 'image-1.jpg'}
OWN_IMAGES = tuple(IMAGE_NAMES.values())
PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'
PNG_END = b'\x00\x00\x00\x00IEND\xaeB`\x82'
# Kept: what shows the picture as drawn, at its size. Text, dates, EXIF, colour profiles (which can name a device) and the rest go.
PNG_KEPT = frozenset((b'IHDR', b'PLTE', b'tRNS', b'gAMA', b'cHRM', b'sRGB', b'pHYs', b'IDAT', b'IEND'))
PNG_BEFORE_DATA = frozenset((b'PLTE', b'tRNS', b'gAMA', b'cHRM', b'sRGB', b'pHYs'))
PNG_NAMED = frozenset((b'tEXt', b'zTXt', b'iTXt', b'eXIf', b'tIME', b'iCCP'))  # named when removed; others are "other"
PNG_LIMITS = {b'PLTE': 768, b'tRNS': 256, b'gAMA': 4, b'cHRM': 32, b'sRGB': 1}  # bytes of data a kept part may carry
PNG_DEPTHS = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}  # bit depths each colour type allows
JPEG_FRAMES = frozenset((0xC0, 0xC1, 0xC2, 0xC3, 0xC9, 0xCA, 0xCB))  # baseline, extended, progressive, lossless; not hierarchical
JPEG_TABLES, JPEG_TABLE_LIMIT = frozenset((0xDB, 0xC4, 0xCC)), 64  # quantization, Huffman and arithmetic-conditioning tables
JPEG_KEPT = JPEG_FRAMES | {0xC4, 0xCC, 0xDA, 0xDB, 0xDD}  # Huffman and arithmetic tables, a scan, quantization tables, restarts
TURNED = ('this photo is stored turned, and it would show sideways once its hidden data is removed. '
          'Export it upright and attach that')
UNREADABLE = ('its Exif data cannot be read, so it is not known whether it is stored turned. '
              'Export it again without Exif and attach that')
CODE = re.compile(r'[0-9a-f]{16}').fullmatch
NOTHING_POSTED = 'This run posted nothing.'
FILE_ID = re.compile(r'F[A-Z0-9]{6,31}').fullmatch
# The bytes of a local file go here, without the token: https on a subdomain of slack.com, nothing else. Never printed or kept.
UPLOAD_ADDRESS = re.compile(r'https://(?:[a-z0-9-]{1,63}\.)+slack\.com/[A-Za-z0-9._~%/+=:,;@?&-]{0,2000}').fullmatch
UNSURE = (SystemExit, OSError, http.client.HTTPException)  # a call that may or may not have reached Slack
FILE_REFUSALS = {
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
# The skill's own folder. realpath, so a symlinked script or skill folder still finds the files beside it.
SKILL_DIR = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
SETUP_FILES = (('The setup steps', 'references/setup.md'), ('The Slack app manifest', 'assets/slack-app-manifest.yaml'))


def channel_id():
    """The project's channel, or the one named with --channel=<id> when the project has none."""
    value = os.environ.get('SLACK_TICKETS_CHANNEL', '').strip()
    named = {a.split('=', 1)[1] for a in sys.argv[1:] if a.startswith('--channel=')}
    if value and not CHANNEL_ID(value):  # never print it: a token put in the wrong variable would land here
        sys.exit('SLACK_TICKETS_CHANNEL is set, but not to a channel id (like C0123456789). Correct it where it is set.')
    ids = (named | {value}) - {''}
    if len(ids) > 1:
        sys.exit('--channel names one channel, and only for a project that has none set.')
    chosen = next(iter(ids), '')
    if not CHANNEL_ID(chosen):
        sys.exit('SLACK_TICKETS_CHANNEL is not set to a channel id (like C0123456789). Set it in the environment (in '
                 'Claude Code: under "env" in the project\'s .claude/settings.local.json, then start a new session), '
                 'or name the channel for one run with --channel=<id>.')
    return chosen


def token():
    value = os.environ.get('SLACK_TICKETS_TOKEN', '').strip()
    if not value:
        try:
            found = subprocess.run(['security', 'find-generic-password', '-s', KEYCHAIN, '-w'], capture_output=True, text=True)
            value = found.stdout.strip() if found.returncode == 0 else ''
        except FileNotFoundError:  # no Keychain outside macOS
            pass
    if not value:
        sys.exit('No Slack token: set SLACK_TICKETS_TOKEN, or store it in the Keychain under "slack-tickets". tickets.py --setup prints the steps.')
    return value


def show_file(title, name):
    """Prints one file of the skill's folder between a header and an end line. Never raises: a missing file is said."""
    try:
        with open(os.path.join(SKILL_DIR, name), encoding='utf-8') as source:
            text = source.read().strip()
    except Exception as error:  # missing, unreadable or not UTF-8
        text = f"(Missing from the skill's folder: {name} ({type(error).__name__}).)"
    try:
        print(f'===== {title}: {name} =====\n{text}\n===== End of {name} =====\n')
    except Exception:  # a terminal that cannot show a character; the files are ASCII, so only a damaged copy
        pass


def open_plain(path):
    """path opened for reading, as bytes, through no link and without waiting on a pipe."""
    return open(path, 'rb', opener=lambda name, flags: os.open(name, flags | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)))


def why_not(info, limit=1_000_000, over='over 1 MB'):
    """Why a file that was just opened must not be read, from its fstat; '' when it may."""
    return ('not a plain file' if not stat.S_ISREG(info.st_mode)
            else 'it has more than one name' if info.st_nlink != 1
            else over if info.st_size > limit else '')


def sources():
    """The register of client documents: the project's (this checkout, then the main checkout), else the one under the
    home folder. Never raises. Reads only a plain file with one name and at most 1 MB, reached through no link, so it
    cannot print another file or stall."""
    places = []
    try:  # the top folders of this checkout and of the main one, as the state files find them
        places += [(os.path.dirname(os.path.dirname(path)), ('.claude', 'slack-tickets', 'sources.md')) for path in reversed(state_paths())]
    except Exception:  # the current folder may be gone
        pass
    try:
        places.append((os.path.join(os.path.expanduser('~'), '.claude', 'slack-tickets'), (channel_id(), 'sources.md')))
    except SystemExit:  # no channel is configured, so there is no second place
        pass
    for base, names in places:
        path = os.path.join(base, *names)
        if any(os.path.islink(os.path.join(base, *names[:depth])) for depth in range(1, len(names) + 1)):
            print(f'(Not read: {path} is reached through a link.)')
            continue
        try:  # the checks and the read use one descriptor
            with open_plain(path) as source:
                refusal = why_not(os.fstat(source.fileno()))
                text = '' if refusal else source.read(1_000_000).decode('utf-8')
        except FileNotFoundError:
            continue
        except Exception as error:  # unreadable or not UTF-8
            print(f'(Not read: {path} ({type(error).__name__}).)')
            continue
        if refusal:
            print(f'(Not read: {path} ({refusal}).)')
            continue
        text = CONTROLS.sub(' ', text).strip()
        if not text:
            print(f'The register is empty: {path}')
            return
        # The header's line count is what bounds the register: a line in the body can still look like the end marker.
        lines = count(text.count('\n') + 1, 'line')
        try:
            print(f'===== The register: {path} ({lines}) =====\n{text}\n===== End of the register =====')
        except Exception:  # a terminal that cannot show a character
            pass
        return
    print('No register yet. tickets.py --sources-template prints the template.')


def setup():
    """The setup steps and the Slack app manifest, from the skill's own folder, for an agent to lead someone through.
    Reads no token, checks no channel, calls nobody."""
    for title, name in SETUP_FILES:
        show_file(title, name)


class Refused(SystemExit):
    """A call Slack answered with ok: false. It stops the run as any failed call does; error is Slack's own word."""

    def __init__(self, message, error):
        super().__init__(message)
        self.error = error


def call(method, tok, read=False, form=False, headers=None, **payload):
    """One Slack call. Reading methods take their arguments in the address, the files methods as a form, other writing ones
    as JSON. headers, when given, is a dict that receives the response's headers, named in lower case."""
    no_redirects()
    url = f'https://slack.com/api/{method}'
    sent = {'Authorization': f'Bearer {tok}'}
    data = None
    if read:
        url += '?' + urllib.parse.urlencode(payload)
    elif form:
        data = urllib.parse.urlencode(payload).encode('ascii')
        sent['Content-Type'] = 'application/x-www-form-urlencoded'
    else:
        data = json.dumps(payload).encode('utf-8')
        sent['Content-Type'] = 'application/json; charset=utf-8'
    for _ in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=sent), timeout=30) as response:
                body = json.loads(response.read().decode('utf-8'))
                if headers is not None:
                    headers.update((key.lower(), value) for key, value in response.headers.items())
        except urllib.error.HTTPError as error:
            if error.code == 429:
                time.sleep(int(error.headers.get('Retry-After', '5')))
                continue
            sys.exit(f'{method}: HTTP {error.code}')
        except (urllib.error.URLError, TimeoutError, ValueError) as error:
            sys.exit(f'{method}: Slack could not be reached ({type(error).__name__})')
        if not body.get('ok'):
            hint = ''
            if body.get('needed'):
                hint = f' (the app needs one of the scopes {body["needed"]}; add it and reinstall the app)'
            elif body.get('error') in ('not_in_channel', 'channel_not_found'):
                hint = ' (invite the app to the channel: /invite @<the app>)'
            raise Refused(f'{method}: {body.get("error", "unknown error")}{hint}', body.get('error'))
        return body
    sys.exit(f'{method}: rate limited too many times')


def hidden(char):
    """A character a person cannot see or that moves the cursor: any format, control (but not a tab or a newline),
    surrogate or private-use character, and the variation selectors."""
    return char not in '\n\t' and (unicodedata.category(char) in HIDDEN_CATEGORIES
                                   or '\ufe00' <= char <= '\ufe0f' or '\U000e0100' <= char <= '\U000e01ef')


def clean(text):
    """Text from Slack that cannot draw a line of the script's own: every line break becomes a newline, every hidden
    character a space."""
    return ''.join(' ' if hidden(char) else char for char in LINE_BREAKS.sub('\n', text))


def seen(char):
    """True for one visible character that is not ASCII."""
    return char > '\x7f' and not char.isspace() and not hidden(char)


def glue_placed(text):
    """True when each EMOJI_GLUE character directly follows a visible non-ASCII character, never another of them. U+FE0F
    may also stand before U+20E3, which ends a keycap emoji. U+200D may follow a U+FE0F that is placed, when a visible
    non-ASCII character follows it, as in a rainbow flag."""
    for number, char in enumerate(text):
        if ord(char) in EMOJI_GLUE:
            before = text[number - 1:number]
            keycap = char == '\ufe0f' and text[number + 1:number + 2] == '\u20e3'
            joined = char == '\u200d' and before == '\ufe0f' and seen(text[number + 1:number + 2])
            if (before and ord(before) in EMOJI_GLUE and not joined) or not (seen(before) or keycap or joined):
                return False
    return True


def one_line(text):
    return ' '.join(clean(text).split())


def cut(text, length):
    return text[:length] + '...' if len(text) > length else text


def count(number, noun):
    return f'{number} {noun}' + ('' if number == 1 else 's')


def open_to_replace(path):
    """path opened for writing, and emptied only once it passes what reading a state file asks: no link, no waiting on a pipe
    (opening one for writing blocks until something reads it), and a plain file of one name and at most 1 MB."""
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    try:
        fd = os.open(path, flags, 0o666)
    except OSError as error:
        if error.errno == errno.ENXIO:  # a pipe nobody reads, or a socket
            raise OSError(0, 'not a plain file') from error
        raise
    try:
        refusal = why_not(os.fstat(fd))
        if refusal:
            raise OSError(0, refusal)
        os.ftruncate(fd, 0)
        return os.fdopen(fd, 'w', encoding='utf-8')
    except BaseException:
        os.close(fd)
        raise


def save(path, value, guarded=False):
    text = io.StringIO()
    json.dump(value, text, indent=2)  # before the file is opened: a value JSON cannot hold must not truncate it
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    with (open_to_replace(path) if guarded else open(path, 'w', encoding='utf-8')) as out:
        out.write(text.getvalue())


def load(path):
    try:
        with open(path, encoding='utf-8') as source:
            return json.load(source)
    except FileNotFoundError:
        return {}


def load_state(path):
    """A state file's JSON, opened as the register is: {} when there is no file, an OSError when it is not a plain file of at
    most 1 MB. A planted file may be a pipe, a link or huge, and --list reads it too."""
    try:
        with open_plain(path) as source:
            refusal = why_not(os.fstat(source.fileno()))
            if refusal:
                raise OSError(0, refusal)
            return json.loads(source.read().decode('utf-8'))
    except FileNotFoundError:
        return {}


def state_paths():
    """Where the state may be kept: .slack-tickets/state.json in the main checkout, which every git worktree shares,
    then the same file in the checkout the script is run from, for a sandbox that may not write outside it."""
    try:
        found = subprocess.run(['git', 'rev-parse', '--git-common-dir', '--show-toplevel'], capture_output=True, text=True, timeout=10)
        lines = found.stdout.split('\n') if found.returncode == 0 else []
    except (OSError, subprocess.TimeoutExpired):  # no git on this machine, or it hangs
        lines = []
    common = os.path.abspath(lines[0]) if lines and lines[0] else ''
    own = os.path.abspath(lines[1]) if len(lines) > 1 and lines[1] else os.getcwd()
    # Only a plain .git folder names the project; a submodule or a separate git dir is its own project.
    main = os.path.dirname(common) if os.path.basename(common) == '.git' and os.path.isdir(common) else own
    roots = [main] if os.path.realpath(own) == os.path.realpath(main) else [main, own]
    return [os.path.join(root, '.slack-tickets', 'state.json') for root in roots]


def state_name():
    """The caller's own state, or '' for the shared one: SLACK_TICKETS_STATE, or --state=<name> when that names no other."""
    value = os.environ.get('SLACK_TICKETS_STATE', '').strip()
    named = {a.split('=', 1)[1] for a in sys.argv[1:] if a.startswith('--state=')}
    if value and not STATE_NAME(value):  # never printed, as with the channel
        sys.exit('SLACK_TICKETS_STATE is set, but not to a state name (up to 32 lowercase letters, digits and hyphens). '
                 'Correct it where it is set.')
    if not all(STATE_NAME(name) for name in named):
        sys.exit('--state=<name> takes a state name: up to 32 lowercase letters, digits and hyphens.')
    names = (named | {value}) - {''}
    if len(names) > 1:
        sys.exit('--state names one state, and only when SLACK_TICKETS_STATE is not set to another.')
    return next(iter(names), '')


def state_files(name=''):
    """The places of one state, in state_paths()'s order: state.json, or state-<name>.json for a caller's own."""
    paths = state_paths()
    return paths if not name else [os.path.join(os.path.dirname(path), f'state-{name}.json') for path in paths]


def state_path():
    """The shared file: the first of state_paths()."""
    return state_paths()[0]


def linked(path):
    """True when the state file or its folder is a link, which could send a read or a write outside the project."""
    return os.path.islink(path) or os.path.islink(os.path.dirname(path))


def git_run(folder, *args):
    """One git command run in folder, or None when git is not there, hangs or the folder is not usable."""
    try:
        return subprocess.run(['git', '-C', folder, *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None


def git_exit(folder, *args):
    """The exit code of one git command run in folder, or None when git could not run it."""
    found = git_run(folder, *args)
    return None if found is None else found.returncode


def tracked(path):
    """True when git tracks the state file: a file that arrives with a branch, never the script's own."""
    pathspec = ':(icase).slack-tickets/' + os.path.basename(path)  # a file system that ignores letter case opens STATE.json as state.json
    return git_exit(os.path.dirname(os.path.dirname(path)), '--no-literal-pathspecs', 'ls-files', '--error-unmatch', '--', pathspec) == 0


def believable(last):
    """A reply's timestamp that can be true: a number, and not in the future (a day's slack for a clock that is off)."""
    try:
        return 0 < float(last) <= time.time() + 86400
    except (TypeError, ValueError, OverflowError):
        return False


def read_state(path):
    """The believable part of one state file. Raises on a file that is oddly shaped or unreadable."""
    state = {} if linked(path) or not os.path.lexists(path) or tracked(path) else load_state(path)
    times = {key: {ts: last for ts, last in state.get(key, {}).items() if isinstance(last, str) and believable(last)}
             for key in ('seen', 'hinted', 'waiting')}
    names = {user: one_line(str(name)) for user, name in state.get('names', {}).items()}
    found = state.get('oldest_open')
    bounds = {channel: last if isinstance(last, str) and TIMESTAMP(last) and believable(last) else ''
              for channel, last in (found.items() if isinstance(found, dict) else ()) if CHANNEL_ID(channel)}
    return dict(times, names=names, bounds=bounds)


def recall(name=''):
    """What --answers remembered in one state, read as something a stranger could have put in the project, from every place
    state_paths() names: the later timestamp per reply, hint or waiting thread wins, the first name per user stays, the earliest
    bound of each channel wins (an odd one means reading all of that channel). A missing, unreadable, linked, tracked or oddly shaped file
    counts as nothing remembered. Never raises."""
    seen, hinted, waiting, names, bounds = {}, {}, {}, {}, {}
    try:
        paths = state_files(name)
    except Exception:  # whatever the surroundings are, --list must still load with the skill
        paths = []
    for path in paths:
        try:
            part = read_state(path)
        except Exception:  # one bad file must not hide the other
            continue
        for merged, more in ((seen, part['seen']), (hinted, part['hinted']), (waiting, part['waiting'])):
            for ts, last in more.items():
                merged[ts] = max(merged.get(ts, last), last, key=float)
        for user, name in part['names'].items():
            names.setdefault(user, name)
        for channel, found in part['bounds'].items():
            bounds.setdefault(channel, []).append(found)
    return {'names': names, 'seen': seen, 'hinted': hinted, 'waiting': waiting,
            'oldest_open': {channel: '' if '' in found else min(found, key=float) for channel, found in bounds.items()}}


def write_state(path, state):
    """state may be a function of the path that returns what to write: it runs after every check, so what it read is as fresh as
    can be at the write."""
    folder = os.path.dirname(path)
    if linked(path):
        raise OSError(0, 'a link stands in its place')
    if tracked(path):
        raise OSError(0, 'git tracks it')
    os.makedirs(folder, exist_ok=True)
    try:  # before the state, so the state is never in the project without it; 'x' does not follow a link
        with open(os.path.join(folder, '.gitignore'), 'x', encoding='utf-8') as out:
            out.write('*\n')
    except FileExistsError:
        pass
    if git_exit(os.path.dirname(folder), 'check-ignore', '-q', '--', '.slack-tickets/' + os.path.basename(path)) == 1:
        raise OSError(0, 'git would not ignore it')
    save(path, state(path) if callable(state) else state, guarded=True)


def remember(state, name='', say=print):
    """Saves what was shown, in the caller's state. A folder that cannot be written costs a repeat next time, not the
    answers just printed. Returns whether it was written somewhere."""
    try:
        paths = state_files(name)
    except OSError as error:  # the current folder may be gone
        say(f'What was shown could not be remembered ({error.strerror}). The same replies will show as new next time.')
        return False
    failed = []
    for path in paths:
        try:
            write_state(path, state)
        except OSError as error:
            failed.append((path, error.strerror))
            continue
        if failed:
            say(f'Remembered in this checkout only ({path}). The shared file could not be used ({failed[0][0]}: {failed[0][1]}).')
        return True
    tried = '; '.join(f'{path}: {reason}' for path, reason in failed)
    say(f'What was shown could not be remembered ({tried}). The same replies will show as new next time.')
    return False


def remember_run(found, say=print):
    """Saves what a reading command showed. A bound that --reopen moved back after the command began stays moved back: the
    command read that ticket as closed."""
    state, name, channel, began = found['state'], found['name'], found['channel'], found['started']

    def settled(path):
        moved, mine = recall(name)['oldest_open'].get(channel), state['oldest_open'].get(channel)
        if moved and mine and began and float(moved) < min(float(began), float(mine)):
            state['oldest_open'][channel] = moved
        return state
    return remember(settled, name, say)


class Turned(ValueError):
    """An image whose Exif says it is stored turned."""


class Unreadable(ValueError):
    """An image whose Exif cannot be read to say whether it is stored turned."""


def checkout_top():
    """The top folder of the checkout the current folder is in, as git reports it; None when git does not."""
    try:
        found = git_run(os.getcwd(), 'rev-parse', '--show-toplevel')
    except OSError:  # the current folder is gone
        return None
    top = found.stdout.strip() if found and found.returncode == 0 else ''
    return os.path.abspath(top) if top else None


def dotted(path, top):
    """True when a part of path, as written and as it really is, starts with a dot. One prefix is exempt: when top, the
    current checkout's top folder from checkout_top(), is <dir>/.claude/worktrees/<name> (a Claude Code worktree), its
    .claude and worktrees parts do not count for a file below it, so .git, .claude and .env in the worktree still do."""
    for place, root in ((os.path.abspath(path), top), (os.path.realpath(path), top and os.path.realpath(top))):
        exempt = set()
        if root and (place + os.sep).startswith(root + os.sep):
            base = root.split(os.sep)
            if base[-3:-1] == ['.claude', 'worktrees']:
                exempt = {len(base) - 3, len(base) - 2}
        if any(part.startswith('.') for number, part in enumerate(place.split(os.sep)) if number not in exempt):
            return True
    return False


def descriptor_path(fd):
    """The path the system gives an open descriptor, or None where it cannot say."""
    if fcntl and hasattr(fcntl, 'F_GETPATH'):
        return os.fsdecode(fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024)).split(b'\0', 1)[0])
    if os.path.isdir('/proc/self/fd'):
        return os.readlink(f'/proc/self/fd/{fd}')
    return None


def odd_path(path):
    return not path or '\n' in path or '\t' in path or clean(path) != path


def load_image(path):
    """One PNG or JPEG named for a post, read once through one descriptor and stripped of all it carries besides its
    picture. The image as a dict, or a str that says why it is refused. Reads only a plain file of one name and at most
    IMAGE_LIMIT bytes, reached through no link and by no path with a dot part (see dotted()); an image stored turned is
    refused. A leading ~ is the home folder."""
    path = os.path.expanduser(path)
    if odd_path(path):
        return PATH_REFUSAL
    kind = IMAGE_KINDS.get(os.path.splitext(path)[1].lower())
    if not kind:
        return 'only a .png, .jpg or .jpeg file can be attached'
    try:
        top = checkout_top()
        if dotted(path, top):
            return DOT_REFUSAL
    except (OSError, ValueError) as error:
        return f'its path cannot be read ({type(error).__name__})'
    try:
        with open_plain(path) as source:
            info = os.fstat(source.fileno())
            real = descriptor_path(source.fileno()) or os.path.realpath(path)
            refusal = why_not(info, IMAGE_LIMIT, 'over 10 MB') or (
                'it is empty' if not info.st_size else PATH_REFUSAL if odd_path(real) else DOT_REFUSAL if dotted(real, top) else '')
            data = b'' if refusal else source.read(IMAGE_LIMIT + 1)
    except FileNotFoundError:
        return 'there is no such file'
    except OSError as error:
        return ('it is reached through a link' if error.errno == errno.ELOOP else 'not a plain file' if error.errno == errno.EISDIR
                else f'it cannot be read ({type(error).__name__})')
    if refusal or len(data) > IMAGE_LIMIT:
        return refusal or 'over 10 MB'
    if not data.startswith(PNG_SIGNATURE if kind == 'PNG' else b'\xff\xd8\xff'):
        return f'its name says {kind} and its bytes are not a {kind}'
    try:
        sent, width, height, removed, after = strip_image(kind, data)
    except Turned:
        return TURNED
    except Unreadable:
        return UNREADABLE
    except ValueError as error:  # the parsers' own fixed words, never the file's
        return f'it is not a whole {kind} ({error})'
    counted = {}
    for name in removed:
        counted[name] = counted.get(name, 0) + 1
    said = [f'{name} {number}' for name, number in counted.items()] + ([f'{after} bytes after its end'] if after else [])
    return {'kind': kind, 'name': IMAGE_NAMES[kind], 'data': sent, 'real': real, 'read': len(data), 'width': width, 'height': height,
            'removed': ', '.join(said) or 'nothing', 'sha256': hashlib.sha256(sent).hexdigest()}


def png_parts(data):
    """A PNG's parts (chunks) in order, as (name, bytes), and how many bytes follow its end. ValueError when it is not
    a whole PNG."""
    if not data.startswith(PNG_SIGNATURE):
        raise ValueError('it does not start as a PNG')
    parts, pos = [], len(PNG_SIGNATURE)
    while not parts or parts[-1][0] != b'IEND':
        if pos + 12 > len(data):
            raise ValueError('it ends before its last part')
        length = int.from_bytes(data[pos:pos + 4], 'big')
        name, end = data[pos + 4:pos + 8], pos + 12 + length
        if length > 0x7fffffff or end > len(data):
            raise ValueError('a part runs past the end of the file')
        if not re.fullmatch(rb'[A-Za-z]{4}', name):
            raise ValueError('a part has a name that is not four letters')
        if binascii.crc32(data[pos + 4:end - 4]) != int.from_bytes(data[end - 4:end], 'big'):
            raise ValueError('a part is damaged: its checksum is wrong')
        parts.append((name, data[pos:end]))
        if len(parts) > IMAGE_PARTS:
            raise ValueError('it has too many parts')
        pos = end
    return parts, len(data) - pos


def strip_png(data):
    """The parts of a PNG that draw it, where the output starts, its size, and the names of the parts removed."""
    parts, after = png_parts(data)
    names = [name for name, _ in parts]
    head = parts[0][1]
    if names[0] != b'IHDR' or len(head) != 25:
        raise ValueError('it does not begin with its header')
    width, height = int.from_bytes(head[8:12], 'big'), int.from_bytes(head[12:16], 'big')
    if (not (0 < width < 2 ** 31 and 0 < height < 2 ** 31) or head[16] not in PNG_DEPTHS.get(head[17], ()) or head[18:20] != b'\x00\x00'
            or head[20] > 1):
        raise ValueError('its header is not one a PNG can have')
    if any(names.count(name) > 1 for name in (b'IHDR', b'IEND') + tuple(PNG_BEFORE_DATA)) or parts[-1][1] != PNG_END:
        raise ValueError('it holds a part twice that a PNG holds once')
    if any(name not in PNG_KEPT and name[:1].isupper() for name in names):
        raise ValueError('it holds a part this script does not know and that is needed to show it')
    if any(len(part) - 12 > PNG_LIMITS.get(name, len(part)) for name, part in parts):
        raise ValueError('a part is longer than a PNG allows')
    if any(len(part) != 21 for name, part in parts if name == b'pHYs'):
        raise ValueError('a part is not the size a PNG gives it')
    if any(name == b'eXIf' and exif_orientation(part[8:-4]) != 1 for name, part in parts):
        raise Turned()
    kept = [(name, part) for name, part in parts if name in PNG_KEPT]
    order = [name for name, _ in kept]
    if b'IDAT' not in order or (head[17] == 3 and b'PLTE' not in order):
        raise ValueError('it has no picture data, or no palette for it')
    first, last = order.index(b'IDAT'), len(order) - 1 - order[::-1].index(b'IDAT')
    if set(order[first:last + 1]) != {b'IDAT'} or PNG_BEFORE_DATA & set(order[last:]):
        raise ValueError('its parts are out of order')
    removed = [name.decode('ascii') if name in PNG_NAMED else 'other' for name in names if name not in PNG_KEPT]
    return [part for _, part in kept], PNG_SIGNATURE, width, height, removed, after


def jpeg_parts(data):
    """A JPEG's parts in order, as (marker, bytes), each scan's coded data inside its SOS part, and how many bytes follow
    its end marker. ValueError when it is not a whole JPEG."""
    if not data.startswith(b'\xff\xd8'):
        raise ValueError('it does not start as a JPEG')
    parts, pos = [], 2
    while True:
        if pos >= len(data) or data[pos] != 0xFF:
            raise ValueError('it is damaged: a part does not start where the one before it ends')
        while pos < len(data) and data[pos] == 0xFF:  # fill bytes may stand before any marker
            pos += 1
        if pos >= len(data):
            raise ValueError('it ends before its end marker')
        marker = data[pos]
        pos += 1
        if marker == 0xD9:
            return parts, len(data) - pos
        if marker in (0x00, 0x01) or 0xD0 <= marker <= 0xD8:
            raise ValueError('it holds a marker out of place')
        if pos + 2 > len(data):
            raise ValueError('a part runs past the end of the file')
        length = int.from_bytes(data[pos:pos + 2], 'big')
        if length < 2 or pos + length > len(data):
            raise ValueError('a part runs past the end of the file')
        part = bytes((0xFF, marker)) + data[pos:pos + length]
        pos += length
        if marker == 0xDA:  # the coded data runs to the first marker that is not a stuffed byte or a restart
            start = pos
            while True:
                at = data.find(b'\xff', pos)
                if at < 0 or at + 1 >= len(data):
                    raise ValueError('it ends inside its picture data')
                if data[at + 1] == 0x00 or 0xD0 <= data[at + 1] <= 0xD7:
                    pos = at + 2
                    continue
                break
            part += data[start:at]
            pos = at
        parts.append((marker, part))
        if len(parts) > IMAGE_PARTS:
            raise ValueError('it has too many parts')


def adobe(marker, part):
    """The 14-byte Adobe segment, which tells a decoder how the colours are stored, and nothing else."""
    return marker == 0xEE and part[2:4] == b'\x00\x0e' and part[4:9] == b'Adobe'


def exif_orientation(tiff):
    """The Orientation in the first directory of an Exif part's TIFF block, 1 when it names none. Unreadable on any doubt."""
    order = {b'II': 'little', b'MM': 'big'}.get(tiff[:2])
    if not order or int.from_bytes(tiff[2:4], order) != 42:
        raise Unreadable()
    start = int.from_bytes(tiff[4:8], order)
    entries = int.from_bytes(tiff[start:start + 2], order)
    if start < 8 or len(tiff) < start + 2 + 12 * entries:
        raise Unreadable()
    for at in range(start + 2, start + 2 + 12 * entries, 12):
        if int.from_bytes(tiff[at:at + 2], order) == 0x0112:
            if int.from_bytes(tiff[at + 2:at + 4], order) != 3 or int.from_bytes(tiff[at + 4:at + 8], order) != 1:
                raise Unreadable()
            return int.from_bytes(tiff[at + 8:at + 10], order)
    return 1


def strip_jpeg(data):
    """The parts of a JPEG that draw it, where the output starts, its size, and the names of the parts removed. Turned when
    its Exif says it is stored turned: without Exif it would show sideways. Unreadable when its Exif cannot say."""
    parts, after = jpeg_parts(data)
    markers = [marker for marker, _ in parts]
    if sum(marker in JPEG_TABLES for marker in markers) > JPEG_TABLE_LIMIT:
        raise ValueError('it has too many parts')
    frames = [at for at, marker in enumerate(markers) if marker in JPEG_FRAMES]
    frame = parts[frames[0]][1] if frames else b''
    if (len(frames) != 1 or 0xDA not in markers or markers.index(0xDA) < frames[0] or len(frame) < 10 or not 1 <= frame[9] <= 4
            or int.from_bytes(frame[2:4], 'big') != 8 + 3 * frame[9]):
        raise ValueError('it does not have one frame header before its picture data')
    height, width = int.from_bytes(frame[5:7], 'big'), int.from_bytes(frame[7:9], 'big')
    if not (width and height):
        raise ValueError('its frame header gives no size')
    if any(not (marker in JPEG_KEPT or 0xE0 <= marker <= 0xEF or marker == 0xFE) for marker in markers):
        raise ValueError('it holds a part this script does not know')
    if any(marker == 0xE1 and part[4:10] == b'Exif\x00\x00' and exif_orientation(part[10:]) != 1 for marker, part in parts):
        raise Turned()
    kept = [part for marker, part in parts if marker in JPEG_KEPT or adobe(marker, part)]
    removed = ['COM' if marker == 0xFE else f'APP{marker - 0xE0}' for marker, part in parts
               if not (marker in JPEG_KEPT or adobe(marker, part))]
    return kept, b'\xff\xd8', width, height, removed, after


def strip_image(kind, data):
    """The image rebuilt from its kept parts, checked to parse again to the same parts and to end as its type ends."""
    kept, start, width, height, removed, after = (strip_png if kind == 'PNG' else strip_jpeg)(data)
    out = start + b''.join(kept) + (b'' if kind == 'PNG' else b'\xff\xd9')
    again, rest = (png_parts if kind == 'PNG' else jpeg_parts)(out)
    if rest or [part for _, part in again] != kept or not out.endswith(PNG_END if kind == 'PNG' else b'\xff\xd9'):
        raise ValueError('it did not come out whole')
    return out, width, height, removed, after


def image_lines(image, given, shown=None):
    """Facts about an image for a dry run, never its content. shown is given with a note, when it has one."""
    named = f'File: {shown or given}' + (f' (the file is {image["real"]})' if image['real'] != given else '')
    return [named, f'Type: {image["kind"]}, {image["width"]} x {image["height"]} pixels, {image["read"]} bytes as read',
            f'Removed: {image["removed"]}', f'Posted as: {image["name"]}, {len(image["data"])} bytes, sha256 {image["sha256"][:12]}']


def post_code(parts):
    """A short hash over everything a post sends, every text and the exact bytes of every image as sent."""
    return hashlib.sha256(json.dumps(parts, ensure_ascii=True, separators=(',', ':')).encode('ascii')).hexdigest()[:16]


def check_code(flags, code, what, kind='an image'):
    """Stops a --post that carries an image or a mention when its --code= is missing or is not this post's; a code without
    either too. kind says which, for the refusal."""
    given = next((flag.split('=', 1)[1] for flag in flags if flag.startswith('--code=')), None)
    if code is None:
        if given is not None:
            sys.exit('Not posted: --code= is for a post that carries an image or a mention, and this one carries neither.')
        return
    if '--post' in flags and given is None:
        sys.exit(f'Not posted: this {what} carries {kind}, so --post needs --code=<code>, the post code its dry run printed.')
    if '--post' in flags and given != code:  # the new code is never printed: a changed post needs a new dry run, shown
        sys.exit('Not posted: --code= is not the post code of what would be posted now: the text, the image, the people mentioned or what '
                 'is already posted changed since that dry run. Run the dry run again.')


def carries(image, mention):
    """What a post carries that its --code= binds to the dry run: an image, a mention, or both."""
    return ' and '.join(what for what, present in (('an image', image), ('a mention', mention)) if present)


def refusal(word):
    """Slack's error word for a file call and what it means. Only a plain word is printed: it is Slack's text."""
    word = word if isinstance(word, str) and re.fullmatch(r'[a-z0-9_]{1,60}', word) else 'unknown_error'
    return f'{word}: {FILE_REFUSALS[word]}' if word in FILE_REFUSALS else word


def reason(stop):
    """Why a call that may have reached Slack stopped, for a line a person reads: the call's own words, else the kind of error."""
    return str(stop.code) if isinstance(stop, SystemExit) else type(stop).__name__


class Stay(urllib.request.HTTPRedirectHandler):
    """Follows no redirect: the bytes of a local file go only to the address that was checked."""

    def redirect_request(self, *args, **kwargs):
        return None


def no_redirects():
    """Makes every urlopen call, so every Slack call, follow no redirect: the token goes only to the address the script names."""
    urllib.request.install_opener(urllib.request.build_opener(Stay))


def open_upload(request):
    """The one request that carries an image's bytes."""
    return urllib.request.build_opener(Stay).open(request, timeout=60)


def upload(tok, image):
    """Slack's first two steps: an address for the image, then its bytes, sent there without the token (the address is the
    credential). The file stays private to the app until share(). Returns its id, or stops with 'Not posted:' before
    anything of this run is posted."""
    try:
        got = call('files.getUploadURLExternal', tok, form=True, filename=image['name'], length=len(image['data']))
    except Refused as stop:
        sys.exit(f'Not posted: Slack would not take the image ({refusal(stop.error)}). {NOTHING_POSTED}')
    except UNSURE as stop:
        sys.exit(f'Not posted: the image could not be uploaded ({reason(stop)}). {NOTHING_POSTED}')
    address, file_id = got.get('upload_url'), got.get('file_id')
    if not (isinstance(address, str) and UPLOAD_ADDRESS(address)):
        sys.exit(f'Not posted: Slack gave an upload address that is not https on slack.com, so the image was not sent. {NOTHING_POSTED}')
    if not (isinstance(file_id, str) and FILE_ID(file_id)):
        sys.exit(f'Not posted: Slack gave no usable file id, so the image was not sent. {NOTHING_POSTED}')
    request = urllib.request.Request(address, data=image['data'], headers={'Content-Type': 'application/octet-stream'}, method='POST')
    try:
        with open_upload(request) as response:
            status = response.status
    except urllib.error.HTTPError as error:  # a redirect lands here too, since none is followed
        status = error.code
        error.close()
    except (OSError, ValueError, http.client.HTTPException) as error:  # a timeout is an OSError
        sys.exit(f'Not posted: the image could not be sent to {urllib.parse.urlsplit(address).hostname} ({type(error).__name__}). '
                 f"An agent's sandbox must allow that host. {NOTHING_POSTED}")
    if status != 200:
        sys.exit(f'Not posted: the upload address answered HTTP {status}, not 200. {NOTHING_POSTED}')
    return file_id


def share(tok, file_id, name, channel, thread):
    """Slack's third step, allowed once per file: the uploaded image into the thread. True when Slack's answer names this
    file, False when it says ok without naming it (whether it shows is then not known). Raises Refused when Slack refuses;
    any other failure is raised as call() raises it."""
    body = call('files.completeUploadExternal', tok, form=True, files=json.dumps([{'id': file_id, 'title': name}]),
                channel_id=channel, thread_ts=thread)
    files = body.get('files')
    return isinstance(files, list) and any(isinstance(f, dict) and f.get('id') == file_id for f in files)


def details_text(t):
    """The Details as posted: the batch's own text, then, when the ticket has a route, the line that names it last."""
    route = t.get('route')
    return f'{t.get("details", "").rstrip()}\n*Tracked in:* {route}' if route else t.get('details', '')


def member_ids(value):
    """value when it is a list of 1 to MENTIONS different member ids of people, else None. Slackbot is no person to notify."""
    if (isinstance(value, list) and 1 <= len(value) <= MENTIONS
            and all(isinstance(user, str) and MEMBER_ID(user) and user != SLACKBOT for user in value) and len(set(value)) == len(value)):
        return value
    return None


def for_field(to):
    """The field that mentions the people a post is for: the only place the script writes a mention."""
    return '*For:* ' + ', '.join(f'<@{user}>' for user in to)


def top_text(t):
    """The top-level message as posted: the batch's own text, and when the ticket has "to", the For field at the end of the
    line is_ticket() reads its fields from (the first after the question with an Urgency or Asked by field). Last on that
    line, so the fields before it keep their place."""
    top, to = t.get('top', ''), member_ids(t.get('to'))
    if not to:
        return top
    body = top.lstrip()
    lines = body.split('\n')
    at = next((n for n in range(1, len(lines))
               if any(part.startswith(('Urgency:', 'Asked by:')) for part in fields(lines[n:n + 1]))), None)
    if at is None:  # not a ticket: problems() says so
        return top
    line = lines[at]
    lines[at] = re.sub(r'[\s\u00b7]+$', '', line) + f' \u00b7 {for_field(to)}' + ('\r' if line.endswith('\r') else '')
    return top[:len(top) - len(body)] + '\n'.join(lines)


def shown_name(name, user):
    """A Slack name for a line of the script's own, where it stands last: normalised (a full-width colon is a colon), one line,
    without the invisible fillers and the marks that set off a field or a person (as in People.who(), and the comma and
    brackets), cut; the id when nothing is left or the name is not text."""
    name = unicodedata.normalize('NFKC', name) if isinstance(name, str) else ''
    return cut(' '.join(re.sub(r'[|\[\]:;,()]', ' ', FILLERS.sub('', one_line(name))).split()) or user, NAME_LENGTH)


def problems(tickets):
    found = []
    ids = [t.get('id') for t in tickets]
    if not all(isinstance(i, str) and i for i in ids) or len(ids) != len(set(ids)):
        found.append('every ticket needs its own id')
    for t in tickets:
        top, details = t.get('top', ''), t.get('details', '')
        if not top.strip() or not details.strip():
            found.append(f'{t.get("id")}: both parts are required')
        if '<@' in top or '<@' in details or '<!' in top or '<!' in details or BROADCAST(top) or BROADCAST(details):
            found.append(f"{t.get('id')}: nobody is mentioned in a ticket's text; a person to notify goes in \"to\", by member id")
        if not re.search(r'Asked by:\*? *[^\s*]', top):
            found.append(f'{t.get("id")}: the top-level message says who asked ("Asked by: <name>")')
        if not is_ticket({'text': top}):
            found.append(f'{t.get("id")}: the first line must start with "*Q:", and the "Urgency" or "Asked by" field must be on a line after it')
        route = t.get('route')
        if route is not None and not (isinstance(route, str) and IS_ROUTE(route)):
            found.append(f'{t.get("id")}: "route" names one work item, like app#12 or ENG-1405, and nothing else')
        if re.search(r'^[ *_]*Tracked in:', details, re.M):
            found.append(f'{t.get("id")}: the "Tracked in" line comes from "route"; take it out of the Details')
        to = t.get('to')
        if to is not None and not member_ids(to):
            found.append(f'{t.get("id")}: "to" lists 1 to {MENTIONS} different member ids of people, like ["U0123ABCD"]; '
                         'never Slackbot, a channel or a group')
        if to is not None and any(re.match(r'[ *_]*for[ *_]*:', part, re.I) for part in fields(top.split('\n'))):
            found.append(f'{t.get("id")}: the "For" field comes from "to"; take it out of the top-level message')
        attach = t.get('attach')
        if attach is not None and not (isinstance(attach, str) and attach):
            found.append(f'{t.get("id")}: "attach" names one PNG or JPEG file')
        if len(top_text(t)) > 3500 or len(details_text(t)) > 3500:
            found.append(f'{t.get("id")}: too long for one message')
    return found


def mark(state, attach):
    """The dry run's word for where a ticket stands, from what the result file holds."""
    top = f'top posted at {state["ts"]}' if 'ts' in state else ''
    if not state.get('details_ts'):
        if not top:
            return 'to post'
        return f'{top}; to post: Details' + (', image' if attach and 'file_share' not in state else '')
    if not attach or state.get('file_share') == 'done':
        return 'already posted'
    if 'file_share' in state:
        return 'posted, image not attached: drag it in by hand'
    return 'posted, image to attach' + (f'; {top}' if top else '')


def not_attached(name, state, link):
    """The line for a ticket whose image is not known to be in its thread."""
    where = link or 'its thread'
    if state.get('file_share') == 'refused':
        return f'{name}: the image was not attached ({refusal(state.get("file_error"))}). The text is posted. Drag the file into the thread by hand: {where}'
    return (f'{name}: it is not known whether the image is in the thread: Slack did not confirm it. Look at {where}, and drag the file '
            'in by hand if it is missing. This batch never shares it again.')


def trusted(record, channel):
    """True when a result file's record is one this run may act on: a dict whose channel, when it has one, is this run's, whose
    timestamps, when it has them, are timestamps, and that does not hold a Details without its top."""
    return (isinstance(record, dict) and ('channel' not in record or record['channel'] == channel)
            and all(key not in record or stamp(record[key]) is not None for key in ('ts', 'details_ts'))
            and ('details_ts' not in record or 'ts' in record))


def own_link(link, channel):
    """True for a link to a message of this channel on a slack.com workspace: the only kind the result file may make the script print."""
    return isinstance(link, str) and bool(re.fullmatch(
        r'https://[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.slack\.com/archives/' + channel + r'/p[0-9]+(?:\?[A-Za-z0-9._~%/+=:,;@&-]*)?', link))


def recorded(state):
    """What a result file records of a ticket that changes what a post does, for the post code."""
    return [state.get('ts'), bool(state.get('details_ts')), 'file_share' in state, state.get('file_share')]


def check_people(tok, to_check):
    """The token's own ids, and mentioned() for each ticket id in to_check, which maps it to the member ids of its "to". One
    lookup per person for the whole run."""
    own = us(tok)
    people = People(tok, {}, own)
    return own, {key: mentioned(tok, ids, own, f'{cut(one_line(key), 60)}: ', people) for key, ids in to_check.items()}


def post(path, flags):
    batch = load(path)
    tickets = batch.get('tickets', [])
    channel = channel_id()
    if batch.get('channel') and batch['channel'] != channel:
        sys.exit('Not posted: the batch names another channel. Take "channel" out of the batch.')
    wrong = problems(tickets)
    if wrong:
        sys.exit('Not posted:\n  ' + '\n  '.join(wrong))
    images, refused = {}, []
    folder = os.path.dirname(os.path.abspath(path))
    for t in tickets:  # a relative path is read from the batch file's folder, so the reviewed batch means one file
        if t.get('attach'):
            found = load_image(os.path.join(folder, os.path.expanduser(t['attach'])))
            if isinstance(found, str):
                refused.append(f'{t["id"]}: {one_line(t["attach"])}: {found}')
            else:
                images[t['id']] = found
    if refused:
        sys.exit('Not posted:\n  ' + '\n  '.join(refused))
    result_path = path[:-5] + '.result.json' if path.endswith('.json') else path + '.result.json'
    done = load(result_path)
    stale = [t['id'] for t in tickets if not isinstance(done, dict) or (t['id'] in done and not trusted(done[t['id']], channel))]
    if stale:
        who = f'a record for {cut(one_line(stale[0]), 60)}' if len(stale) == 1 else f'{len(stale)} records'
        sys.exit(f'Not posted: {one_line(result_path)} holds {who} that this run cannot trust: it names another channel, or a timestamp '
                 'that is not one. If the batch was posted to another channel, run it for that channel. '
                 'Do not move the file away unless every ticket in it should be posted again.')
    to_check = {t['id']: t['to'] for t in tickets if t.get('to') and not done.get(t['id'], {}).get('ts')}
    asked = {user for ids in to_check.values() for user in ids}
    if len(asked) > BATCH_PEOPLE:
        sys.exit(f'Not posted: this batch would mention {len(asked)} different people; at most {BATCH_PEOPLE} in one batch. Post it in parts.')
    code = post_code(['batch', channel, [[t['id'], top_text(t), details_text(t)]
                                          + ([images[t['id']]['name'], images[t['id']]['sha256']] if t['id'] in images else [None, None])
                                          + recorded(done.get(t['id'], {})) for t in tickets]]) if images or to_check else None
    check_code(flags, code, 'batch', carries(images, to_check))

    if '--post' not in flags:
        checked, seen = {}, set()
        if to_check:
            try:
                tok = token()
            except SystemExit:
                tok = None  # the dry run still shows the ids without a token
            if tok:
                own, checked = check_people(tok, to_check)
                seen = set(channel_people(channel, tok, own))
        for t in tickets:
            idle = t.get('to') and t['id'] not in to_check
            print(f'--- {t["id"]} ({mark(done.get(t["id"], {}), t.get("attach"))})\n{t["top"] if idle else top_text(t)}\n  [thread]\n{details_text(t)}\n')
            if idle:
                print('"to" is not used here: the top-level message is already posted.\n')
            if t['id'] in to_check:
                print('  [mentioned in the top-level message, each one is notified]\n'
                      + '\n'.join(mention_lines(t['to'], checked.get(t['id']), seen)) + '\n')
            if t['id'] in images:
                attach = t['attach']
                expanded = os.path.expanduser(attach)
                joined = os.path.join(folder, expanded)
                shown = attach if os.path.isabs(expanded) else f"{attach} (from the batch's folder: {joined})"
                lines = image_lines(images[t['id']], joined if expanded == attach else attach, shown)
                print('  [image, in the thread after the Details]\n' + '\n'.join(lines) + '\n')
        if code:
            print(f'Post code: {code}')
        if to_check:
            different = f'{len(asked)} different {"person" if len(asked) == 1 else "people"}'
            print(f'Mentions: {sum(len(ids) for ids in to_check.values())} in {count(len(to_check), "ticket")}, {different}.')
        print(f'Dry run: {count(len(tickets), "ticket")}' + (f' and {count(len(images), "image")}' if images else '') + f' for {channel}, nothing posted. '
              + (f'Add --post --code={code} to post.' if code else 'Add --post to post.'))
        return

    tok = token()
    checked = check_people(tok, to_check)[1] if to_check else {}  # every person is checked again, before anything is uploaded or posted
    uploaded = {}  # this run's own uploads: a share only ever uses one of these, never an id read back from the result file
    for t in tickets:  # every image goes up first, private to the app, so a refused upload stops the run before any text
        if t['id'] in images and 'file_share' not in done.get(t['id'], {}):
            uploaded[t['id']] = upload(tok, images[t['id']])
    missing = 0
    for t in tickets:
        state = done.setdefault(t['id'], {})
        if not state.get('ts'):
            sent = call('chat.postMessage', tok, channel=channel, text=top_text(t), unfurl_links=False, unfurl_media=False)
            state['ts'], state['channel'] = sent['ts'], channel  # never Slack's answered id: a rerun trusts only this run's channel
            save(result_path, done)
            for line in mentioned_lines(checked.get(t['id'])):
                print(line)
            time.sleep(1.2)
        if not state.get('details_ts'):
            reply = call('chat.postMessage', tok, channel=channel, thread_ts=state['ts'], text=details_text(t), unfurl_links=False, unfurl_media=False)
            state['details_ts'] = reply['ts']
            save(result_path, done)
            time.sleep(1.2)
        image = images.get(t['id'])
        if image and 'file_share' not in state:
            state['file_id'], state['file_share'] = uploaded[t['id']], 'trying'  # saved before the call: Slack takes a share once
            save(result_path, done)
            try:
                if share(tok, uploaded[t['id']], image['name'], channel, state['ts']):
                    state['file_share'] = 'done'
            except Refused as stop:
                state['file_share'], state['file_error'] = 'refused', stop.error if isinstance(stop.error, str) else ''
            except UNSURE as stop:
                sys.stdout.flush()  # what was printed comes before this line in one pipe
                sys.exit(f'Not attached: {t["id"]}: it is not known whether the image reached the thread ({reason(stop)}). '
                         'Run the batch again: it posts only what is missing, never this image again, and says where to look.')
            save(result_path, done)
            time.sleep(1.2)
        if state.get('link'):  # read from the file: printed only when it is a link to this channel
            link = state['link'] if own_link(state['link'], channel) else f'the thread of {state["ts"]}'
        else:
            link = state['link'] = call('chat.getPermalink', tok, read=True, channel=channel, message_ts=state['ts']).get('permalink')
            save(result_path, done)
        print(f'{t["id"]}: {link}')
        if image and state.get('file_share') != 'done':
            missing += 1
            print(not_attached(t['id'], state, link))
    print(f'Posted {count(len(tickets), "ticket")}. Results: {result_path}')
    if missing:
        sys.stdout.flush()
        sys.exit(f'Not attached: {count(missing, "image")}. The texts are posted; each line above says why and where to drag the file by hand.')


def fields(lines):
    """A ticket's lines split into its fields, each label read with or without its bold."""
    return [re.sub(r'^\*([^*:]+:)\*', r'\1', part.strip()) for line in lines for part in line.split('\u00b7')]


def is_ticket(message):
    """A ticket's first message: top-level, starts with *Q: and has an Urgency or an Asked by field, bold or not."""
    if message.get('thread_ts', message.get('ts')) != message.get('ts'):
        return False
    lines = (message.get('text') or '').lstrip().split('\n')
    return lines[0].startswith('*Q:') and any(part.startswith(('Urgency:', 'Asked by:')) for part in fields(lines[1:]))


def looks_like_ticket(message):
    """A message that starts like a ticket but that is_ticket() left out."""
    return (message.get('text') or '').lstrip().startswith('*Q:') and not is_ticket(message)


def lookalike_count(messages):
    return sum(1 for m in messages if looks_like_ticket(m))


def lookalikes(messages):
    """The line that counts messages starting like a ticket that is_ticket() left out, so a wrong rule shows."""
    found = lookalike_count(messages)
    return [f'Not tickets, though they start with *Q: (no Urgency or Asked by field), in what was read: {found}.'] if found else []


def conversation_count(messages):
    return sum(1 for m in messages if by_people(m) and not looks_like_ticket(m))


def conversation(messages):
    """The line that says the channel carries messages by people besides the tickets; none when it does not. A message
    the look-alike line already counts is not counted again."""
    found = conversation_count(messages)
    return [f'Not tickets, top-level messages by people, in what was read: {found}.'] if found else []


def history(channel, tok, oldest=''):
    """The channel's top-level messages, oldest first: every one, or those from the one at oldest on."""
    since = {'oldest': oldest, 'inclusive': 'true'} if oldest else {}
    messages, cursor = [], None
    while True:
        page = call('conversations.history', tok, read=True, channel=channel, limit=200, **since, **({'cursor': cursor} if cursor else {}))
        messages += page.get('messages', [])
        cursor = page.get('response_metadata', {}).get('next_cursor')
        if not cursor:
            break
    return sorted(messages, key=lambda m: float(m['ts']))


def read_from(channel, tok, oldest):
    """The top-level messages from where the read starts, and that start: the earlier of the remembered bound and
    WINDOW_DAYS ago. Everything, and no start, when there is no bound or when the bound's message is not among what was
    read or is not a ticket (deleted since, or a value that was never true)."""
    if oldest:
        cutoff = time.time() - WINDOW_DAYS * 86400
        since = oldest if float(oldest) <= cutoff else f'{cutoff:.6f}'
        messages = history(channel, tok, since)
        if any(m.get('ts') == oldest and is_ticket(m) for m in messages):
            return messages, since
    return history(channel, tok), ''


def bound(tickets, is_closed):
    """Where the next read may start: the oldest open ticket, else the newest ticket; nothing when there are none."""
    return next((t['ts'] for t in tickets if not is_closed(t)), tickets[-1]['ts'] if tickets else '')


def read_thread(channel, tok, ts, pages=0, oldest=''):
    """A thread's messages over at most pages pages (0: all), only those after oldest when given, and whether more
    were left unread. Callers pick the top-level message out by its ts: Slack may leave it out after oldest."""
    since = {'oldest': oldest} if oldest else {}
    messages, cursor, read = [], None, 0
    while True:
        page = call('conversations.replies', tok, read=True, channel=channel, ts=ts, limit=200, **since, **({'cursor': cursor} if cursor else {}))
        messages += page.get('messages', [])
        cursor = page.get('response_metadata', {}).get('next_cursor')
        read += 1
        if not cursor or read == pages:
            return messages, bool(cursor)


def replies(channel, tok, ts):
    """Every message of a ticket's thread, the ticket first, over as many pages as Slack serves."""
    return read_thread(channel, tok, ts)[0]


def when(ts):
    return datetime.datetime.fromtimestamp(float(ts)).strftime('%b %d %H:%M')


def replies_count(number):
    return f'{number} repl' + ('y' if number == 1 else 'ies')


def attached(message):
    files = message.get('files')
    return f' [{len(files)} file(s) attached]' if isinstance(files, list) and files else ''


def thread_size(top, fallback):
    return top['reply_count'] if isinstance(top.get('reply_count'), int) else fallback


def through_app(message, side):
    """A person's message that another app sent for them."""
    return bool(message.get('user') and message.get('bot_id') and side not in (THIS_APP, AN_APP))


class People:
    """Names and sides of the people in the channel. Names are kept in the state; users.info is asked once per run."""

    def __init__(self, tok, names, own=None):
        self.tok, self.names, self.own, self.profiles = tok, names, own or {}, {}

    def profile(self, user):
        """users.info's user, or None for one Slack cannot find. Any other failure stops, so a missing scope shows."""
        if user not in self.profiles:
            try:
                self.profiles[user] = call('users.info', self.tok, read=True, user=user).get('user') or {}
            except SystemExit as stop:  # a deleted, foreign or not visible user
                if stop.code not in ('users.info: user_not_found', 'users.info: user_not_visible'):
                    raise
                self.profiles[user] = None
        return self.profiles[user]

    def known(self, user):
        """The user's name, or None when there is no user or Slack does not know them."""
        if user and user not in self.names:
            found = self.profile(user)
            if found is None:
                return None
            self.names[user] = one_line(next((n for n in (found.get('real_name'), found.get('name')) if n and isinstance(n, str)), user))
        return self.names.get(user) or user or None

    def name(self, user):
        return self.known(user) or 'someone'

    def lookup(self, user):
        """known() for a lookup that only the JSON form makes: None when it fails, and it is not tried again."""
        try:
            return self.known(user)
        except (SystemExit, Exception):  # call() fails through sys.exit
            self.profiles[user] = None
            return None

    def plain(self, text, look_up=True):
        text = re.sub(r'<@(\w+)(?:\|[^>]*)?>', lambda m: '@' + (self.name(m.group(1)) if look_up else self.names.get(m.group(1), 'someone')), clean(text or ''))
        text = re.sub(r'<(https?://[^|>]+)\|([^>]+)>', r'\2', text)
        return re.sub(r'<(https?://[^>]+)>', r'\1', text)

    def who(self, message):
        """The side and the name for a script line: a name cannot carry the marks of a field of the line."""
        name = ' '.join(re.sub(r'[|\[\]:]', ' ', self.name(message.get('user'))).split()) or 'someone'
        side = self.side(message)
        through = ' (through an app)' if through_app(message, side) else ''
        return f'{side}: {cut(name, FIELD_LENGTH)}{through}'

    def ours(self, message):
        user, bot = message.get('user'), message.get('bot_id')
        return bool((bot and bot == self.own.get('bot_id')) or (user and user == self.own.get('user_id')))

    def this_app(self, message):
        """ours() for the JSON: None when Slack did not say which user or app the token is."""
        return self.ours(message) if self.own.get('user_id') or self.own.get('bot_id') else None

    def person(self, message):
        return self.side(message) not in (THIS_APP, AN_APP)

    def side(self, message):
        """Where a message comes from, seen from the app's own workspace. What Slack does not say is UNKNOWN, never INSIDE.
        A message with a user is the user's, also when another app posted it."""
        user = message.get('user')
        if self.ours(message):
            return THIS_APP
        if not user:
            return AN_APP
        team = self.own.get('team_id')
        if not team:
            return UNKNOWN
        posted = message.get('user_team') or message.get('team')  # the poster's workspace in a channel shared between organizations
        if posted and posted != team:
            return OUTSIDE
        found = self.profile(user)
        if not found:
            return UNKNOWN
        if found.get('is_bot'):
            return AN_APP
        if found.get('is_stranger') or found.get('is_restricted') or found.get('is_ultra_restricted'):
            return OUTSIDE
        home = found.get('team_id')
        return INSIDE if home == team else OUTSIDE if home else UNKNOWN


def writers(message):
    """The member ids of a top-level message's author, when the message is the author's own writing and no notice of the
    channel (a join, a topic), and of the people Slack lists in its reply_users."""
    users = message.get('reply_users')
    author = [message.get('user')] if message.get('subtype') in (None, 'file_share', 'thread_broadcast') else []
    return [user for user in author + (users if isinstance(users, list) else []) if isinstance(user, str) and MEMBER_ID(user)]


def channel_people(channel, tok, own):
    """Who wrote in the channel in the last WINDOW_DAYS days, newest first, by member id: each top-level message's author and
    the people its reply_users names, from one read of the channel and no other call. An author is ranked by their message, a
    replier by the thread's latest_reply, since Slack does not say when each replied. Someone whose last leave is newer than
    the newest top-level message they started or replied under (a reply counts as made when its thread began, since Slack
    does not say when) is left out, and so is this app's own user."""
    cutoff = time.time() - WINDOW_DAYS * 86400
    found, proven, left = {}, {}, {}
    for message in history(channel, tok, f'{cutoff:.6f}'):
        last = max(message['ts'], stamp(message.get('latest_reply')) or message['ts'], key=float)
        repliers = message.get('reply_users')
        if message.get('subtype') in ('channel_leave', 'group_leave') and isinstance(message.get('user'), str):
            left[message['user']] = max(left.get(message['user'], message['ts']), message['ts'], key=float)
        for user in writers(message):
            if user != own.get('user_id'):
                when = last if isinstance(repliers, list) and user in repliers else message['ts']
                found[user] = max(found.get(user, when), when, key=float)
                proven[user] = max(proven.get(user, message['ts']), message['ts'], key=float)
    return sorted((user for user in found if float(left.get(user, 0)) < float(proven[user])), key=lambda user: -float(found[user]))


def unreachable(profile, user):
    """Why users.info's profile for user is no person a mention may notify, or '' when it is one."""
    return ('Slack cannot find this person' if not isinstance(profile, dict) or profile.get('id') != user
            else 'this person is deactivated' if profile.get('deleted')
            else 'this is an app, not a person' if profile.get('is_bot')
            else 'this person is not in any channel this app shares with them, so Slack would notify nobody. '
                 'Add them to the channel first, or tag them by hand' if profile.get('is_stranger') else '')


def mentioned(tok, ids, own, where='', people=None):
    """Each member id a post mentions, checked with Slack just before it is shown or posted: (id, name, side) per person, the
    name fresh from users.info, never a remembered one. Stops with "Not posted:" on an id that is not a person this app may
    notify, or that could not be checked. people shares the lookups of one run."""
    people = People(tok, {}, own) if people is None else people
    found = []
    for user in ids:
        if user == own.get('user_id'):
            sys.exit(f'Not posted: {where}{user}: that is this app itself, not a person.')
        try:
            profile = people.profile(user)
        except UNSURE as stop:
            sys.exit(f'Not posted: {where}{user}: this person could not be checked ({reason(stop)}).')
        why = unreachable(profile, user)
        if why:
            sys.exit(f'Not posted: {where}{user}: {why}.')
        found.append((user, shown_name(people.known(user), user), people.side({'user': user})))
    return found


def mention_lines(to, notified, seen):
    """The dry run's lines on the people a post mentions, one per person: the script's own fields first, the Slack name last."""
    if notified is None:
        return [f'Mention: {user} (not checked)' for user in to] + [NOT_CHECKED]
    lines = [f'Mention: {user} ({side}, {"wrote" if user in seen else "not seen"} here in the last {WINDOW_DAYS} days): {name}'
             for user, name, side in notified]
    return lines + ([NOT_SEEN] if any(user not in seen for user, _, _ in notified) else [])


def mentioned_lines(notified):
    """The lines that say who a post mentioned, from mentioned()'s answer, one per person."""
    return [f'Mentioned: {user} ({side}): {name}' for user, name, side in notified or []]


def people_list():
    """--people: who wrote in the channel in the last WINDOW_DAYS days, with the member id a mention takes, the side and the
    Slack name, fresh from users.info: our own workspace first, then the others, newest first within each. At most PEOPLE rows
    and LOOKUPS lookups. Apps, Slackbot, deactivated people, strangers and ids Slack cannot find are left out, and so is
    anyone Slack could not be reached for, who is counted. A refusal by Slack stops the command. Writes no state."""
    channel, tok = channel_id(), token()
    own = us(tok)
    ids = [user for user in channel_people(channel, tok, own) if user != SLACKBOT]
    people = People(tok, {}, own)
    rows, unchecked = [], 0
    for user in ids[:LOOKUPS]:
        try:
            profile = people.profile(user)
            if not unreachable(profile, user):
                rows.append((user, people.side({'user': user}), shown_name(people.known(user), user)))
        except Refused:
            raise
        except UNSURE:
            unchecked += 1
    rows.sort(key=lambda row: SIDE_ORDER.get(row[1], len(SIDE_ORDER)))
    shown = rows[:PEOPLE]
    same = [unicodedata.normalize('NFKC', name).casefold() for _, _, name in shown]
    print(f'People who wrote in {channel} in the last {WINDOW_DAYS} days, inside first, then newest first: {len(shown)}')
    for (user, side, name), key in zip(shown, same):
        twins = same.count(key)
        print(f'- {user} ({side}{f", {twins} people show this name" if twins > 1 else ""}): {name}')
    if unchecked:
        print(f'Not checked: {unchecked} {"person" if unchecked == 1 else "people"} (Slack did not answer for them).')
    cut_off = len(rows) - len(shown) + max(0, len(ids) - LOOKUPS)
    if cut_off:
        print(f'Not listed: {cut_off} more who wrote, past the cut at {PEOPLE} people and {LOOKUPS} lookups.')
    print(PEOPLE_END)


def listing(json_form=False):
    """One line per open ticket, or one JSON document. Claude Code loads it into the skill's text, so it never exits with an error."""
    if json_form:
        run_json('list', list_data, list_json, never_fail=True)
        return
    try:
        lines = list_lines()
    except SystemExit as stop:
        lines = [f'The ticket list could not be read: {stop.code}']
    except Exception as error:  # a failing command would stop the skill from loading in Claude Code
        lines = [f'The ticket list could not be read: {type(error).__name__}']
    try:
        print('\n'.join(lines))
    except Exception as error:  # a character the terminal cannot show must not stop the skill from loading
        try:
            print(f'The ticket list could not be read: {type(error).__name__}')
        except Exception:
            pass


def list_data():
    """What --list shows, for either form. Raises as any reading command does; listing() catches it. The token's own ids
    are only what the check marks already asked for: --list asks Slack for nothing else."""
    channel, tok, name = channel_id(), token(), state_name()
    state = recall(name)
    messages, since = read_from(channel, tok, state['oldest_open'].get(channel, ''))
    tickets = [m for m in messages if is_ticket(m)]
    own = asker(tok)
    is_closed = closer(tok, own)
    still_open = [t for t in tickets if not is_closed(t)]
    return {'channel': channel, 'tok': tok, 'name': name, 'state': state, 'messages': messages, 'since': since, 'open': still_open,
            'own': own(ask=False) or {}}


def list_lines():
    found = list_data()
    since = found['since']
    read = f', read from {datetime.datetime.fromtimestamp(float(since)).strftime("%b %d")} on' if since else ''
    named = f', state {found["name"]}' if found['name'] else ''
    lines = [f'Channel {found["channel"]}{named}: {len(found["open"])} open{read}. Open tickets, oldest first:']
    return (lines + [ticket_line(t, found['state']['seen'], found['state']['names']) for t in found['open']]
            + lookalikes(found['messages']) + conversation(found['messages']))


def ticket_fields(t):
    """A ticket's question, urgency and asker as --list reads them, before they are cut; None for a field it lacks."""
    lines = re.sub(r'<[^>|]*\|([^>]*)>', r'\1', clean(t.get('text') or '')).split('\n')
    parts = fields(lines[1:])
    level = next((part[len('Urgency:'):].strip() for part in parts if part.startswith('Urgency:')), None)
    by = next((part[len('Asked by:'):].strip() for part in parts if part.startswith('Asked by:')), None)
    return lines[0].strip('* ').removeprefix('Q:').strip(), level, by


def addressed(t):
    """The member ids that a ticket's "For" field mentions, in order, once each, at most MENTIONS; [] when it has none. Read
    from the raw text: a name given beside an id is the poster's text and is not read. Slack text all the same: a ticket
    posted from a person's account can name anyone."""
    lines = clean(t.get('text') or '').lstrip().split('\n')
    part = next((part for part in fields(lines[1:]) if part.startswith('For:')), '')
    return list(dict.fromkeys(MENTION(part)))[:MENTIONS]


def addressees(t, names):
    """addressed(t) as (id, name) pairs, with the names already known; None for one that is not."""
    return [(user, names.get(user)) for user in addressed(t)]


def to_json(pairs):
    """The people a ticket is for, as (id, name) pairs: the name cut as a poster's is, None when not known."""
    return [{'user_id': user, 'name': None if name is None else cut(name, FIELD_LENGTH)} for user, name in pairs]


def short_level(level):
    return cut(re.sub(r':[a-z_]+:', '', level).strip() or level, FIELD_LENGTH)


def news(t, seen):
    """Someone besides its author replied after what this state last showed: --list's NEW since the last check."""
    return bool(repliers(t)) and float(t.get('latest_reply', '0')) > float(seen.get(t['ts'], '0'))


def ticket_line(t, seen, names):
    """The --list line of one open ticket; names are the remembered ones, and a person it is for shows by id without one."""
    question, level, by = ticket_fields(t)
    level = short_level('?' if level is None else level)
    by = cut(by or '', FIELD_LENGTH)
    day = datetime.datetime.fromtimestamp(float(t['ts'])).strftime('%b %d')
    thread = t.get('reply_count', 0)
    # The ticket's own Details reply comes from its author; anyone else in the thread is an answer or a routing tag.
    others = repliers(t)
    fresh = (', others replied' if others else ', no reply yet') + (', NEW since the last check' if news(t, seen) else '')
    question = cut(question, QUESTION_LENGTH)
    person = '' if t.get('bot_id') else "; posted from a person's account"
    mentions = ', '.join(shown_name(names.get(user), user) for user in addressed(t))
    return (f'- {question} [{level}; {day}{" by " + by if by else ""}{person}{"; for " + mentions if mentions else ""}; '
            f'thread {thread}{fresh}; ts {t["ts"]}]')


def ticket_at(ts, tok, channel):
    """The message at ts when it is a ticket, else None."""
    parent = (call('conversations.replies', tok, read=True, channel=channel, ts=ts, limit=1).get('messages') or [{}])[0]
    return parent if parent.get('ts') == ts and is_ticket(parent) else None


def top_level_at(ts, tok, channel):
    """The top-level message at ts in channel and '', or None and why there is none."""
    try:
        found = call('conversations.replies', tok, read=True, channel=channel, ts=ts, limit=1).get('messages') or []
    except SystemExit as stop:  # a ts of another channel
        if stop.code != 'conversations.replies: thread_not_found':
            raise
        found = []
    first = found[0] if found else {}
    if not first.get('ts'):
        return None, 'that timestamp is not a message in this channel.'
    if first['ts'] == ts and first.get('thread_ts', ts) == ts:
        return first, ''
    parent = first['ts'] if first['ts'] != ts else first.get('thread_ts')
    if isinstance(parent, str) and TIMESTAMP(parent):
        return None, f"that timestamp is a reply in the thread of {parent}. Use {parent}, the thread's top-level message."
    return None, 'that timestamp is not a top-level message in this channel.'


def reply(ts, path, flags):
    with open(path, encoding='utf-8', newline='') as source:  # a lone carriage return is not turned into a newline here
        text = source.read().replace('\r\n', '\n')
    plain = text.translate(EMOJI_GLUE)
    if clean(plain) != plain or INVISIBLE(text) or not glue_placed(text):
        sys.exit('Not posted: the reply holds characters that cannot be seen. Type it again as plain text.')
    text = text.strip()
    bare = text.translate(EMOJI_GLUE)
    if not text or len(text) > 3500 or any('<@' in t or '<!' in t or BROADCAST(t) for t in (text, bare)):
        sys.exit(REPLY_REFUSAL)
    given_to = next((flag.split('=', 1)[1] for flag in flags if flag.startswith('--to=')), None)
    to = None if given_to is None else member_ids(given_to.split(','))
    if given_to is not None and not to:
        sys.exit(TO_REFUSAL)
    if to and re.search(r'^[ *_]*for[ *_]*:', text, re.I | re.M):
        sys.exit('Not posted: the "For" line comes from --to=; take it out of the reply.')
    posted = f'{text}\n{for_field(to)}' if to else text
    if len(posted) > 3500:
        sys.exit(REPLY_REFUSAL)
    if not TIMESTAMP(ts):
        sys.exit("Not posted: the first argument is the thread's timestamp, as printed by --answers or --talk (like 1700000000.000100).")
    given = next((flag.split('=', 1)[1] for flag in flags if flag.startswith('--attach=')), None)
    image = None
    if given is not None:
        image = load_image(given)
        if isinstance(image, str):
            sys.exit(f'Not posted: {one_line(given) or "(no file named)"}: {image}.')
    channel, name = channel_id(), state_name()
    code = post_code(['reply', channel, ts, posted] + ([image['name'], image['sha256']] if image else [])) if image or to else None
    check_code(flags, code, 'reply', carries(image, to))
    try:
        tok = token()
    except SystemExit:
        if '--post' in flags:
            raise
        tok = None  # the dry run still shows the text without a token
    top, own = None, {}
    if tok:
        top, why = top_level_at(ts, tok, channel)
        if not top:
            sys.exit(f'Not posted: {why}')
        if not is_ticket(top) and not LABEL(bare):
            sys.exit('Not posted: a reply outside a ticket\'s thread goes out under the app\'s name, so it starts with a bold '
                     'label and the name it speaks for, like "*Reply* (Jo Tester): ".')
        own = us(tok)
    dry = '--post' not in flags
    target = ''
    if top:
        people = People(tok, recall(name)['names'], own)
        try:  # the lookups for the name come before the post, and the lines are printed only once it succeeded
            target = (f'It starts with: {when(ts)} | {"a ticket" if is_ticket(top) else "not a ticket"} | '
                      f'thread {thread_size(top, 0)} | {people.who(top)}\n  '
                      + cut(one_line(people.plain(top.get('text'), look_up=False)), HINT_LENGTH))
        except SystemExit as stop:
            sys.exit(stop.code if dry else f'Not posted: {stop.code}')
    notified = mentioned(tok, to, own) if to and tok else None
    if dry:
        print(f'--- reply in the thread of {ts}')
        print(target or 'Not read without a token: the message the thread starts with. Whether it is a ticket was not checked.')
        print(f'--- the reply\n{posted}')
        links = list(dict.fromkeys(found.group(1) or found.group(2) for found in LINK(text)))
        if links:
            print('Links in it: ' + ' '.join(links))
        if to:
            seen = set(channel_people(channel, tok, own)) if tok else set()
            print('--- mentioned in it, each one is notified\n' + '\n'.join(mention_lines(to, notified, seen)))
        if image:
            print('--- the image, in the thread after the reply\n' + '\n'.join(image_lines(image, given)))
        if code:
            print(f'Post code: {code}')
        print(f'\nDry run for {channel}, nothing posted. Add --post{" --code=" + code if code else ""} to post.')
        return
    file_id = upload(tok, image) if image else None  # before the text: a refused upload stops the run with nothing posted
    sent = call('chat.postMessage', tok, channel=channel, thread_ts=ts, text=posted, unfurl_links=False, unfurl_media=False)
    for line in mentioned_lines(notified):
        print(line)
    print(f'{target}\nReplied in the thread of {ts} ({sent["ts"]}).')
    if image:
        sys.stdout.flush()
        where = permalink(people.own, channel, ts) or f'the thread of {ts}'
        again = 'Do not run this command again: it would post the reply a second time.'
        try:
            taken, why = share(tok, file_id, image['name'], channel, ts), 'Slack answered without naming the file'
        except Refused as stop:
            sys.exit(f'Not attached: Slack refused to share the image ({refusal(stop.error)}). The reply was posted, the image was not. '
                     f'Drag the file into the thread by hand: {where}. {again}')
        except UNSURE as stop:
            taken, why = False, reason(stop)
        if not taken:
            sys.exit(f'Not attached: it is not known whether the image reached the thread ({why}). The reply was posted. '
                     f'Look at {where}, and drag the file in by hand if it is missing. {again}')
        print(f'Attached {image["name"]} to the thread of {ts} (Slack shows it once it has processed it: {where}).')


def same_author(one, other):
    """Two messages from the same person or the same bot; a message with neither has no author to share."""
    return any(one.get(key) and one.get(key) == other.get(key) for key in ('user', 'bot_id'))


def own_details(reply, ticket):
    """The ticket's own Details reply: from its author, opening with the word Details, bold or not."""
    return same_author(reply, ticket) and (reply.get('text') or '').lstrip(' *\n').startswith('Details')


def own_parts(thread, ticket):
    """The ts of the replies that are part of a ticket, not answers: its author's Details, and the image the script put
    right after the first of them, a message of the same author with no text and one file under the name the script gives."""
    details = [n for n, r in enumerate(thread) if own_details(r, ticket)]
    kept = {thread[n].get('ts') for n in details}
    if details and details[0] + 1 < len(thread):
        image = thread[details[0] + 1]
        files = image.get('files')
        if (same_author(image, ticket) and isinstance(files, list) and len(files) == 1 and not clean(image.get('text') or '').strip()
                and isinstance(files[0], dict) and any(files[0].get(key) in OWN_IMAGES for key in ('name', 'title'))):
            kept.add(image.get('ts'))
    return kept


def route_of(ticket, thread):
    """The work item a ticket is tracked in: the last line of its author's first Details reply when that line is exactly
    "*Tracked in:* <route>", bold or not, with a link read as its words; else None. Slack text: cleaned, and it must pass
    the batch's own pattern."""
    details = next((r for r in thread if own_details(r, ticket)), None)
    if details is None:
        return None
    last = clean(details.get('text') or '').rstrip().rsplit('\n', 1)[-1]
    found = ROUTE_LINE(re.sub(r'<[^>|]*\|([^>]*)>', r'\1', last))
    return found.group(1) if found else None


def us(tok):
    """The token's own user, bot and workspace ids and the workspace's address from auth.test; none when Slack does not say."""
    try:
        who = call('auth.test', tok)
        return {key: who[key] for key in ('user_id', 'bot_id', 'team_id', 'url') if isinstance(who.get(key), str) and who[key]}
    except (SystemExit, Exception):  # call() fails through sys.exit; --list must not fail over it, and a miss leaves a ticket open
        return {}


def asker(tok):
    """us(tok), asked once and only when first needed, so that closer() and the JSON's own flags share one auth.test.
    Called with ask=False it gives what was already asked, else None."""
    found = []

    def own(ask=True):
        if ask and not found:
            found.append(us(tok))
        return found[0] if found else None
    return own


def identity(tok, found=None):
    """The token's own user and bot ids, from auth.test or from what it already answered; none when Slack does not say,
    so that a check mark then reads as open."""
    found = us(tok) if found is None else found
    return {found[key] for key in ('user_id', 'bot_id') if key in found}


def check_marks(ticket):
    """Who put a check mark on a ticket."""
    return {u for r in ticket.get('reactions') or [] if r.get('name') == CLOSED for u in r.get('users') or []}


def closer(tok, own=None):
    """A test for a closed ticket: a check mark from its author or from this token, whose ids are asked for once and
    only when a check mark comes from someone else. own, when given, is an asker() to share that one call with."""
    me = None

    def is_closed(ticket):
        nonlocal me
        users = check_marks(ticket)
        if not users or ticket.get('user') in users:
            return bool(users)
        if me is None:
            me = identity(tok, own() if own else None)
        return bool(users & me)
    return is_closed


def repliers(ticket):
    """Who replied in a ticket's thread, its author left out."""
    return set(ticket.get('reply_users') or []) - {ticket.get('user'), ticket.get('bot_id'), None}


def by_people(message):
    """A person's own top-level message: not a ticket, not from an app, not a join or a reply also sent to the channel."""
    return bool(message.get('user')) and not message.get('bot_id') and message.get('subtype') in (None, 'file_share') and not is_ticket(message)


def hints(ticket, messages):
    """The first HINTS messages by people other than the ticket's author, posted after it and before the next ticket."""
    found = []
    for message in messages[messages.index(ticket) + 1:]:
        if is_ticket(message) or len(found) == HINTS:
            break
        if by_people(message) and not same_author(message, ticket):
            found.append(message)
    return found


def close(ts):
    if not TIMESTAMP(ts):
        sys.exit('Not closed: the argument is the ticket\'s timestamp, as printed by --answers (like 1700000000.000100).')
    channel, tok = channel_id(), token()
    ticket = ticket_at(ts, tok, channel)
    if not ticket:
        sys.exit('Not closed: that timestamp is not a ticket in this channel.')
    if closer(tok)(ticket):
        print(f'Already closed {ts}.')
        return
    try:
        call('reactions.add', tok, channel=channel, timestamp=ts, name=CLOSED)
    except SystemExit as stop:
        if stop.code != 'reactions.add: already_reacted':
            raise
        print(f'Already closed {ts}.')
        return
    print(f'Closed {ts}.')


def state_names():
    """The names of the callers' own states kept in the project, in either place, sorted. A file name is read as a case-blind
    disk reads it, in lower case. Files that git tracks, links and anything but a regular file are no state. Never raises."""
    found = set()
    try:
        folders = [os.path.dirname(path) for path in state_paths()]
    except OSError:
        return []
    for folder in folders:
        try:
            files = [] if os.path.islink(folder) else os.listdir(folder)
            tracked_files = git_run(os.path.dirname(folder), '--no-literal-pathspecs', 'ls-files', '-z', '--', ':(icase).slack-tickets')
        except OSError:
            continue
        held = {path.lower() for path in tracked_files.stdout.split('\0')} if tracked_files and tracked_files.returncode == 0 else set()
        for file in files:
            name = file.lower()
            name = name[len('state-'):-len('.json')] if name.startswith('state-') and name.endswith('.json') else ''
            try:
                plain = stat.S_ISREG(os.lstat(os.path.join(folder, file)).st_mode)
            except OSError:
                continue
            if STATE_NAME(name) and plain and f'.slack-tickets/state-{name}.json' not in held:
                found.add(name)
    return sorted(found)


def lowered(path, channel, ts):
    """The state file at path as it is now, read just before it is written, with only the channel's bound moved back to ts when it
    is later. A bound that is odd already means reading all of the channel."""
    state = load_state(path)
    found = state.setdefault('oldest_open', {}) if isinstance(state, dict) else None
    if not isinstance(found, dict):
        raise OSError(0, 'it is not a state file')
    kept = found.get(channel)
    if channel not in found or (isinstance(kept, str) and TIMESTAMP(kept) and believable(kept) and float(kept) > float(ts)):
        found[channel] = ts
    return state


def lower_state(name, channel, ts):
    """Moves the read bound of channel back to ts in every place the state is kept that holds a later one. Returns '' when it
    is moved, or needs no move, 'here' when the shared place could not be written and only this checkout's own copy took it, and
    'failed' when no place gives the bound on a merged read, whatever could not be read or written. A file that cannot be
    read or written costs that state and no other, and is left as it was."""
    try:
        paths = state_files(name)
    except Exception:  # the current folder may be gone
        return 'failed'
    gives = unread = blocked = shared_blocked = wrote = False
    for number, path in enumerate(paths):
        try:
            held = read_state(path)['bounds'].get(channel)
        except Exception:
            unread = True
            continue
        if held is None:
            continue
        if float(held or 0) > float(ts):  # a place with no bound, or an odd one, already means reading all of the channel
            try:
                write_state(path, lambda found: lowered(found, channel, ts))
                wrote = True
            except Exception:
                blocked, shared_blocked = True, shared_blocked or number == 0
                continue
        gives = True
    if blocked and not gives and len(paths) > 1:  # the earlier bound wins in a merged read, so this checkout's copy is enough
        try:
            write_state(paths[1], lambda found: lowered(found, channel, ts))
            gives = wrote = True
        except Exception:
            pass
    if not gives and (blocked or unread):
        return 'failed'
    return 'here' if shared_blocked and wrote else ''


def lower_bounds(channel, ts):
    """Moves the read bound of channel back to ts, never forward, in the shared state and in each caller's own, so a
    ticket opened again at ts is read from every caller's next command on. Says which states only this checkout's copy took.
    Returns the states it could not move and the named states it left alone, past the first NAMED_STATES."""
    names = state_names()
    moved = [(name or 'shared', lower_state(name, channel, ts)) for name in [''] + names[:NAMED_STATES]]
    here = [name for name, result in moved if result == 'here']
    if here:
        print(f'The read bound was moved back in this checkout only for: {", ".join(here)}.')
    return [name for name, result in moved if result == 'failed'], names[NAMED_STATES:]


def reopen(ts):
    """Takes this token's check mark off a ticket. When the ticket is then open, every state's read bound moves back to
    it, so --list shows it at once. Its author's check mark stays: a token can take off only its own."""
    if not TIMESTAMP(ts):
        sys.exit("Not reopened: the argument is the ticket's timestamp, as printed by --answers (like 1700000000.000100).")
    channel, tok = channel_id(), token()
    try:
        ticket = ticket_at(ts, tok, channel)
    except SystemExit as stop:  # a ts of another channel
        if stop.code != 'conversations.replies: thread_not_found':
            raise
        ticket = None
    if not ticket:
        sys.exit('Not reopened: that timestamp is not a ticket in this channel.')
    author = ticket.get('user')
    try:  # all that can raise from the ticket's own data, before anything is removed
        marks = check_marks(ticket)
        held_by_author = bool(author) and author in marks
    except (TypeError, AttributeError):
        sys.exit('Not reopened: the ticket carries reactions in a shape this script does not know, so nothing was taken off.')
    try:
        call('reactions.remove', tok, channel=channel, timestamp=ts, name=CLOSED)
        removed = True
    except SystemExit as stop:
        if stop.code != 'reactions.remove: no_reaction':
            raise
        removed = False
    me = identity(tok)
    ours = f"Took this app's check mark off {ts}." if removed else f"This app's check mark was not on {ts}."
    if not me:  # Slack did not say whose token this is, so the author's check mark cannot be told from ours
        print(ours)
        print("Whether its author's check mark is still on it could not be checked: tickets.py --list shows whether it is open.")
    elif held_by_author and author not in me:
        print(ours)
        print("Still closed by its author's check mark: only its author can take it off, in Slack.")
        return
    else:
        print(f'Reopened {ts}.' if removed else f'Already open {ts}.')
    sys.stdout.flush()  # said before any state file is touched: a state may be hostile
    failed, left = lower_bounds(channel, ts)
    if failed:
        print(f'The read bound could not be moved back for: {", ".join(failed)}. There the ticket may stay off the list '
              'until tickets.py --answers --all runs.')
    if left:
        more = f' (and {len(left) - NAMES_LISTED} more)' if len(left) > NAMES_LISTED else ''
        print(f'The read bound was not moved back for {count(len(left), "more named state")}: {", ".join(left[:NAMES_LISTED])}{more}.')


def answers_data(flags, json_form=False):
    """What --answers shows, and the state to remember after it, for either form. Every lookup is made here, the
    prose's in the order the lines print, so both forms show the same replies under the same names."""
    channel, tok, name = channel_id(), token(), state_name()
    state = recall(name)
    started = state['oldest_open'].get(channel, '')
    names, seen = state.setdefault('names', {}), state.setdefault('seen', {})
    hinted = state.setdefault('hinted', {})
    before = dict(seen)
    own = asker(tok)
    people = People(tok, names)
    show_all, peek = '--all' in flags, '--peek' in flags
    messages, since = read_from(channel, tok, '' if show_all else state['oldest_open'].get(channel, ''))
    tickets = [m for m in messages if is_ticket(m)]
    is_closed = closer(tok, own)

    open_count, shown = 0, []
    for ticket in tickets:
        closed = is_closed(ticket)
        open_count += 0 if closed else 1
        last_seen = '0' if show_all else seen.get(ticket['ts'], '0')
        latest = ticket.get('latest_reply', '0')
        fresh, fetched, thread = [], False, []
        if ticket.get('reply_count') and (show_all or float(latest) > float(last_seen)):
            thread, fetched = replies(channel, tok, ticket['ts'])[1:], True
            # The ticket's own Details reply, from its author, and the image the script shared after it, are part of the ticket.
            own_ts = own_parts(thread, ticket)
            fresh = [r for r in thread if float(r['ts']) > float(last_seen) and r.get('ts') not in own_ts]
        offered = [] if closed or repliers(ticket) else hints(ticket, messages)
        new_hints = [m for m in offered if show_all or float(m['ts']) > float(hinted.get(ticket['ts'], '0'))]
        if not fresh and not new_hints and not show_all:
            if fetched and not peek:  # nothing to show, so no need to read it again until it grows
                seen[ticket['ts']] = latest
            continue
        if not fetched and ticket.get('reply_count'):  # shown for its hints alone: its thread is read once, for the route
            thread = replies(channel, tok, ticket['ts'])[1:]
        lines = people.plain(ticket['text']).split('\n')
        to = addressees(ticket, people.names)
        poster = None if ticket.get('bot_id') else people.name(ticket.get('user'))
        said = [(reply, people.plain(reply.get('text')), people.known(reply.get('user'))) for reply in fresh]
        noted = [(m, cut(one_line(people.plain(m.get('text'), look_up=False)), HINT_LENGTH), people.known(m.get('user')))
                 for m in new_hints]
        shown.append({'ticket': ticket, 'closed': closed, 'lines': lines, 'poster': poster, 'replies': said, 'hints': noted,
                      'route': route_of(ticket, thread), 'to': to})
        if not peek and not show_all:
            seen[ticket['ts']] = latest
            if new_hints:
                hinted[ticket['ts']] = new_hints[-1]['ts']
    if json_form and shown:  # after the prose's lookups: a hint shows only the names looked up before it
        people.own = own()
        for item in shown:
            item['posted_by'] = poster_json(item['ticket'], people, look_up=True)
    if not peek:
        newest, kept = bound(tickets, is_closed), state['oldest_open'].get(channel, '')
        if not show_all or not kept or (newest and float(newest) < float(kept)) or all(t['ts'] != kept for t in tickets):
            state['oldest_open'][channel] = newest
    return {'channel': channel, 'name': name, 'state': state, 'started': started, 'before': before, 'people': people, 'messages': messages,
            'since': since, 'shown': shown, 'open': open_count, 'all': show_all, 'peek': peek}


def answers_prose(found):
    for item in found['shown']:
        ticket, lines = item['ticket'], item['lines']
        question = cut(lines[0].strip('*').strip(), QUESTION_LENGTH)
        parts = fields(lines)
        urgency = cut(next((part for part in parts if part.startswith('Urgency:')), ''), FIELD_LENGTH)
        by = next((' by ' + cut(part[len('Asked by:'):].strip(), FIELD_LENGTH) for part in parts if part.startswith('Asked by:')), '')
        route = f' | route {item["route"]}' if item['route'] else ''
        mention = f' | for {", ".join(shown_name(name, user) for user, name in item["to"])}' if item['to'] else ''
        poster = '' if item['poster'] is None else f" | posted from a person's account ({item['poster']})"
        print(f'[{"closed" if item["closed"] else "open"}] {question}\n  {urgency} | asked {when(ticket["ts"])}{by} | ts {ticket["ts"]}{route}{mention}{poster}')
        for reply, body, author in item['replies']:
            body = body.replace('\n', '\n      ')
            files = f' [{len(reply["files"])} file(s) attached]' if reply.get('files') else ''
            print(f'    {author or "someone"}, {when(reply["ts"])}: {body}{files}')
        if item['hints']:
            print('  Not in its thread: posted in the channel after it, by others, and may be unrelated:')
            for m, text, author in item['hints']:
                print(f'    > {author or "someone"}, {when(m["ts"])}: {text}')
    if not found['shown']:
        print('No new replies.')
    for line in lookalikes(found['messages']):
        print(line)
    print(f'{count(found["open"], "ticket")} open.')


def answers(flags):
    if '--json' in flags:
        run_json('answers', lambda: answers_data(flags, True), answers_json, keep=True)
        return
    found = answers_data(flags)
    answers_prose(found)
    remember_run(found)


def scrub(value):
    """Every string of a JSON document through clean(), wherever it came from: the document may reach an agent too."""
    if isinstance(value, str):
        return clean(value)
    if isinstance(value, list):
        return [scrub(item) for item in value]
    if isinstance(value, dict):
        return {key: scrub(item) for key, item in value.items()}
    return value


def document(command, doc):
    """One JSON document of the contract, on one line and in ASCII, so no terminal can refuse a character of it."""
    return json.dumps(scrub(dict({'version': JSON_VERSION, 'command': command}, **doc)), ensure_ascii=True, allow_nan=False)


def stderr_note(line):
    """A note in JSON mode: on stderr, which may be closed or broken, and never on stdout, which holds the document."""
    try:
        if sys.stderr is not None:
            print(line, file=sys.stderr)
    except Exception:
        sys.stderr = None  # a broken pipe would fail again when the interpreter flushes it at exit, with status 120


def run_json(command, gather, render, keep=False, never_fail=False):
    """A reading command as one JSON document on stdout and nothing else. A stop becomes an error document and exit code
    1, except for --list, which never fails. What was shown is remembered after the document is out, as in the prose,
    and a note about that goes to stderr."""
    try:
        found = gather()
        doc = render(found)
    except SystemExit as stop:
        found, doc = None, {'error': str(stop.code)}
    except Exception as error:
        found, doc = None, {'error': type(error).__name__}
    try:
        text = document(command, doc)
    except Exception as error:  # a value JSON cannot hold: the script's own mistake, still said as a document
        found, doc = None, {'error': type(error).__name__}
        text = document(command, doc)
    try:
        print(text)
        sys.stdout.flush()
    except Exception:
        if never_fail:
            return
        raise
    if found is not None and keep:
        remember_run(found, say=stderr_note)
    if 'error' in doc and not never_fail:
        sys.exit(1)


def text_id(value):
    return value if isinstance(value, str) and value else None


def stamp(value):
    """A timestamp as Slack shapes it, else None: what Slack sent is outsider data."""
    return value if isinstance(value, str) and TIMESTAMP(value) else None


def permalink(own, channel, ts):
    """A message's address in Slack, from the workspace address auth.test gave; None when that is missing or is not a
    plain https address, since it is printed."""
    url = own.get('url') if own else None
    if not (isinstance(url, str) and WORKSPACE(url) and isinstance(ts, str) and TIMESTAMP(ts)):
        return None
    return f'{url}archives/{channel}/p{ts.replace(".", "")}'


def file_names(message):
    """The names of a message's first FILES_LISTED files, each on one line and cut ('' for a file without one), and how
    many files were left out."""
    files = message.get('files')
    if not isinstance(files, list):
        return [], 0
    names = [cut(one_line(str(f.get('name') or f.get('title') or '')), FILE_LENGTH) if isinstance(f, dict) else '' for f in files[:FILES_LISTED]]
    return names, max(len(files) - FILES_LISTED, 0)


def poster_json(message, people, look_up):
    """Who posted a ticket. Its name only from what is remembered unless look_up: --list asks Slack for no name."""
    user = text_id(message.get('user'))
    name = (people.lookup(user) if look_up else people.names.get(user)) if user else None
    return {'user_id': user, 'bot_id': text_id(message.get('bot_id')), 'name': None if name is None else cut(name, FIELD_LENGTH),
            'app': bool(message.get('bot_id')), 'this_app': people.this_app(message)}


def message_json(message, people, text, name):
    """One reply or hint: who wrote it, whether this app did (None when Slack did not say whose token this is), the text
    as the prose prints it, and the names of its files."""
    names, left = file_names(message)
    return {'ts': stamp(message.get('ts')), 'user_id': text_id(message.get('user')), 'bot_id': text_id(message.get('bot_id')),
            'name': None if name is None else cut(name, FIELD_LENGTH), 'this_app': people.this_app(message), 'text': text,
            'files': names, 'files_not_listed': left}


def ticket_json(t, posted_by, seen, closed, link, to):
    """One ticket, read as --list reads it; to is who its For field names, as (id, name) pairs."""
    question, level, by = ticket_fields(t)
    return {'ts': stamp(t['ts']), 'permalink': link, 'closed': closed, 'question': cut(question, QUESTION_LENGTH),
            'urgency': None if level is None else short_level(level), 'asked_by': None if by is None else cut(by, FIELD_LENGTH),
            'posted_by': posted_by, 'reply_count': int(thread_size(t, 0)), 'latest_reply': stamp(t.get('latest_reply')),
            'others_replied': bool(repliers(t)), 'news': news(t, seen), 'to': to_json(to)}


def sided_json(item, people):
    message, side = item['message'], item['side']
    return dict(message_json(message, people, item['text'], item['name']), side=side, through_app=through_app(message, side))


def list_json(found):
    people = People(found['tok'], found['state']['names'], found['own'])
    return {'channel': found['channel'], 'state': found['name'] or None, 'read_from': stamp(found['since']),
            'open': len(found['open']),
            'tickets': [ticket_json(t, poster_json(t, people, look_up=False), found['state']['seen'], False,
                                    permalink(people.own, found['channel'], t['ts']), addressees(t, people.names))
                       for t in found['open']],
            'lookalikes': lookalike_count(found['messages']), 'conversation': conversation_count(found['messages'])}


def answers_json(found):
    people = found['people']
    return {'channel': found['channel'], 'state': found['name'] or None, 'all': found['all'], 'peek': found['peek'],
            'read_from': stamp(found['since']), 'open': found['open'],
            'tickets': [dict(ticket_json(item['ticket'], item['posted_by'], found['before'], item['closed'],
                                         permalink(people.own, found['channel'], item['ticket']['ts']), item['to']),
                             route=item['route'], replies=[message_json(r, people, body, author) for r, body, author in item['replies']],
                             hints=[message_json(m, people, text, author) for m, text, author in item['hints']])
                        for item in found['shown']],
            'lookalikes': lookalike_count(found['messages'])}


def talk_json(found):
    people = found['people']
    return {'channel': found['channel'], 'state': found['name'] or None, 'all': found['all'], 'peek': found['peek'],
            'threads': [{'ts': stamp(b['top']['ts']), 'permalink': permalink(people.own, found['channel'], b['top']['ts']),
                         'last_word': b['side'], 'reply_count': int(b['total']), 'may_answer_ticket': stamp(b['hint']),
                         'first': sided_json(b['first'], people), 'replies': [sided_json(item, people) for item in b['replies']],
                         'earlier_not_shown': b['earlier'], 'new_not_shown': b['new_hidden'], 'long_thread': bool(b['more']),
                         'new_read': b['read']} for b in found['blocks']],
            'older_not_shown': found['left'] if found['all'] else 0, 'not_read_yet': 0 if found['all'] else found['left'],
            'last_word_outside_or_unknown': found['open_ended'], 'still_waiting': found['still'],
            'left_window': len(found['gone']), 'left_window_ts': found['named']}


def thread_json(found):
    people = found['people']
    return {'channel': found['channel'], 'ts': found['ts'], 'permalink': permalink(people.own, found['channel'], found['ts']),
            'is_ticket': is_ticket(found['top']), 'route': found['route'],
            'to': to_json(addressees(found['top'], people.names) if is_ticket(found['top']) else []),
            'reply_count': int(thread_size(found['top'], len(found['later']))),
            'messages': [sided_json(item, people) for item in found['entries']],
            'earlier_not_shown': len(found['later']) - len(found['listed']), 'long_thread': bool(found['more'])}


def entry(people, message, shape):
    """One message of --talk or --thread: the prose's "side: name", then its text through shape(). The name comes first
    because a mention in the text shows the names looked up so far."""
    who = people.who(message)
    return {'message': message, 'who': who, 'side': people.side(message), 'name': people.known(message.get('user')),
            'text': shape(people.plain(message.get('text'), look_up=False))}


def talk_text(text):
    return cut(one_line(text), TALK_LENGTH)


def talk_data(flags, json_form=False):
    """What --talk shows, and the state to remember after it, for either form. Every lookup is made here, in the order
    the lines print."""
    channel, tok, name = channel_id(), token(), state_name()
    state = recall(name)
    started = state['oldest_open'].get(channel, '')
    seen, waiting = state['seen'], state['waiting']
    show_all, keep = '--all' in flags, not ({'--all', '--peek'} & flags)
    cutoff = time.time() - WINDOW_DAYS * 86400
    messages = history(channel, tok, f'{cutoff:.6f}')
    own = us(tok)
    people = People(tok, state['names'], own)
    is_closed = closer(tok, (lambda: own) if json_form else None)
    after = {m['ts']: t['ts'] for t in messages if is_ticket(t) and not is_closed(t) and not repliers(t) for m in hints(t, messages)}

    def newest(m):
        """The channel's own newest timestamp of a thread: its latest reply, or the message itself."""
        return max(m['ts'], m.get('latest_reply') or m['ts'], key=float)

    def shown_to(m):
        """What was shown of a thread. The state is untrusted: a time after the thread's newest message is no time at all."""
        found = '0' if show_all else seen.get(m['ts'], '0')
        return found if float(found) <= float(newest(m)) else '0'

    def settle(top, upto, ended=False):
        """A thread with nothing to print is not news again: seen moves on, and the thread stays waiting unless we had the last word."""
        if keep:
            seen[top['ts']] = upto
            if ended:
                waiting.pop(top['ts'], None)
            elif top['ts'] in waiting:
                waiting[top['ts']] = upto

    threads = [m for m in messages if float(m['ts']) >= cutoff and not is_ticket(m)  # also when Slack sent older ones
               and m.get('subtype') in (None, 'file_share', 'bot_message') and (m.get('user') or m.get('bot_id'))
               and not (m.get('bot_id') and people.ours(m) and not m.get('reply_count'))]  # this app's own message: once someone replies in it
    news = sorted((m for m in threads if float(newest(m)) > float(shown_to(m))), key=lambda m: float(newest(m)), reverse=show_all)
    blocks, left, reads = [], 0, 0
    for top in news:
        replied = bool(top.get('reply_count'))
        if not replied and not top.get('user'):  # an app's message nobody replied to: nothing to read, nothing to print
            settle(top, newest(top))
            continue
        if len(blocks) == TALK_THREADS or (replied and reads == TALK_READS):
            left += 1
            continue
        last_seen = shown_to(top)
        since = last_seen if TIMESTAMP(last_seen) else ''  # state is untrusted: only a real timestamp goes to Slack
        thread, more = read_thread(channel, tok, top['ts'], TALK_PAGES, since) if replied else ([], False)
        reads += replied
        later = [r for r in thread if r.get('ts') != top['ts'] and float(r['ts']) > float(last_seen)]
        read_to = max((r['ts'] for r in later), key=float, default=top['ts'])
        upto = read_to if more else max(newest(top), read_to, key=float)  # a reply that came after the channel was read counts
        ended = (not show_all and not more and bool(later) and people.side(later[-1]) == THIS_APP
                 and not (last_seen != '0' and any(people.person(m) for m in later)))  # a person wrote since it was shown
        if ended or not any(people.person(m) for m in [top] + later) or (not later and float(top['ts']) <= float(last_seen)):
            settle(top, upto, ended)
            continue
        side = UNKNOWN if more else people.side((later or [top])[-1])
        side = UNKNOWN if side == AN_APP else side
        listed = later[-TALK_REPLIES:]
        total = thread_size(top, len(later))
        earlier, new_hidden = 0 if more else max(total - len(later), 0), len(later) - len(listed)
        if show_all:
            earlier, new_hidden = earlier + new_hidden, 0
        first = entry(people, top, talk_text)
        shown = [entry(people, r, talk_text) for r in listed]
        blocks.append({'top': top, 'side': side, 'upto': upto, 'total': total, 'hint': after.get(top['ts']), 'first': first,
                       'replies': shown, 'earlier': earlier, 'new_hidden': new_hidden, 'more': more, 'read': len(later)})
    if show_all:
        blocks.reverse()
    open_ended = 0
    for block in blocks:
        ts, side, upto = block['top']['ts'], block['side'], block['upto']
        open_ended += side in (OUTSIDE, UNKNOWN)
        if keep:
            seen[ts] = upto
            if side in (OUTSIDE, UNKNOWN):
                waiting[ts] = upto
            else:
                waiting.pop(ts, None)
    still, gone = 0, []
    if not show_all:
        printed = {block['top']['ts'] for block in blocks}
        still = sum(1 for m in threads if m['ts'] not in printed and m['ts'] in waiting and float(waiting[m['ts']]) >= float(newest(m)))
    if keep:
        gone = [ts for ts, last in waiting.items() if float(last) < cutoff or (TIMESTAMP(ts) and float(ts) < cutoff)]
        for ts in gone:
            del waiting[ts]
    return {'channel': channel, 'name': name, 'state': state, 'started': started, 'people': people, 'all': show_all, 'peek': '--peek' in flags,
            'blocks': blocks, 'left': left, 'open_ended': open_ended, 'still': still, 'gone': gone,
            'named': [ts for ts in gone if TIMESTAMP(ts)][:10]}


def talk_lines(block):
    top, first, side = block['top'], block['first'], block['side']
    hint = f' | may answer the ticket {block["hint"]}' if block['hint'] else ''
    lines = [f'[last word {side}] ts {top["ts"]} | thread {block["total"]}{hint} | {when(top["ts"])} | {first["who"]}',
             '  ' + first['text'] + attached(top)]
    if block['earlier']:
        lines.append(f'    (earlier, not shown: {replies_count(block["earlier"])})')
    if block['new_hidden']:
        lines.append(f'    (new, not shown: {replies_count(block["new_hidden"])}. tickets.py --thread {top["ts"]} shows them.)')
    for item in block['replies']:
        r = item['message']
        lines.append(f'    {when(r["ts"])} | {item["who"]}: {item["text"]}{attached(r)}')
    if block['more']:
        lines.append(f'    (a long thread: {block["read"]} new messages were read, not all. tickets.py --thread {top["ts"]} shows more.)')
    return lines


def talk_prose(found):
    blocks, left, show_all = found['blocks'], found['left'], found['all']
    for block in blocks:
        print('\n'.join(talk_lines(block)))
    if not blocks:
        print(f'No conversation in the last {WINDOW_DAYS} days.' if show_all else 'No new conversation.')
    if left and show_all:
        print(f'Not shown: {count(left, "older thread")}.')
    elif left:
        print(f'Not read yet: {count(left, "more thread")} that may have news. They are read at the next checks, oldest first.')
    if blocks:
        print(f'Last word outside or unknown: {found["open_ended"]} of {count(len(blocks), "thread")} shown.')
    if found['still']:
        print(f'Shown before, last word still outside or unknown: {count(found["still"], "thread")}. tickets.py --talk --all shows them again.')
    if found['gone']:
        named = found['named']
        print(f'Older than two weeks now, last word still outside or unknown: {count(len(found["gone"]), "thread")}. tickets.py --thread <ts> reads one.'
              + (f' Their ts: {" ".join(named)}' if named else ''))


def talk(flags):
    """Threads that are not tickets, started in the last WINDOW_DAYS days by a person or an app, and that hold a message by
    a person: those with news since the last --talk, oldest first, or every one with --all, the newest. At most
    TALK_THREADS are printed and TALK_READS read per run, each marked by where its last word came from."""
    if '--json' in flags:
        run_json('talk', lambda: talk_data(flags, True), talk_json, keep=True)
        return
    found = talk_data(flags)
    talk_prose(found)
    remember_run(found)


def thread_data(ts):
    """One thread, bounded: its first message and its last THREAD_REPLIES replies, each cut to THREAD_LENGTH."""
    if not TIMESTAMP(ts):
        sys.exit("Not read: the argument is a top-level message's timestamp, as printed by --talk (like 1700000000.000100).")
    channel, tok, name = channel_id(), token(), state_name()
    top, why = top_level_at(ts, tok, channel)
    if not top:
        sys.exit(f'Not read: {why}')
    people = People(tok, recall(name)['names'], us(tok))
    thread, more = read_thread(channel, tok, ts, THREAD_PAGES)
    later = [r for r in thread if r.get('ts') != ts]
    listed = later[-THREAD_REPLIES:]
    entries = [entry(people, m, lambda text: cut(text, THREAD_LENGTH)) for m in [top] + listed]
    return {'channel': channel, 'ts': ts, 'top': top, 'people': people, 'later': later, 'listed': listed,
            'entries': entries, 'more': more, 'route': route_of(top, later) if is_ticket(top) else None}


def thread_prose(found):
    later, listed = found['later'], found['listed']
    print(f'Thread {found["ts"]} in {found["channel"]}, {"a ticket" if is_ticket(found["top"]) else "not a ticket"}, '
          f'{replies_count(thread_size(found["top"], len(later)))}:')
    for number, item in enumerate(found['entries']):
        message = item['message']
        if number == 1 and len(later) > len(listed):
            print(f'  (earlier, not shown: {replies_count(len(later) - len(listed))})')
        print(f'  {when(message["ts"])} | {item["who"]}{attached(message)}')
        print('\n'.join('    ' + line for line in item['text'].split('\n')))
    if found['more']:
        print(f'(A long thread: only its first {THREAD_PAGES * 200} messages were read, so the newest are not shown.)')


def show_thread(ts, json_form=False):
    if json_form:
        run_json('thread', lambda: thread_data(ts), thread_json)
        return
    thread_prose(thread_data(ts))


def images_line(scopes):
    """The --check line on images, from the scopes Slack names in a response's x-oauth-scopes header. Only whether
    files:write is one of them is said: the header is Slack's text and is never printed."""
    if not isinstance(scopes, str):
        return 'Attaching images: not known, Slack did not say which scopes the app has.'
    if 'files:write' in {scope.strip() for scope in scopes.split(',')}:
        return 'Attaching images: yes.'
    return 'Attaching images: no, the app lacks files:write. tickets.py --setup says how to add it.'


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    flags = {a for a in sys.argv[1:] if a.startswith('--')}
    if any(flag not in FLAGS and not flag.startswith(('--channel=', '--state=', '--attach=', '--code=', '--to=')) for flag in flags):
        sys.exit(__doc__)
    if len(flags & {'--reply', '--close', '--reopen'}) > 1:  # one command per call: --reopen beside --close would close
        sys.exit(__doc__)
    command = next((flag for flag in ORDER if flag in flags), None)
    if (('--json' in flags and command not in ('--list', '--answers', '--talk', '--thread'))
            or (any(flag.startswith('--state=') for flag in flags) and command not in ('--list', '--answers', '--talk'))):
        sys.exit(__doc__)
    if '--people' in flags and any(flag != '--people' and not flag.startswith('--channel=') for flag in flags):
        sys.exit(__doc__)
    attaching = [flag for flag in flags if flag.startswith('--attach=')]
    coded = [flag for flag in flags if flag.startswith('--code=')]
    mentioning = [flag for flag in flags if flag.startswith('--to=')]
    if ((mentioning and (command != '--reply' or len(mentioning) > 1))
            or (attaching and (command != '--reply' or len(attaching) > 1))
            or (coded and ('--post' not in flags or command not in (None, '--reply') or len(coded) > 1
                           or not CODE(coded[0].split('=', 1)[1])))):
        sys.exit(__doc__)
    if '--setup' in flags:
        setup()
    elif '--sources-template' in flags:
        show_file('The register template', 'assets/sources-template.md')
    elif '--sources' in flags:
        sources()
    elif '--check' in flags:
        print(f'Channel {channel_id()}.')
        found = {}
        who = call('auth.test', token(), headers=found)
        print(f'Posting as {who.get("user")} in {who.get("team")}' + (' (a bot)' if who.get('bot_id') else ' (a person)'))
        print(images_line(found.get('x-oauth-scopes')))
    elif '--list' in flags:
        listing('--json' in flags)
    elif '--answers' in flags:
        answers(flags)
    elif '--talk' in flags:
        talk(flags)
    elif '--thread' in flags:
        if len(args) != 1:
            sys.exit(__doc__)
        show_thread(args[0], '--json' in flags)
    elif '--people' in flags:
        if args:
            sys.exit(__doc__)
        people_list()
    elif '--reply' in flags:
        if len(args) != 2:
            sys.exit(__doc__)
        reply(args[0], args[1], flags)
    elif '--close' in flags:
        if len(args) != 1:
            sys.exit(__doc__)
        close(args[0])
    elif '--reopen' in flags:
        if len(args) != 1:
            sys.exit(__doc__)
        reopen(args[0])
    elif len(args) == 1:
        post(args[0], flags)
    else:
        sys.exit(__doc__)


if __name__ == '__main__':
    main()
