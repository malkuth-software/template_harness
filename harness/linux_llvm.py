#!/usr/bin/env python3
"""Fetch, verify and unpack the LLVM release harness/toolchain.lock pins for a Linux host.

Every Linux build compiles with LLVM's own release archive of the pinned
release (coordinator ruling, 2026-12-06): apt.llvm.org's repository of a
release series serves snapshots of its branch (23.1.8~++ while 23.1.7 is the
pin), so a distribution package cannot hold the pin exactly. The archive is
LLVM's GitHub release asset (LLVM-<release>-Linux-X64.tar.zst,
LLVM-<release>-Linux-ARM64.tar.zst), pinned by SHA-256 and size in
[linux_llvm."<arch>"] of harness/toolchain.lock, as windows_toolchain.json
pins the Windows archives.

When harness/toolchain.lock pins our own package for this Linux host
([toolchain."linux-<arch>-<gnu|musl>"], pinned_toolchain.py), every command
takes it instead (cache-key then keys on its SHA-256, and bindings does
nothing, the package having no libclang); the official archive below is the
documented fallback while those tables hold PLACEHOLDER.

Commands:
  path      print the unpacked prefix, fetching and unpacking it first when it
            is not there (or its stamp does not match the pin)
  install   path, then make the prefix the system's LLVM of that series:
            /usr/lib/llvm-<major> names it (as apt.llvm.org's packages are
            laid out, so every /usr/lib/llvm-<major>/bin and lib/cmake path
            keeps working) and /usr/local/bin/<program>-<major> names each
            program (clang-23, clang++-23, lld-23, clang-tidy-23, ...), with
            sudo when not run as root
  cache-key print `key=<key>` and `path=<prefix>` (GitHub output lines) for
            actions/cache, fetching nothing: the key names the machine, the
            archive's SHA-256 and the trim recipe (RECIPE), so a new pin or a
            new trim is a new cache entry
  bindings  path, then add Clang's Python bindings (clang.cindex, for
            harness/clang_ast_libclang.py) at <prefix>/lib/python3/
            dist-packages/clang: the archive holds none, so they come from
            llvm-project's clang/bindings/python at the commit
            [linux_llvm.bindings] pins (the release tag's commit)

The archive unpacks to about 12 GB, 9 GB of it programs a build never runs
(flang, MLIR, BOLT, LLDB). Only the parts a build reads are kept: the
programs in PROGRAMS (with their links: clang++, clang-23, ld.lld, wasm-ld,
llvm-ranlib, ...), include/ (the LLVM and Clang development headers and
libc++'s), lib/clang/ (resource headers, compiler-rt, the sanitizer and
fuzzer runtimes), lib/cmake/, the target runtime directories lib/<triple>/
(libc++, libc++abi, libunwind), LLVM's, Clang's and lld's static libraries
(lib/libLLVM*.a, lib/libclang*.a, lib/liblld*.a; not Flang's, MLIR's, BOLT's or
Polly's, which no build of ours links: about 855 MB less) and the shared
libraries libclang, libclang-cpp, libLTO and libRemarks; about 2.5 GB.
The release is built without a shared libLLVM, so a LibTooling tool links
libclang-cpp alone (it carries the LLVM it uses). LLVM's and Clang's CMake
packages check that every program and library they export exists, so each
exported file left out is an empty placeholder (mode 0644; never run or
linked by a GUI.Forms build). The prefix is
<cache>/llvm-<release>-linux-<arch>-<first 16 digits of sha256>-<first 12 of
RECIPE>; the cache is
--cache, else HARNESS_TOOLCHAIN_CACHE, else <workspace>/.toolchain (the
workspace is HARNESS_WORKSPACE, else the directory holding the harness
checkout). The download goes to --download (default: a temporary directory)
and is deleted once unpacked.

CI keeps the trimmed prefix in actions/cache under the cache-key key, in
$RUNNER_TEMP/linux-llvm (HARNESS_TOOLCHAIN_CACHE): every job that installs
the pinned LLVM restores it in a step before the install (id linux-llvm) and
saves it after on a miss outside pull requests (test_linux_llvm.py L11), so
a job downloads only on a cache miss. A prefix
is reused, by any command, only when its stamp names the pinned SHA-256 and
RECIPE and the tree digest it records (every kept file's path, size and
SHA-256 and every link's target; the Python bindings and the stamp left out)
matches the tree on disk; anything else is removed and fetched again.

Options: --lock FILE (harness/toolchain.lock), --arch x64|arm64 (default: this
machine's), --cache DIR, --download DIR.

Unpacking runs GNU tar through `zstd -d --long=31` (both on Ubuntu 24.04):
the archive is compressed with a 1 GiB window, which plain `tar --zstd`
refuses.
Exit status: 0 done, 1 a fetch or verification failure, 2 a usage error.
Standard library only; Python 3.11 or later (tomllib).
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request

if sys.version_info < (3, 11):
    print('linux_llvm: needs Python 3.11 or later (tomllib); this is ' + sys.version.split()[0], file=sys.stderr)
    sys.exit(2)

import tomllib  # noqa: E402

HARNESS: Path = Path(__file__).resolve().parent
LOCK: Path = HARNESS / 'toolchain.lock'
PLACEHOLDER: str = 'PLACEHOLDER'
CACHE_VARIABLE: str = 'HARNESS_TOOLCHAIN_CACHE'
FIELDS: tuple[str, ...] = ('release', 'asset', 'url', 'sha256', 'bytes')
STAMP: str = 'linux-llvm.json'
DOWNLOAD_CHUNK: int = 1 << 20
# The programs kept (bin/), each with the links the archive makes to it.
PROGRAMS: tuple[str, ...] = (
    'clang', 'clang-23', 'clang++', 'clang-cpp', 'clang-cl', 'clang-tidy', 'run-clang-tidy',
    'clang-apply-replacements', 'clang-format', 'clang-scan-deps', 'lld', 'ld.lld', 'ld64.lld', 'lld-link',
    'wasm-ld', 'llvm-ar', 'llvm-ranlib', 'llvm-lib', 'llvm-dlltool', 'llvm-nm', 'llvm-objdump', 'llvm-objcopy',
    'llvm-strip', 'llvm-readobj', 'llvm-readelf', 'llvm-symbolizer', 'llvm-config', 'llvm-profdata', 'llvm-cov',
    'llvm-dwarfdump', 'llvm-cxxfilt', 'llvm-link', 'llvm-rc')
# The members kept, below the archive's one top directory (tar --wildcards).
KEPT: tuple[str, ...] = tuple('bin/' + program for program in PROGRAMS) + (
    'include/*', 'lib/clang/*', 'lib/cmake/*', 'lib/*-linux-gnu/*', 'lib/libLLVM*.a', 'lib/libclang*.a',
    'lib/liblld*.a', 'lib/libclang.so*', 'lib/libclang-cpp.so*', 'lib/libLTO.so*', 'lib/libRemarks.so*')
DECOMPRESS: str = 'zstd -d --long=31'
EXPORTED: re.Pattern[str] = re.compile(r'_cmake_import_check_files_for_\S+ "\$\{_IMPORT_PREFIX\}/([^"]+)"')
# What the trim keeps and how: a change to any of it is a new prefix and cache key.
RECIPE: str = hashlib.sha256(json.dumps({'schema': 1, 'programs': PROGRAMS, 'kept': KEPT, 'decompress': DECOMPRESS,
                                         'exported': EXPORTED.pattern}).encode('utf-8')).hexdigest()
TREE_CHUNK: int = 1 << 22
BINDINGS_REPOSITORY: str = 'https://github.com/llvm/llvm-project.git'
BINDINGS_PATH: str = 'clang/bindings/python/clang'
MACHINES: dict[str, str] = {'x86_64': 'x64', 'amd64': 'x64', 'aarch64': 'arm64', 'arm64': 'arm64'}


class PinError(Exception):
    """A fetch or verification failure; the message says what to do."""


@dataclass(frozen=True)
class Pin:
    arch: str
    release: str
    asset: str
    url: str
    sha256: str
    bytes: int


def host_arch() -> str:
    machine: str = platform.machine().lower()
    if machine not in MACHINES:
        raise PinError('no pinned Linux LLVM for machine ' + machine)
    return MACHINES[machine]


def load_pin(lock: Path, arch: str) -> Pin:
    """[linux_llvm."<arch>"] of the lock file, refusing a missing field or a placeholder."""
    try:
        document: dict[str, object] = tomllib.loads(lock.read_text(encoding='utf-8'))
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise PinError(f'cannot read {lock}: {error}') from None
    tables: object = document.get('linux_llvm')
    table: object = tables.get(arch) if isinstance(tables, dict) else None
    if not isinstance(table, dict):
        raise PinError(f'{lock} has no [linux_llvm."{arch}"] table')
    for field in FIELDS:
        expected: type = int if field == 'bytes' else str
        if not isinstance(table.get(field), expected):
            raise PinError(f'{lock}: [linux_llvm."{arch}"] {field} must be a{"n integer" if expected is int else " string"}')
        if expected is str and PLACEHOLDER in table[field]:
            raise PinError(f'{lock}: [linux_llvm."{arch}"] {field} holds a placeholder')
    sha256: str = table['sha256']
    if len(sha256) != 64 or any(character not in '0123456789abcdef' for character in sha256):
        raise PinError(f'{lock}: [linux_llvm."{arch}"] sha256 must be 64 lower-case hexadecimal digits')
    if not table['asset'].endswith('.tar.zst') or not table['url'].endswith('/' + table['asset'].replace('+', '%2B')):
        raise PinError(f'{lock}: [linux_llvm."{arch}"] url must end in the asset, a .tar.zst archive')
    pin: Pin = Pin(arch=arch, release=table['release'], asset=table['asset'], url=table['url'], sha256=sha256,
                   bytes=table['bytes'])
    return pin


def cache_root(given: str | None) -> Path:
    """--cache, else HARNESS_TOOLCHAIN_CACHE, else <workspace>/.toolchain."""
    if given:
        return Path(given).resolve()
    if os.environ.get(CACHE_VARIABLE):
        return Path(os.environ[CACHE_VARIABLE]).resolve()
    workspace: Path = Path(os.environ['HARNESS_WORKSPACE']) if os.environ.get('HARNESS_WORKSPACE') \
        else HARNESS.parent.parent
    return (workspace / '.toolchain').resolve()


def prefix_of(pin: Pin, root: Path) -> Path:
    prefix: Path = root / ('llvm-' + pin.release + '-linux-' + pin.arch + '-' + pin.sha256[:16] + '-' + RECIPE[:12])
    return prefix


def cache_key(pin: Pin) -> str:
    key: str = 'linux-llvm-v1-' + pin.arch + '-' + pin.sha256[:16] + '-' + RECIPE[:12]
    return key


def tree_digest(prefix: Path) -> str:
    """SHA-256 over every kept file's path, size and content digest and every link's target, in path order."""
    digest = hashlib.sha256()
    skipped: Path = prefix / 'lib' / 'python3'
    path: Path
    for path in sorted(prefix.rglob('*')):
        if path == prefix / STAMP or path == skipped or skipped in path.parents:
            continue
        name: str = path.relative_to(prefix).as_posix()
        if path.is_symlink():
            digest.update(b'L ' + name.encode('utf-8') + b' ' + os.readlink(path).encode('utf-8') + b'\n')
        elif path.is_file():
            content = hashlib.sha256()
            with path.open('rb') as handle:
                while chunk := handle.read(TREE_CHUNK):
                    content.update(chunk)
            digest.update(f'F {name} {path.stat().st_size} {content.hexdigest()}\n'.encode('utf-8'))
    return digest.hexdigest()


def stamped(prefix: Path, pin: Pin) -> bool:
    """Whether prefix holds a complete earlier unpacking of pin."""
    try:
        record: object = json.loads((prefix / STAMP).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    if not isinstance(record, dict) or record.get('sha256') != pin.sha256 or record.get('recipe') != RECIPE:
        return False
    return (prefix / 'bin' / 'clang').is_file() and record.get('tree') == tree_digest(prefix)


def download(pin: Pin, destination: Path) -> Path:
    """Fetch the archive to destination and check its size and digest; raises PinError on a mismatch."""
    destination.mkdir(parents=True, exist_ok=True)
    archive: Path = destination / pin.asset
    digest = hashlib.sha256()
    size: int = 0
    try:
        with urllib.request.urlopen(pin.url) as response, archive.open('wb') as output:
            while True:
                chunk: bytes = response.read(DOWNLOAD_CHUNK)
                if not chunk:
                    break
                digest.update(chunk)
                size += len(chunk)
                output.write(chunk)
    except OSError as error:
        archive.unlink(missing_ok=True)
        raise PinError(f'cannot download {pin.url}: {error}') from None
    if size != pin.bytes or digest.hexdigest() != pin.sha256:
        archive.unlink(missing_ok=True)
        raise PinError(f'{pin.asset} is {size} bytes with sha256 {digest.hexdigest()}, not the pinned {pin.bytes} '
                       f'bytes, {pin.sha256} (harness/toolchain.lock)')
    return archive


def unpack(pin: Pin, archive: Path, prefix: Path) -> None:
    """Unpack the kept members of a verified archive into prefix and stamp it."""
    if prefix.exists():
        shutil.rmtree(prefix)
    prefix.mkdir(parents=True)
    top: str = pin.asset[: -len('.tar.zst')]
    command: list[str] = ['tar', '--use-compress-program=' + DECOMPRESS, '-xf', str(archive), '-C', str(prefix),
                          '--strip-components=1', '--wildcards'] + [top + '/' + member for member in KEPT]
    completed: subprocess.CompletedProcess[str] = subprocess.run(command, capture_output=True, text=True)
    if completed.returncode != 0 or not (prefix / 'bin' / 'clang').is_file():
        shutil.rmtree(prefix, ignore_errors=True)
        raise PinError(f'cannot unpack {archive.name} ({" ".join(command[:3])}): '
                       f'{(completed.stderr or completed.stdout).strip()}')
    record: dict[str, object] = {'schema': 1, 'release': pin.release, 'asset': pin.asset, 'sha256': pin.sha256,
                                 'arch': pin.arch, 'recipe': RECIPE, 'placeholders': placeholders(prefix)}
    record['tree'] = tree_digest(prefix)
    (prefix / STAMP).write_text(json.dumps(record, indent=2) + '\n', encoding='utf-8')


def placeholders(prefix: Path) -> list[str]:
    """Write an empty placeholder for each file the CMake packages export that was not kept; their paths."""
    written: list[str] = []
    exports: Path
    for exports in sorted((prefix / 'lib' / 'cmake').glob('*/*-release.cmake')):
        relative: str
        for relative in EXPORTED.findall(exports.read_text(encoding='utf-8')):
            target: Path = prefix / relative
            if not target.exists() and not target.is_symlink():
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b'')
                target.chmod(0o644)
                written.append(relative)
    return sorted(set(written))


def load_bindings_commit(lock: Path) -> str:
    """[linux_llvm.bindings] commit: the llvm-project commit of the pinned release's tag."""
    try:
        document: dict[str, object] = tomllib.loads(lock.read_text(encoding='utf-8'))
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise PinError(f'cannot read {lock}: {error}') from None
    tables: object = document.get('linux_llvm')
    table: object = tables.get('bindings') if isinstance(tables, dict) else None
    commit: object = table.get('commit') if isinstance(table, dict) else None
    if not isinstance(commit, str) or len(commit) != 40 or any(c not in '0123456789abcdef' for c in commit):
        raise PinError(f'{lock}: [linux_llvm.bindings] commit must be 40 lower-case hexadecimal digits')
    return commit


