"""Attaching an image, the local half: reading a PNG or JPEG for a post, refusing everything else, removing its hidden data,
and the dry runs with their post code. Every image is assembled from bytes here, and nothing is uploaded: the upload flow
is in test_upload.py. Nothing here reaches Slack, and a refusal makes no Slack call."""
import binascii
import fcntl
import hashlib
import os
import re
import shutil
import struct
import tempfile
import unittest
import zlib
from unittest import mock

from helpers import CHANNEL, TicketsTestCase, tickets, within
from test_list_answers import BEN, T1, T2, T3, US, SlackTestCase, lines_of, ticket, top
from test_state import git, make_repo, needs_git

SIGNATURE, PNG_END = tickets.PNG_SIGNATURE, tickets.PNG_END
DOT = 'it is in a folder, or has a name, that starts with a dot'
TWICE = 'it holds a part twice that a PNG holds once'
MANY = 'it has too many parts'
PATH = 'its path is empty or holds a control character'
KIND = 'only a .png, .jpg or .jpeg file can be attached'
WRONG_CODE = ('Not posted: --code= is not the post code of what would be posted now: the text, the image or what is already posted '
              'changed since that dry run. Run the dry run again.')
PHYS = b'\x00\x00\x0b\x13\x00\x00\x0b\x13\x01'
TURNED = ('this photo is stored turned, and it would show sideways once its hidden data is removed. '
          'Export it upright and attach that')
UNREADABLE = ('its Exif data cannot be read, so it is not known whether it is stored turned. '
              'Export it again without Exif and attach that')


def chunk(name, data=b''):
    return struct.pack('>I', len(data)) + name + data + struct.pack('>I', binascii.crc32(name + data))


def seg(marker, payload):
    return bytes((0xFF, marker)) + struct.pack('>H', len(payload) + 2) + payload


class ImageBytes:
    """Images built from bytes. A PNG comes back with its header and picture chunks, to compare the output with."""
    IDAT_DATA = zlib.compress(bytes(range(16)))
    DQT = seg(0xDB, b'\x00' + bytes([1] * 64))
    DHT_DC = seg(0xC4, b'\x00' + bytes([1] + [0] * 15) + b'\x00')
    DHT_AC = seg(0xC4, b'\x10' + bytes([1] + [0] * 15) + b'\x00')
    SOS = seg(0xDA, b'\x01\x01\x00\x00\x3f\x00') + b'\x3f'
    ADOBE = seg(0xEE, b'Adobe\x00\x64\x00\x00\x00\x00\x01')

    @staticmethod
    def png(width=1, height=1, color=0, extra=(), late=(), after=b'', idat=None, depth=8):
        ihdr = chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, depth, color, 0, 0, 0))
        idat = chunk(b'IDAT', ImageBytes.IDAT_DATA) if idat is None else idat
        return SIGNATURE + ihdr + b''.join(extra) + idat + b''.join(late) + PNG_END + after, ihdr, idat

    @staticmethod
    def sof(width=1, height=1, marker=0xC0, components=1):
        return seg(marker, struct.pack('>BHHB', 8, height, width, components) + b'\x01\x11\x00' * components)

    @staticmethod
    def jpeg(extra=b'', scan=None, after=b'', frame=None, middle=b''):
        scan = ImageBytes.SOS if scan is None else scan
        frame = ImageBytes.sof() if frame is None else frame
        return (b'\xff\xd8' + extra + ImageBytes.DQT + frame + middle + ImageBytes.DHT_DC + ImageBytes.DHT_AC + scan
                + b'\xff\xd9' + after)

    @staticmethod
    def tiff(orientation=1, order='<', secret=b'TOPSECRET-GPS'):
        """An Exif TIFF block: a description naming the secret, and the orientation (None leaves the tag out)."""
        entries = 1 + (orientation is not None)
        tail = 8 + 2 + 12 * entries + 4
        body = struct.pack(order + 'HHII', 0x010e, 2, len(secret) + 1, tail)
        if orientation is not None:
            body += struct.pack(order + 'HHIHH', 0x0112, 3, 1, orientation, 0)
        return ((b'II' if order == '<' else b'MM') + struct.pack(order + 'HIH', 42, 8, entries) + body + struct.pack(order + 'I', 0)
                + secret + b'\x00')

    @staticmethod
    def exif(orientation=1, order='<', secret=b'TOPSECRET-GPS'):
        """An Exif APP1 segment holding ImageBytes.tiff()."""
        return seg(0xE1, b'Exif\x00\x00' + ImageBytes.tiff(orientation, order, secret))


class AttachTestCase(SlackTestCase):
    def setUp(self):
        super().setUp()
        self.note = self.write('note.txt', 'Fine text')

    def save(self, name, data):
        path = os.path.join(self.tmp, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'wb') as out:
            out.write(data)
        return path

    def ready(self):
        self.slack.respond('conversations.replies', {'ok': True, 'messages': [ticket(T1)]})
        self.slack.respond('auth.test', US)
        self.slack.respond('users.info', lambda user, **payload: {'ok': True, 'user': {'id': user, 'real_name': 'Tickets'}})

    def attach(self, path, *flags):
        return self.run_main('--reply', T1, self.note, f'--attach={path}', *flags)

    def refused(self, path, reason, shown=None):
        self.slack.calls.clear()
        result = self.attach(path)
        self.assertEqual(result.code, f'Not posted: {path if shown is None else shown}: {reason}.')
        self.assertEqual(result.out, '')
        self.assertEqual(self.slack.calls, [])

    def accepted(self, path):
        self.ready()
        result = self.attach(path)
        self.assertIsNone(result.code, result.code)
        self.assertIn('--- the image, in the thread after the reply\n', result.out)
        return result.out

    def bad_data(self, name, data, reason, kind='PNG'):
        with self.subTest(name=name):
            self.refused(self.save(f'{name}.{kind.lower()}', data), f'it is not a whole {kind} ({reason})')

    def outside(self):
        """A scratch folder that is not part of this checkout, in a place no part of whose path starts with a dot."""
        folder = os.path.realpath(tempfile.mkdtemp(prefix='tickets-outside-'))
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        if any(part.startswith('.') for part in folder.split(os.sep)):
            self.skipTest('the temporary folder is itself in a folder whose name starts with a dot')
        return folder

    def facts(self, out):
        """The lines of a dry run's image block, after its heading."""
        return lines_of(out.split('--- the image, in the thread after the reply\n', 1)[1])

    def code_of(self, out):
        return re.search(r'^Post code: ([0-9a-f]{16})$', out, re.M).group(1)


