"""Integrity of the prebuilt macOS runtime payload, including configured headers.

A runtime built here records this machine's compiler and SDK and is checked
against them. One installed from a pinned release (pinned_runtime.py, with
runtime-release.json beside the manifest) is checked for its payload and
target, and for a compiler of the same release; the compiler and SDK it was
built with are the publisher's.
"""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import shutil
from typing import Any

import macos_sdk

VERSION: str = '23.1.7'
# The static archives the payload must carry beside the dylibs, for programs
# that link their C++ runtime statically (build_macos_runtimes.py).
STATIC_ARCHIVES: tuple[str, ...] = ('libc++.a', 'libc++abi.a', 'libunwind.a')
SOURCE_SHA256: str = 'dad1251bcc0b96000c6dc68097b571b7de9794cb77c30c0adbd35d297de6923c'


def payload_hashes(prefix: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    library: Path
    for library in sorted((prefix / 'lib').glob('*.dylib')):
        if not library.is_symlink():
            result['lib/' + library.name] = hashlib.sha256(library.read_bytes()).hexdigest()
    if len(result) != 3:
        raise RuntimeError('Expected exactly three LLVM runtime libraries')
    name: str
    for name in STATIC_ARCHIVES:
        archive: Path = prefix / 'lib' / name
        if not archive.is_file() or archive.is_symlink():
            raise RuntimeError('Static LLVM runtime archive is missing: lib/' + name)
        result['lib/' + name] = hashlib.sha256(archive.read_bytes()).hexdigest()
    link: Path
    for link in sorted((prefix / 'lib').glob('*.dylib')):
        if link.is_symlink():
            result['lib/' + link.name] = hashlib.sha256(str(link.readlink()).encode('utf-8')).hexdigest()
    headers: Path = prefix / 'include/c++/v1'
    if not (headers / '__config_site').is_file():
        raise RuntimeError('Configured libc++ headers are missing')
    digest: Any = hashlib.sha256()
    header: Path
    for header in sorted(headers.rglob('*')):
        if header.is_file():
            digest.update(header.relative_to(headers).as_posix().encode('utf-8'))
            digest.update(b'\0')
            digest.update(header.read_bytes())
            digest.update(b'\0')
    result['include/c++/v1'] = digest.hexdigest()
    return result


def description(prefix: Path) -> dict[str, object]:
    compiler: str | None = shutil.which('clang++')
    if compiler is None:
        raise RuntimeError('clang++ is missing')
    result: dict[str, object] = {
        'llvm_version': VERSION, 'source_sha256': SOURCE_SHA256,
        'architecture': 'arm64', 'deployment_target': '14.0',
        'payload_sha256': payload_hashes(prefix),
        # The SDK the runtime builds against (macos_sdk.py: macOS 15), not xcrun's newest.
        'sdk': macos_sdk.pinned_sdk_version(),
        'compiler_sha256': hashlib.sha256(Path(compiler).read_bytes()).hexdigest(),
        'compiler': subprocess.check_output(['clang++', '--version'], text=True)}
    return result


# Written beside the manifest by pinned_runtime.py install: the runtime came
# from the checksum-pinned release it names, built on another machine.
RELEASE_RECORD: str = 'runtime-release.json'
# The fields of a published runtime's manifest that describe what it is, not who built it.
RELEASED_FIELDS: dict[str, str] = {'llvm_version': VERSION, 'source_sha256': SOURCE_SHA256, 'architecture': 'arm64',
                                   'deployment_target': '14.0'}


def clang_release() -> str | None:
    """The release clang++ on PATH reports ("clang version 23.1.7"), or None."""
    if shutil.which('clang++') is None:
        return None
    text: str = subprocess.check_output(['clang++', '--version'], text=True)
    match: re.Match[str] | None = re.search(r'\bclang version (\d+\.\d+\.\d+)', text)
    return None if match is None else match.group(1)


def verify_released(prefix: Path, recorded: dict[str, object]) -> None:
    """A runtime from a pinned release: its payload as its manifest records it, the manifest's target this
    one, and a compiler of the same release here. The builder's compiler and SDK are its own, not checked."""
    field: str
    for field, expected in RELEASED_FIELDS.items():
        if recorded.get(field) != expected:
            raise RuntimeError('Published runtime ' + field + ' is ' + repr(recorded.get(field)) + ', not ' + expected)
    if recorded.get('payload_sha256') != payload_hashes(prefix):
        raise RuntimeError('Published runtime payload does not match its manifest; install it again '
                           '(harness/pinned_runtime.py install)')
    if clang_release() != VERSION:
        raise RuntimeError('clang++ here is release ' + str(clang_release()) + ', not ' + VERSION)


def verify(prefix: Path) -> None:
    recorded: object = json.loads((prefix / 'runtime-manifest.json').read_text(encoding='utf-8'))
    if (prefix / RELEASE_RECORD).is_file() and isinstance(recorded, dict):
        verify_released(prefix, recorded)
        print('LLVM runtime payload (published release) and compiler release verified')
        return
    current: dict[str, object] = description(prefix)
    if recorded != current:
        raise RuntimeError('Runtime integrity/compiler/SDK mismatch; restore the matching cache or rebuild runtimes')
    print('LLVM runtime payload, compiler and SDK verified')


if __name__ == '__main__':
    verify(Path(sys.argv[1]))
