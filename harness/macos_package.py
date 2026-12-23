#!/usr/bin/env python3
"""What packages a macOS application needs, written without a Mac or an Apple tool.

    python3 -B harness/macos_package.py codesign --force --deep --sign - Example.app
    python3 -B harness/macos_package.py codesign --verify --deep --strict Example.app
    python3 -B harness/macos_package.py ditto -c -k --keepParent Example.app Example.zip
    python3 -B harness/macos_package.py iconutil -c icns Example.iconset -o Example.icns
    python3 -B harness/macos_package.py lipo -archs program

Each command takes the arguments our packagers give the Apple tool of that
name, and refuses any other. command_folder() makes a folder holding them all,
with LLVM's otool, install_name_tool and strip, for the front of PATH: a
packager calls the same names there as it calls on a Mac (tapeout_app.py).

The signature is ad hoc: a code directory of SHA-256 page hashes, an empty
requirement set and an empty certificate slot, as xnu's cs_blobs.h and Apple's
technical note TN3126 describe them. A bundle's main executable also holds the
hashes of Info.plist and of _CodeSignature/CodeResources, which lists the hash
of every other file, and the code hash of every nested program and library.

The same inputs give the same bytes: archives carry one fixed time, a fixed
order, and modes reduced to 0755 for what is executable and 0644 for the rest.
"""
from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import plistlib
import re
import shlex
import stat
import struct
import sys
from typing import Any
import zipfile
import zlib


class PackageError(RuntimeError):
    """An input this module cannot package or verify; the message says why."""


# --- the Mach-O file -----------------------------------------------------------------------

MACH_O_64: bytes = b'\xcf\xfa\xed\xfe'
MACH_O_OTHERS: tuple[bytes, ...] = (b'\xca\xfe\xba\xbe', b'\xca\xfe\xba\xbf', b'\xce\xfa\xed\xfe', b'\xfe\xed\xfa\xcf',
                                    b'\xfe\xed\xfa\xce')
HEADER_SIZE: int = 32
MH_EXECUTE: int = 2
LC_SEGMENT_64: int = 0x19
LC_CODE_SIGNATURE: int = 0x1D
SEGMENT: struct.Struct = struct.Struct('<II16sQQQQiiII')
SIGNATURE_COMMAND: struct.Struct = struct.Struct('<IIII')
# cputype: the name lipo prints and the size of a memory page, which __LINKEDIT's size is a multiple of.
MACHINES: dict[int, tuple[str, int]] = {0x0100000C: ('arm64', 0x4000), 0x01000007: ('x86_64', 0x1000)}


@dataclass(frozen=True)
class Image:
    """A 64-bit Mach-O file of one architecture, as far as signing reads it."""
    arch: str
    page: int
    executable: bool
    commands: int
    commands_size: int
    text: tuple[int, int]
    linkedit_at: int
    linkedit: tuple[int, int]
    signature_at: int
    signature: tuple[int, int]
    first_section: int


def is_mach_o(path: Path) -> bool:
    magic: bytes
    with path.open('rb') as stream:
        magic = stream.read(4)
    return magic == MACH_O_64 or magic in MACH_O_OTHERS