class FileRefusalTests(AttachTestCase):
    def test_a_file_that_is_not_a_png_or_a_jpeg_by_its_name_is_refused(self):
        for name in ('notes.txt', 'anim.gif', 'shot', 'shot.png.exe', 'shot.pdf'):
            with self.subTest(name=name):
                self.refused(self.save(name, ImageBytes.png()[0]), KIND)
        self.refused(self.save('x.PNG.txt', b''), KIND)

    def test_the_first_bytes_and_the_name_must_agree(self):
        self.refused(self.save('a.jpg', ImageBytes.png()[0]), 'its name says JPEG and its bytes are not a JPEG')
        self.refused(self.save('a.png', ImageBytes.jpeg()), 'its name says PNG and its bytes are not a PNG')
        self.refused(self.save('b.png', b'just some text, not a picture'), 'its name says PNG and its bytes are not a PNG')
        self.refused(self.save('b.jpeg', b'GIF89a not a jpeg'), 'its name says JPEG and its bytes are not a JPEG')

    def test_an_empty_file_and_one_over_ten_megabytes_are_refused(self):
        self.refused(self.save('empty.png', b''), 'it is empty')
        path = self.save('big.png', b'')
        with open(path, 'r+b') as out:
            out.truncate(10_000_001)
        self.refused(path, 'over 10 MB')

    def test_a_missing_file_a_folder_and_no_name_are_refused(self):
        self.refused(os.path.join(self.tmp, 'missing.png'), 'there is no such file')
        os.mkdir(os.path.join(self.tmp, 'folder.png'))
        self.refused(os.path.join(self.tmp, 'folder.png'), 'not a plain file')
        result = self.run_main('--reply', T1, self.note, '--attach=')
        self.assertEqual(result.code, f'Not posted: (no file named): {PATH}.')
        self.assertEqual(self.slack.calls, [])

    def test_a_path_with_a_control_or_hidden_character_is_refused_and_shown_on_one_line(self):
        for why, name in (('an escape', 'shot\x1b.png'), ('a newline', 'shot\n.png'), ('a tab', 'shot\t.png'),
                          ('a right-to-left override', 'shot\u202e.png'), ('a zero-width space', 'shot\u200b.png'),
                          ('a carriage return', 'shot\r.png')):
            with self.subTest(why=why):
                self.refused(os.path.join(self.tmp, name), PATH, shown=os.path.join(self.tmp, 'shot .png'))

    def test_a_link_in_the_name_is_not_followed(self):
        path = self.save('real.png', ImageBytes.png()[0])
        os.symlink(path, os.path.join(self.tmp, 'link.png'))
        self.refused(os.path.join(self.tmp, 'link.png'), 'it is reached through a link')

    def test_a_file_with_two_names_is_refused(self):
        path = self.save('real.png', ImageBytes.png()[0])
        os.link(path, os.path.join(self.tmp, 'second.png'))
        self.refused(os.path.join(self.tmp, 'second.png'), 'it has more than one name')

    def test_a_named_pipe_is_refused_without_waiting_on_it(self):
        pipe = os.path.join(self.tmp, 'pipe.png')
        os.mkfifo(pipe)
        with within(5):
            self.refused(pipe, 'not a plain file')

    def test_the_file_is_opened_once_and_read_through_that_descriptor(self):
        opened = self.patch(self.tickets, 'open_plain', wraps=self.tickets.open_plain)
        self.accepted(self.save('shot.png', ImageBytes.png()[0]))
        self.assertEqual(opened.call_count, 1)

    def test_a_file_is_not_read_in_a_way_that_could_follow_or_wait(self):
        seen, real = [], os.open

        def spy(path, flags, *args, **kwargs):
            seen.append((path, flags))
            return real(path, flags, *args, **kwargs)
        self.patch(os, 'open', side_effect=spy)
        self.accepted(self.save('shot.png', ImageBytes.png()[0]))
        flags = [flags for path, flags in seen if str(path).endswith('shot.png')]
        self.assertEqual(len(flags), 1)
        self.assertTrue(flags[0] & os.O_NOFOLLOW and flags[0] & os.O_NONBLOCK)


class DotFolderTests(AttachTestCase):
    def test_a_name_or_a_folder_starting_with_a_dot_inside_the_checkout_is_refused(self):
        data = ImageBytes.png()[0]
        for name in ('.hidden/shot.png', 'shots/.shot.png', '.git/shot.png', '.claude/shot.png', '.env/shot.png',
                     '.slack-tickets/shot.png', 'a/.b/c/shot.png'):
            with self.subTest(name=name):
                self.refused(self.save(name, data), DOT)

    def test_a_linked_folder_that_leads_into_a_dot_folder_is_refused(self):
        self.save('.secret/shot.png', ImageBytes.png()[0])
        os.symlink('.secret', os.path.join(self.tmp, 'pics'))
        self.refused(os.path.join(self.tmp, 'pics', 'shot.png'), DOT)

    def test_dots_that_only_fold_away_do_not_count(self):
        self.save('shot.png', ImageBytes.png()[0])
        os.mkdir(os.path.join(self.tmp, 'sub'))
        self.accepted('./shot.png')
        self.accepted(os.path.join('..', os.path.basename(self.tmp), 'shot.png'))
        self.accepted(os.path.join('.', 'sub', '..', 'shot.png'))

    @needs_git
    def test_a_checkout_that_is_itself_in_a_dot_folder_can_attach_what_is_below_its_top(self):
        worktree = os.path.join(self.tmp, '.claude', 'worktrees', 'w1')
        os.makedirs(worktree)
        make_repo(worktree)
        os.chdir(worktree)
        data = ImageBytes.png()[0]
        self.accepted(self.save('.claude/worktrees/w1/shots/a.png', data))
        self.accepted(self.save('.claude/worktrees/w1/b.png', data))
        for name in ('.git/a.png', '.claude/a.png', '.env/a.png', '.slack-tickets/a.png', 'shots/.a.png'):
            with self.subTest(name=name):
                self.refused(self.save(f'.claude/worktrees/w1/{name}', data), DOT)

    @needs_git
    def test_in_a_git_checkout_the_top_is_the_repository_whatever_folder_the_command_runs_in(self):
        repo = os.path.join(self.tmp, '.claude', 'worktrees', 'w1')
        os.makedirs(os.path.join(repo, 'sub'))
        make_repo(repo)
        os.chdir(os.path.join(repo, 'sub'))
        data = ImageBytes.png()[0]
        self.accepted(self.save('.claude/worktrees/w1/shots/a.png', data))
        for name in ('.git/a.png', '.env/a.png', 'sub/.a.png'):
            with self.subTest(name=name):
                self.refused(self.save(f'.claude/worktrees/w1/{name}', data), DOT)

    def test_in_such_a_checkout_a_linked_folder_into_a_dot_folder_is_refused(self):
        worktree = os.path.join(self.tmp, '.claude', 'worktrees', 'w1')
        os.makedirs(os.path.join(worktree, '.git'))
        os.chdir(worktree)
        self.save('.claude/worktrees/w1/.git/a.png', ImageBytes.png()[0])
        os.symlink('.git', os.path.join(worktree, 'pics'))
        self.refused(os.path.join(worktree, 'pics', 'a.png'), DOT)

    def test_outside_the_checkout_every_part_of_the_path_counts(self):
        folder = self.outside()
        data = ImageBytes.png()[0]
        self.accepted(self.save_in(folder, 'plain/shot.png', data))
        self.refused(self.save_in(folder, '.work/shot.png', data), DOT)
        self.refused(self.save_in(folder, 'plain/.shot.png', data), DOT)
        os.symlink(os.path.join(folder, '.work'), os.path.join(folder, 'pics'))
        self.refused(os.path.join(folder, 'pics', 'shot.png'), DOT)

    def test_a_worktree_does_not_open_the_dot_folders_of_the_main_checkout_beside_it(self):
        worktree = os.path.join(self.tmp, '.claude', 'worktrees', 'w1')
        os.makedirs(worktree)
        os.chdir(worktree)
        data = ImageBytes.png()[0]
        self.refused(self.save('.claude/worktrees/other/a.png', data), DOT)
        self.refused(self.save('.git/a.png', data), DOT)

    @needs_git
    def test_a_project_below_a_dot_folder_attaches_nothing(self):
        for parent in ('.config', '.hidden/deeper'):
            with self.subTest(parent=parent):
                repo = os.path.join(self.tmp, parent, 'tool')
                os.makedirs(repo)
                make_repo(repo)
                os.chdir(repo)
                self.refused(self.save(f'{parent}/tool/shots/a.png', ImageBytes.png()[0]), DOT)

    def test_a_current_folder_with_a_dot_name_and_no_git_attaches_nothing(self):
        folder = os.path.join(self.tmp, '.secret')
        os.makedirs(folder)
        os.chdir(folder)
        self.refused(self.save('.secret/a.png', ImageBytes.png()[0]), DOT)
        self.refused(self.save('.secret/sub/a.png', ImageBytes.png()[0]), DOT)

    @needs_git
    def test_a_real_worktree_attaches_below_its_top_and_nothing_else_of_the_dot_folders_around_it(self):
        repo = os.path.join(self.tmp, 'repo')
        os.makedirs(repo)
        make_repo(repo)
        worktree = os.path.join(repo, '.claude', 'worktrees', 'w1')
        git('worktree', 'add', '-q', worktree, cwd=repo)
        os.chdir(worktree)
        data = ImageBytes.png()[0]
        self.accepted(self.save('repo/.claude/worktrees/w1/shots/a.png', data))
        self.refused(os.path.join(worktree, '.git', 'a.png'), DOT)
        for name in ('.env/a.png', '.claude/a.png', 'shots/.a.png', '../../a.png', '../../worktrees/other/a.png', '../a.png'):
            with self.subTest(name=name):
                self.refused(self.save(f'repo/.claude/worktrees/w1/{name}', data), DOT)
        self.refused(self.save('repo/.claude/a.png', data), DOT)
        self.refused(self.save('repo/.claude/worktrees/other/a.png', data), DOT)

    @needs_git
    def test_only_a_claude_worktree_prefix_is_exempt_and_only_below_a_path_without_dots(self):
        data = ImageBytes.png()[0]
        for parent, accepted in (('.hidden/repo', False), ('repo', True)):
            with self.subTest(parent=parent):
                worktree = os.path.join(self.tmp, parent, '.claude', 'worktrees', 'w1')
                os.makedirs(worktree)
                make_repo(worktree)
                os.chdir(worktree)
                path = self.save(f'{parent}/.claude/worktrees/w1/a.png', data)
                if accepted:
                    self.accepted(path)
                else:
                    self.refused(path, DOT)
        other = os.path.join(self.tmp, 'repo2', '.work', 'trees', 'w1')
        os.makedirs(other)
        make_repo(other)
        os.chdir(other)
        self.refused(self.save('repo2/.work/trees/w1/a.png', data), DOT)
        named = os.path.join(self.tmp, 'repo3', '.claude', 'worktrees', '.w1')
        os.makedirs(named)
        make_repo(named)
        os.chdir(named)
        self.refused(self.save('repo3/.claude/worktrees/.w1/a.png', data), DOT)

    @unittest.skipUnless(hasattr(fcntl, 'F_GETPATH') or os.path.isdir('/proc/self/fd'), 'the system cannot name an open descriptor')
    def test_the_rule_is_applied_to_the_file_that_was_opened_not_only_to_the_path_that_was_checked(self):
        data = ImageBytes.png()[0]
        real = self.tickets.open_plain
        for name in ('.secret', 'bad\x1bdir'):
            with self.subTest(name=name):
                self.save(f'{name}/shot.png', data)
                self.save('pics/shot.png', data)

                def swapped(path, name=name):
                    shutil.rmtree(os.path.join(self.tmp, 'pics'))
                    os.symlink(name, os.path.join(self.tmp, 'pics'))
                    return real(path)
                with mock.patch.object(self.tickets, 'open_plain', swapped):
                    self.refused(os.path.join(self.tmp, 'pics', 'shot.png'), DOT if name == '.secret' else PATH)
                os.unlink(os.path.join(self.tmp, 'pics'))

    def test_a_linked_folder_into_a_folder_with_a_control_character_is_refused(self):
        self.save('bad\x1bdir/shot.png', ImageBytes.png()[0])
        os.symlink('bad\x1bdir', os.path.join(self.tmp, 'pics'))
        self.refused(os.path.join(self.tmp, 'pics', 'shot.png'), PATH)

    def save_in(self, folder, name, data):
        path = os.path.join(folder, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'wb') as out:
            out.write(data)
        return path


