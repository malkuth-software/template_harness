#!/usr/bin/env python3
"""Fetch, verify and unpack our own LLVM package for a host (llvm-<release>-gf<N>, malkuth-software/toolchain-cache).

Every host's compiler is our own build of the pinned release with the
recorded patch series (owner, 2026-12-06: built packages CI imports from the
toolchain repository, 350 MB at most). One package per host, pinned by
SHA-256 and size in [toolchain."<host>"] of harness/toolchain.lock:

  host               package
  macos-arm64        llvm-<release>-<vendor>-macos-arm64.tar.zst
  linux-x64-gnu      ... linux-x64-gnu, linux-arm64-gnu (glibc)
  linux-x64-musl     ... linux-x64-musl, linux-arm64-musl (musl)
  windows-x64        ... windows-x64, windows-arm64 (MinGW-w64 + libc++ programs)

The recipe and the patch series are in toolchain-cache's llvm/<release>/
(TOOLCHAIN.md there). A table whose sha256 is PLACEHOLDER is not published
yet: `published` says so (exit 3) and the host's old route stays in use
(Linux: linux_llvm.py's official-archive fallback; macOS: Homebrew llvm@23;
Windows: LLVM's own release archives, harness/windows_toolchain.json).

Commands:
  published   exit 0 when this host's package is pinned, 3 when not
  path        print the unpacked prefix, fetching it first when it is not there
              or does not verify
  install     path; on Linux also name the prefix /usr/lib/llvm-<major> and its
              programs /usr/local/bin/<program>-<major> (linux_llvm.link_commands)
  cache-key   print `key=` and `path=` lines for actions/cache, fetching nothing

A prefix is reused only when its stamp names the pinned SHA-256 and its tree
digest (linux_llvm.tree_digest) matches the tree on disk; anything else is
removed and fetched again. The prefix is
<cache>/llvm-<release>-<vendor>-<host>-<first 16 digits of sha256>; the cache
is --cache, else HARNESS_TOOLCHAIN_CACHE, else <workspace>/.toolchain.

Options: --lock FILE, --host HOST (default: this machine's), --cache DIR,
--download DIR. Unpacking reads the archive through the zstd program.
Exit status: 0 done, 1 a fetch or verification failure, 2 usage, 3 not published.
Standard library only; Python 3.11 or later.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib

sys.path.insert(0, str(Path(__file__).resolve().parent))
import linux_llvm  # noqa: E402

HOSTS: tuple[str, ...] = ('macos-arm64', 'linux-x64-gnu', 'linux-arm64-gnu', 'linux-x64-musl', 'linux-arm64-musl',
                          'windows-x64', 'windows-arm64')
FIELDS: tuple[str, ...] = ('repository', 'tag', 'asset', 'sha256', 'bytes', 'release', 'vendor', 'patchset')
STAMP: str = linux_llvm.STAMP  # the one name tree_digest leaves out
NOT_PUBLISHED: int = 3
PinError = linux_llvm.PinError


@dataclass(frozen=True)
class Package:
    host: str
    repository: str
    tag: str
    asset: str
    sha256: str
    bytes: int
    release: str
    vendor: str
    patchset: str

    @property
    def url(self) -> str:
        return f'https://github.com/{self.repository}/releases/download/{self.tag}/{self.asset}'


def host_of(system: str, machine: str, musl: bool) -> str:
    """The package host for a platform.system(), platform.machine() and C library."""
    machine = {'amd64': 'x64', 'x86_64': 'x64', 'x64': 'x64', 'aarch64': 'arm64', 'arm64': 'arm64'}.get(machine.lower(), '')
    if system == 'Darwin' and machine == 'arm64':
        return 'macos-arm64'
    if system == 'Linux' and machine:
        return f'linux-{machine}-{"musl" if musl else "gnu"}'
    if system == 'Windows' and machine:
        return 'windows-' + machine
    raise PinError(f'no toolchain package for {system} {machine or "this machine"}')


def is_musl() -> bool:
    return platform.system() == 'Linux' and (Path('/etc/alpine-release').exists() or not platform.libc_ver()[0])


def this_host() -> str:
    return host_of(platform.system(), platform.machine(), is_musl())


def linux_host(arch: str | None) -> str:
    """The Linux package host for linux_llvm.py's --arch (x64, arm64; default: this machine's)."""
    return host_of('Linux', arch or platform.machine(), is_musl())


def load(lock: Path, host: str, required: bool = True) -> Package | None:
    """[toolchain."<host>"], or None while it holds a placeholder (or, not required, is absent);
    a malformed table raises PinError."""
    if host not in HOSTS:
        raise PinError(f'unknown toolchain host {host} (one of {", ".join(HOSTS)})')
    try:
        document: dict[str, object] = tomllib.loads(lock.read_text(encoding='utf-8'))
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise PinError(f'cannot read {lock}: {error}') from None
    tables: object = document.get('toolchain')
    table: object = tables.get(host) if isinstance(tables, dict) else None
    if not isinstance(table, dict):
        if not required:
            return None
        raise PinError(f'{lock} has no [toolchain."{host}"] table')
    field: str
    for field in FIELDS:
        if not isinstance(table.get(field), int if field == 'bytes' else str):
            raise PinError(f'{lock}: [toolchain."{host}"] {field} is missing or of the wrong type')
    if linux_llvm.PLACEHOLDER in table['sha256']:
        return None
    for field in ('sha256', 'patchset'):
        value: str = table[field]
        if len(value) != 64 or any(character not in '0123456789abcdef' for character in value):
            raise PinError(f'{lock}: [toolchain."{host}"] {field} must be 64 lower-case hexadecimal digits')
    expected: str = f'llvm-{table["release"]}-{table["vendor"]}-{host}.tar.zst'
    if table['asset'] != expected or table['bytes'] <= 0:
        raise PinError(f'{lock}: [toolchain."{host}"] asset must be {expected}, with its size in bytes')
    return Package(host=host, **{field: table[field] for field in FIELDS})


def prefix_of(package: Package, root: Path) -> Path:
    prefix: Path = root / f'llvm-{package.release}-{package.vendor}-{package.host}-{package.sha256[:16]}'
    return prefix


def cache_key(package: Package) -> str:
    key: str = f'toolchain-v1-{package.host}-{package.sha256[:16]}'
    return key


def stamped(prefix: Path, package: Package) -> bool:
    try:
        record: object = json.loads((prefix / STAMP).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    return isinstance(record, dict) and record.get('sha256') == package.sha256 \
        and record.get('tree') == linux_llvm.tree_digest(prefix)


def unpack(archive: Path, prefix: Path) -> None:
    """Unpack the package's one top directory into prefix (zstd -d piped into tarfile, links kept inside)."""
    if prefix.exists():
        shutil.rmtree(prefix)
    staging: Path = Path(tempfile.mkdtemp(prefix='toolchain-', dir=prefix.parent))
    try:
        with subprocess.Popen(['zstd', '-d', '-c', '-q', str(archive)], stdout=subprocess.PIPE) as process:
            assert process.stdout is not None
            with tarfile.open(fileobj=process.stdout, mode='r|') as stream:
                stream.extractall(staging, filter='data')
        if process.returncode != 0:
            raise PinError(f'zstd could not read {archive.name} (status {process.returncode})')
        tops: list[Path] = list(staging.iterdir())
        if len(tops) != 1 or not (tops[0] / 'toolchain.json').is_file():
            raise PinError(f'{archive.name} is not a toolchain package (one top directory with toolchain.json)')
        tops[0].rename(prefix)
    except (OSError, tarfile.TarError) as error:
        raise PinError(f'cannot unpack {archive.name}: {error}') from None
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def ensure(package: Package, root: Path, download_directory: str | None) -> Path:
    prefix: Path = prefix_of(package, root)
    if stamped(prefix, package):
        return prefix
    root.mkdir(parents=True, exist_ok=True)
    pin: linux_llvm.Pin = linux_llvm.Pin(package.host, package.release, package.asset, package.url, package.sha256,
                                         package.bytes)
    with tempfile.TemporaryDirectory() as scratch:
        archive: Path = linux_llvm.download(pin, Path(download_directory) if download_directory else Path(scratch))
        try:
            unpack(archive, prefix)
        finally:
            archive.unlink(missing_ok=True)
    manifest: dict[str, object] = json.loads((prefix / 'toolchain.json').read_text(encoding='utf-8'))
    if (manifest.get('host'), manifest.get('release'), manifest.get('patchset')) != \
            (package.host, package.release, package.patchset):
        shutil.rmtree(prefix, ignore_errors=True)
        raise PinError(f'{package.asset} says it is {manifest.get("host")} {manifest.get("release")} patch set '
                       f'{manifest.get("patchset")}, not what harness/toolchain.lock pins')
    record: dict[str, object] = {'schema': 1, 'sha256': package.sha256, 'tree': linux_llvm.tree_digest(prefix)}
    (prefix / STAMP).write_text(json.dumps(record, indent=2) + '\n', encoding='utf-8')
    return prefix