def add_bindings(prefix: Path, commit: str) -> Path:
    """Clang's Python bindings at commit, under prefix/lib/python3/dist-packages/clang; that directory."""
    destination: Path = prefix / 'lib' / 'python3' / 'dist-packages' / 'clang'
    if (destination / 'cindex.py').is_file() and (destination / '.commit').is_file() \
            and (destination / '.commit').read_text(encoding='utf-8').strip() == commit:
        return destination
    with tempfile.TemporaryDirectory() as scratch:
        checkout: Path = Path(scratch) / 'llvm-project'
        steps: list[list[str]] = [
            ['git', 'init', '-q', str(checkout)],
            ['git', '-C', str(checkout), 'remote', 'add', 'origin', BINDINGS_REPOSITORY],
            ['git', '-C', str(checkout), 'sparse-checkout', 'set', '--no-cone', '/' + BINDINGS_PATH + '/'],
            ['git', '-C', str(checkout), 'fetch', '-q', '--depth', '1', '--filter=blob:none', 'origin', commit],
            ['git', '-C', str(checkout), 'checkout', '-q', '--detach', 'FETCH_HEAD']]
        step: list[str]
        for step in steps:
            completed: subprocess.CompletedProcess[str] = subprocess.run(step, capture_output=True, text=True)
            if completed.returncode != 0:
                raise PinError(f'cannot fetch the Clang bindings ({" ".join(step[:4])}): '
                               f'{(completed.stderr or completed.stdout).strip()}')
        source: Path = checkout / BINDINGS_PATH
        if not (source / 'cindex.py').is_file():
            raise PinError(f'llvm-project {commit} has no {BINDINGS_PATH}/cindex.py')
        if destination.exists():
            shutil.rmtree(destination)
        shutil.copytree(source, destination)
    (destination / '.commit').write_text(commit + '\n', encoding='utf-8')
    return destination