def read_image(data: bytes | bytearray, name: str) -> Image:
    if data[:4] != MACH_O_64:
        raise PackageError(f'{name} is not a 64-bit Mach-O file of one architecture')
    machine: int = struct.unpack_from('<I', data, 4)[0]
    if machine not in MACHINES:
        raise PackageError(f'{name} is for an architecture this tool does not sign ({machine:#x})')
    kind: int
    count: int
    size: int
    kind, count, size = struct.unpack_from('<III', data, 12)
    offset: int = HEADER_SIZE
    text: tuple[int, int] = (0, 0)
    linkedit_at: int = 0
    linkedit: tuple[int, int] = (0, 0)
    signature_at: int = 0
    signature: tuple[int, int] = (0, 0)
    first_section: int = len(data)
    index: int
    for index in range(count):
        command: int
        length: int
        command, length = struct.unpack_from('<II', data, offset)
        if length < 8 or offset + length > HEADER_SIZE + size:
            raise PackageError(f'{name} has a load command that runs past its header')
        if command == LC_SEGMENT_64:
            fields: tuple[Any, ...] = SEGMENT.unpack_from(data, offset)
            segment: bytes = fields[2].rstrip(b'\0')
            if segment == b'__TEXT':
                text = (fields[5], fields[6])
            elif segment == b'__LINKEDIT':
                linkedit_at, linkedit = offset, (fields[5], fields[6])
            section: int
            for section in range(fields[9]):
                start: int = struct.unpack_from('<I', data, offset + SEGMENT.size + section * 80 + 48)[0]
                if start:
                    first_section = min(first_section, start)
        elif command == LC_CODE_SIGNATURE:
            signature_at, signature = offset, struct.unpack_from('<II', data, offset + 8)
        offset += length
    if not linkedit_at or sum(linkedit) != len(data):
        raise PackageError(f'{name} does not end with its __LINKEDIT segment')
    if signature_at and sum(signature) != len(data):
        raise PackageError(f'{name} has a signature that is not its last part')
    arch: str
    page: int
    arch, page = MACHINES[machine]
    return Image(arch, page, kind == MH_EXECUTE, count, size, text, linkedit_at, linkedit, signature_at, signature,
                 first_section)


# --- the signature ----------------------------------------------------------------------------

SUPER_BLOB: int = 0xFADE0CC0
CODE_DIRECTORY: int = 0xFADE0C02
REQUIREMENTS: int = 0xFADE0C01
CERTIFICATES: int = 0xFADE0B01
SLOT_CODE_DIRECTORY: int = 0
SLOT_INFO: int = 1
SLOT_REQUIREMENTS: int = 2
SLOT_RESOURCES: int = 3
SLOT_CERTIFICATES: int = 0x10000
DIRECTORY_VERSION: int = 0x20400
# magic, length, version, flags, hash offset, identifier offset, special slots, code slots, code limit; hash size,
# hash type, platform, page size (a power of two); spare, scatter, team, spare; 64-bit code limit; the executable
# segment's start, size and flags.
DIRECTORY: struct.Struct = struct.Struct('>9I4B4IQ3Q')
AD_HOC: int = 0x2
SHA_256: int = 2
HASH_SIZE: int = 32
CODE_HASH_SIZE: int = 20
PAGE_BITS: int = 12
MAIN_BINARY: int = 1
EMPTY_REQUIREMENTS: bytes = struct.pack('>3I', REQUIREMENTS, 12, 0)
EMPTY_CERTIFICATES: bytes = struct.pack('>2I', CERTIFICATES, 8)


def aligned(value: int, unit: int) -> int:
    return (value + unit - 1) // unit * unit


def page_hashes(data: bytes | bytearray, limit: int, bits: int = PAGE_BITS) -> list[bytes]:
    view: memoryview = memoryview(data)[:limit]
    return [hashlib.sha256(view[start:start + (1 << bits)]).digest() for start in range(0, limit, 1 << bits)]


def code_directory(data: bytearray, image: Image, limit: int, identifier: str, special: list[bytes]) -> bytes:
    """`special` are the hashes of slots 1, 2, ... of what is signed beside the code; zeros for what is not there."""
    name: bytes = identifier.encode('utf-8') + b'\0'
    pages: list[bytes] = page_hashes(data, limit)
    hashes_at: int = DIRECTORY.size + len(name) + HASH_SIZE * len(special)
    length: int = hashes_at + HASH_SIZE * len(pages)
    header: bytes = DIRECTORY.pack(
        CODE_DIRECTORY, length, DIRECTORY_VERSION, AD_HOC, hashes_at, DIRECTORY.size, len(special), len(pages), limit,
        HASH_SIZE, SHA_256, 0, PAGE_BITS, 0, 0, 0, 0, 0, image.text[0], image.text[1],
        MAIN_BINARY if image.executable else 0)
    return header + name + b''.join(reversed(special)) + b''.join(pages)


