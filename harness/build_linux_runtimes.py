#!/usr/bin/env python3
"""Build the pinned LLVM runtimes for Linux as position-independent static archives.

The prefix holds libc++, libc++abi and libunwind as static archives only, for
the host's C library (glibc or musl, detected; --libc overrides) and
architecture. They are position independent, so a shared library of the
consumer's own (a C ABI library) can link them, and hermetic (hidden
visibility), so it exports none of their symbols. A consumer links them
instead of its distribution's archives: the runtime is then the same on every
Linux. The distribution's clang only compiles them (the bootstrap compiler).

--sanitizer thread builds the ThreadSanitizer variant (runtime_recipe.py:
libc++ and libc++abi instrumented, so TSan sees libc++abi's static guards)
into its own build directory; give it its own --prefix, outside
.build/toolchain/, by convention
.build/sanitizer-runtimes/llvm-<version>-linux-<arch>-<libc>-tsan.

The configuration is runtime_recipe.py's (linux_options), which also names
the runtime's recipe digest; a change to what this script installs beyond
those options raises runtime_recipe.RECIPE_REVISION.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import shutil
from pathlib import Path
import subprocess
import urllib.request

from linux_runtime_manifest import C_LIBRARIES, VERSION, SOURCE_SHA256, c_library, description
import runtime_recipe


def run(arguments: list[str]) -> None:
    subprocess.run(arguments, check=True)


def configure_arguments(source: Path, build: Path, prefix: Path, library: str,
                        sanitizer: str | None = None) -> list[str]:
    """The runtimes build's configuration: runtime_recipe.py's options (static, position independent,
    hermetic, and the sanitizer's for a sanitized variant) with this build's paths."""
    arguments: list[str] = ['cmake', '-S', str(source / 'runtimes'), '-B', str(build),
                            '-DCMAKE_INSTALL_PREFIX=' + str(prefix)] + runtime_recipe.linux_options(library, sanitizer)
    return arguments


def main() -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work', type=Path, required=True)
    parser.add_argument('--prefix', type=Path, required=True)
    parser.add_argument('--libc', choices=C_LIBRARIES, default=None)
    parser.add_argument('--jobs', type=int, default=4)
    parser.add_argument('--sanitizer', choices=tuple(runtime_recipe.SANITIZERS), default=None,
                        help='build the sanitized variant (runtime_recipe.py) instead of the plain runtime')
    args: argparse.Namespace = parser.parse_args()
    library: str = args.libc if args.libc is not None else c_library()
    if library != c_library():
        raise RuntimeError('Build the ' + library + ' runtimes on a ' + library + ' host')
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
    suffix: str = '' if args.sanitizer is None else '-' + args.sanitizer
    build: Path = work / ('build-linux-' + library + suffix)
    run(configure_arguments(source, build, prefix, library, args.sanitizer))
    run(['cmake', '--build', str(build), '--parallel', str(args.jobs)])
    run(['cmake', '--install', str(build)])
    licenses: Path = prefix / 'share/licenses/llvm-runtimes'
    licenses.mkdir(parents=True, exist_ok=True)
    for component in ('libcxx', 'libcxxabi', 'libunwind', 'libc'):
        shutil.copyfile(source / component / 'LICENSE.TXT', licenses / (component + '-LICENSE.TXT'))
    receipt: dict[str, object] = description(prefix, library)
    (prefix / 'runtime-manifest.json').write_text(json.dumps(receipt, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
