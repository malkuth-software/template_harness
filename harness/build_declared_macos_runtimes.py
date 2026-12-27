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
                                   [--key TEXT] [--jobs N] [--sanitizer thread --runtimes DIR]

--sanitizer thread builds the ThreadSanitizer variant (runtime_recipe.py: libc++ and libc++abi
instrumented, so TSan sees libc++abi's static guards) from the plain declaration-built runtime at
--runtimes, which must come from the same STXlib commit: its libc++, libc++abi and libunwind are
built again here through STXlib's cmake/macos-from-linux.cmake with
runtime_recipe.DECLARED_VARIANT_OPTIONS and LLVM_USE_SANITIZER, and the plain runtime's builtins and
sanitizer dylibs are copied beside them. Give it its own --prefix, by convention
.build/sanitizer-runtimes/llvm-<version>-macos14-tsan (harness/macos_cross.py tsan).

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
import runtime_recipe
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


# The sanitizer dylib each variant's libc++ and libc++abi name (runtime_recipe.SANITIZERS).
SANITIZER_DYLIBS: dict[str, str] = {'thread': 'libclang_rt.tsan_osx_dynamic.dylib'}


def check_plain(plain: Path, commit: str) -> None:
    """plain is a complete declaration-built runtime of STXlib commit."""
    if not macos_runtime_manifest.declared(plain):
        raise SystemExit(f'--runtimes {plain} is not a declaration-built runtime ({DECLARED_STAMP})')
    built: str = macos_runtime_manifest.declared_sdk(plain)
    if built != macos_runtime_manifest.DECLARED_SDK_PREFIX + commit:
        raise SystemExit(f'--runtimes {plain} was built from {built}, not STXlib {commit}')
    parts: list[Path] = [plain / 'lib' / name for name in DECLARED_ARCHIVES]
    parts += [plain / 'lib/darwin' / name for name in DECLARED_SANITIZERS]
    missing: list[str] = [str(path.relative_to(plain)) for path in parts if not path.is_file()]
    if missing:
        raise SystemExit(f'--runtimes {plain} lacks ' + ', '.join(missing))


def variant_arguments(source: Path, build: Path, prefix: Path, stxlib: Path, compiler_rt: Path,
                      sanitizer: str) -> list[str]:
    """The variant's configure: STXlib's toolchain file, the recipe's options and the builtins to seed.

    On Apple, libc++ and libc++abi look for the sanitizer's dylib in the directory of the compiler-rt
    builtins library (libcxx/src and libcxxabi/src CMakeLists.txt), and LLVM's find_compiler_rt_library
    rewrites clang's libclang_rt.osx.a to a name that does not exist; seeding
    COMPILER_RT_LIBRARY_builtins_ (the target empty, as the recipe sets none) skips that lookup. The
    directory holds the plain runtime's builtins and dylib; it is the build's, not part of the recipe."""
    result: list[str] = ['cmake', '-S', str(source / 'runtimes'), '-B', str(build),
                         '-DCMAKE_TOOLCHAIN_FILE=' + str(stxlib / 'cmake/macos-from-linux.cmake'),
                         '-DCMAKE_INSTALL_PREFIX=' + str(prefix)]
    result += list(runtime_recipe.DECLARED_VARIANT_OPTIONS) + runtime_recipe.sanitizer_options(sanitizer)
    result.append('-DCOMPILER_RT_LIBRARY_builtins_=' + (compiler_rt / 'libclang_rt.osx.a').as_posix())
    return result


def build_variant(plain: Path, stxlib: Path, prefix: Path, work: Path, programs: Path, source: Path,
                  sanitizer: str, jobs: int) -> None:
    """The sanitized variant at prefix: libc++, libc++abi and libunwind instrumented, the plain
    runtime's builtins and sanitizer dylibs beside them."""
    compiler_rt: Path = work / ('compiler-rt-' + sanitizer)
    shutil.rmtree(compiler_rt, ignore_errors=True)
    compiler_rt.mkdir(parents=True)
    shutil.copy2(plain / 'lib/libclang_rt.osx.a', compiler_rt / 'libclang_rt.osx.a')
    shutil.copy2(plain / 'lib/darwin' / SANITIZER_DYLIBS[sanitizer], compiler_rt / SANITIZER_DYLIBS[sanitizer])
    build: Path = work / ('runtimes-tree-' + sanitizer)
    shutil.rmtree(build, ignore_errors=True)
    # STXlib's toolchain file in its bootstrap mode (no runtimes prefix), as build_runtimes.sh runs it.
    environment: dict[str, str] = dict(os.environ, STXMAC_ARCH=ARCH, STXMAC_LLVM_BIN=str(programs),
                                       STXMAC_RUNTIMES_PREFIX='', STXMAC_WORK=str(build / 'stxmac'))
    run(variant_arguments(source, build, prefix, stxlib, compiler_rt, sanitizer), environment)
    run(['cmake', '--build', str(build), '--parallel', str(jobs)], environment)
    run(['cmake', '--install', str(build)], environment)
    (prefix / 'lib/darwin').mkdir(parents=True, exist_ok=True)
    shutil.copy2(plain / 'lib/libclang_rt.osx.a', prefix / 'lib/libclang_rt.osx.a')
    name: str
    for name in DECLARED_SANITIZERS:
        shutil.copy2(plain / 'lib/darwin' / name, prefix / 'lib/darwin' / name)
    shutil.rmtree(build, ignore_errors=True)


def main() -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--stxlib', type=Path, required=True)
    parser.add_argument('--prefix', type=Path, required=True)
    parser.add_argument('--work', type=Path, required=True)
    parser.add_argument('--llvm-bin', type=Path, default=None)
    parser.add_argument('--key', default='')
    parser.add_argument('--jobs', type=int, default=4)
    parser.add_argument('--sanitizer', choices=tuple(runtime_recipe.SANITIZERS), default=None,
                        help='build the sanitized variant from the plain runtime at --runtimes')
    parser.add_argument('--runtimes', type=Path, default=None,
                        help='the plain declaration-built runtime a --sanitizer variant is built from')
    arguments: argparse.Namespace = parser.parse_args()
    if (arguments.sanitizer is None) != (arguments.runtimes is None):
        parser.error('--sanitizer and --runtimes go together')
    stxlib: Path = arguments.stxlib.resolve()
    prefix: Path = arguments.prefix.resolve()
    work: Path = arguments.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    commit: str = subprocess.run(['git', '-C', str(stxlib), 'rev-parse', 'HEAD'], check=True, capture_output=True,
                                 text=True).stdout.strip()
    programs: Path = arguments.llvm_bin.resolve() if arguments.llvm_bin else program_directory(work / 'bin')
    plain: Path | None = arguments.runtimes.resolve() if arguments.runtimes else None
    if plain is not None:
        check_plain(plain, commit)
        if plain == prefix:
            parser.error('a variant needs a --prefix of its own')
    source: Path = llvm_source(work)
    if prefix.exists():
        shutil.rmtree(prefix)
    if plain is not None:
        build_variant(plain, stxlib, prefix, work, programs, source, arguments.sanitizer, arguments.jobs)
    else:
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
    stamp: dict[str, str] = {'key': arguments.key, 'stxlib': commit, 'arch': ARCH}
    if arguments.sanitizer is not None:
        stamp['sanitizer'] = arguments.sanitizer
    (prefix / DECLARED_STAMP).write_text(json.dumps(stamp, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    macos_runtime_manifest.write(prefix)
    shutil.rmtree(work / 'runtimes-tree', ignore_errors=True)
    shutil.rmtree(source, ignore_errors=True)


if __name__ == '__main__':
    main()