class PngTests(AttachTestCase):
    def test_a_whole_png_is_read_for_its_size(self):
        out = self.accepted(self.save('shot.png', ImageBytes.png(width=3, height=2)[0]))
        self.assertIn('Type: PNG, 3 x 2 pixels, ', '\n'.join(self.facts(out)))

    def test_the_output_keeps_only_the_parts_that_draw_the_picture(self):
        extra = [chunk(b'tEXt', b'Comment\x00TOPSECRET'), chunk(b'iTXt', b'XML:com.adobe.xmp\x00\x00\x00\x00\x00TOPSECRET'),
                 chunk(b'zTXt', b'k\x00\x00' + zlib.compress(b'TOPSECRET')), chunk(b'eXIf', ImageBytes.tiff(1, '>')),
                 chunk(b'tIME', b'\x07\xe8\x01\x01\x00\x00\x00'), chunk(b'iCCP', b'name\x00\x00' + zlib.compress(b'TOPSECRET')),
                 chunk(b'pHYs', PHYS), chunk(b'prVt', b'TOPSECRET'), chunk(b'gAMA', b'\x00\x00\xb1\x8f')]
        data, ihdr, idat = ImageBytes.png(extra=extra, after=b'TRAILING')
        image = self.tickets.load_image(self.save('shot.png', data))
        self.assertEqual(image['data'], SIGNATURE + ihdr + chunk(b'pHYs', PHYS) + chunk(b'gAMA', b'\x00\x00\xb1\x8f') + idat + PNG_END)
        self.assertNotIn(b'TOPSECRET', image['data'])
        self.assertEqual(image['removed'], 'tEXt 1, iTXt 1, zTXt 1, eXIf 1, tIME 1, iCCP 1, other 1, 8 bytes after its end')
        self.assertEqual((image['kind'], image['name'], image['read'], image['sha256']),
                         ('PNG', 'image-1.png', len(data), hashlib.sha256(image['data']).hexdigest()))

    def test_a_png_with_nothing_to_remove_comes_out_as_it_went_in(self):
        data = ImageBytes.png()[0]
        image = self.tickets.load_image(self.save('shot.png', data))
        self.assertEqual((image['data'], image['removed']), (data, 'nothing'))

    def test_a_palette_png_keeps_its_palette_and_transparency(self):
        palette, trns = chunk(b'PLTE', b'\x00\x00\x00\xff\xff\xff'), chunk(b'tRNS', b'\x00\xff')
        data, ihdr, idat = ImageBytes.png(color=3, extra=[chunk(b'tEXt', b'a\x00b'), palette, trns])
        image = self.tickets.load_image(self.save('shot.png', data))
        self.assertEqual(image['data'], SIGNATURE + ihdr + palette + trns + idat + PNG_END)

    def test_picture_data_in_several_chunks_is_kept_in_order(self):
        second = chunk(b'IDAT', b'more')
        data, ihdr, idat = ImageBytes.png(late=[chunk(b'tEXt', b'a\x00b'), second])
        image = self.tickets.load_image(self.save('shot.png', data))
        self.assertEqual(image['data'], SIGNATURE + ihdr + idat + second + PNG_END)

    def test_a_png_that_is_damaged_or_odd_is_refused_in_fixed_words(self):
        good, ihdr, idat = ImageBytes.png()
        flipped = bytearray(good)
        flipped[len(SIGNATURE) + len(ihdr) + 10] ^= 0xFF
        wide = chunk(b'IHDR', struct.pack('>IIBBBBB', 0, 1, 8, 0, 0, 0, 0))
        color = chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 5, 0, 0, 0))
        cases = {
            'wrong-checksum': (bytes(flipped), 'a part is damaged: its checksum is wrong'),
            'cut-before-iend': (good[:-12], 'it ends before its last part'),
            'cut-in-a-part': (good[:len(SIGNATURE) + len(ihdr) + 14], 'a part runs past the end of the file'),
            'signature-only': (SIGNATURE, 'it ends before its last part'),
            'huge-length': (SIGNATURE + b'\xff\xff\xff\xffIHDR' + b'\x00' * 20, 'a part runs past the end of the file'),
            'length-past-the-end': (SIGNATURE + struct.pack('>I', 5000) + b'IHDR' + b'\x00' * 20, 'a part runs past the end of the file'),
            'name-not-letters': (SIGNATURE + struct.pack('>I', 0) + b'I1DR' + b'\x00' * 4 + PNG_END, 'a part has a name that is not four letters'),
            'unknown-critical-chunk': (ImageBytes.png(extra=[chunk(b'ABCD')])[0],
                                       'it holds a part this script does not know and that is needed to show it'),
            'no-picture-data': (SIGNATURE + ihdr + PNG_END, 'it has no picture data, or no palette for it'),
            'two-headers': (ImageBytes.png(extra=[ihdr])[0], 'it holds a part twice that a PNG holds once'),
            'gamma-after-picture-data': (ImageBytes.png(late=[chunk(b'gAMA', b'\x00\x00\xb1\x8f')])[0], 'its parts are out of order'),
            'palette-after-picture-data': (ImageBytes.png(late=[chunk(b'PLTE', b'\x00\x00\x00')])[0], 'its parts are out of order'),
            'palette-colour-without-a-palette': (ImageBytes.png(color=3)[0], 'it has no picture data, or no palette for it'),
            'picture-data-split-by-a-kept-part': (ImageBytes.png(late=[chunk(b'tRNS', b'\x00'), chunk(b'IDAT', b'x')])[0],
                                                  'its parts are out of order'),
            'no-header-first': (SIGNATURE + idat + PNG_END, 'it does not begin with its header'),
            'a-header-of-the-wrong-size': (SIGNATURE + chunk(b'IHDR', b'\x00' * 12) + idat + PNG_END, 'it does not begin with its header'),
            'zero-width': (SIGNATURE + wide + idat + PNG_END, 'its header is not one a PNG can have'),
            'a-colour-type-png-has-not-got': (SIGNATURE + color + idat + PNG_END, 'its header is not one a PNG can have'),
            'an-end-part-with-data': (SIGNATURE + ihdr + idat + chunk(b'IEND', b'TOPSECRET'), 'it holds a part twice that a PNG holds once'),
            'a-gamma-part-that-carries-more': (ImageBytes.png(extra=[chunk(b'gAMA', b'\x00' * 100)])[0],
                                                'a part is longer than a PNG allows'),
            'a-pixel-size-part-too-short': (ImageBytes.png(extra=[chunk(b'pHYs', PHYS[:8])])[0], 'a part is not the size a PNG gives it'),
            'a-pixel-size-part-too-long': (ImageBytes.png(extra=[chunk(b'pHYs', PHYS + b'x')])[0], 'a part is not the size a PNG gives it'),
            'a-pixel-size-part-after-the-picture-data': (ImageBytes.png(late=[chunk(b'pHYs', PHYS)])[0], 'its parts are out of order'),
        }
        for name, (data, reason) in cases.items():
            self.bad_data(name, data, reason)

    def test_a_png_holds_each_optional_part_at_most_once(self):
        bodies = {b'tRNS': b'\x00', b'gAMA': b'\x00\x00\xb1\x8f', b'cHRM': b'\x00' * 32, b'sRGB': b'\x00', b'PLTE': b'\x00\x00\x00',
                  b'pHYs': PHYS}
        for name, body in bodies.items():
            self.bad_data(f'twice-{name.decode()}', ImageBytes.png(extra=[chunk(name, body)] * 2)[0], TWICE)
        self.bad_data('a-thousand', ImageBytes.png(extra=[chunk(b'tRNS', b'\x00')] * 1000)[0], TWICE)
        self.accepted(self.save('each-once.png', ImageBytes.png(extra=[chunk(name, body) for name, body in bodies.items() if name != b'PLTE'])[0]))

    def test_the_pixel_density_is_kept_so_a_retina_screenshot_opens_at_its_own_size(self):
        data, ihdr, idat = ImageBytes.png(extra=[chunk(b'pHYs', PHYS)])
        image = self.tickets.load_image(self.save('shot.png', data))
        self.assertEqual((image['data'], image['removed']), (data, 'nothing'))

    def test_the_bit_depth_must_be_one_the_colour_type_allows(self):
        allowed = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
        palette = [chunk(b'PLTE', b'\x00\x00\x00\xff\xff\xff')]
        for color, depths in allowed.items():
            for depth in range(33):
                with self.subTest(color=color, depth=depth):
                    path = self.save('depth.png', ImageBytes.png(color=color, depth=depth, extra=palette if color == 3 else ())[0])
                    found = self.tickets.load_image(path)
                    if depth in depths:
                        self.assertIsInstance(found, dict)
                    else:
                        self.assertEqual(found, 'it is not a whole PNG (its header is not one a PNG can have)')

    def test_compression_filter_and_interlace_must_be_values_a_png_can_have(self):
        idat = chunk(b'IDAT', ImageBytes.IDAT_DATA)
        for why, tail in (('compression 1', (1, 0, 0)), ('filter 1', (0, 1, 0)), ('interlace 2', (0, 0, 2))):
            with self.subTest(why=why):
                header = chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 0, *tail))
                found = self.tickets.load_image(self.save('shot.png', SIGNATURE + header + idat + PNG_END))
                self.assertEqual(found, 'it is not a whole PNG (its header is not one a PNG can have)')

    def test_a_png_of_a_hundred_thousand_tiny_parts_is_refused_not_read(self):
        data, ihdr, idat = ImageBytes.png(extra=[chunk(b'tEXt', b'a\x00')] * 100_000)
        self.bad_data('many', data, 'it has too many parts')


