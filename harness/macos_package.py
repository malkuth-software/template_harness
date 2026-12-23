#!/usr/bin/env python3
"""The part of packaging a macOS application that a host without Apple's tools does.

Everything Apple's checks look at on a user's Mac is made by Apple's tools: a
GitHub worker signs the application with codesign and wraps it with ditto and
pkgbuild (macos_worker.py). It is built, complete but for that, on the
building host. An application's packager stays the one description of its
packages. It calls the same tools there as on a Mac, by name, and the
commands of this file answer:

- codesign, ditto and pkgbuild write down what the packager asks for and keep
  the application as it is at that moment. hand_over() then writes, for each
  application, one archive holding it, a manifest of its files and those calls;
- iconutil writes the .icns file of an iconset, and lipo -archs reads a file;
- otool, install_name_tool and strip are LLVM's.

command_folder() makes a folder holding them all for the front of PATH
(tapeout_app.py). Each takes the arguments the packagers use, and refuses any
other. A program keeps the ad hoc signature its linker gave it. The same
inputs give the same archive: one fixed time, a fixed order, and the modes
0755 for what is executable and 0644 for the rest.
"""
from __future__ import annotations

import argparse
from collections.abc import Callable
import gzip
import io
import json
import os
from pathlib import Path
import plistlib
import shlex
import shutil
import struct
import sys
import tarfile
from typing import Any
import zlib

import macos_worker

STATE_FILE: str = 'calls.json'
# The mark of a build that is only tried out, in its folder; tapeout_app.py writes it, and every packager and
# macos_release.py refuse a folder that has it.
TRIAL_NAME: str = 'TRIAL'
STATE_FOLDER: str = 'handover'


class PackageError(RuntimeError):
    """An input this module cannot package; the message says why."""


# --- the icon ----------------------------------------------------------------------------------------

PNG_MAGIC: bytes = b'\x89PNG\r\n\x1a\n'
PNG_CHANNELS: dict[int, int] = {0: 1, 2: 3, 4: 2, 6: 4}
# The iconset's file names: the element iconutil writes for each, its size in pixels, and whether the element holds
# compressed ARGB planes (the two smallest) or the PNG as it is.
ICON_ELEMENTS: tuple[tuple[str, bytes, int, bool], ...] = (
    ('icon_16x16.png', b'ic04', 16, True), ('icon_16x16@2x.png', b'ic11', 32, False),
    ('icon_32x32.png', b'ic05', 32, True), ('icon_32x32@2x.png', b'ic12', 64, False),
    ('icon_128x128.png', b'ic07', 128, False), ('icon_128x128@2x.png', b'ic13', 256, False),
    ('icon_256x256.png', b'ic08', 256, False), ('icon_256x256@2x.png', b'ic14', 512, False),
    ('icon_512x512.png', b'ic09', 512, False), ('icon_512x512@2x.png', b'ic10', 1024, False))


def png_size(data: bytes, name: str) -> tuple[int, int]:
    if data[:8] != PNG_MAGIC or data[12:16] != b'IHDR':
        raise PackageError(f'{name} is not a PNG file')
    result: tuple[int, int] = struct.unpack_from('>II', data, 16)
    return result


