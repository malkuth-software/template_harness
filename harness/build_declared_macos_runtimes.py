#!/usr/bin/env python3
"""Build the macOS 14 arm64 LLVM runtimes on a Linux host from STXlib's generated declarations.

Owner ruling, 2026-12-23: what ships for macOS (the SDK, the caches applications inherit, the
runtime release) is built on the Linux build host, and a Mac runs it. This is that runtime:
STXlib's tools/macos_runtimes/build_runtimes.sh (libc++, libc++abi, libunwind and compiler-rt's
builtins, static, and the asan, ubsan and tsan dylibs) against STXlib's declarations in
src/hosted/macos/api, through STXlib's cmake/macos-from-linux.cmake, linked by the gf1 ld64.lld
for linux-x64 (pinned_lld.py --host linux-x64; there is no fallback to a stock linker). No Apple
header, stub, module data or library is read.

  build_declared_macos_runtimes.py --stxlib DIR --prefix DIR --work DIR [--llvm-bin DIR]
                                   [--key TEXT] [--jobs N]

--stxlib is an STXlib checkout (its commit is recorded as the runtime's stand-in for an SDK);
--llvm-bin a directory with the pinned clang's programs and the gf1 ld64.lld (default: one made
in --work from clang on PATH and pinned_lld.py); --key is recorded in the stamp for a caller's
cache. The prefix gets the payload, the LLVM notices under share/licenses/llvm-runtimes,
macos_runtime_manifest.DECLARED_STAMP and runtime-manifest.json; runtime-release.yml packs it
with pinned_runtime.py pack. Standard library only; Python 3.11 or later.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import urllib.request

import macos_runtime_manifest
from macos_runtime_manifest import DECLARED_ARCHIVES, DECLARED_SANITIZERS, DECLARED_STAMP, SOURCE_SHA256, VERSION

HERE: Path = Path(__file__).resolve().parent
ARCH: str = 'arm64'
LLD_HOST: str = 'linux-x64'
PROGRAMS: tuple[str, ...] = ('clang', 'clang++', 'llvm-ar', 'llvm-ranlib', 'llvm-nm', 'llvm-objdump', 'llvm-objcopy',
                             'llvm-strip', 'llvm-cxxfilt')
NOTICES: tuple[str, ...] = ('libcxx', 'libcxxabi', 'libunwind', 'compiler-rt')
SOURCE_URL: str = ('https://github.com/llvm/llvm-project/releases/download/llvmorg-' + VERSION
                   + '/llvm-project-' + VERSION + '.src.tar.xz')


def run(arguments: list[str], environment: dict[str, str] | None = None) -> None:
    print('+ ' + ' '.join(arguments), flush=True)
    subprocess.run(arguments, check=True, env=environment)


def file_sha256(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def gf1_lld() -> Path:
    """The pinned gf1 ld64.lld for this host; pinned_lld.py fails while it is unpublished."""
    output: str = subprocess.run([sys.executable, '-B', str(HERE / 'pinned_lld.py'), 'path', '--host', LLD_HOST],
                                 check=True, capture_output=True, text=True).stdout.strip()
    program: Path = Path(output)
    version: str = subprocess.run([str(program), '--version'], check=True, capture_output=True, text=True).stdout
    if 'gf1 LLD ' + VERSION not in version:
        raise SystemExit(f'{program} reports {version.strip()!r}, not the gf1 ld64.lld')
    return program


def program_directory(destination: Path) -> Path:
    """The pinned clang's programs and the gf1 ld64.lld, which the toolchain file searches first."""
    clang: str | None = shutil.which('clang')
    if clang is None:
        raise SystemExit('no clang on PATH (the pinned LLVM ' + VERSION + ': linux_llvm.py install)')
    llvm: Path = Path(clang).resolve().parent
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True)
    name: str
    for name in PROGRAMS:
        if not (llvm / name).exists():
            raise SystemExit(f'no {name} in {llvm}')
        (destination / name).symlink_to(llvm / name)
    (destination / 'ld64.lld').symlink_to(gf1_lld())
    return destination


def llvm_source(work: Path) -> Path:
    """The whole LLVM source tree, downloaded and checked against its SHA-256 once."""
    source: Path = work / ('llvm-project-' + VERSION + '.src')
    if (source / 'runtimes/CMakeLists.txt').is_file():
        return source
    archive: Path = work / (source.name + '.tar.xz')
    if not archive.is_file():
        print('downloading ' + SOURCE_URL, flush=True)
        partial: Path = archive.with_suffix('.partial')
        with urllib.request.urlopen(SOURCE_URL, timeout=600) as response, partial.open('wb') as output:
            shutil.copyfileobj(response, output, 1 << 20)
        partial.replace(archive)
    if file_sha256(archive) != SOURCE_SHA256:
        archive.unlink()
        raise SystemExit('LLVM source SHA-256 mismatch')
    with tarfile.open(archive, 'r:xz') as tar:
        tar.extractall(work, filter='data')
    archive.unlink()
    return source


def main() -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--stxlib', type=Path, required=True)
    parser.add_argument('--prefix', type=Path, required=True)
    parser.add_argument('--work', type=Path, required=True)
    parser.add_argument('--llvm-bin', type=Path, default=None)
    parser.add_argument('--key', default='')
    parser.add_argument('--jobs', type=int, default=4)
    arguments: argparse.Namespace = parser.parse_args()
    stxlib: Path = arguments.stxlib.resolve()
    prefix: Path = arguments.prefix.resolve()
    work: Path = arguments.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    commit: str = subprocess.run(['git', '-C', str(stxlib), 'rev-parse', 'HEAD'], check=True, capture_output=True,
                                 text=True).stdout.strip()
    programs: Path = arguments.llvm_bin.resolve() if arguments.llvm_bin else program_directory(work / 'bin')
    source: Path = llvm_source(work)
    if prefix.exists():
        shutil.rmtree(prefix)
    environment: dict[str, str] = dict(os.environ, LLVM_SRC=str(source), STXMAC_ARCH=ARCH,
                                       STXMAC_LLVM_BIN=str(programs), BUILD_DIR=str(work / 'runtimes-tree'),
                                       PREFIX=str(prefix), JOBS=str(arguments.jobs))
    run(['sh', str(stxlib / 'tools/macos_runtimes/build_runtimes.sh')], environment)
    required: list[Path] = [prefix / 'lib' / name for name in DECLARED_ARCHIVES]
    required += [prefix / 'lib/darwin' / name for name in DECLARED_SANITIZERS]
    missing: list[str] = [str(path.relative_to(prefix)) for path in required if not path.is_file()]
    if missing:
        raise SystemExit('the runtimes lack ' + ', '.join(missing))
    licences: Path = prefix / 'share/licenses/llvm-runtimes'
    licences.mkdir(parents=True, exist_ok=True)
    part: str
    for part in NOTICES:
        shutil.copy2(source / part / 'LICENSE.TXT', licences / (part + '-LICENSE.TXT'))
    (prefix / DECLARED_STAMP).write_text(json.dumps({'key': arguments.key, 'stxlib': commit, 'arch': ARCH},
                                                    indent=1, sort_keys=True) + '\n', encoding='utf-8')
    macos_runtime_manifest.write(prefix)
    shutil.rmtree(work / 'runtimes-tree', ignore_errors=True)
    shutil.rmtree(source, ignore_errors=True)


if __name__ == '__main__':
    main()