def super_blob(directory: bytes) -> bytes:
    blobs: list[tuple[int, bytes]] = [(SLOT_CODE_DIRECTORY, directory), (SLOT_REQUIREMENTS, EMPTY_REQUIREMENTS),
                                      (SLOT_CERTIFICATES, EMPTY_CERTIFICATES)]
    offset: int = 12 + 8 * len(blobs)
    index: bytes = b''
    slot: int
    blob: bytes
    for slot, blob in blobs:
        index += struct.pack('>2I', slot, offset)
        offset += len(blob)
    return struct.pack('>3I', SUPER_BLOB, offset, len(blobs)) + index + b''.join(blob for slot, blob in blobs)


def signed_bytes(source: bytes, name: str, identifier: str, info: bytes = b'', resources: bytes = b'') -> bytes:
    """The file with its signature replaced, or added where the header has room for its load command."""
    data: bytearray = bytearray(source)
    image: Image = read_image(data, name)
    limit: int = aligned(image.signature[0] if image.signature_at else len(data), 16)
    del data[image.signature[0] if image.signature_at else len(data):]
    data.extend(bytes(limit - len(data)))
    command_at: int = image.signature_at
    if not command_at:
        command_at = HEADER_SIZE + image.commands_size
        if command_at + SIGNATURE_COMMAND.size > image.first_section or any(
                data[command_at:command_at + SIGNATURE_COMMAND.size]):
            raise PackageError(f'{name} has no room in its header for a signature; link it with -headerpad')
        struct.pack_into('<II', data, 16, image.commands + 1, image.commands_size + SIGNATURE_COMMAND.size)
    special: list[bytes] = [hashlib.sha256(info).digest() if info else bytes(HASH_SIZE),
                            hashlib.sha256(EMPTY_REQUIREMENTS).digest()]
    if resources:
        special.append(hashlib.sha256(resources).digest())
    # The size does not depend on the hashes, and the header, which states it, is itself hashed.
    size: int = aligned(len(super_blob(code_directory(data, image, limit, identifier, special))), 16)
    SIGNATURE_COMMAND.pack_into(data, command_at, LC_CODE_SIGNATURE, SIGNATURE_COMMAND.size, limit, size)
    length: int = limit + size - image.linkedit[0]
    struct.pack_into('<Q', data, image.linkedit_at + 32, aligned(length, image.page))
    struct.pack_into('<Q', data, image.linkedit_at + 48, length)
    signature: bytes = super_blob(code_directory(data, image, limit, identifier, special))
    return bytes(data) + signature + bytes(size - len(signature))


@dataclass(frozen=True)
class Signature:
    """A signature that was read back and whose page hashes hold."""
    identifier: str
    code_hash: bytes
    special: dict[int, bytes]


def read_signature(path: Path) -> Signature:
    """The signature of a Mach-O file, after every page hash and the requirement set's were checked."""
    data: bytes = path.read_bytes()
    image: Image = read_image(data, str(path))
    if not image.signature_at:
        raise PackageError(f'{path} is not signed')
    blob: bytes = data[image.signature[0]:]
    magic: int
    length: int
    count: int
    magic, length, count = struct.unpack_from('>3I', blob)
    if magic != SUPER_BLOB or length > len(blob):
        raise PackageError(f'{path} has a signature that is not one')
    parts: dict[int, bytes] = {}
    index: int
    for index in range(count):
        slot: int
        offset: int
        slot, offset = struct.unpack_from('>2I', blob, 12 + 8 * index)
        size: int = struct.unpack_from('>I', blob, offset + 4)[0]
        if offset + size > length:
            raise PackageError(f'{path} has a signature part that runs past its end')
        parts[slot] = blob[offset:offset + size]
    directory: bytes = parts.get(SLOT_CODE_DIRECTORY, b'')
    if len(directory) < DIRECTORY.size:
        raise PackageError(f'{path} has no code directory')
    fields: tuple[int, ...] = DIRECTORY.unpack_from(directory)
    hashes_at: int = fields[4]
    specials: int = fields[6]
    limit: int = fields[8]
    if fields[0] != CODE_DIRECTORY or fields[9:11] != (HASH_SIZE, SHA_256) or not PAGE_BITS <= fields[12] <= 14:
        raise PackageError(f'{path} has a code directory this tool does not read')
    if limit != image.signature[0]:
        raise PackageError(f'{path} has code its signature does not cover')
    stored: list[bytes] = [directory[hashes_at + HASH_SIZE * slot:hashes_at + HASH_SIZE * (slot + 1)]
                           for slot in range(-specials, fields[7])]
    if stored[specials:] != page_hashes(data, limit, fields[12]):
        raise PackageError(f'{path} was changed after it was signed')
    special: dict[int, bytes] = {slot: stored[specials - slot] for slot in range(1, specials + 1)
                                 if any(stored[specials - slot])}
    if special.get(SLOT_REQUIREMENTS) != hashlib.sha256(parts.get(SLOT_REQUIREMENTS, b'')).digest():
        raise PackageError(f'{path} has a requirement set its code directory does not match')
    identifier: str = directory[fields[5]:directory.index(b'\0', fields[5])].decode('utf-8')
    return Signature(identifier, hashlib.sha256(directory).digest()[:CODE_HASH_SIZE], special)