class JpegTests(AttachTestCase):
    def test_a_whole_jpeg_is_read_for_its_size(self):
        out = self.accepted(self.save('shot.jpg', ImageBytes.jpeg(frame=ImageBytes.sof(width=7, height=5))))
        self.assertIn('Type: JPEG, 7 x 5 pixels, ', '\n'.join(self.facts(out)))

    def test_the_output_keeps_only_the_parts_that_draw_the_picture(self):
        extra = (seg(0xE0, b'JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00') + ImageBytes.exif()
                 + seg(0xE1, b'http://ns.adobe.com/xap/1.0/\x00<x>TOPSECRET</x>') + seg(0xE2, b'ICC_PROFILE\x00TOPSECRET')
                 + seg(0xED, b'Photoshop 3.0\x00TOPSECRET') + seg(0xFE, b'TOPSECRET') + ImageBytes.ADOBE)
        data = ImageBytes.jpeg(extra=extra, after=b'TRAILING')
        image = self.tickets.load_image(self.save('shot.jpg', data))
        expected = (b'\xff\xd8' + ImageBytes.ADOBE + ImageBytes.DQT + ImageBytes.sof() + ImageBytes.DHT_DC + ImageBytes.DHT_AC
                    + ImageBytes.SOS + b'\xff\xd9')
        self.assertEqual(image['data'], expected)
        self.assertNotIn(b'TOPSECRET', image['data'])
        self.assertEqual(image['removed'], 'APP0 1, APP1 2, APP2 1, APP13 1, COM 1, 8 bytes after its end')
        self.assertEqual((image['kind'], image['name'], image['sha256']), ('JPEG', 'image-1.jpg', hashlib.sha256(expected).hexdigest()))

    def test_every_kept_jpeg_name_is_posted_as_image_1_jpg(self):
        for name in ('shot.jpg', 'shot.JPG', 'shot.jpeg', 'shot.JpEg'):
            with self.subTest(name=name):
                self.assertEqual(self.tickets.load_image(self.save(name, ImageBytes.jpeg()))['name'], 'image-1.jpg')
        self.assertEqual(self.tickets.load_image(self.save('shot.PNG', ImageBytes.png()[0]))['name'], 'image-1.png')

    def test_an_adobe_part_of_the_wrong_form_is_removed(self):
        for why, part in (('too long', seg(0xEE, b'Adobe\x00\x64\x00\x00\x00\x00\x01TOPSECRET')), ('not Adobe', seg(0xEE, b'Other\x00\x64\x00\x00\x00\x00\x01')),
                          ('too short', seg(0xEE, b'Adobe'))):
            with self.subTest(why=why):
                image = self.tickets.load_image(self.save('shot.jpg', ImageBytes.jpeg(extra=part)))
                self.assertNotIn(b'TOPSECRET', image['data'])
                self.assertNotIn(b'Adobe', image['data'])
                self.assertEqual(image['removed'], 'APP14 1')

    def test_the_scan_is_kept_byte_for_byte(self):
        scan = ImageBytes.SOS[:-1] + b'\x3f\xff\x00\xff\xd0\x12\xff\x00\xff\xd7\x00'
        data = ImageBytes.jpeg(extra=b'\xff' + seg(0xE1, b'x'), scan=scan, middle=seg(0xDD, b'\x00\x10'))
        image = self.tickets.load_image(self.save('shot.jpg', data))
        self.assertIn(scan + b'\xff\xd9', image['data'])
        self.assertIn(seg(0xDD, b'\x00\x10'), image['data'])
        self.assertEqual(image['removed'], 'APP1 1')

    def test_a_progressive_jpeg_with_two_scans_keeps_both(self):
        second = seg(0xDA, b'\x01\x01\x00\x01\x3f\x00') + b'\x01\x02'
        data = ImageBytes.jpeg(frame=ImageBytes.sof(marker=0xC2), scan=ImageBytes.SOS + ImageBytes.DHT_AC + second)
        self.assertEqual(self.tickets.load_image(self.save('p.jpg', data))['removed'], 'nothing')

    def test_a_jpeg_that_is_damaged_or_odd_is_refused_in_fixed_words(self):
        whole = ImageBytes.jpeg()
        sof = ImageBytes.sof()
        cases = {
            'cut-inside-the-scan': (whole[:-3], 'it ends inside its picture data'),
            'no-end-marker': (whole[:-2], 'it ends inside its picture data'),
            'cut-after-a-lone-ff': (whole[:-1], 'it ends inside its picture data'),
            'only-the-start-marker': (b'\xff\xd8\xff', 'it ends before its end marker'),
            'ends-before-its-scan': (b'\xff\xd8' + ImageBytes.DQT + sof, 'it is damaged: a part does not start where the one before it ends'),
            'a-jpg-marker': (ImageBytes.jpeg(extra=seg(0xC8, b'x')), 'it holds a part this script does not know'),
            'a-hierarchical-frame': (ImageBytes.jpeg(extra=ImageBytes.sof(marker=0xC5)), 'it holds a part this script does not know'),
            'a-jpg-extension-marker': (ImageBytes.jpeg(extra=seg(0xF0, b'x')), 'it holds a part this script does not know'),
            'a-define-number-of-lines-part': (ImageBytes.jpeg(extra=seg(0xDC, b'\x00\x01')), 'it holds a part this script does not know'),
            'two-frame-headers': (ImageBytes.jpeg(extra=sof), 'it does not have one frame header before its picture data'),
            'no-frame-header': (b'\xff\xd8' + ImageBytes.DQT + ImageBytes.SOS + b'\xff\xd9',
                                'it does not have one frame header before its picture data'),
            'scan-before-the-frame-header': (b'\xff\xd8' + ImageBytes.DQT + ImageBytes.SOS + sof + b'\xff\xd9',
                                             'it does not have one frame header before its picture data'),
            'a-short-frame-header': (ImageBytes.jpeg(frame=seg(0xC0, b'\x08\x00\x01')), 'it does not have one frame header before its picture data'),
            'a-frame-header-with-a-byte-too-many': (ImageBytes.jpeg(frame=seg(0xC0, struct.pack('>BHHB', 8, 1, 1, 1) + b'\x01\x11\x00x')),
                                                   'it does not have one frame header before its picture data'),
            'a-frame-header-with-no-components': (ImageBytes.jpeg(frame=ImageBytes.sof(components=0)),
                                                  'it does not have one frame header before its picture data'),
            'a-frame-header-with-five-components': (ImageBytes.jpeg(frame=ImageBytes.sof(components=5)),
                                                    'it does not have one frame header before its picture data'),
            'a-component-count-the-length-does-not-match': (ImageBytes.jpeg(frame=seg(0xC0, struct.pack('>BHHB', 8, 1, 1, 2) + b'\x01\x11\x00')),
                                                            'it does not have one frame header before its picture data'),
            'a-frame-of-no-height': (ImageBytes.jpeg(frame=ImageBytes.sof(height=0)), 'its frame header gives no size'),
            'a-frame-of-no-width': (ImageBytes.jpeg(frame=ImageBytes.sof(width=0)), 'its frame header gives no size'),
            'a-length-past-the-end': (b'\xff\xd8\xff\xe1\xff\xff' + b'x' * 10, 'a part runs past the end of the file'),
            'a-length-of-one': (b'\xff\xd8\xff\xe1\x00\x01' + whole[2:], 'a part runs past the end of the file'),
            'a-length-cut-off': (b'\xff\xd8\xff\xe1\x00', 'a part runs past the end of the file'),
            'ends-in-fill-bytes': (b'\xff\xd8\xff\xff\xff', 'it ends before its end marker'),
            'a-marker-out-of-place': (ImageBytes.jpeg(extra=b'\xff\xd0'), 'it holds a marker out of place'),
            'a-second-start-marker': (ImageBytes.jpeg(extra=b'\xff\xd8'), 'it holds a marker out of place'),
            'junk-between-parts': (ImageBytes.jpeg(extra=seg(0xE1, b'x') + b'junk'), 'it is damaged: a part does not start where the one before it ends'),
        }
        for name, (data, reason) in cases.items():
            self.bad_data(name, data, reason, kind='JPEG')

    def test_a_frame_header_of_one_to_four_components_passes(self):
        for components in (1, 3, 4):
            with self.subTest(components=components):
                data = ImageBytes.jpeg(frame=ImageBytes.sof(components=components))
                self.assertEqual(self.tickets.load_image(self.save('shot.jpg', data))['removed'], 'nothing')

    def test_a_jpeg_holds_at_most_64_table_parts(self):
        tables = {'DQT': seg(0xDB, b'\x00' + bytes([1] * 64)), 'DAC': seg(0xCC, b'\x00\x00'), 'DHT': ImageBytes.DHT_DC}
        for name, table in tables.items():
            with self.subTest(name=name):
                self.assertEqual(self.tickets.load_image(self.save('sixty-four.jpg', ImageBytes.jpeg(extra=table * 61)))['kind'], 'JPEG')
                self.bad_data(f'sixty-five-{name}', ImageBytes.jpeg(extra=table * 62), MANY, kind='JPEG')
        mixed = tables['DQT'] * 30 + tables['DAC'] * 30 + tables['DHT'] * 2
        self.bad_data('sixty-five-mixed', ImageBytes.jpeg(extra=mixed), MANY, kind='JPEG')

    def test_a_jpeg_of_a_hundred_thousand_tiny_parts_is_refused(self):
        self.bad_data('many', ImageBytes.jpeg(extra=seg(0xFE, b'') * 100_001), 'it has too many parts', kind='JPEG')


