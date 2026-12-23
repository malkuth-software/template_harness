#!/usr/bin/env python3
"""Tests of macos_package.py and macos_worker.py on small made-up files. No compiler, Mac or Apple tool takes part.

    python3 -B harness/test_macos_package.py
"""
from __future__ import annotations

from collections.abc import Callable
import json
import os
from pathlib import Path
import plistlib
import shutil
import struct
import subprocess
import tarfile
import tempfile
from typing import Any
import unittest
import zlib

import macos_package
from macos_package import PackageError
import macos_worker
from macos_worker import WorkerError

ARM64: int = 0x0100000C
IDENTIFIER: str = 'org.example.sample'


def program(code: bytes = b'\x1f\x20\x03\xd5' * 1500, machine: int = ARM64) -> bytes:
    """A made-up Mach-O file as a linker leaves it: a header, code, and __LINKEDIT with a signature at its end."""
    page: int = 0x4000
    signature: bytes = b'linker signature'
    commands: bytes = b''
    name: bytes
    start: int
    length: int
    for name, start, length in ((b'__TEXT', 0, page), (b'__LINKEDIT', page, 16 + len(signature))):
        commands += struct.pack('<II16sQQQQiiII', macos_worker.LC_SEGMENT_64, 72, name, 0x100000000 + start, page, start,
                                length, 5, 5, 0, 0)
    commands += struct.pack('<IIII', macos_worker.LC_CODE_SIGNATURE, 16, page + 16, len(signature))
    header: bytes = struct.pack('<8I', 0xFEEDFACF, machine, 0, 2, 3, len(commands), 0, 0)
    return (header + commands + code).ljust(page, b'\0') + b'names'.ljust(16, b'\0') + signature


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
            'Frameworks/libextra.dylib': program(b'\x00\x22' * 700), 'Resources/data.txt': b'data',
            'Resources/fonts/one.ttf': b'font', 'Resources/en.lproj/text.strings': b'words'}
        path: str
        data: bytes
        for path, data in files.items():
            (app / 'Contents' / path).parent.mkdir(parents=True, exist_ok=True)
            (app / 'Contents' / path).write_bytes(data)
            (app / 'Contents' / path).chmod(0o755 if data[:4] == macos_worker.MACH_O_64 else 0o664)
        (app / 'Contents/Resources/alias.txt').symlink_to('data.txt')
        return app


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


def fake_signature(path: Path, size: int = 64) -> None:
    """Replace a made-up program's signature as codesign does: other bytes, and the sizes that go with them."""
    data: bytearray = bytearray(path.read_bytes())
    at: int = data.index(struct.pack('<II', macos_worker.LC_CODE_SIGNATURE, 16))
    start: int = struct.unpack_from('<I', data, at + 8)[0]
    del data[start:]
    data += os.urandom(size)
    struct.pack_into('<I', data, at + 12, size)
    linkedit: int = data.index(b'__LINKEDIT') - 8
    begin: int = struct.unpack_from('<Q', data, linkedit + 40)[0]
    struct.pack_into('<Q', data, linkedit + 48, len(data) - begin)
    path.write_bytes(data)


