#!/usr/bin/env python3
"""What goes into the harness's LLVM C++ runtimes, and the digest that names it.

A runtime (libc++, libc++abi and libunwind of the pinned LLVM, built by
build_declared_macos_runtimes.py for macOS or build_linux_runtimes.py) is
fixed by:

  - the LLVM source: its release and the SHA-256 of its source archive;
  - the recipe: the runtimes build's configuration options, below, and
    RECIPE_REVISION, raised by hand when anything else the build scripts do
    changes the payload (what is installed, the licences copied); for macOS,
    the STXlib commit whose declarations and build_runtimes.sh build it
    (toolchain.lock [macos_declarations]), which holds those options;
  - the target: macOS 14.0 arm64, one Linux architecture and C library, or
    one FreeBSD architecture (cross-built against the pinned FreeBSD sysroot,
    build_freebsd_runtimes.py; the sysroot's pin is part of the recipe);
  - the compiler: clang of that same release (require_compiler refuses any
    other), so the release is the compiler's identity here;
  - the sanitizer, for a sanitized variant: a runtime whose libc++ and
    libc++abi are built with -fsanitize=<name> (LLVM_USE_SANITIZER), named
    by a suffix on the plain runtime's directory (SANITIZER_SUFFIXES).

A sanitized variant exists because a program links its C++ runtime
statically. ThreadSanitizer intercepts the C++ runtime's entry points only
when they are imported from a shared library; linked in from an archive,
libc++abi's __cxa_guard_acquire and __cxa_guard_release are neither
intercepted nor instrumented, so TSan cannot see a function-local static's
guard publish it and reports its first concurrent reads as a data race (every
guarded static in the program). The thread variant's libc++abi is itself
instrumented, so the guard's atomics are visible. AddressSanitizer needs no
variant: its interceptors are malloc, free and the C library's, which stay
imported, and the sanitized trees link the plain runtime.

digest() hashes exactly these, so a change to anything else (the scripts'
comments or structure, the harness around them, the linker the harness pins
for products) never names a new runtime. Not in it, by choice: the macOS
SDK (the deployment target fixes the minimum the payload may use) and, on
Linux, the C library's version, which is a host fact: a cache built on the
host takes it as a key of its own (pinned_runtime.py ci), and a published
runtime records the version it was built on, which a host must have or
exceed (pinned_runtime.py install).

The macOS runtime that ships is the declaration-built one, made on the Linux
build host (owner ruling, 2026-12-23), and MACOS_DIRECTORY's digest is its
recipe's. build_macos_runtimes.py's recipe, on a Mac with Apple's SDK, stays
only for the Mac-host proofs (bootstrap.yml) under a digest of its own,
digest(MAC_HOST_RECIPE) (coordinator ruling, 2026-12-23): the same directory on
disk, never pinned or packed. The macOS ThreadSanitizer variant is declaration-built too
(build_declared_macos_runtimes.py --sanitizer, on the build host beside the plain
runtime; coordinator, 2026-12-24): its recipe is the declared one plus
DECLARED_VARIANT_OPTIONS and the sanitizer's options. The Mac-host recipe has no
variant.

Usage:
  python3 harness/runtime_recipe.py digest [--directory NAME]   prints the recipe digest
  python3 harness/runtime_recipe.py directory [--directory NAME] [--sanitizer thread]
                                                               prints this host's runtime directory name
                                                               (or NAME's), or its sanitized variant's
Standard library only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tomllib

from macos_runtime_manifest import SOURCE_SHA256, VERSION
import linux_runtime_manifest

# Raised by hand when the build scripts change the payload other than through the options below.
RECIPE_REVISION: int = 1
MACOS_DEPLOYMENT_TARGET: str = '14.0'
MACOS_ARCHITECTURE: str = 'arm64'
MACOS_DIRECTORY: str = 'llvm-' + VERSION + '-macos14'
# The sanitized variants: LLVM_USE_SANITIZER's value, and the suffix on the plain runtime's directory name.
SANITIZERS: dict[str, str] = {'thread': 'Thread'}
SANITIZER_SUFFIXES: dict[str, str] = {'thread': '-tsan'}
# The recipe name (not a directory) of build_macos_runtimes.py's runtime, built on a Mac.
MAC_HOST_RECIPE: str = MACOS_DIRECTORY + '-mac-host'
# What builds the declaration-built runtime besides STXlib: its linker's release (the gf1 ld64.lld).
DECLARED_BUILDER: str = 'stxlib-declarations'
# A declaration-built sanitized variant's libc++, libc++abi and libunwind (build_declared_macos_runtimes.py
# --sanitizer), through STXlib's cmake/macos-from-linux.cmake: the configuration of STXlib's
# tools/macos_runtimes/build_runtimes.sh, which builds the plain runtime, plus sanitizer_options. The
# builtins and the sanitizer dylibs are the plain runtime's, from the same STXlib commit.
DECLARED_VARIANT_OPTIONS: tuple[str, ...] = (
    '-G', 'Ninja', '-DCMAKE_BUILD_TYPE=Release',
    '-DLLVM_ENABLE_RUNTIMES=libcxx;libcxxabi;libunwind',
    '-DLLVM_INCLUDE_TESTS=OFF', '-DLLVM_INCLUDE_DOCS=OFF',
    '-DLIBCXX_INCLUDE_TESTS=OFF', '-DLIBCXX_INCLUDE_BENCHMARKS=OFF', '-DLIBCXX_INCLUDE_DOCS=OFF',
    '-DLIBCXXABI_INCLUDE_TESTS=OFF', '-DLIBUNWIND_INCLUDE_TESTS=OFF', '-DLIBUNWIND_INCLUDE_DOCS=OFF',
    '-DLIBCXX_ENABLE_SHARED=OFF', '-DLIBCXXABI_ENABLE_SHARED=OFF', '-DLIBUNWIND_ENABLE_SHARED=OFF',
    '-DLIBCXX_ENABLE_STATIC=ON', '-DLIBCXXABI_ENABLE_STATIC=ON', '-DLIBUNWIND_ENABLE_STATIC=ON',
    '-DLIBCXX_HERMETIC_STATIC_LIBRARY=ON', '-DLIBCXXABI_HERMETIC_STATIC_LIBRARY=ON', '-DLIBUNWIND_HIDE_SYMBOLS=ON',
    '-DLIBCXXABI_STATICALLY_LINK_UNWINDER_IN_STATIC_LIBRARY=OFF',
    '-DLIBCXX_STATICALLY_LINK_ABI_IN_STATIC_LIBRARY=OFF',
    '-DLIBCXXABI_USE_LLVM_UNWINDER=ON', '-DLIBCXX_CXX_ABI=libcxxabi',
    '-DLIBCXX_ENABLE_VENDOR_AVAILABILITY_ANNOTATIONS=OFF', '-DLIBCXX_INSTALL_MODULES=OFF')

# The options every runtimes build takes (no paths: those are the build's own).
COMMON_OPTIONS: tuple[str, ...] = (
    '-G', 'Ninja', '-DCMAKE_BUILD_TYPE=Release', '-DCMAKE_C_COMPILER=clang', '-DCMAKE_CXX_COMPILER=clang++',
    '-DCMAKE_ASM_COMPILER=clang',
    '-DLLVM_ENABLE_RUNTIMES=libcxx;libcxxabi;libunwind',
    '-DLLVM_INCLUDE_TESTS=OFF', '-DLIBCXX_INCLUDE_TESTS=OFF', '-DLIBCXX_INCLUDE_BENCHMARKS=OFF',
    '-DLIBCXXABI_INCLUDE_TESTS=OFF', '-DLIBUNWIND_INCLUDE_TESTS=OFF',
    '-DLIBCXX_ENABLE_STATIC=ON', '-DLIBCXXABI_ENABLE_STATIC=ON', '-DLIBUNWIND_ENABLE_STATIC=ON',
    # Hidden visibility in the archives: a shared library that links them exports none of their symbols.
    '-DLIBCXX_HERMETIC_STATIC_LIBRARY=ON', '-DLIBCXXABI_HERMETIC_STATIC_LIBRARY=ON',
    '-DLIBUNWIND_HIDE_SYMBOLS=ON',
    # Three separate archives: a program links all three (libc++abi.a holds no libunwind objects).
    '-DLIBCXXABI_STATICALLY_LINK_UNWINDER_IN_STATIC_LIBRARY=OFF',
    '-DLIBCXX_STATICALLY_LINK_ABI_IN_STATIC_LIBRARY=OFF',
    '-DLIBCXXABI_USE_LLVM_UNWINDER=ON')


def sanitizer_options(sanitizer: str | None) -> list[str]:
    """The options a sanitized variant adds (none for the plain runtime): libc++ and libc++abi built with it."""
    if sanitizer is None:
        return []
    if sanitizer not in SANITIZERS:
        raise ValueError('no runtime variant for the sanitizer ' + sanitizer)
    result: list[str] = ['-DLLVM_USE_SANITIZER=' + SANITIZERS[sanitizer]]
    return result


def sanitized_directory(directory: str, sanitizer: str | None) -> str:
    """The directory name of directory's variant for sanitizer (directory itself for None)."""
    if sanitizer is None:
        return directory
    if sanitizer not in SANITIZER_SUFFIXES:
        raise ValueError('no runtime variant for the sanitizer ' + sanitizer)
    result: str = directory + SANITIZER_SUFFIXES[sanitizer]
    return result