class OrientationTests(AttachTestCase):
    def jpeg_with(self, segment, name='photo.jpg'):
        return self.save(name, ImageBytes.jpeg(extra=segment))

    def test_an_upright_photo_and_a_jpeg_without_exif_pass(self):
        for why, data in (('orientation 1', ImageBytes.exif(1)), ('orientation 1, big-endian', ImageBytes.exif(1, order='>')),
                          ('no orientation tag', ImageBytes.exif(None)), ('no exif', b'')):
            with self.subTest(why=why):
                self.accepted(self.jpeg_with(data))

    def test_a_photo_stored_turned_is_refused_whatever_the_turn(self):
        for orientation in (2, 3, 4, 5, 6, 7, 8, 0, 9, 65535):
            for order in ('<', '>'):
                with self.subTest(orientation=orientation, order=order):
                    self.refused(self.jpeg_with(ImageBytes.exif(orientation, order=order)), TURNED)

    def test_a_second_exif_part_that_turns_the_photo_is_refused(self):
        self.refused(self.jpeg_with(ImageBytes.exif(1) + ImageBytes.exif(6)), TURNED)

    def test_an_exif_part_that_cannot_be_read_is_refused_in_its_own_words(self):
        good = ImageBytes.exif(1)
        tiff = good[4 + 6:]

        def exif_of(payload):
            return seg(0xE1, b'Exif\x00\x00' + payload)
        cases = {
            'nothing after the header': exif_of(b''),
            'a short block': exif_of(b'II*\x00'),
            'a byte order that is neither': exif_of(b'XX' + tiff[2:]),
            'a wrong magic number': exif_of(tiff[:2] + b'\x2b\x00' + tiff[4:]),
            'a directory at offset 0': exif_of(tiff[:4] + b'\x00\x00\x00\x00' + tiff[8:]),
            'a directory past the end': exif_of(tiff[:4] + b'\xff\xff\x00\x00' + tiff[8:]),
            'a count of entries past the end': exif_of(tiff[:8] + b'\xff\xff' + tiff[10:]),
            'cut inside the entries': exif_of(tiff[:20]),
            'the orientation not a short': exif_of(tiff.replace(b'\x12\x01\x03\x00', b'\x12\x01\x04\x00')),
            'the orientation with a count of two': exif_of(tiff.replace(b'\x12\x01\x03\x00\x01\x00', b'\x12\x01\x03\x00\x02\x00')),
        }
        for why, segment in cases.items():
            with self.subTest(why=why):
                self.refused(self.jpeg_with(segment), UNREADABLE)

    def png_with(self, block, name='photo.png'):
        return self.save(name, ImageBytes.png(extra=[chunk(b'eXIf', block)])[0])

    def test_a_png_stored_turned_is_refused_whatever_the_turn(self):
        for orientation in (2, 3, 4, 5, 6, 7, 8, 0, 9, 65535):
            for order in ('<', '>'):
                with self.subTest(orientation=orientation, order=order):
                    self.refused(self.png_with(ImageBytes.tiff(orientation, order)), TURNED)

    def test_an_upright_png_and_one_without_an_orientation_pass_and_lose_their_exif(self):
        for why, block in (('orientation 1', ImageBytes.tiff(1)), ('orientation 1, big-endian', ImageBytes.tiff(1, '>')),
                           ('no orientation tag', ImageBytes.tiff(None))):
            with self.subTest(why=why):
                path = self.png_with(block)
                self.accepted(path)
                image = self.tickets.load_image(path)
                self.assertEqual(image['removed'], 'eXIf 1')
                self.assertNotIn(b'TOPSECRET', image['data'])

    def test_a_second_exif_chunk_that_turns_the_png_is_refused(self):
        data = ImageBytes.png(extra=[chunk(b'eXIf', ImageBytes.tiff(1))], late=[chunk(b'eXIf', ImageBytes.tiff(6))])[0]
        self.refused(self.save('photo.png', data), TURNED)

    def test_a_png_exif_chunk_that_cannot_be_read_is_refused_in_its_own_words(self):
        tiff = ImageBytes.tiff(1)
        for why, block in (('nothing', b''), ('a short block', b'II*\x00'), ('a byte order that is neither', b'XX' + tiff[2:]),
                           ('a wrong magic number', tiff[:2] + b'\x2b\x00' + tiff[4:]), ('a directory at offset 0', tiff[:4] + b'\x00' * 4 + tiff[8:]),
                           ('cut inside the entries', tiff[:20]), ('the orientation not a short', tiff.replace(b'\x12\x01\x03\x00', b'\x12\x01\x04\x00'))):
            with self.subTest(why=why):
                self.refused(self.png_with(block), UNREADABLE)

    def test_the_turned_photo_is_refused_in_a_batch_too(self):
        for path, reason in ((self.jpeg_with(ImageBytes.exif(6)), TURNED), (self.png_with(ImageBytes.tiff(6)), TURNED),
                             (self.jpeg_with(seg(0xE1, b'Exif\x00\x00II*\x00'), 'bad.jpg'), UNREADABLE)):
            with self.subTest(path=path):
                batch = self.write_json('batch.json', {'tickets': [{'id': 'a', 'top': top(), 'details': 'x', 'attach': path}]})
                self.assertEqual(self.run_main(batch).code, f'Not posted:\n  a: {path}: {reason}')
                self.assertEqual(self.slack.calls, [])