def run(command: str, package: Package, cache: str | None, download_directory: str | None) -> int:
    """One command for a published package; prints what it promises."""
    root: Path = linux_llvm.cache_root(cache)
    if command == 'cache-key':
        print('key=' + cache_key(package))
        print('path=' + str(prefix_of(package, root)))
        return 0
    prefix: Path = ensure(package, root, download_directory)
    if command == 'install' and package.host.startswith('linux-'):
        linux_llvm.install(prefix, package.release)
    print(prefix)
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('command', choices=('published', 'path', 'install', 'cache-key'))
    parser.add_argument('--lock', type=Path, default=linux_llvm.LOCK)
    parser.add_argument('--host', choices=HOSTS)
    parser.add_argument('--cache')
    parser.add_argument('--download')
    arguments = parser.parse_args(argv)
    try:
        package: Package | None = load(arguments.lock, arguments.host or this_host())
        if package is None:
            if arguments.command != 'published':
                print('pinned_toolchain: this host\'s package is not published yet (PLACEHOLDER in '
                      'harness/toolchain.lock)', file=sys.stderr)
            return NOT_PUBLISHED
        if arguments.command == 'published':
            return 0
        return run(arguments.command, package, arguments.cache, arguments.download)
    except PinError as error:
        print('pinned_toolchain: ' + str(error), file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as error:
        print('pinned_toolchain: ' + ' '.join(error.cmd) + f' failed with status {error.returncode}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