def split_sanitizer(directory: str) -> tuple[str, str | None]:
    """The plain runtime's directory name and the sanitizer of a variant's name (None for a plain runtime)."""
    name: str
    suffix: str
    for name, suffix in SANITIZER_SUFFIXES.items():
        if directory.endswith(suffix):
            result: tuple[str, str | None] = (directory[:-len(suffix)], name)
            return result
    return directory, None


def is_macos_directory(directory: str) -> bool:
    """Whether directory names the macOS runtime or one of its sanitized variants."""
    result: bool = split_sanitizer(directory)[0] == MACOS_DIRECTORY
    return result


def macos_options(sanitizer: str | None = None) -> list[str]:
    """The macOS 14 arm64 build's options: the archives beside the dylibs (which keep their exports)."""
    result: list[str] = list(COMMON_OPTIONS) + [
        '-DCMAKE_OSX_ARCHITECTURES=' + MACOS_ARCHITECTURE, '-DCMAKE_OSX_DEPLOYMENT_TARGET=' + MACOS_DEPLOYMENT_TARGET,
        '-DCMAKE_INSTALL_NAME_DIR=@rpath', '-DCMAKE_BUILD_WITH_INSTALL_NAME_DIR=ON',
        '-DLIBCXX_ENABLE_SHARED=ON', '-DLIBCXXABI_ENABLE_SHARED=ON', '-DLIBUNWIND_ENABLE_SHARED=ON',
        '-DLIBCXX_ENABLE_VENDOR_AVAILABILITY_ANNOTATIONS=OFF'] + sanitizer_options(sanitizer)
    return result