class NeverRaisesTests(TicketsTestCase):
    def feed(self, kind, data):
        try:
            tickets.strip_image(kind, data)
        except ValueError:
            pass

    def test_no_cut_and_no_changed_byte_of_a_small_image_raises_anything_but_a_refusal(self):
        exif_jpeg = ImageBytes.jpeg(extra=ImageBytes.exif(1) + ImageBytes.ADOBE + seg(0xFE, b'hi'))
        pngs = ImageBytes.png(extra=[chunk(b'tEXt', b'a\x00b'), chunk(b'gAMA', b'\x00\x00\xb1\x8f')], after=b'xy')[0]
        for kind, data in (('PNG', pngs), ('JPEG', exif_jpeg)):
            with self.subTest(kind=kind):
                for cut in range(len(data) + 1):
                    self.feed(kind, data[:cut])
                for at in range(len(data)):
                    for value in (0x00, 0x01, 0x7F, 0x80, 0xFF, 0xD9, 0xDA):
                        self.feed(kind, data[:at] + bytes((value,)) + data[at + 1:])

    def test_a_huge_declared_length_and_odd_markers_are_refused(self):
        for data in (SIGNATURE + b'\x7f\xff\xff\xffIDAT', SIGNATURE + b'\x80\x00\x00\x00IDAT', SIGNATURE + b'\x00' * 11):
            self.feed('PNG', data)
        for data in (b'\xff\xd8\xff\xda\xff\xff', b'\xff\xd8\xff\xe1\x80\x00', b'\xff\xd8\xff\xda\x00\x02\xff', b'\xff\xd8' + b'\xff' * 1000):
            self.feed('JPEG', data)