def ensure(pin: Pin, root: Path, download_directory: str | None) -> Path:
    """The unpacked prefix of pin under root, fetched and unpacked when it is not complete and verified."""
    prefix: Path = prefix_of(pin, root)
    if stamped(prefix, pin):
        return prefix
    with tempfile.TemporaryDirectory() as scratch:
        archive: Path = download(pin, Path(download_directory) if download_directory else Path(scratch))
        try:
            unpack(pin, archive, prefix)
        finally:
            archive.unlink(missing_ok=True)
    return prefix


def link_commands(prefix: Path, release: str) -> list[list[str]]:
    """The commands that make prefix the system's LLVM of its series (see install in the docstring)."""
    major: str = release.split('.')[0]
    commands: list[list[str]] = [['ln', '-sfn', str(prefix), '/usr/lib/llvm-' + major], ['mkdir', '-p', '/usr/local/bin']]
    program: Path
    for program in sorted((prefix / 'bin').iterdir()):
        if program.is_file() and os.access(program, os.X_OK):
            commands.append(['ln', '-sfn', '/usr/lib/llvm-' + major + '/bin/' + program.name,
                             '/usr/local/bin/' + program.name + '-' + major])
    # The archive keeps its shared runtimes (libc++.so.1, libunwind.so.1) in
    # lib/<triple>/, which the loader does not search; apt's packages
    # registered theirs. Without this a program built with -stdlib=libc++
    # (not the harness's static link) cannot start.
    runtimes: list[str] = sorted('/usr/lib/llvm-' + major + '/lib/' + directory.name
                                 for directory in (prefix / 'lib').glob('*-linux-*')
                                 if directory.is_dir() and any(directory.glob('libc++.so*')))
    if runtimes:
        commands.append(['sh', '-c', 'printf "%s\\n" "$@" > /etc/ld.so.conf.d/llvm-' + major + '.conf', 'sh', *runtimes])
        commands.append(['ldconfig'])
    return commands