def linux_options(library: str, sanitizer: str | None = None) -> list[str]:
    """The Linux build's options for a C library: static and position independent only."""
    result: list[str] = list(COMMON_OPTIONS) + [
        '-DCMAKE_POSITION_INDEPENDENT_CODE=ON',
        '-DLIBCXX_ENABLE_SHARED=OFF', '-DLIBCXXABI_ENABLE_SHARED=OFF', '-DLIBUNWIND_ENABLE_SHARED=OFF',
        '-DLIBCXX_CXX_ABI=libcxxabi']
    if library == 'musl':
        result.append('-DLIBCXX_HAS_MUSL_LIBC=ON')
    result.extend(sanitizer_options(sanitizer))
    return result


def macos_declarations(lock: Path | None = None) -> tuple[str, str]:
    """The STXlib repository and commit toolchain.lock's [macos_declarations] names."""
    path: Path = lock if lock is not None else Path(__file__).resolve().parent / 'toolchain.lock'
    table: object = tomllib.loads(path.read_text(encoding='utf-8')).get('macos_declarations')
    if not isinstance(table, dict) or not isinstance(table.get('repository'), str) \
            or not re.fullmatch(r'[0-9a-f]{40}', str(table.get('commit', ''))):
        raise ValueError(str(path) + ' needs [macos_declarations] with repository and a 40-digit commit')
    return table['repository'], table['commit']


# The FreeBSD runtimes (owner, 2026-12-15: GUI.Forms links libc++ 23 on FreeBSD too, never the
# base's libc++ 21): cross-built on the Linux build host, by FreeBSD processor name.
FREEBSD_PROCESSORS: dict[str, str] = {'arm64': 'aarch64', 'x64': 'x86_64'}


