#!/usr/bin/env python3
"""Emit a compiler/SDK identity; source identity is a separate cache dimension.

The identity covers the compiler and, on macOS and Linux, the linker: lld
from the compiler's own LLVM release (ld64.lld on macOS, ld.lld on Linux),
which a product's toolchain file names by path (GUI.Forms' cmake/llvm.cmake;
owner, 2026-11-29: lld on every platform). It is looked for where that file
looks: beside clang, also through clang's symbolic link (the pinned release
archive's ld.lld in /usr/lib/llvm-23/bin, Alpine's lld23 in /usr/lib/llvm23/bin), and
on macOS in Homebrew's lld@23 keg, which Homebrew keeps beside llvm@23 since
it split lld out (built from the same 23.1.7 source). A linker found must be
LLD 23.1.7; none found is recorded as such (linker=none), for products whose
toolchain does not pin lld yet. Windows' lld-link comes from the same pinned
LLVM archive as clang (windows_toolchain.json) and stays out of this identity.

On macOS the linker is not looked up: it is the patched ld64.lld
harness/toolchain.lock pins (docs/patched-linker.md), so the identity takes
the pin itself (tag and program_sha256, linker=23.1.7-pinned) and needs no
download; harness/cmake/llvm.cmake fetches and checks that very file.
"""
import hashlib
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
from typing import TextIO

sys.path.insert(0, str(Path(__file__).resolve().parent))
import macos_sdk  # noqa: E402
import pinned_lld  # noqa: E402

VERSION: str = '23.1.7'
# lld's program name for each host whose identity carries the linker.
LINKER_NAMES: dict[str, str] = {'Darwin': 'ld64.lld', 'Linux': 'ld.lld'}
# Homebrew's keg for lld of the pinned release, beside llvm@23's.
HOMEBREW_LLD_KEG: str = 'lld@23'


def linker_directories(compiler: Path, system: str) -> list[Path]:
    """Where lld of the compiler's release may sit, first first, without repeats."""
    resolved: Path = compiler.resolve()
    directories: list[Path] = [compiler.parent, resolved.parent]
    if system == 'Darwin':
        # <prefix>/opt/llvm@23/bin/clang -> <prefix>/opt/lld@23/bin, and
        # <prefix>/Cellar/llvm@23/<version>/bin/clang -> the same.
        if len(compiler.parents) > 2:
            directories.append(compiler.parents[2] / HOMEBREW_LLD_KEG / 'bin')
        if len(resolved.parents) > 4:
            directories.append(resolved.parents[4] / 'opt' / HOMEBREW_LLD_KEG / 'bin')
    unique: list[Path] = []
    directory: Path
    for directory in directories:
        if directory not in unique:
            unique.append(directory)
    return unique


def find_linker(compiler: Path, system: str) -> Path | None:
    """lld beside the compiler (linker_directories), or None; None too on a host without an entry in LINKER_NAMES."""
    name: str | None = LINKER_NAMES.get(system)
    if name is None:
        return None
    directory: Path
    for directory in linker_directories(compiler, system):
        candidate: Path = directory / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


def linker_version(text: str) -> str | None:
    """The release in lld's --version text after any vendor ("LLD 23.1.7 ...", "Homebrew LLD 23.1.7 ...",
    "gf1 LLD 23.1.7" for the pinned, patched ld64.lld), or None."""
    match: re.Match[str] | None = re.search(r'\bLLD (\d+\.\d+\.\d+)\b', text)
    return None if match is None else match.group(1)


def main() -> None:
    version: str = subprocess.check_output(['clang', '--version'], text=True)
    if re.search(r'clang version 23\.1\.7(?:\s|$)', version) is None:
        raise RuntimeError('Expected LLVM 23.1.7; got ' + version)
    compiler_path: str | None = shutil.which('clang')
    if compiler_path is None:
        raise RuntimeError('clang is missing')
    compiler_hash: str = hashlib.sha256(Path(compiler_path).read_bytes()).hexdigest()
    commands: list[list[str]] = [['clang', '--version'], ['ccache', '--version']]
    values: list[str] = [compiler_hash, os.environ.get('ImageVersion', ''), platform.machine()]
    command: list[str]
    for command in commands:
        values.append(subprocess.check_output(command, text=True))
    if platform.system() == 'Darwin':
        # The SDK the build uses (macos_sdk.py), as xcrun printed it, line end included.
        values.append(macos_sdk.pinned_sdk_version() + '\n')
    linker: Path | None = None if platform.system() == 'Darwin' else find_linker(Path(compiler_path), platform.system())
    linker_release: str = 'none'
    if platform.system() == 'Darwin':
        pin: pinned_lld.Pin = pinned_lld.load_pin(pinned_lld.LOCK)
        linker_release = pin.release + '-pinned'
        values.append(pin.repository + ' ' + pin.tag + ' ' + pin.program_sha256)
    elif linker is not None:
        linker_text: str = subprocess.check_output([str(linker), '--version'], text=True)
        found: str | None = linker_version(linker_text)
        if found != VERSION:
            raise RuntimeError('Expected LLD ' + VERSION + ' at ' + str(linker) + '; got ' + linker_text)
        linker_release = found
        values.append(hashlib.sha256(linker.read_bytes()).hexdigest())
        values.append(linker_text)
    text: str = '\n'.join(values)
    digest: str = hashlib.sha256(text.encode('utf-8')).hexdigest()
    environment_commands: list[list[str]] = [['cmake', '--version'], ['ninja', '--version']]
    if platform.system() == 'Darwin':
        environment_commands.append(['brew', 'list', '--versions'])
    elif platform.system() != 'Windows':
        environment_commands.append(['dpkg-query', '-W', '-f=${binary:Package}=${Version}\n'])
    for command in environment_commands:
        values.append(subprocess.check_output(command, text=True))
    if platform.system() == 'Windows':
        # The pinned tool archives (windows_toolchain.json): their digests, in place of a package listing.
        values.append(hashlib.sha256((Path(__file__).resolve().parent / 'windows_toolchain.json').read_bytes()).hexdigest())
    environment: str = hashlib.sha256('\n'.join(values).encode('utf-8')).hexdigest()
    destination: Path = Path(os.environ['GITHUB_OUTPUT'])
    stream: TextIO
    with destination.open('a', encoding='utf-8') as stream:
        stream.write('identity=' + digest + '\n')
        stream.write('version=' + VERSION + '\n')
        stream.write('linker=' + linker_release + '\n')
        stream.write('environment=' + environment + '\n')


if __name__ == '__main__':
    main()
