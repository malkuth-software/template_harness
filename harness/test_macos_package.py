#!/usr/bin/env python3
"""Tests of macos_package.py on small made-up files. No compiler, Mac or Apple tool takes part.

    python3 -B harness/test_macos_package.py
"""
from __future__ import annotations

from collections.abc import Callable
import os
from pathlib import Path
import plistlib
import shutil
import stat
import struct
import subprocess
import tempfile
import unittest
import zipfile
import zlib

import macos_package
from macos_package import PackageError

ARM64: int = 0x0100000C
IDENTIFIER: str = 'org.example.sample'


def segment(name: bytes, address: int, size: int, start: int, length: int, sections: bytes = b'') -> bytes:
    return macos_package.SEGMENT.pack(macos_package.LC_SEGMENT_64, macos_package.SEGMENT.size + len(sections), name,
                                      address, size, start, length, 5, 5, len(sections) // 80, 0) + sections


def program(code: bytes = b'\x1f\x20\x03\xd5' * 1500, machine: int = ARM64, kind: int = 2, room: int = 512) -> bytes:
    """An unsigned Mach-O file: one page of header and code, then __LINKEDIT. `room` is left after the commands."""
    base: int = 0x100000000
    commands: int = 2 * macos_package.SEGMENT.size + 80 + 24
    start: int = macos_package.HEADER_SIZE + commands + room
    text: int = macos_package.aligned(start + len(code), 0x4000)
    section: bytes = struct.pack('<16s16sQQ8I', b'__text', b'__TEXT', base + start, len(code), start, 2, 0, 0,
                                 0x80000400, 0, 0, 0)
    linkedit: bytes = b'names\0\0\0'
    header: bytes = struct.pack('<8I', 0xFEEDFACF, machine, 0, kind, 3, commands, 0x200085, 0)
    body: bytes = (header + segment(b'__TEXT', base, text, 0, text, section)
                   + segment(b'__LINKEDIT', base + text, 0x4000, text, len(linkedit))
                   + struct.pack('<6I', 0x32, 24, 1, 14 << 16, 15 << 16, 0))
    return body + bytes(room) + code + bytes(text - start - len(code)) + linkedit


def png(size: int, pixel: Callable[[int, int], bytes], color: int = 6) -> bytes:
    """A PNG that uses each row filter in turn."""
    channels: int = macos_package.PNG_CHANNELS[color]
    rows: list[bytes] = [b''.join(pixel(x, y)[:channels] for x in range(size)) for y in range(size)]
    raw: bytes = b''
    y: int
    row: bytes
    for y, row in enumerate(rows):
        above: bytes = rows[y - 1] if y else bytes(len(row))
        kind: int = y % 5
        raw += bytes([kind]) + bytes(
            (value - macos_package.predicted(kind, row[at - channels] if at >= channels else 0, above[at],
                                             above[at - channels] if at >= channels else 0)) & 0xFF
            for at, value in enumerate(row))

    def chunk(name: bytes, data: bytes) -> bytes:
        return struct.pack('>I', len(data)) + name + data + struct.pack('>I', zlib.crc32(name + data))

    return (macos_package.PNG_MAGIC + chunk(b'IHDR', struct.pack('>IIBBBBB', size, size, 8, color, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b''))


def unpacked(data: bytes, size: int) -> list[bytes]:
    """The planes of an icon's compressed ARGB element."""
    result: list[bytes] = []
    plane: bytearray = bytearray()
    at: int = 0
    while at < len(data):
        value: int = data[at]
        if value < 128:
            plane += data[at + 1:at + 2 + value]
            at += 2 + value
        else:
            plane += data[at + 1:at + 2] * (value - 125)
            at += 2
        if len(plane) == size * size:
            result.append(bytes(plane))
            plane.clear()
    return result


class Scratch(unittest.TestCase):
    def setUp(self) -> None:
        folder: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root: Path = Path(folder.name).resolve()

    def bundle(self, name: str = 'Sample.app') -> Path:
        """An application with one of everything the packagers ship."""
        app: Path = self.root / name
        files: dict[str, bytes] = {
            'Info.plist': plistlib.dumps({'CFBundleIdentifier': IDENTIFIER, 'CFBundleExecutable': 'sample'}),
            'PkgInfo': b'APPL????', 'MacOS/sample': program(), 'MacOS/sample-cli': program(b'\x00\x11' * 900),
            'Frameworks/libextra.dylib': program(kind=6), 'Resources/data.txt': b'data',
            'Resources/fonts/one.ttf': b'font', 'Resources/en.lproj/text.strings': b'words'}
        path: str
        data: bytes
        for path, data in files.items():
            (app / 'Contents' / path).parent.mkdir(parents=True, exist_ok=True)
            (app / 'Contents' / path).write_bytes(data)
            (app / 'Contents' / path).chmod(0o755 if data[:4] == macos_package.MACH_O_64 else 0o664)
        (app / 'Contents/Resources/alias.txt').symlink_to('data.txt')
        return app


class SignatureTests(Scratch):
    def signed(self, data: bytes) -> Path:
        path: Path = self.root / 'program'
        path.write_bytes(data)
        path.chmod(0o755)
        macos_package.sign_file(path, 'program')
        return path

    def test_a_signature_is_added_replaced_and_read_back(self) -> None:
        for machine in (ARM64, 0x01000007):
            with self.subTest(machine=machine):
                path: Path = self.signed(program(machine=machine))
                first: bytes = path.read_bytes()
                self.assertEqual(macos_package.read_signature(path).identifier, 'program')
                self.assertEqual(path.stat().st_mode & 0o777, 0o755)
                macos_package.sign_file(path, 'program')
                self.assertEqual(path.read_bytes(), first)
                macos_package.sign_file(path, 'a.longer.identifier.than.before')
                self.assertEqual(macos_package.read_signature(path).identifier, 'a.longer.identifier.than.before')

    def test_a_change_of_any_byte_the_signature_covers_is_found(self) -> None:
        path: Path = self.signed(program())
        data: bytes = path.read_bytes()
        limit: int = macos_package.read_image(data, 'program').signature[0]
        at: int
        for at in (*range(40, limit, 977), limit - 1):
            changed: bytearray = bytearray(data)
            changed[at] ^= 1
            path.write_bytes(changed)
            with self.subTest(at=at), self.assertRaises((PackageError, struct.error)):
                macos_package.read_signature(path)

    def test_what_cannot_be_signed_is_refused(self) -> None:
        cases: dict[str, bytes] = {
            'no room': program(room=8), 'one architecture': b'\xca\xfe\xba\xbe' + bytes(60),
            'architecture this tool': program(machine=7), '__LINKEDIT': program() + b'more'}
        message: str
        data: bytes
        for message, data in cases.items():
            with self.subTest(message=message), self.assertRaisesRegex(PackageError, message):
                macos_package.signed_bytes(data, 'program', 'program')


class BundleTests(Scratch):
    def test_the_same_bundle_gives_the_same_bytes(self) -> None:
        trees: list[dict[str, bytes]] = []
        folder: str
        for folder in ('one', 'two'):
            app: Path = self.bundle(folder + '/Sample.app')
            macos_package.sign_bundle(app)
            macos_package.sign_bundle(app)
            macos_package.verify_bundle(app)
            trees.append({path.relative_to(app).as_posix(): path.read_bytes()
                          for path in app.rglob('*') if path.is_file()})
        self.assertEqual(trees[0], trees[1])

    def test_the_seal_lists_every_file_by_its_kind(self) -> None:
        app: Path = self.bundle()
        macos_package.sign_bundle(app)
        seal: dict[str, dict[str, object]] = plistlib.loads((app / 'Contents' / macos_package.SEAL).read_bytes())
        self.assertEqual(sorted(seal['files2']), [
            'Frameworks/libextra.dylib', 'MacOS/sample-cli', 'Resources/alias.txt', 'Resources/data.txt',
            'Resources/en.lproj/text.strings', 'Resources/fonts/one.ttf'])
        self.assertEqual(seal['files2']['Resources/alias.txt'], {'symlink': 'data.txt'})
        self.assertEqual(sorted(seal['files']), ['Resources/data.txt', 'Resources/en.lproj/text.strings',
                                                 'Resources/fonts/one.ttf'])

    def test_every_kind_of_change_is_found(self) -> None:
        def add(contents: Path) -> None:
            (contents / 'Resources/new.txt').write_text('new', encoding='utf-8')

        def relink(contents: Path) -> None:
            (contents / 'Resources/alias.txt').unlink()
            (contents / 'Resources/alias.txt').symlink_to('/etc/hosts')

        def append(name: str) -> Callable[[Path], None]:
            def change(contents: Path) -> None:
                with (contents / name).open('ab') as stream:
                    stream.write(b' ')
            return change

        def resign(contents: Path) -> None:
            (contents / 'MacOS/sample-cli').write_bytes(program(b'\x00\x12' * 900))
            macos_package.sign_file(contents / 'MacOS/sample-cli', 'sample-cli')

        changes: dict[str, tuple[Callable[[Path], None], str]] = {
            'a file changed': (append('Resources/data.txt'), 'data.txt was changed'),
            'a file added': (add, 'new.txt is not sealed'),
            'a file removed': (lambda contents: (contents / 'Resources/fonts/one.ttf').unlink(), 'one.ttf is missing'),
            'a link moved': (relink, 'alias.txt is not the link'),
            'the property list': (append('Info.plist'), 'Info.plist was changed'),
            'the seal': (append(macos_package.SEAL), 'CodeResources was changed'),
            'nested code signed again': (resign, 'sample-cli is not the code')}
        name: str
        change: Callable[[Path], None]
        message: str
        for name, (change, message) in changes.items():
            with self.subTest(name=name):
                app: Path = self.bundle(name + '/Sample.app')
                macos_package.sign_bundle(app)
                change(app / 'Contents')
                with self.assertRaisesRegex(PackageError, message):
                    macos_package.verify_bundle(app)

    def test_what_a_seal_cannot_cover_is_refused(self) -> None:
        places: dict[str, str] = {'MacOS/notes.txt': 'place for code', 'stray': 'place for code',
                                  '../beside.txt': 'beside Contents'}
        name: str
        message: str
        for name, message in places.items():
            with self.subTest(name=name):
                app: Path = self.bundle(name.replace('/', '-').strip('.') + '/Sample.app')
                (app / 'Contents' / name).resolve().write_text('text', encoding='utf-8')
                with self.assertRaisesRegex(PackageError, message):
                    macos_package.sign_bundle(app)


class IconTests(Scratch):
    def test_every_size_has_its_element_and_small_ones_their_pixels(self) -> None:
        iconset: Path = self.root / 'Sample.iconset'
        iconset.mkdir()
        pixel: Callable[[int, int], bytes] = lambda x, y: bytes(
            [x * 7 & 255, y * 5 & 255, 9, 255 if x > y else x * 3 & 255])
        name: str
        size: int
        for name, _, size, _ in macos_package.ICON_ELEMENTS:
            if size <= 128:
                (iconset / name).write_bytes(png(size, pixel))
        data: bytes = macos_package.icon_bytes(iconset)
        self.assertEqual(data, macos_package.icon_bytes(iconset))
        self.assertEqual((data[:4], struct.unpack_from('>I', data, 4)[0]), (b'icns', len(data)))
        elements: dict[bytes, bytes] = {}
        at: int = 8
        while at < len(data):
            length: int = struct.unpack_from('>I', data, at + 4)[0]
            elements[data[at:at + 4]] = data[at + 8:at + length]
            at += length
        self.assertEqual(list(elements), [b'ic04', b'ic11', b'ic05', b'ic12', b'ic07'])
        kind: bytes
        for kind, size in ((b'ic04', 16), (b'ic05', 32)):
            self.assertEqual(elements[kind][:4], b'ARGB')
            expected: list[bytes] = [bytes(pixel(x, y)[channel] for y in range(size) for x in range(size))
                                     for channel in (3, 0, 1, 2)]
            self.assertEqual(unpacked(elements[kind][4:], size), expected)
        self.assertEqual(elements[b'ic07'], (iconset / 'icon_128x128.png').read_bytes())

    def test_colour_types_without_alpha_are_opaque(self) -> None:
        color: int
        for color in (0, 2, 4):
            planes: list[bytes] = macos_package.png_pixels(png(16, lambda x, y: bytes([x, 200, 7, 0]), color), 'icon')
            self.assertEqual([len(plane) for plane in planes], [256] * 4)
            self.assertEqual(planes[0][0], 200 if color == 4 else 255)

    def test_a_wrong_size_and_a_stray_file_are_refused(self) -> None:
        iconset: Path = self.root / 'Sample.iconset'
        iconset.mkdir()
        (iconset / 'icon_16x16.png').write_bytes(png(17, lambda x, y: bytes(4)))
        with self.assertRaisesRegex(PackageError, '16 by 16'):
            macos_package.icon_bytes(iconset)
        (iconset / 'notes.txt').write_text('notes', encoding='utf-8')
        with self.assertRaisesRegex(PackageError, 'notes.txt'):
            macos_package.icon_bytes(iconset)


class ArchiveTests(Scratch):
    def test_modes_links_order_and_times_do_not_depend_on_the_host(self) -> None:
        archives: list[bytes] = []
        time: int
        for time in (1_000_000_000, 1_700_000_000):
            app: Path = self.bundle(str(time) + '/Sample.app')
            path: Path
            for path in app.rglob('*'):
                os.utime(path, (time, time), follow_symlinks=False)
            if time == 1_700_000_000:
                (app / 'Contents/Resources/data.txt').chmod(0o600)
            output: Path = self.root / f'{time}.zip'
            macos_package.write_zip(app, output)
            archives.append(output.read_bytes())
        self.assertEqual(archives[0], archives[1])
        archive: zipfile.ZipFile
        with zipfile.ZipFile(output) as archive:
            modes: dict[str, int] = {entry.filename: entry.external_attr >> 16 for entry in archive.infolist()}
            self.assertEqual(archive.read('Sample.app/Contents/Resources/alias.txt'), b'data.txt')
        self.assertEqual(modes['Sample.app/'], stat.S_IFDIR | 0o755)
        self.assertEqual(modes['Sample.app/Contents/MacOS/sample'], stat.S_IFREG | 0o755)
        self.assertEqual(modes['Sample.app/Contents/Resources/data.txt'], stat.S_IFREG | 0o644)
        self.assertTrue(stat.S_ISLNK(modes['Sample.app/Contents/Resources/alias.txt']))
        self.assertEqual(list(modes)[0], 'Sample.app/')


class CommandTests(Scratch):
    def folder(self) -> Path:
        llvm: Path = self.root / 'llvm bin'
        llvm.mkdir()
        name: str
        for name in macos_package.LLVM_COMMANDS.values():
            (llvm / name).write_text('', encoding='utf-8')
        return macos_package.command_folder(self.root / 'commands folder', llvm)

    def test_packagers_command_lines_work_from_the_folder(self) -> None:
        folder: Path = self.folder()
        app: Path = self.bundle()
        lines: list[list[str]] = [
            ['codesign', '--force', '--sign', '-', str(app / 'Contents/MacOS/sample-cli')],
            ['codesign', '--force', '--deep', '--sign', '-', str(app)],
            ['codesign', '--verify', '--deep', '--strict', str(app)],
            ['ditto', '-c', '-k', '--sequesterRsrc', '--keepParent', str(app), str(self.root / 'Sample.zip')]]
        line: list[str]
        for line in lines:
            subprocess.run([str(folder / line[0]), *line[1:]], check=True)
        self.assertTrue(zipfile.is_zipfile(self.root / 'Sample.zip'))
        listed: str = subprocess.run([str(folder / 'lipo'), '-archs', str(app / 'Contents/MacOS/sample')], check=True,
                                     capture_output=True, text=True).stdout
        self.assertEqual(listed.strip(), 'arm64')

    def test_an_argument_that_is_not_known_is_refused(self) -> None:
        folder: Path = self.folder()
        app: Path = self.bundle()
        line: list[str]
        for line in (['codesign', '--force', '--sign', 'Someone', str(app)], ['codesign', '--sign', '-', str(app)],
                     ['codesign', '--force', '--sign', '-', '--options', 'runtime', str(app)],
                     ['ditto', str(app), str(self.root / 'copy')], ['pkgbuild', '--root', str(app), 'x.pkg']):
            with self.subTest(line=line[:3]):
                self.assertNotEqual(subprocess.run([str(folder / line[0]), *line[1:]], capture_output=True,
                                                   check=False).returncode, 0)

    def test_a_missing_llvm_program_is_named(self) -> None:
        shutil.rmtree(self.folder().parent / 'llvm bin')
        with self.assertRaisesRegex(PackageError, 'llvm-objdump'):
            macos_package.command_folder(self.root / 'commands folder', self.root / 'llvm bin')


if __name__ == '__main__':
    unittest.main()