def freebsd_directory(arch: str) -> str:
    """The FreeBSD runtime's directory name: llvm-<release>-freebsd-<processor> (arch x64 or arm64)."""
    if arch not in FREEBSD_PROCESSORS:
        raise ValueError('a FreeBSD runtime is for x64 or arm64, not ' + arch)
    return 'llvm-' + VERSION + '-freebsd-' + FREEBSD_PROCESSORS[arch]


def freebsd_options(arch: str) -> list[str]:
    """The FreeBSD build's options: the Linux static recipe (position independent, static only,
    libc++abi), for FreeBSD. The target triple and sysroot are the build's paths
    (build_freebsd_runtimes.configure_arguments); the release they name is in the recipe."""
    if arch not in FREEBSD_PROCESSORS:
        raise ValueError('a FreeBSD runtime is for x64 or arm64, not ' + arch)
    result: list[str] = list(COMMON_OPTIONS) + [
        '-DCMAKE_SYSTEM_NAME=FreeBSD', '-DCMAKE_SYSTEM_PROCESSOR=' + FREEBSD_PROCESSORS[arch],
        '-DCMAKE_TRY_COMPILE_TARGET_TYPE=STATIC_LIBRARY',
        # lib/libc++.a, as the Linux payload has it (linux_runtime_manifest.payload_hashes).
        '-DLLVM_ENABLE_PER_TARGET_RUNTIME_DIR=OFF',
        '-DCMAKE_POSITION_INDEPENDENT_CODE=ON',
        '-DLIBCXX_ENABLE_SHARED=OFF', '-DLIBCXXABI_ENABLE_SHARED=OFF', '-DLIBUNWIND_ENABLE_SHARED=OFF',
        '-DLIBCXX_CXX_ABI=libcxxabi',
        # FreeBSD's libc has clock_gettime and dladdr: without these the
        # sysroot's librt and libdl stubs pass the runtimes' library checks and
        # the archives name rt and dl as dependent libraries, which lld turns
        # into DT_NEEDED entries a stripped base (the Pi appliance) lacks.
        '-DLIBCXX_HAS_RT_LIB=NO', '-DLIBUNWIND_HAS_DL_LIB=NO', '-DLIBCXXABI_HAS_DL_LIB=NO']
    return result


def host_directory(sanitizer: str | None = None) -> str:
    """This host's runtime directory name under .build/toolchain/, or its sanitized variant's."""
    plain: str = MACOS_DIRECTORY
    if platform.system() != 'Darwin':
        plain = linux_runtime_manifest.runtime_directory_name(linux_runtime_manifest.c_library(), platform.machine())
    result: str = sanitized_directory(plain, sanitizer)
    return result


def recipe(directory: str) -> dict[str, object]:
    """Everything that goes into the runtime named by directory (the module's note)."""
    common: dict[str, object] = {'revision': RECIPE_REVISION, 'llvm_version': VERSION,
                                 'source_sha256': SOURCE_SHA256, 'compiler_release': VERSION,
                                 'directory': directory}
    plain: str
    sanitizer: str | None
    plain, sanitizer = split_sanitizer(directory)
    # A plain runtime's recipe has no sanitizer field, so its digest is the one it had before variants.
    if sanitizer is not None:
        common['sanitizer'] = sanitizer
    if plain == MACOS_DIRECTORY:
        # STXlib's build_runtimes.sh holds the plain runtime's options; its commit stands for them and the
        # declarations. A sanitized variant (the owner's ruling of 2026-12-23 covers it: built on the Linux
        # build host, a Mac only runs it) adds the libc++ build the harness configures itself.
        common.update({'system': 'macos', 'architecture': MACOS_ARCHITECTURE,
                       'deployment_target': MACOS_DEPLOYMENT_TARGET, 'builder': DECLARED_BUILDER,
                       'stxlib': macos_declarations()[1], 'linker_release': VERSION})
        if sanitizer is not None:
            common['options'] = list(DECLARED_VARIANT_OPTIONS) + sanitizer_options(sanitizer)
        return common
    # The Mac-host recipe (build_macos_runtimes.py on a Mac), for the Mac-host proofs only: no variant.
    if directory == MAC_HOST_RECIPE:
        common.update({'system': 'macos', 'architecture': MACOS_ARCHITECTURE,
                       'deployment_target': MACOS_DEPLOYMENT_TARGET, 'options': macos_options(sanitizer)})
        return common
    arch: str
    for arch in FREEBSD_PROCESSORS:
        if directory == freebsd_directory(arch):
            common.update({'system': 'freebsd', 'architecture': FREEBSD_PROCESSORS[arch],
                           'freebsd_sysroot': freebsd_sysroot_pin(arch), 'options': freebsd_options(arch)})
            return common
    match: re.Match[str] | None = re.fullmatch(r'llvm-' + re.escape(VERSION) + r'-linux-([A-Za-z0-9_]+)-(glibc|musl)',
                                               plain)
    if match is None:
        raise ValueError('no runtime is named ' + directory)
    common.update({'system': 'linux', 'architecture': match.group(1), 'c_library': match.group(2),
                   'options': linux_options(match.group(2), sanitizer)})
    return common