def replace_file(path: Path, data: bytes) -> None:
    """A new file in the old one's place, with its mode: a program that runs keeps the pages it was started from."""
    mode: int = stat.S_IMODE(path.stat().st_mode)
    new: Path = path.with_name(path.name + '.signed')
    new.write_bytes(data)
    new.chmod(mode)
    os.replace(new, path)


def sign_file(path: Path, identifier: str, info: bytes = b'', resources: bytes = b'') -> None:
    replace_file(path, signed_bytes(path.read_bytes(), str(path), identifier, info, resources))


# --- the bundle's seal ------------------------------------------------------------------------------

SEAL: str = '_CodeSignature/CodeResources'
UNSEALED: re.Pattern[str] = re.compile(r'^(_CodeSignature|CodeResources|_MASReceipt)(/|$)')
# What codesign writes into every bundle: which files the older list (`files`, SHA-1) and the current one (`files2`,
# SHA-256) hold, and how. The rule of the greatest weight that matches a path decides.
RULES: dict[str, Any] = {
    '^Resources/': True,
    '^Resources/.*\\.lproj/': {'optional': True, 'weight': 1000.0},
    '^Resources/.*\\.lproj/locversion.plist$': {'omit': True, 'weight': 1100.0},
    '^Resources/Base\\.lproj/': {'weight': 1010.0},
    '^version.plist$': True,
}
RULES2: dict[str, Any] = {
    '.*\\.dSYM($|/)': {'weight': 11.0},
    '^(.*/)?\\.DS_Store$': {'omit': True, 'weight': 2000.0},
    '^(Frameworks|SharedFrameworks|PlugIns|Plug-ins|XPCServices|Helpers|MacOS|Library/(Automator|Spotlight|LoginItems))/':
        {'nested': True, 'weight': 10.0},
    '^.*': True,
    '^Info\\.plist$': {'omit': True, 'weight': 20.0},
    '^PkgInfo$': {'omit': True, 'weight': 20.0},
    '^Resources/': {'weight': 20.0},
    '^Resources/.*\\.lproj/': {'optional': True, 'weight': 1000.0},
    '^Resources/.*\\.lproj/locversion.plist$': {'omit': True, 'weight': 1100.0},
    '^Resources/Base\\.lproj/': {'weight': 1010.0},
    '^[^/]+$': {'nested': True, 'weight': 10.0},
    '^embedded\\.provisionprofile$': {'weight': 20.0},
    '^version\\.plist$': {'weight': 20.0},
}


def rule_of(rules: dict[str, Any], name: str) -> dict[str, Any] | None:
    """The settings of the rule that decides a path, or None when no rule matches it."""
    result: dict[str, Any] | None = None
    pattern: str
    value: Any
    for pattern, value in rules.items():
        settings: dict[str, Any] = value if isinstance(value, dict) else {}
        if re.search(pattern, name) and (result is None or settings.get('weight', 1.0) > result.get('weight', 1.0)):
            result = settings
    return result