def predicted(kind: int, left: int, above: int, corner: int) -> int:
    """A PNG filter's prediction of one byte (PNG specification, section 9)."""
    if kind == 4:
        estimate: int = left + above - corner
        distances: tuple[int, int, int] = (abs(estimate - left), abs(estimate - above), abs(estimate - corner))
        return (left, above, corner)[distances.index(min(distances))]
    return (0, left, above, (left + above) // 2)[kind]


def png_pixels(data: bytes, name: str) -> list[bytes]:
    """The alpha, red, green and blue planes of an 8-bit PNG without a palette."""
    width: int
    height: int
    width, height = png_size(data, name)
    depth: int
    color: int
    interlace: int
    depth, color, _, _, interlace = struct.unpack_from('>5B', data, 24)
    if depth != 8 or color not in PNG_CHANNELS or interlace:
        raise PackageError(f'{name} is not an 8-bit PNG of grey or colour without interlacing; save it as RGBA')
    packed: bytes = b''
    offset: int = 8
    while offset < len(data):
        size: int = struct.unpack_from('>I', data, offset)[0]
        if data[offset + 4:offset + 8] == b'IDAT':
            packed += data[offset + 8:offset + 8 + size]
        offset += 12 + size
    raw: bytes = zlib.decompress(packed)
    channels: int = PNG_CHANNELS[color]
    stride: int = width * channels
    if len(raw) != (stride + 1) * height:
        raise PackageError(f'{name} has {len(raw)} bytes of pixels, not {(stride + 1) * height}')
    pixels: bytearray = bytearray()
    above: bytes = bytes(stride)
    row: int
    for row in range(height):
        start: int = row * (stride + 1)
        kind: int = raw[start]
        if kind > 4:
            raise PackageError(f'{name} has a row filter {kind}')
        line: bytearray = bytearray(raw[start + 1:start + 1 + stride])
        at: int
        for at in range(stride):
            inside: bool = at >= channels
            line[at] = (line[at] + predicted(kind, line[at - channels] if inside else 0, above[at],
                                             above[at - channels] if inside else 0)) & 0xFF
        above = bytes(line)
        pixels += line
    planes: list[bytes] = [bytes(pixels[channel::channels]) for channel in range(channels)]
    alpha: bytes = planes.pop() if channels in (2, 4) else b'\xff' * (width * height)
    return [alpha, *(planes if len(planes) == 3 else planes * 3)]


def run_lengths(plane: bytes) -> bytes:
    """An icon's compression of one plane: a byte below 128 says that many and one more bytes follow as they are, and
    one from 128 up that the next byte repeats, 125 times fewer than it says."""
    result: bytearray = bytearray()
    literal: bytearray = bytearray()
    at: int = 0
    while at < len(plane):
        length: int = 1
        while length < 130 and at + length < len(plane) and plane[at + length] == plane[at]:
            length += 1
        if length >= 3:
            if literal:
                result += bytes([len(literal) - 1]) + literal
                literal.clear()
            result += bytes([length + 125, plane[at]])
            at += length
            continue
        literal.append(plane[at])
        at += 1
        if len(literal) == 128:
            result += bytes([127]) + literal
            literal.clear()
    if literal:
        result += bytes([len(literal) - 1]) + literal
    return bytes(result)


def icon_bytes(iconset: Path) -> bytes:
    """The .icns file of an iconset folder."""
    known: set[str] = {element[0] for element in ICON_ELEMENTS}
    others: list[str] = sorted(path.name for path in iconset.iterdir() if path.name not in known)
    if others:
        raise PackageError(f'{iconset} holds something that is no icon size: ' + ', '.join(others))
    body: bytes = b''
    name: str
    kind: bytes
    size: int
    planes: bool
    for name, kind, size, planes in ICON_ELEMENTS:
        path: Path = iconset / name
        if not path.is_file():
            continue
        data: bytes = path.read_bytes()
        if png_size(data, str(path)) != (size, size):
            raise PackageError(f'{path} is not {size} by {size} pixels')
        if planes:
            data = b'ARGB' + b''.join(run_lengths(plane) for plane in png_pixels(data, str(path)))
        body += kind + struct.pack('>I', len(data) + 8) + data
    if not body:
        raise PackageError(f'{iconset} has no icon')
    return b'icns' + struct.pack('>I', len(body) + 8) + body


# --- what a packager asked for --------------------------------------------------------------------------

class Calls:
    """The calls of one packaging run, kept in a folder between the commands: per application the codesign, ditto and
    pkgbuild calls, and the application itself once it is wrapped."""

    def __init__(self, folder: Path) -> None:
        self.folder: Path = folder
        self.path: Path = folder / STATE_FILE
        self.apps: dict[str, dict[str, Any]] = {}
        if self.path.is_file():
            self.apps = json.loads(self.path.read_text(encoding='utf-8'))

    def app(self, name: str) -> dict[str, Any]:
        return self.apps.setdefault(name, {'sign': [], 'zip': None, 'package': None, 'files': None})

    def save(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.apps, indent=2, sort_keys=True), encoding='utf-8')

    def kept(self, name: str) -> Path:
        return self.folder / macos_worker.APPLICATIONS / name

    def add_signature(self, path: Path, options: list[str]) -> None:
        parts: tuple[str, ...] = path.absolute().parts
        places: list[int] = [index for index, part in enumerate(parts) if part.endswith('.app')]
        if not places or not path.exists():
            raise PackageError(f'{path} is in no application bundle')
        app: dict[str, Any] = self.app(parts[places[-1]])
        if app['files'] is not None:
            raise PackageError(f'{path} is signed after its application was wrapped')
        app['sign'].append({'path': '/'.join(parts[places[-1] + 1:]) or '.', 'options': options})

    def add_output(self, bundle: Path, kind: str, call: dict[str, Any]) -> None:
        """Keep the application for the worker, or prove that a second package holds the same one."""
        app: dict[str, Any] = self.app(bundle.name)
        if not app['sign']:
            raise PackageError(f'{bundle} is wrapped before the packager signs it')
        if app[kind] is not None:
            raise PackageError(f'{bundle.name} has two {kind} calls: {app[kind]["name"]} and {call["name"]}')
        files: dict[str, dict[str, Any]] = macos_worker.manifest_of(bundle)
        if app['files'] is None:
            shutil.copytree(bundle, self.kept(bundle.name), symlinks=True)
            app['files'] = files
        else:
            macos_worker.require_same(f'{call["name"]} would hold another {bundle.name}', app['files'], files)
        app[kind] = call