class DryRunTests(AttachTestCase):
    def test_a_reply_dry_run_with_an_image_shows_facts_and_a_code_and_never_the_content(self):
        data = ImageBytes.png(extra=[chunk(b'tEXt', b'Comment\x00TOPSECRET')])[0]
        path = self.save('shots/shot.png', data)
        self.ready()
        result = self.attach(path)
        self.assertIsNone(result.code)
        sent = self.tickets.load_image(path)
        lines = lines_of(result.out)
        self.assertEqual(lines[0], f'--- reply in the thread of {T1}')
        self.assertEqual(lines[3:6], ['--- the reply', 'Fine text', '--- the image, in the thread after the reply'])
        code = self.code_of(result.out)
        self.assertEqual(lines[6:], [
            f'File: {path}', f'Type: PNG, 1 x 1 pixels, {len(data)} bytes as read', 'Removed: tEXt 1',
            f'Posted as: image-1.png, {len(sent["data"])} bytes, sha256 {sent["sha256"][:12]}', f'Post code: {code}', '',
            f'Dry run for {CHANNEL}, nothing posted. Add --post --code={code} to post.'])
        self.assertNotIn('TOPSECRET', result.out)
        self.assertNotIn('\x89PNG', result.out)
        self.assertNotIn(sent['sha256'], result.out)
        self.assertNotIn('chat.postMessage', self.slack.methods())

    def test_a_reply_dry_run_without_a_token_still_shows_the_image(self):
        self.patch(self.tickets, 'token', side_effect=SystemExit('No Slack token'))
        result = self.attach(self.save('shot.jpg', ImageBytes.jpeg()))
        self.assertIsNone(result.code)
        self.assertIn('Type: JPEG, 1 x 1 pixels, ', result.out)
        self.assertEqual(self.slack.calls, [])

    def test_a_reply_without_an_image_ends_as_it_did(self):
        self.ready()
        result = self.run_main('--reply', T1, self.note)
        self.assertEqual(lines_of(result.out)[-2:], ['', f'Dry run for {CHANNEL}, nothing posted. Add --post to post.'])
        self.assertNotIn('Post code', result.out)

    def batch(self, folder='.', attach='shot.png', route=None, name='batch.json', details='*Details*\nWhy.'):
        ticket_data = {'id': 'a', 'top': top(), 'details': details, 'attach': attach}
        if route:
            ticket_data['route'] = route
        plain = {'id': 'b', 'top': top('Next?'), 'details': 'No image.'}
        return self.write_json(os.path.join(folder, name), {'tickets': [ticket_data, plain]})

    def test_a_batch_dry_run_shows_the_image_block_the_code_and_the_last_line(self):
        data = ImageBytes.png(extra=[chunk(b'tEXt', b'Comment\x00TOPSECRET')])[0]
        path = self.save('shot.png', data)
        sent = self.tickets.load_image(path)
        out = self.run_main(self.batch(attach=path, route='app#12')).out
        code = self.code_of(out)
        self.assertEqual(
            out, f'--- a (to post)\n{top()}\n  [thread]\n*Details*\nWhy.\n*Tracked in:* app#12\n\n  [image, in the thread after the Details]\n'
                 f'File: {path}\nType: PNG, 1 x 1 pixels, {len(data)} bytes as read\nRemoved: tEXt 1\n'
                 f'Posted as: image-1.png, {len(sent["data"])} bytes, sha256 {sent["sha256"][:12]}\n\n'
                 f'--- b (to post)\n{top("Next?")}\n  [thread]\nNo image.\n\n'
                 f'Post code: {code}\nDry run: 2 tickets and 1 image for {CHANNEL}, nothing posted. Add --post --code={code} to post.\n')
        self.assertNotIn('TOPSECRET', out)
        self.assertEqual(self.slack.calls, [])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, 'batch.result.json')))

    def test_a_batch_without_an_image_ends_as_it_did(self):
        path = self.write_json('plain.json', {'tickets': [{'id': 'a', 'top': top(), 'details': 'x'}]})
        out = self.run_main(path).out
        self.assertEqual(lines_of(out)[-1], f'Dry run: 1 ticket for {CHANNEL}, nothing posted. Add --post to post.')
        self.assertNotIn('Post code', out)

    def test_a_relative_attach_is_read_from_the_batchs_folder_whatever_the_current_folder(self):
        folder = self.outside()
        self.save_in(folder, 'work/pics/shot.png', ImageBytes.png()[0])
        batch = self.batch(folder=os.path.join(folder, 'work'), attach='pics/shot.png')
        first = self.run_main(batch).out
        os.chdir(self.outside())
        second = self.run_main(batch).out
        self.assertEqual(first, second)
        self.assertIn(f"File: pics/shot.png (from the batch's folder: {os.path.join(folder, 'work', 'pics', 'shot.png')})\n", first)

    def save_in(self, folder, name, data):
        path = os.path.join(folder, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'wb') as out:
            out.write(data)
        return path

    def test_a_batch_names_each_refused_image_and_posts_nothing(self):
        batch = self.write_json('batch.json', {'tickets': [
            {'id': 'a', 'top': top(), 'details': 'x', 'attach': self.save('notes.txt', b'x')},
            {'id': 'b', 'top': top('Two?'), 'details': 'x', 'attach': os.path.join(self.tmp, 'missing.png')},
            {'id': 'c', 'top': top('Three?'), 'details': 'x', 'attach': self.save('fine.png', ImageBytes.png()[0])}]})
        for flags in ((), ('--post',)):
            with self.subTest(flags=flags):
                code = self.run_main(batch, *flags).code
                self.assertEqual(code, f'Not posted:\n  a: {os.path.join(self.tmp, "notes.txt")}: {KIND}\n'
                                       f'  b: {os.path.join(self.tmp, "missing.png")}: there is no such file')
        self.assertEqual(self.slack.calls, [])

    def test_a_batch_attach_that_is_not_a_name_is_a_problem(self):
        good = {'id': 'a', 'top': top(), 'details': 'x'}
        for attach in ('', 5, ['a.png'], True):
            with self.subTest(attach=attach):
                self.assertEqual(self.tickets.problems([dict(good, attach=attach)]), ['a: "attach" names one PNG or JPEG file'])
        self.assertEqual(self.tickets.problems([dict(good, attach=None)]), [])
        self.assertEqual(self.tickets.problems([dict(good, attach='a.png')]), [])

    def test_the_file_line_names_the_real_file_when_it_differs_from_the_path_given(self):
        real = self.save('real/shot.png', ImageBytes.png()[0])
        os.symlink(os.path.join(self.tmp, 'real'), os.path.join(self.tmp, 'pics'))
        linked = os.path.join(self.tmp, 'pics', 'shot.png')
        self.ready()
        for given in (os.path.join('real', 'shot.png'), os.path.join('real', '..', 'real', 'shot.png'), linked):
            with self.subTest(given=given):
                self.assertEqual(self.facts(self.attach(given).out)[0], f'File: {given} (the file is {real})')
        self.assertEqual(self.facts(self.attach(real).out)[0], f'File: {real}')

    def test_a_batch_dry_run_names_the_real_file_beside_the_joined_path(self):
        real = self.save('work/real/shot.png', ImageBytes.png()[0])
        os.symlink(os.path.join(self.tmp, 'work', 'real'), os.path.join(self.tmp, 'work', 'pics'))
        folder = os.path.join(self.tmp, 'work')
        for given in ('pics/shot.png', 'real/../real/shot.png'):
            with self.subTest(given=given):
                out = self.run_main(self.batch(folder='work', attach=given)).out
                self.assertIn(f"\nFile: {given} (from the batch's folder: {os.path.join(folder, given)}) (the file is {real})\n", out)
        out = self.run_main(self.batch(folder='work', attach='real/shot.png')).out
        self.assertIn(f"\nFile: real/shot.png (from the batch's folder: {real})\n", out)
        out = self.run_main(self.batch(folder='work', attach=real)).out
        self.assertIn(f'\nFile: {real}\n', out)

    def test_a_leading_tilde_is_the_home_folder_for_a_reply_and_for_a_batch(self):
        home = self.outside()
        os.environ['HOME'] = home
        real = self.save_in(home, 'pics/shot.png', ImageBytes.png()[0])
        self.ready()
        self.assertEqual(self.facts(self.attach('~/pics/shot.png').out)[0], f'File: ~/pics/shot.png (the file is {real})')
        self.refused('~/pics/missing.png', 'there is no such file')
        out = self.run_main(self.batch(attach='~/pics/shot.png')).out
        self.assertIn(f'\nFile: ~/pics/shot.png (the file is {real})\n', out)
        self.assertEqual(self.code_of(out), self.code_of(self.run_main(self.batch(attach=real)).out))
        missing = self.run_main(self.batch(attach='~/pics/missing.png'), '--post', '--code=' + '0' * 16)
        self.assertEqual(missing.code, 'Not posted:\n  a: ~/pics/missing.png: there is no such file')
        self.assertEqual(self.slack.made('files.getUploadURLExternal'), [])

    def test_the_dry_run_marks_what_is_posted_and_what_is_left(self):
        path = self.save('shot.png', ImageBytes.png()[0])
        batch = self.batch(attach=path)
        marks = {'nothing': ({}, 'to post'), 'top only': ({'ts': T1}, f'top posted at {T1}; to post: Details, image'),
                 'text only': ({'ts': T1, 'details_ts': T1}, f'posted, image to attach; top posted at {T1}'),
                 'shared': ({'ts': T1, 'details_ts': T1, 'file_share': 'done'}, 'already posted'),
                 'trying': ({'ts': T1, 'details_ts': T1, 'file_share': 'trying'}, 'posted, image not attached: drag it in by hand'),
                 'refused': ({'ts': T1, 'details_ts': T1, 'file_share': 'refused'}, 'posted, image not attached: drag it in by hand')}
        for why, (state, mark) in marks.items():
            with self.subTest(why=why):
                self.write_json('batch.result.json', {'a': state, 'b': {'ts': T1, 'details_ts': T1}})
                out = self.run_main(batch).out
                self.assertIn(f'--- a ({mark})\n', out)
                self.assertIn('--- b (already posted)\n', out)