@dataclass(frozen=True)
class Bundle:
    root: Path
    contents: Path
    info: bytes
    identifier: str
    executable: Path


def read_bundle(root: Path) -> Bundle:
    contents: Path = root / 'Contents'
    plist: Path = contents / 'Info.plist'
    if not plist.is_file():
        raise PackageError(f'{root} is not an application bundle: it has no Contents/Info.plist')
    others: list[str] = [path.name for path in root.iterdir() if path.name != 'Contents']
    if others:
        raise PackageError(f'{root} holds something beside Contents, which no signature covers: '
                           + ', '.join(sorted(others)))
    info: bytes = plist.read_bytes()
    values: dict[str, Any] = plistlib.loads(info)
    identifier: str = values.get('CFBundleIdentifier', '')
    executable: Path = contents / 'MacOS' / values.get('CFBundleExecutable', '')
    if not identifier or not executable.is_file():
        raise PackageError(f'{root} names no CFBundleIdentifier, or a CFBundleExecutable it does not hold')
    return Bundle(root, contents, info, identifier, executable)


def sealed_files(bundle: Bundle) -> list[tuple[str, Path]]:
    """Every file and symbolic link below Contents but the main executable and the seal, by name."""
    result: list[tuple[str, Path]] = []
    path: Path
    for path in bundle.contents.rglob('*'):
        name: str = path.relative_to(bundle.contents).as_posix()
        if UNSEALED.match(name) or path == bundle.executable or (path.is_dir() and not path.is_symlink()):
            continue
        result.append((name, path))
    return sorted(result)


def nested_code(bundle: Bundle) -> list[Path]:
    """The programs and libraries the bundle holds beside its main executable."""
    result: list[Path] = []
    name: str
    path: Path
    for name, path in sealed_files(bundle):
        rule: dict[str, Any] | None = rule_of(RULES2, name)
        if rule is None or not rule.get('nested') or path.is_symlink():
            continue
        if any(part.endswith(('.app', '.framework', '.bundle', '.xpc', '.appex')) for part in name.split('/')[:-1]):
            raise PackageError(f'{path} is in a bundle inside the bundle, which this tool does not sign')
        if not is_mach_o(path):
            raise PackageError(f'{path} is in a place for code and is none; put it in Contents/Resources')
        result.append(path)
    return result


def seal_entry(path: Path, rule: dict[str, Any]) -> dict[str, Any]:
    if path.is_symlink():
        return {'symlink': os.readlink(path)}
    if rule.get('nested'):
        code: Signature = read_signature(path)
        return {'cdhash': code.code_hash, 'requirement': f'cdhash H"{code.code_hash.hex()}"'}
    result: dict[str, Any] = {'hash2': hashlib.sha256(path.read_bytes()).digest()}
    if rule.get('optional'):
        result['optional'] = True
    return result


def code_resources(bundle: Bundle) -> bytes:
    """The text of _CodeSignature/CodeResources. Nested code is signed before this is called."""
    files: dict[str, Any] = {}
    files2: dict[str, Any] = {}
    name: str
    path: Path
    for name, path in sealed_files(bundle):
        rule: dict[str, Any] | None = rule_of(RULES, name)
        if rule is not None and not rule.get('omit') and not path.is_symlink():
            digest: bytes = hashlib.sha1(path.read_bytes(), usedforsecurity=False).digest()
            files[name] = {'hash': digest, 'optional': True} if rule.get('optional') else digest
        rule = rule_of(RULES2, name)
        if rule is not None and not rule.get('omit'):
            files2[name] = seal_entry(path, rule)
    return plistlib.dumps({'files': files, 'files2': files2, 'rules': RULES, 'rules2': RULES2}, sort_keys=True)


def sign_bundle(root: Path) -> None:
    bundle: Bundle = read_bundle(root)
    path: Path
    for path in nested_code(bundle):
        sign_file(path, path.name)
    resources: bytes = code_resources(bundle)
    seal: Path = bundle.contents / SEAL
    seal.parent.mkdir(exist_ok=True)
    seal.write_bytes(resources)
    sign_file(bundle.executable, bundle.identifier, bundle.info, resources)