def write_archive(app: Path, description: dict[str, Any], output: Path) -> None:
    """The hand-over of one application: its description, then the application."""
    raw: Any
    with output.open('wb') as raw, gzip.GzipFile('', 'wb', 9, raw, 0) as packed, tarfile.open(
            fileobj=packed, mode='w', format=tarfile.PAX_FORMAT) as archive:
        text: bytes = (json.dumps(description, indent=2, sort_keys=True) + '\n').encode('utf-8')
        entry: tarfile.TarInfo = tarfile.TarInfo(macos_worker.DESCRIPTION)
        entry.mode, entry.size = 0o644, len(text)
        archive.addfile(entry, io.BytesIO(text))
        path: Path
        for path in [app, *sorted(app.rglob('*'), key=lambda path: path.relative_to(app).parts)]:
            entry = tarfile.TarInfo(f'{macos_worker.APPLICATIONS}/{path.relative_to(app.parent).as_posix()}')
            entry.mode = 0o755
            if path.is_symlink():
                entry.type, entry.linkname = tarfile.SYMTYPE, os.readlink(path)
                archive.addfile(entry)
            elif path.is_dir():
                entry.type = tarfile.DIRTYPE
                archive.addfile(entry)
            else:
                entry.mode, entry.size = macos_worker.handed_mode(path), path.stat().st_size
                stream: Any
                with path.open('rb') as stream:
                    archive.addfile(entry, stream)


def trial_text(folder: Path) -> str:
    """Why nothing under folder may be packaged or released: the text of its trial mark, or ''."""
    mark: Path = folder / TRIAL_NAME
    return mark.read_text(encoding='utf-8').strip() if mark.is_file() else ''


def hand_over(folder: Path, output: Path) -> list[Path]:
    """Write the archive of every application the packagers wrapped, named after its packages."""
    parent: Path
    for parent in folder.parents:
        if trial_text(parent):
            raise PackageError(trial_text(parent))
    calls: Calls = Calls(folder)
    result: list[Path] = []
    name: str
    app: dict[str, Any]
    for name, app in sorted(calls.apps.items()):
        if app['files'] is None:
            raise PackageError(f'{name} was signed and never wrapped')
        description: dict[str, Any] = {'schema': macos_worker.SCHEMA, 'app': name, **app}
        macos_worker.check_description(description)
        package: str = macos_worker.output_names(description)[-1]
        archive: Path = output / (package.rpartition('.')[0] + macos_worker.ARCHIVE_SUFFIX)
        if archive.exists():
            raise PackageError(f'two applications would be handed over as {archive.name}')
        write_archive(calls.kept(name), description, archive)
        result.append(archive)
    if not result:
        raise PackageError('the packagers wrapped no application')
    return result


# --- the commands ---------------------------------------------------------------------------------------------

def codesign(arguments: list[str], folder: Path) -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(prog='codesign', allow_abbrev=False)
    parser.add_argument('--sign')
    parser.add_argument('--force', action='store_true')
    parser.add_argument('--deep', action='store_true')
    parser.add_argument('--verify', action='store_true')
    parser.add_argument('--strict', action='store_true')
    parser.add_argument('path', type=Path)
    options: argparse.Namespace = parser.parse_args(arguments)
    if options.verify == (options.sign is not None):
        parser.error('give --verify, or --sign - for an ad hoc signature')
    if not options.verify and options.sign != '-':
        parser.error('only an ad hoc signature is asked of the worker: --sign -')
    calls: Calls = Calls(folder)
    calls.add_signature(options.path, arguments[:-1])
    calls.save()


