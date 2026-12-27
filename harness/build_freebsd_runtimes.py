#!/usr/bin/env python3
"""Cross-build the pinned LLVM runtimes for FreeBSD as position-independent static archives.

The sibling of build_linux_runtimes.py for the FreeBSD targets (owner,
2026-12-15: GUI.Forms links libc++ 23 on FreeBSD as on every platform, never
the base system's libc++ 21 over libcxxrt). It runs on the Linux build host
(the NUC's toolchain volume, runner/nuc/toolchain-volume.sh step freebsd)
with clang of the runtimes' own release, against the FreeBSD sysroot
toolchain.lock pins (harness/freebsd_sysroot.py), and installs libc++,
libc++abi and libunwind as static, hermetic, position-independent archives
into

    <prefix> = $GF_TOOLCHAIN/runtimes/llvm-<release>-freebsd-<processor>

(runtime_recipe.freebsd_directory), with the configured headers, the
licences and runtime-manifest.json, the same payload the Linux runtimes
carry (linux_runtime_manifest.payload_hashes: three archives, no shared
library). The manifest names system "freebsd", the processor, the sysroot
pin and the recipe digest; GUI.Forms' cmake/llvm.cmake refuses a FreeBSD
build whose runtime's manifest does not name freebsd.

    python3 harness/build_freebsd_runtimes.py --arch arm64 --source LLVM_SRC --work DIR [--prefix DIR]
        [--sysroot DIR] [--jobs N]

--source is an unpacked llvm-project-<release>.src tree (the volume's
llvm_source; its archive's SHA-256 is checked where it is unpacked);
--sysroot defaults to the pinned sysroot under $GF_TOOLCHAIN/targets, which
must carry the pin's stamp. Nothing is downloaded. Exit status: 0 built,
1 a refusal (wrong compiler, sysroot not the pin, a payload that is not
static), 2 usage.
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

import freebsd_sysroot
import linux_runtime_manifest
import runtime_recipe
from macos_runtime_manifest import SOURCE_SHA256, VERSION


def tool_beside(compiler: str, name: str) -> str:
    """An LLVM tool of the compiler's own release: beside clang (through its link), else on PATH."""
    found: str | None = shutil.which(compiler)
    if found is not None:
        for directory in (Path(found).parent, Path(os.path.realpath(found)).parent):
            candidate: Path = directory / name
            if candidate.is_file():
                return str(candidate)
    on_path: str | None = shutil.which(name)
    if on_path is None:
        raise RuntimeError(name + ' is missing beside ' + compiler)
    return on_path


def configure_arguments(source: Path, build: Path, prefix: Path, arch: str, triple: str,
                        sysroot: Path) -> list[str]:
    """The runtimes build's configuration: runtime_recipe.freebsd_options with this build's paths,
    the target triple and the sysroot."""
    arguments: list[str] = ['cmake', '-S', str(source / 'runtimes'), '-B', str(build),
                            '-DCMAKE_INSTALL_PREFIX=' + str(prefix)] + runtime_recipe.freebsd_options(arch)
    language: str
    for language in ('C', 'CXX', 'ASM'):
        arguments.append(f'-DCMAKE_{language}_COMPILER_TARGET={triple}')
    arguments += ['-DCMAKE_SYSROOT=' + str(sysroot),
                  '-DCMAKE_AR=' + tool_beside('clang', 'llvm-ar'),
                  '-DCMAKE_RANLIB=' + tool_beside('clang', 'llvm-ranlib'),
                  '-DCMAKE_NM=' + tool_beside('clang', 'llvm-nm'),
                  # The sysroot's own libraries only, never the build host's.
                  '-DCMAKE_FIND_ROOT_PATH=' + str(sysroot),
                  '-DCMAKE_FIND_ROOT_PATH_MODE_LIBRARY=ONLY', '-DCMAKE_FIND_ROOT_PATH_MODE_INCLUDE=ONLY',
                  '-DCMAKE_FIND_ROOT_PATH_MODE_PROGRAM=NEVER']
    return arguments