def seal_problem(path: Path, entry: Any) -> str:
    """Why a file is not what its entry in `files2` says, or ''."""
    if not isinstance(entry, dict):
        return 'has an entry this tool does not read'
    if 'symlink' in entry:
        return '' if path.is_symlink() and os.readlink(path) == entry['symlink'] else 'is not the link that was sealed'
    if path.is_symlink() or not path.is_file():
        return '' if entry.get('optional') and not path.is_symlink() else 'is missing'
    if 'cdhash' in entry:
        code: Signature = read_signature(path)
        same: bool = (code.code_hash == entry['cdhash']
                      and entry.get('requirement') == f'cdhash H"{code.code_hash.hex()}"')
        return '' if same else 'is not the code that was sealed'
    return '' if hashlib.sha256(path.read_bytes()).digest() == entry.get('hash2') else 'was changed after it was sealed'


def verify_bundle(root: Path) -> None:
    """Check every hash of a signed bundle, from the seal it carries; PackageError names what does not hold."""
    bundle: Bundle = read_bundle(root)
    signature: Signature = read_signature(bundle.executable)
    seal: Path = bundle.contents / SEAL
    if not seal.is_file():
        raise PackageError(f'{root} has no {SEAL}')
    text: bytes = seal.read_bytes()
    problems: list[str] = []
    if signature.identifier != bundle.identifier:
        problems.append(f'the signature names {signature.identifier}, Info.plist {bundle.identifier}')
    if signature.special.get(SLOT_INFO) != hashlib.sha256(bundle.info).digest():
        problems.append('Info.plist was changed after it was signed')
    if signature.special.get(SLOT_RESOURCES) != hashlib.sha256(text).digest():
        problems.append(f'{SEAL} was changed after it was signed')
    values: dict[str, Any] = plistlib.loads(text)
    entries: dict[str, Any] = values['files2']
    name: str
    path: Path
    for name in sorted(entries):
        problem: str = seal_problem(bundle.contents / name, entries[name])
        if problem:
            problems.append(f'{name} {problem}')
    for name, path in sealed_files(bundle):
        rule: dict[str, Any] | None = rule_of(values['rules2'], name)
        if name not in entries and not (rule is not None and rule.get('omit')):
            problems.append(f'{name} is not sealed')
    entry: Any
    for name, entry in sorted(values['files'].items()):
        path = bundle.contents / name
        digest: Any = entry['hash'] if isinstance(entry, dict) else entry
        if path.is_file() and hashlib.sha1(path.read_bytes(), usedforsecurity=False).digest() != digest:
            problems.append(f'{name} does not match the older list')
    if problems:
        raise PackageError(f'{root}: ' + '; '.join(problems))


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


# --- the archive ------------------------------------------------------------------------------------------

ARCHIVE_TIME: tuple[int, int, int, int, int, int] = (1980, 1, 1, 0, 0, 0)
UNIX: int = 3
FOLDER_ATTRIBUTE: int = 0x10


def archived_mode(path: Path) -> int:
    """The type and mode an archive states: a link and what is executable 0755, any other file 0644."""
    mode: int = path.lstat().st_mode
    if stat.S_ISLNK(mode):
        return stat.S_IFLNK | 0o755
    if stat.S_ISDIR(mode):
        return stat.S_IFDIR | 0o755
    if not stat.S_ISREG(mode):
        raise PackageError(f'{path} is neither a file, a folder nor a symbolic link')
    return stat.S_IFREG | (0o755 if mode & 0o111 else 0o644)


def tree_of(root: Path) -> list[Path]:
    """The folder and everything in it, each folder before what it holds."""
    return [root, *sorted(root.rglob('*'), key=lambda path: path.relative_to(root).parts)]