def ditto(arguments: list[str], folder: Path) -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(prog='ditto', allow_abbrev=False)
    parser.add_argument('-c', action='store_true', required=True, dest='create')
    parser.add_argument('-k', action='store_true', required=True, dest='zip')
    parser.add_argument('--keepParent', action='store_true', required=True)
    parser.add_argument('--sequesterRsrc', action='store_true')
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    options: argparse.Namespace = parser.parse_args(arguments)
    calls: Calls = Calls(folder)
    calls.add_output(options.source, 'zip', {'name': options.output.name, 'options': arguments[:-2]})
    calls.save()


def bundles_in(root: Path) -> list[Path]:
    others: list[str] = [path.name for path in root.iterdir() if path.suffix != '.app']
    if others:
        raise PackageError(f'{root} holds something that is no application: ' + ', '.join(sorted(others)))
    return sorted(root.iterdir())


def pkgbuild(arguments: list[str], folder: Path) -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(prog='pkgbuild', allow_abbrev=False)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--analyze', action='store_true')
    parser.add_argument('--component-plist', type=Path)
    parser.add_argument('--install-location')
    parser.add_argument('--identifier')
    parser.add_argument('--version')
    parser.add_argument('--compression', choices=('latest', 'legacy'))
    parser.add_argument('--min-os-version')
    parser.add_argument('output', type=Path)
    options: argparse.Namespace = parser.parse_args(arguments)
    bundles: list[Path] = bundles_in(options.root)
    if options.analyze:
        # The names alone: the worker takes the rest of the template from its own pkgbuild.
        options.output.write_bytes(plistlib.dumps([{'RootRelativeBundlePath': bundle.name} for bundle in bundles]))
        return
    if len(bundles) != 1 or not (options.component_plist and options.install_location and options.identifier
                                 and options.version):
        parser.error('a package holds one application and states its component list, install location, identifier and '
                     'version')
    kept: list[str] = []
    name: str
    for name in ('install_location', 'identifier', 'version', 'compression', 'min_os_version'):
        value: str | None = getattr(options, name)
        if value is not None:
            kept += ['--' + name.replace('_', '-'), value]
    calls: Calls = Calls(folder)
    calls.add_output(bundles[0], 'package', {'name': options.output.name, 'options': kept, 'components':
                                             plistlib.loads(options.component_plist.read_bytes())})
    calls.save()


def iconutil(arguments: list[str], folder: Path) -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(prog='iconutil', allow_abbrev=False)
    parser.add_argument('-c', choices=('icns',), required=True, dest='convert')
    parser.add_argument('-o', type=Path, required=True, dest='output')
    parser.add_argument('iconset', type=Path)
    options: argparse.Namespace = parser.parse_args(arguments)
    options.output.write_bytes(icon_bytes(options.iconset))


def lipo(arguments: list[str], folder: Path) -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(prog='lipo', allow_abbrev=False)
    parser.add_argument('-archs', type=Path, required=True, dest='path')
    print(macos_worker.read_code(parser.parse_args(arguments).path)[0])


COMMANDS: dict[str, Callable[[list[str], Path], None]] = {
    'codesign': codesign, 'ditto': ditto, 'iconutil': iconutil, 'lipo': lipo, 'pkgbuild': pkgbuild}
# LLVM's programs that answer to an Apple tool's name.
LLVM_COMMANDS: dict[str, str] = {'otool': 'llvm-objdump', 'install_name_tool': 'llvm-objcopy', 'strip': 'llvm-strip'}


def command_folder(folder: Path, llvm_bin: Path) -> Path:
    """Fill a folder for the front of PATH with every command here, under the name a packager calls, and forget the
    calls of an earlier run."""
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    name: str
    program: str
    for name, program in LLVM_COMMANDS.items():
        if not (llvm_bin / program).is_file():
            raise PackageError(f'{llvm_bin} has no {program}')
        (folder / name).symlink_to(llvm_bin / program)
    for name in COMMANDS:
        script: Path = folder / name
        script.write_text('#!/bin/sh\nexec ' + shlex.join([sys.executable, '-B', str(Path(__file__).resolve()), name,
                                                           str(folder / STATE_FOLDER)]) + ' "$@"\n', encoding='utf-8')
        script.chmod(0o755)
    return folder


def main(arguments: list[str]) -> int:
    if len(arguments) < 2 or arguments[0] not in COMMANDS:
        print('macos_package: give one of ' + ', '.join(sorted(COMMANDS)) + ', the folder of the calls, and the '
              "tool's arguments", file=sys.stderr)
        return 2
    try:
        COMMANDS[arguments[0]](arguments[2:], Path(arguments[1]))
    except (PackageError, macos_worker.WorkerError, OSError) as error:
        print(f'{arguments[0]}: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