def description(prefix: Path, arch: str, pin: freebsd_sysroot.Pin) -> dict[str, object]:
    """The runtime's manifest: the Linux payload's fields with the FreeBSD target in place of a C library."""
    compiler: str | None = shutil.which('clang++')
    if compiler is None:
        raise RuntimeError('clang++ is missing')
    directory: str = runtime_recipe.freebsd_directory(arch)
    result: dict[str, object] = {
        'llvm_version': VERSION, 'source_sha256': SOURCE_SHA256,
        'system': 'freebsd', 'architecture': runtime_recipe.FREEBSD_PROCESSORS[arch], 'target': pin.triple,
        'freebsd_sysroot': {'release': pin.release, 'build': pin.build, 'sha256': pin.sha256},
        'directory': directory, 'recipe_digest': runtime_recipe.digest(directory),
        'position_independent': True, 'hermetic': True,
        'payload_sha256': linux_runtime_manifest.payload_hashes(prefix),
        'compiler_sha256': hashlib.sha256(Path(compiler).read_bytes()).hexdigest(),
        'compiler': subprocess.check_output(['clang++', '--version'], text=True)}
    return result


def main(argv: list[str] | None = None) -> int:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--arch', choices=tuple(runtime_recipe.FREEBSD_PROCESSORS), required=True)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--work', type=Path, required=True)
    parser.add_argument('--prefix', type=Path, default=None)
    parser.add_argument('--sysroot', type=Path, default=None)
    parser.add_argument('--lock', type=Path, default=freebsd_sysroot.HERE / 'toolchain.lock')
    parser.add_argument('--jobs', type=int, default=4)
    args: argparse.Namespace = parser.parse_args(argv)
    try:
        runtime_recipe.require_compiler()
        pin: freebsd_sysroot.Pin = freebsd_sysroot.load_pin(args.lock, args.arch)
        sysroot: Path = (args.sysroot or freebsd_sysroot.sysroot_of(pin, None)).resolve()
        if not freebsd_sysroot.stamped(pin, sysroot):
            raise RuntimeError(f'{sysroot} is not the pinned freebsd-{args.arch} sysroot '
                               '(harness/freebsd_sysroot.py path)')
        source: Path = args.source.resolve()
        component: str
        for component in ('runtimes', 'cmake', 'libcxx', 'libcxxabi', 'libunwind', 'llvm/cmake'):
            if not (source / component).exists():
                raise RuntimeError(f'{source} lacks {component}: give an unpacked llvm-project-{VERSION}.src')
        directory: str = runtime_recipe.freebsd_directory(args.arch)
        prefix: Path
        if args.prefix is not None:
            prefix = args.prefix.resolve()
        else:
            toolchain: str = os.environ.get('GF_TOOLCHAIN', '')
            if not toolchain:
                raise RuntimeError('give --prefix, or set GF_TOOLCHAIN')
            prefix = Path(toolchain) / 'runtimes' / directory
        work: Path = args.work.resolve()
        build: Path = work / ('build-' + directory)
        shutil.rmtree(build, ignore_errors=True)
        shutil.rmtree(prefix, ignore_errors=True)
        work.mkdir(parents=True, exist_ok=True)
        subprocess.run(configure_arguments(source, build, prefix, args.arch, pin.triple, sysroot), check=True)
        subprocess.run(['cmake', '--build', str(build), '--parallel', str(args.jobs)], check=True)
        subprocess.run(['cmake', '--install', str(build)], check=True)
        licenses: Path = prefix / 'share/licenses/llvm-runtimes'
        licenses.mkdir(parents=True, exist_ok=True)
        for component in ('libcxx', 'libcxxabi', 'libunwind'):
            shutil.copyfile(source / component / 'LICENSE.TXT', licenses / (component + '-LICENSE.TXT'))
        receipt: dict[str, object] = description(prefix, args.arch, pin)
        (prefix / 'runtime-manifest.json').write_text(json.dumps(receipt, indent=2) + '\n', encoding='utf-8')
        print(f'build_freebsd_runtimes: {directory} in {prefix}', flush=True)
        return 0
    except (RuntimeError, freebsd_sysroot.PinError, subprocess.CalledProcessError, OSError) as error:
        print(f'build_freebsd_runtimes: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