def install(prefix: Path, release: str) -> None:
    sudo: list[str] = [] if os.geteuid() == 0 else ['sudo']
    command: list[str]
    for command in link_commands(prefix, release):
        subprocess.run(sudo + command, check=True)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('command', choices=('path', 'install', 'cache-key', 'bindings'))
    parser.add_argument('--lock', type=Path, default=LOCK)
    parser.add_argument('--arch', choices=sorted(set(MACHINES.values())))
    parser.add_argument('--cache')
    parser.add_argument('--download')
    arguments = parser.parse_args(argv)
    try:
        # Our own package for this host, once published, replaces the official archive
        # (pinned_toolchain.py); the official archive stays the fallback until then.
        import pinned_toolchain
        package: object = pinned_toolchain.load(arguments.lock, pinned_toolchain.linux_host(arguments.arch),
                                                required=False)
        if package is not None:
            if arguments.command == 'bindings':
                print('linux_llvm: the pinned toolchain package has no libclang, so no bindings are added '
                      '(the AST reader uses its JSON backend)', file=sys.stderr)
                return 0
            return pinned_toolchain.run(arguments.command, package, arguments.cache, arguments.download)
        pin: Pin = load_pin(arguments.lock, arguments.arch or host_arch())
        if arguments.command == 'cache-key':
            print('key=' + cache_key(pin))
            print('path=' + str(prefix_of(pin, cache_root(arguments.cache))))
            return 0
        prefix: Path = ensure(pin, cache_root(arguments.cache), arguments.download)
        if arguments.command == 'install':
            install(prefix, pin.release)
        if arguments.command == 'bindings':
            add_bindings(prefix, load_bindings_commit(arguments.lock))
    except PinError as error:
        print('linux_llvm: ' + str(error), file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as error:
        print('linux_llvm: ' + ' '.join(error.cmd) + ' failed with status ' + str(error.returncode), file=sys.stderr)
        return 1
    print(prefix)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
