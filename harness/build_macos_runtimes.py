#!/usr/bin/env python3
"""Build the pinned LLVM runtimes with a real macOS 14 arm64 minimum.

The prefix holds libc++, libc++abi and libunwind both as dylibs and as static
archives. The archives let a program link its C++ runtime statically, as it
does on Linux and Windows, so a shipped macOS program depends only on system
libraries (one module per program; a consumer's toolchain file picks the
archives when present). They are hermetic: built with hidden visibility, so a
shared library that links them (a C ABI library) exports none of their
symbols. The dylibs stay for consumers that still link dynamically.

--sanitizer thread builds the ThreadSanitizer variant (runtime_recipe.py:
libc++ and libc++abi instrumented, so TSan sees libc++abi's static guards)
into its own build directory; give it its own --prefix, outside
.build/toolchain/ (where a workspace keeps exactly one plain runtime), by
convention .build/sanitizer-runtimes/llvm-<version>-macos14-tsan.

The configuration is runtime_recipe.py's (macos_options), which also names
the runtime's recipe digest; a change to what this script installs beyond
those options raises runtime_recipe.RECIPE_REVISION.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
import shutil
from pathlib import Path
import subprocess
import urllib.request

from macos_runtime_manifest import VERSION, SOURCE_SHA256, description
import macos_sdk
import runtime_recipe


def run(arguments: list[str]) -> None:
    subprocess.run(arguments, check=True)


def main() -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work', type=Path, required=True)
    parser.add_argument('--prefix', type=Path, required=True)
    parser.add_argument('--jobs', type=int, default=4)
    parser.add_argument('--sanitizer', choices=tuple(runtime_recipe.SANITIZERS), default=None,
                        help='build the sanitized variant (runtime_recipe.py) instead of the plain runtime')
    args: argparse.Namespace = parser.parse_args()
    sanitizer: str | None = args.sanitizer
    # The recipe's compiler (runtime_recipe.py): clang of the runtimes' own release.
    runtime_recipe.require_compiler()
    work: Path = args.work.resolve()
    prefix: Path = args.prefix.resolve()
    work.mkdir(parents=True, exist_ok=True)
    filename: str = 'llvm-project-' + VERSION + '.src.tar.xz'
    archive: Path = work / filename
    if not archive.exists():
        urllib.request.urlretrieve('https://github.com/llvm/llvm-project/releases/download/llvmorg-' +
                                   VERSION + '/' + filename, archive)
    with archive.open('rb') as stream:
        digest: str = hashlib.file_digest(stream, 'sha256').hexdigest()
    if digest != SOURCE_SHA256:
        raise RuntimeError('LLVM source SHA-256 mismatch')
    source: Path = work / ('llvm-project-' + VERSION + '.src')
    entries: list[str] = ['tar', '-xf', str(archive), '-C', str(work)]
    component: str
    for component in ('runtimes', 'cmake', 'libcxx', 'libcxxabi', 'libunwind', 'llvm/cmake', 'libc'):
        if not (source / component).exists() or (component == 'libc' and not (source / 'libc/CMakeLists.txt').exists()):
            entries.append(source.name + '/' + component)
    if len(entries) > 5:
        run(entries)
    build: Path = work / ('build' if sanitizer is None else 'build-' + sanitizer)
    sysroot: str = str(macos_sdk.pinned_sdk())
    run(['cmake', '-S', str(source / 'runtimes'), '-B', str(build), '-DCMAKE_OSX_SYSROOT=' + sysroot,
         '-DCMAKE_INSTALL_PREFIX=' + str(prefix)] + runtime_recipe.macos_options(sanitizer))
    run(['cmake', '--build', str(build), '--parallel', str(args.jobs)])
    run(['cmake', '--install', str(build)])
    licenses: Path = prefix / 'share/licenses/llvm-runtimes'
    licenses.mkdir(parents=True, exist_ok=True)
    for component in ('libcxx', 'libcxxabi', 'libunwind', 'libc'):
        shutil.copyfile(source / component / 'LICENSE.TXT', licenses / (component + '-LICENSE.TXT'))
    receipt: dict[str, object] = description(prefix)
    (prefix / 'runtime-manifest.json').write_text(json.dumps(receipt, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