def write_zip(root: Path, output: Path) -> None:
    """The folder `root`, by its own name, in a zip archive with modes and symbolic links."""
    archive: zipfile.ZipFile
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        path: Path
        for path in tree_of(root):
            mode: int = archived_mode(path)
            name: str = path.relative_to(root.parent).as_posix() + ('/' if stat.S_ISDIR(mode) else '')
            entry: zipfile.ZipInfo = zipfile.ZipInfo(name, ARCHIVE_TIME)
            entry.create_system = UNIX
            entry.external_attr = mode << 16 | (FOLDER_ATTRIBUTE if stat.S_ISDIR(mode) else 0)
            entry.compress_type = zipfile.ZIP_DEFLATED if stat.S_ISREG(mode) else zipfile.ZIP_STORED
            data: bytes = b''
            if stat.S_ISLNK(mode):
                data = os.readlink(path).encode('utf-8')
            elif stat.S_ISREG(mode):
                data = path.read_bytes()
            archive.writestr(entry, data)


# --- the commands ---------------------------------------------------------------------------------------------

def codesign(arguments: list[str]) -> None:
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
    path: Path = options.path
    if options.verify:
        if path.is_dir():
            verify_bundle(path)
        else:
            read_signature(path)
        return
    if options.sign != '-' or not options.force:
        parser.error('only an ad hoc signature that replaces what is there is written: --force --sign -')
    if path.is_dir():
        sign_bundle(path)
    else:
        sign_file(path, path.name)


def ditto(arguments: list[str]) -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(prog='ditto', allow_abbrev=False)
    parser.add_argument('-c', action='store_true', required=True, dest='create')
    parser.add_argument('-k', action='store_true', required=True, dest='zip')
    parser.add_argument('--keepParent', action='store_true', required=True)
    parser.add_argument('--sequesterRsrc', action='store_true', help='nothing here has a resource fork to keep')
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    options: argparse.Namespace = parser.parse_args(arguments)
    write_zip(options.source, options.output)


def iconutil(arguments: list[str]) -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(prog='iconutil', allow_abbrev=False)
    parser.add_argument('-c', choices=('icns',), required=True, dest='convert')
    parser.add_argument('-o', type=Path, required=True, dest='output')
    parser.add_argument('iconset', type=Path)
    options: argparse.Namespace = parser.parse_args(arguments)
    options.output.write_bytes(icon_bytes(options.iconset))


def lipo(arguments: list[str]) -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(prog='lipo', allow_abbrev=False)
    parser.add_argument('-archs', type=Path, required=True, dest='path')
    path: Path = parser.parse_args(arguments).path
    print(read_image(path.read_bytes(), str(path)).arch)


def pkgbuild(arguments: list[str]) -> None:
    raise PackageError('no installer package can be written yet: the format of its bill of materials is not published')


COMMANDS: dict[str, Callable[[list[str]], None]] = {
    'codesign': codesign, 'ditto': ditto, 'iconutil': iconutil, 'lipo': lipo, 'pkgbuild': pkgbuild}
# LLVM's programs that answer to an Apple tool's name.
LLVM_COMMANDS: dict[str, str] = {'otool': 'llvm-objdump', 'install_name_tool': 'llvm-objcopy', 'strip': 'llvm-strip'}


def command_folder(folder: Path, llvm_bin: Path) -> Path:
    """Fill a folder for the front of PATH with every command here, under the name a packager calls."""
    folder.mkdir(parents=True, exist_ok=True)
    name: str
    program: str
    for name, program in LLVM_COMMANDS.items():
        if not (llvm_bin / program).is_file():
            raise PackageError(f'{llvm_bin} has no {program}')
        (folder / name).unlink(missing_ok=True)
        (folder / name).symlink_to(llvm_bin / program)
    for name in COMMANDS:
        script: Path = folder / name
        script.write_text('#!/bin/sh\nexec ' + shlex.join([sys.executable, '-B', str(Path(__file__).resolve()), name])
                          + ' "$@"\n', encoding='utf-8')
        script.chmod(0o755)
    return folder


def main(arguments: list[str]) -> int:
    if not arguments or arguments[0] not in COMMANDS:
        print('macos_package: the first argument is one of ' + ', '.join(sorted(COMMANDS)), file=sys.stderr)
        return 2
    try:
        COMMANDS[arguments[0]](arguments[1:])
    except (PackageError, OSError) as error:
        print(f'{arguments[0]}: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