class PostCodeTests(AttachTestCase):
    def dry(self, text='Fine text', data=None, name='shot.png'):
        self.ready()
        path = self.save(name, ImageBytes.png()[0] if data is None else data)
        self.note = self.write('note.txt', text)
        return self.code_of(self.attach(path).out), path

    def test_the_same_post_has_the_same_code_and_a_changed_one_has_another(self):
        code, path = self.dry()
        self.assertEqual(self.dry()[0], code)
        changed = ImageBytes.png(idat=chunk(b'IDAT', ImageBytes.IDAT_DATA[:-1] + b'\x99'))[0]
        self.assertNotEqual(self.dry(data=changed)[0], code)
        self.assertNotEqual(self.dry(text='Other text')[0], code)
        self.assertNotEqual(self.dry(name='shot.jpg', data=ImageBytes.jpeg())[0], code)

    def test_a_hidden_part_that_is_removed_does_not_change_the_code(self):
        plain = self.dry()[0]
        with_text = ImageBytes.png(extra=[chunk(b'tEXt', b'Comment\x00TOPSECRET')])[0]
        self.assertEqual(self.dry(data=with_text)[0], plain)

    def test_the_code_follows_the_batchs_text_route_and_image(self):
        def code(**extra):
            path = self.save('shot.png', ImageBytes.png()[0])
            batch = self.write_json('batch.json', {'tickets': [dict({'id': 'a', 'top': top(), 'details': 'x', 'attach': path}, **extra)]})
            return self.code_of(self.run_main(batch).out)
        base = code()
        self.assertEqual(code(), base)
        self.assertNotEqual(code(route='app#12'), base)
        self.assertNotEqual(code(details='y'), base)
        self.assertNotEqual(code(top=top('Other?')), base)
        self.assertNotEqual(code(id='b'), base)

    def test_the_post_code_covers_the_mention(self):
        self.slack.respond('auth.test', US)
        self.slack.respond('users.info', lambda user, **payload: {'ok': True, 'user': {'id': user, 'real_name': 'Ben Ours'}})
        self.slack.respond('conversations.history', {'ok': True, 'messages': []})
        path = self.save('shot.png', ImageBytes.png()[0])

        def batch(**extra):
            return self.write_json('batch.json', {'tickets': [dict({'id': 'a', 'top': top(), 'details': 'x', 'attach': path}, **extra)]})
        plain = self.code_of(self.run_main(batch()).out)
        mentioning = batch(to=[BEN])
        self.assertNotEqual(self.code_of(self.run_main(mentioning).out), plain)
        self.slack.calls.clear()
        result = self.run_main(mentioning, '--post', f'--code={plain}')
        self.assertEqual(result.code, WRONG_CODE)
        self.assertEqual((self.slack.calls, self.upload.sent), ([], []))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, 'batch.result.json')))

    def test_the_reply_code_covers_the_mention(self):
        self.slack.respond('conversations.history', {'ok': True, 'messages': []})
        plain, path = self.dry()
        mentioning = ('--reply', T1, self.note, f'--attach={path}', f'--to={BEN}')
        self.assertNotEqual(self.code_of(self.run_main(*mentioning).out), plain)
        self.slack.calls.clear()
        result = self.run_main(*mentioning, '--post', f'--code={plain}')
        self.assertEqual(result.code, WRONG_CODE)
        self.assertEqual((self.slack.calls, self.upload.sent), ([], []))

    def test_the_code_follows_what_the_result_file_records(self):
        path = self.save('shot.png', ImageBytes.png()[0])
        batch = self.write_json('batch.json', {'tickets': [{'id': 'a', 'top': top(), 'details': 'x', 'attach': path}]})

        def code(record):
            self.write_json('batch.result.json', {'a': record} if record is not None else {})
            return self.code_of(self.run_main(batch).out)
        records = {'nothing': None, 'a top': {'ts': T1}, 'another top': {'ts': T3}, 'both texts': {'ts': T1, 'details_ts': T2},
                   'trying': {'ts': T1, 'details_ts': T2, 'file_share': 'trying'},
                   'refused': {'ts': T1, 'details_ts': T2, 'file_share': 'refused'},
                   'done': {'ts': T1, 'details_ts': T2, 'file_share': 'done'}, 'null': {'ts': T1, 'details_ts': T2, 'file_share': None}}
        codes = {why: code(record) for why, record in records.items()}
        self.assertEqual(len(set(codes.values())), len(records), codes)
        self.assertEqual(code(records['both texts']), codes['both texts'])
        self.assertEqual(code({'ts': T1, 'details_ts': T3}), codes['both texts'])
        self.assertEqual(code({'ts': T1, 'channel': CHANNEL}), codes['a top'])

    def test_the_code_does_not_move_with_the_path_the_image_is_named_by(self):
        code = self.dry()[0]
        self.save('other/shot.png', ImageBytes.png()[0])
        self.ready()
        self.assertEqual(self.code_of(self.attach(os.path.join(self.tmp, 'other', 'shot.png')).out), code)

    def test_a_post_with_an_image_needs_its_code(self):
        _, path = self.dry()
        self.slack.calls.clear()
        result = self.attach(path, '--post')
        self.assertEqual(result.code, 'Not posted: this reply carries an image, so --post needs --code=<code>, the post code its dry run printed.')
        self.assertEqual(self.slack.calls, [])

    def test_a_code_that_is_not_the_posts_is_refused_and_the_right_one_is_never_printed(self):
        code, path = self.dry()
        self.slack.calls.clear()
        result = self.attach(path, '--post', '--code=' + '0' * 16)
        self.assertEqual(result.code, WRONG_CODE)
        self.assertNotIn(code, result.code + result.out)
        self.assertEqual(self.slack.calls, [])

    def test_a_batch_post_with_an_image_needs_its_code_and_a_wrong_one_posts_nothing(self):
        path = self.save('shot.png', ImageBytes.png()[0])
        batch = self.write_json('batch.json', {'tickets': [{'id': 'a', 'top': top(), 'details': 'x', 'attach': path}]})
        code = self.code_of(self.run_main(batch).out)
        missing = self.run_main(batch, '--post')
        self.assertEqual(missing.code, 'Not posted: this batch carries an image, so --post needs --code=<code>, the post code its dry run printed.')
        wrong = self.run_main(batch, '--post', '--code=' + '0' * 16)
        self.assertEqual(wrong.code, WRONG_CODE)
        self.assertNotIn(code, wrong.code)
        self.assertEqual(self.slack.calls, [])
        self.assertEqual(self.upload.sent, [])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, 'batch.result.json')))

    def test_a_code_on_a_post_without_an_image_is_refused(self):
        self.ready()
        text_only = self.run_main('--reply', T1, self.note, '--post', '--code=' + '0' * 16)
        self.assertEqual(text_only.code, 'Not posted: --code= is for a post that carries an image, and this one carries none.')
        batch = self.write_json('batch.json', {'tickets': [{'id': 'a', 'top': top(), 'details': 'x'}]})
        self.assertEqual(self.run_main(batch, '--post', '--code=' + '0' * 16).code,
                         'Not posted: --code= is for a post that carries an image, and this one carries none.')
        self.assertNotIn('chat.postMessage', self.slack.methods())
        self.assertEqual(self.slack.made('files.getUploadURLExternal'), [])


class FlagTests(AttachTestCase):
    def usage(self, *argv):
        result = self.run_main(*argv)
        self.assertEqual(result.code, self.tickets.__doc__, argv)
        self.assertEqual(result.out, '')
        self.assertEqual(self.slack.calls, [])

    def test_attach_is_for_a_reply_only_and_once(self):
        batch = self.write_json('batch.json', {'tickets': []})
        shot = self.save('shot.png', ImageBytes.png()[0])
        attach = f'--attach={shot}'
        for argv in (('--list', attach), ('--answers', attach), ('--talk', attach), ('--thread', T1, attach), ('--close', T1, attach),
                     ('--reopen', T1, attach), ('--check', attach), ('--setup', attach), ('--sources', attach), (batch, attach),
                     (batch, attach, '--post'), ('--reply', T1, self.note, attach, f'--attach={shot}x'),
                     ('--reply', T1, self.note, attach, '--json'), ('--reply', T1, self.note, attach, '--state=w'),
                     ('--reply', T1, self.note, '--close', T1, attach), ('--reply', T1, self.note, attach, '--reopen', T1),
                     ('--reply', T1, self.note, attach, '--list'), ('--reply', T1, self.note, attach, '--answers', '--json')):
            with self.subTest(argv=argv):
                self.usage(*argv)

    def test_code_is_for_a_post_that_carries_an_image_and_once(self):
        batch = self.write_json('batch.json', {'tickets': []})
        code = '--code=' + '0' * 16
        for argv in (('--reply', T1, self.note, code), (batch, code), ('--list', '--post', code), ('--answers', '--post', code),
                     ('--close', T1, '--post', code), ('--check', '--post', code), ('--setup', '--post', code),
                     (batch, '--post', code, '--code=' + '1' * 16), (batch, '--post', '--code=' + '0' * 15),
                     (batch, '--post', '--code=' + '0' * 17), (batch, '--post', '--code=' + 'G' * 16),
                     (batch, '--post', '--code=' + 'A' * 16), (batch, '--post', '--code='),
                     ('--reply', T1, self.note, '--post', '--json', code), ('--reply', T1, self.note, '--post', '--state=w', code),
                     ('--reply', T1, self.note, '--post', '--close', T1, code)):
            with self.subTest(argv=argv):
                self.usage(*argv)

    def test_the_flags_are_accepted_where_they_belong(self):
        self.ready()
        shot = self.save('shot.png', ImageBytes.png()[0])
        self.assertIsNone(self.run_main('--reply', T1, self.note, f'--attach={shot}').code)
        self.assertIsNone(self.run_main('--reply', T1, self.note, f'--attach={shot}', f'--channel={CHANNEL}').code)


if __name__ == '__main__':
    unittest.main()