class Mac:
    """Stand-ins for Apple's tools on the worker: they write what those would, in a form of their own."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.breaks: str = ''

    def __call__(self, command: list[str]) -> str:
        self.calls.append(command)
        name: str = command[0]
        if name == 'codesign' and '--sign' in command:
            path: Path = Path(command[-1])
            if path.is_dir():
                if self.breaks:
                    (path / 'Contents' / self.breaks).write_text('changed', encoding='utf-8')
                (path / macos_worker.SEAL).mkdir(exist_ok=True)
                (path / macos_worker.SEAL / 'CodeResources').write_text('seal', encoding='utf-8')
                path = path / 'Contents/MacOS/sample'
            fake_signature(path)
        elif name == 'ditto' and '-x' in command:
            # As ditto does, every mode comes back as it was stored, whatever the umask.
            with tarfile.open(command[-2]) as archive:
                archive.extractall(command[-1], filter='fully_trusted')
        elif name == 'ditto':
            with tarfile.open(command[-1], 'w') as archive:
                archive.add(command[-2], Path(command[-2]).name)
        elif name == 'pkgbuild' and '--analyze' in command:
            root: Path = Path(command[command.index('--root') + 1])
            Path(command[-1]).write_bytes(plistlib.dumps([
                {'RootRelativeBundlePath': path.name, 'BundleIsRelocatable': True, 'BundleOverwriteAction': 'upgrade'}
                for path in root.iterdir()]))
        elif name == 'pkgbuild':
            Path(command[-1]).write_bytes(Path(command[command.index('--component-plist') + 1]).read_bytes())
        return ''


class HandOverTests(Scratch):
    """From a packager's own calls, through the archive, to the calls the worker makes."""

    def commands(self) -> Path:
        llvm: Path = self.root / 'llvm bin'
        llvm.mkdir(exist_ok=True)
        name: str
        for name in macos_package.LLVM_COMMANDS.values():
            (llvm / name).write_text('', encoding='utf-8')
        return macos_package.command_folder(self.root / 'commands folder', llvm)

    def call(self, folder: Path, *line: str) -> int:
        return subprocess.run([str(folder / line[0]), *line[1:]], check=False, capture_output=True).returncode

    def packaged(self, change: Callable[[Path], None] | None = None) -> tuple[Path, list[int]]:
        """What a packager with a zip and an installer does; the folder of its calls and their exit statuses."""
        folder: Path = self.commands()
        app: Path = self.bundle()
        root: Path = self.root / 'installer root'
        components: Path = self.root / 'components.plist'
        statuses: list[int] = [
            self.call(folder, 'codesign', '--force', '--sign', '-', str(app / 'Contents/MacOS/sample-cli')),
            self.call(folder, 'codesign', '--force', '--deep', '--sign', '-', str(app)),
            self.call(folder, 'codesign', '--verify', '--deep', '--strict', str(app)),
            self.call(folder, 'ditto', '-c', '-k', '--sequesterRsrc', '--keepParent', str(app),
                      str(self.root / 'sample-1.0.zip'))]
        if change is not None:
            change(app)
        shutil.copytree(app, root / app.name, symlinks=True)
        statuses.append(self.call(folder, 'pkgbuild', '--analyze', '--root', str(root), str(components)))
        records: list[dict[str, Any]] = plistlib.loads(components.read_bytes())
        records[0]['BundleIsRelocatable'] = False
        components.write_bytes(plistlib.dumps(records))
        statuses.append(self.call(folder, 'pkgbuild', '--root', str(root), '--component-plist', str(components),
                                  '--install-location', '/Applications', '--identifier', IDENTIFIER, '--version', '1.0',
                                  '--compression', 'latest', '--min-os-version', '14.0',
                                  str(self.root / 'sample-1.0.pkg')))
        return folder / macos_package.STATE_FOLDER, statuses

    def handed(self) -> Path:
        folder: Path
        statuses: list[int]
        folder, statuses = self.packaged()
        self.assertEqual(statuses, [0] * 6)
        output: Path = self.root / 'output'
        output.mkdir(exist_ok=True)
        archives: list[Path] = macos_package.hand_over(folder, output)
        self.assertEqual([path.name for path in archives], ['sample-1.0.macos-input.tar.gz'])
        return archives[0]

    def assemble(self, archive: Path, mac: Mac, digest: str = '') -> Path:
        output: Path = self.root / 'made'
        shutil.rmtree(output, ignore_errors=True)
        (output / 'work').mkdir(parents=True)
        macos_worker.assemble(archive, digest or macos_worker.file_sha256(archive), output, output / 'work', False, mac)
        return output

    def test_the_worker_makes_the_packagers_calls_and_no_other(self) -> None:
        mac: Mac = Mac()
        output: Path = self.assemble(self.handed(), mac)
        app: str = str(output / 'work/app/Sample.app')
        self.assertEqual([call for call in mac.calls if call[0] == 'codesign'][:3], [
            ['codesign', '--force', '--sign', '-', app + '/Contents/MacOS/sample-cli'],
            ['codesign', '--force', '--deep', '--sign', '-', app], ['codesign', '--verify', '--deep', '--strict', app]])
        self.assertEqual(mac.calls[-1], [
            'pkgbuild', '--root', str(output / 'work/app'), '--component-plist', str(output / 'work/components.plist'),
            '--install-location', '/Applications', '--identifier', IDENTIFIER, '--version', '1.0', '--compression',
            'latest', '--min-os-version', '14.0', str(output / 'sample-1.0.pkg')])
        self.assertEqual(plistlib.loads((output / 'sample-1.0.pkg').read_bytes()), [
            {'RootRelativeBundlePath': 'Sample.app', 'BundleIsRelocatable': False, 'BundleOverwriteAction': 'upgrade'}])
        record: dict[str, Any] = json.loads((output / 'sample-1.0.macos.json').read_text(encoding='utf-8'))
        self.assertEqual(sorted(record['packages']), ['sample-1.0.pkg', 'sample-1.0.zip'])
        self.assertEqual(sorted(path.name for path in output.iterdir()), [
            'sample-1.0.macos.json', 'sample-1.0.pkg', 'sample-1.0.pkg.sha256', 'sample-1.0.zip',
            'sample-1.0.zip.sha256', 'work'])

    def test_a_signature_may_change_and_nothing_else(self) -> None:
        archive: Path = self.handed()
        name: str
        for name in ('Resources/data.txt', 'Resources/new.txt', 'Info.plist'):
            mac: Mac = Mac()
            mac.breaks = name
            with self.subTest(name=name), self.assertRaisesRegex(WorkerError, 'signing changed more'):
                self.assemble(archive, mac)

    def test_code_is_compared_without_its_signature(self) -> None:
        path: Path = self.root / 'program'
        path.write_bytes(program())
        before: tuple[str, str] = macos_worker.read_code(path)
        self.assertEqual(before[0], 'arm64')
        fake_signature(path, 5000)
        self.assertEqual(macos_worker.read_code(path), before)
        data: bytes = path.read_bytes()
        at: int
        for at in (0x10, 700, 4096):
            path.write_bytes(data[:at] + bytes([data[at] ^ 1]) + data[at + 1:])
            with self.subTest(at=at):
                try:
                    self.assertNotEqual(macos_worker.read_code(path), before)
                except WorkerError:
                    pass

    def test_an_archive_that_is_not_the_one_sent_is_refused(self) -> None:
        archive: Path = self.handed()
        digest: str = macos_worker.file_sha256(archive)
        with self.assertRaisesRegex(WorkerError, 'has the SHA-256'):
            self.assemble(archive, Mac(), '0' * 64)
        app: Path = self.root / 'commands folder' / macos_package.STATE_FOLDER / 'app/Sample.app'
        description: dict[str, Any] = macos_worker.read_description(archive)
        (app / 'Contents/Resources/data.txt').write_text('other', encoding='utf-8')
        macos_package.write_archive(app, description, archive)
        self.assertNotEqual(macos_worker.file_sha256(archive), digest)
        with self.assertRaisesRegex(WorkerError, 'data.txt differs'):
            self.assemble(archive, Mac())

    def test_a_description_that_reaches_outside_is_refused(self) -> None:
        good: dict[str, Any] = macos_worker.read_description(self.handed())
        changes: list[dict[str, Any]] = [
            {'app': '../Other.app'}, {'zip': {'name': '../x.zip', 'options': []}}, {'package': {'name': 'x.zip'}},
            {'sign': [{'path': '/bin/ls', 'options': ['--sign', '-']}]}, {'sign': [{'path': '../x', 'options': []}]},
            {'sign': [{'path': '.', 'options': ['--sign', 'Someone']}]}, {'schema': 2}]
        change: dict[str, Any]
        for change in changes:
            with self.subTest(change=change), self.assertRaises(WorkerError):
                macos_worker.check_description({**good, **change})

    def test_the_same_application_gives_the_same_archive(self) -> None:
        first: bytes = self.handed().read_bytes()
        shutil.rmtree(self.root)
        self.root.mkdir()
        self.assertEqual(self.handed().read_bytes(), first)

    def test_both_packages_hold_one_application(self) -> None:
        statuses: list[int] = self.packaged(
            lambda app: (app / 'Contents/Resources/data.txt').write_text('later', encoding='utf-8') and None)[1]
        self.assertEqual(statuses, [0, 0, 0, 0, 0, 1])

    def test_an_argument_the_worker_would_not_repeat_is_refused(self) -> None:
        folder: Path = self.commands()
        app: Path = self.bundle()
        line: list[str]
        for line in (['codesign', '--force', '--sign', 'Someone', str(app)],
                     ['codesign', '--force', '--sign', '-', '--options', 'runtime', str(app)],
                     ['ditto', str(app), str(self.root / 'copy')],
                     ['ditto', '-c', '-k', '--keepParent', str(app), str(self.root / 'unsigned.zip')],
                     ['pkgbuild', '--root', str(app.parent), '--scripts', 'x', 'x.pkg']):
            with self.subTest(line=line[:4]):
                self.assertNotEqual(self.call(folder, *line), 0)

    def test_lipo_names_the_architecture_and_a_missing_llvm_program_is_named(self) -> None:
        folder: Path = self.commands()
        listed: str = subprocess.run([str(folder / 'lipo'), '-archs', str(self.bundle() / 'Contents/MacOS/sample')],
                                     check=True, capture_output=True, text=True).stdout
        self.assertEqual(listed.strip(), 'arm64')
        shutil.rmtree(self.root / 'llvm bin')
        with self.assertRaisesRegex(PackageError, 'llvm-objdump'):
            macos_package.command_folder(self.root / 'commands folder', self.root / 'llvm bin')


if __name__ == '__main__':
    unittest.main()