def freebsd_sysroot_pin(arch: str) -> dict[str, object]:
    """The pinned FreeBSD sysroot a runtime is built against (toolchain.lock [freebsd_sysroot."<arch>"]):
    its release, build and digest, so a new sysroot pin names a new runtime."""
    import freebsd_sysroot  # Python 3.11 (tomllib); only FreeBSD recipes read it
    pin = freebsd_sysroot.load_pin(freebsd_sysroot.HERE / 'toolchain.lock', arch)
    result: dict[str, object] = {'release': pin.release, 'build': pin.build, 'sha256': pin.sha256}
    return result


def digest(directory: str) -> str:
    """The first 16 hexadecimal digits of the SHA-256 of recipe(directory), as canonical JSON."""
    text: str = json.dumps(recipe(directory), sort_keys=True, separators=(',', ':'))
    result: str = hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]
    return result


def compiler_release(text: str) -> str | None:
    """The release in clang's --version text ("clang version 23.1.7", "Ubuntu clang version 23.1.7 ..."), or None."""
    match: re.Match[str] | None = re.search(r'\bclang version (\d+\.\d+\.\d+)', text)
    return None if match is None else match.group(1)


def require_compiler(compiler: str = 'clang') -> str:
    """clang's first --version line; RuntimeError when it is not the pinned release (the recipe's compiler)."""
    text: str = subprocess.check_output([compiler, '--version'], text=True)
    found: str | None = compiler_release(text)
    if found != VERSION:
        raise RuntimeError(compiler + ' is release ' + str(found) + ', not ' + VERSION + ': the runtimes are built '
                           'with clang of their own release')
    return text.splitlines()[0]


def c_library_version(library: str) -> str:
    """The host's C library version ("2.39"), or '' when it cannot be told."""
    if library == 'glibc':
        try:
            text: str = os.confstr('CS_GNU_LIBC_VERSION') or ''
        except (ValueError, OSError):
            text = ''
        parts: list[str] = text.split()
        return parts[1] if len(parts) == 2 else ''
    loaders: list[Path] = sorted(Path('/lib').glob('ld-musl-*.so.1'))
    if not loaders:
        return ''
    completed = subprocess.run([str(loaders[0])], capture_output=True, text=True, check=False)
    match: re.Match[str] | None = re.search(r'Version (\d+(?:\.\d+)+)', completed.stderr + completed.stdout)
    return '' if match is None else match.group(1)


def version_tuple(text: str) -> tuple[int, ...]:
    """'2.39' -> (2, 39); a part that is not a number counts 0."""
    result: tuple[int, ...] = tuple(int(part) if part.isdigit() else 0 for part in text.split('.'))
    return result


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description='The LLVM runtimes\' recipe digest.')
    parser.add_argument('action', choices=('digest', 'directory'))
    parser.add_argument('--directory', default=None, help='the runtime directory name (default: this host\'s)')
    parser.add_argument('--sanitizer', choices=tuple(SANITIZERS), default=None,
                        help='with directory, the sanitized variant\'s name (of --directory, or this host\'s)')
    arguments = parser.parse_args(argv)
    directory: str = arguments.directory or host_directory(arguments.sanitizer)
    if arguments.directory and arguments.action == 'directory':
        directory = sanitized_directory(arguments.directory, arguments.sanitizer)
    if arguments.action == 'directory':
        print(directory)
        return 0
    try:
        print(digest(directory))
    except ValueError as error:
        print('runtime_recipe: ' + str(error), file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
