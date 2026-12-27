#!/usr/bin/env python3
"""Verify and unpack the FreeBSD sysroot harness/toolchain.lock pins for a cross build.

Every FreeBSD cross build (harness/cmake/llvm-freebsd-target.cmake) compiles
and links against FreeBSD 15.2's base: its headers, crt objects, libc, libthr
and its own C++ runtime (libc++ over libcxxrt). The base comes from STXlib's
appliance artefacts on the M4 (owner, 2026-12-15: our FreeBSD core, not the
release's images), pinned by SHA-256 and size in [freebsd_sysroot."<arch>"]:
the arm64 sysroot tarball and the amd64 base.txz. The build host copies the
pinned file from the table's source (`host:path`, read with scp, read-only)
or is given it with --archive; nothing comes from the network otherwise.

Commands:
  check    validate both tables (exit 0, or 1 naming the first bad field)
  path     print the sysroot directory, unpacking it first when it is not
           there or its stamp does not name the pin
  unpack   as path, always unpacking again
  source   print the table's source (for the integrator's scp)

The sysroot is <root>/freebsd-<arch>/sysroot, the root --root, else
$GF_TOOLCHAIN/targets (the NUC's toolchain volume, where
llvm-freebsd-target.cmake looks), else <workspace>/.toolchain/targets.
Only the table's members are unpacked (lib, usr/include, usr/lib), with
every member's path checked to stay inside the sysroot (no absolute path,
no ".." part; links are kept as links: the base's own absolute links are
made relative to the sysroot so --sysroot finds them).

Options: --lock FILE (harness/toolchain.lock), --arch x64|arm64 (required),
--root DIR, --archive FILE (the pinned file, already copied).
Exit status: 0 done, 1 a verification failure, 2 a usage error.
Standard library only; Python 3.11 or later (tomllib).
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

if sys.version_info < (3, 11):
    print('freebsd_sysroot: needs Python 3.11 or later (tomllib); this is ' + sys.version.split()[0],
          file=sys.stderr)
    raise SystemExit(2)

import tomllib  # noqa: E402

HERE = Path(__file__).resolve().parent
ARCHES = ('arm64', 'x64')
TRIPLES = {'arm64': 'aarch64-unknown-freebsd', 'x64': 'x86_64-unknown-freebsd'}
SHA256 = re.compile(r'[0-9a-f]{64}')
RELEASE = re.compile(r'[1-9][0-9]*\.[0-9]+')
SOURCE = re.compile(r'[A-Za-z0-9._-]+:/[A-Za-z0-9._/-]+')
ASSET = re.compile(r'[A-Za-z0-9._-]+\.(?:tar\.gz|txz|tar\.xz)')
ALLOWED_MEMBERS = ('lib', 'usr/include', 'usr/lib')
STAMP = '.freebsd-sysroot-stamp'


class PinError(Exception):
    pass


@dataclass(frozen=True)
class Pin:
    arch: str
    release: str
    build: str
    triple: str
    source: str
    asset: str
    sha256: str
    bytes: int
    members: tuple[str, ...]


def parse_pin(arch: str, table: object) -> Pin:
    """The table as a Pin, or PinError naming the first bad field."""
    if not isinstance(table, dict):
        raise PinError(f'[freebsd_sysroot."{arch}"] is missing')
    expected = {'release', 'build', 'triple', 'source', 'asset', 'sha256', 'bytes', 'members'}
    if set(table) != expected:
        raise PinError(f'[freebsd_sysroot."{arch}"] fields are {sorted(table)}, not {sorted(expected)}')
    release = table['release']
    if not isinstance(release, str) or not RELEASE.fullmatch(release):
        raise PinError(f'[freebsd_sysroot."{arch}"] release {release!r} is not <major>.<minor>')
    build = table['build']
    if not isinstance(build, str) or not (build == release or build.startswith(release + '-')):
        raise PinError(f'[freebsd_sysroot."{arch}"] build {build!r} is not release {release} or one of its builds')
    triple = table['triple']
    if triple != TRIPLES[arch] + release:
        raise PinError(f'[freebsd_sysroot."{arch}"] triple {triple!r} is not {TRIPLES[arch] + release}')
    source = table['source']
    if not isinstance(source, str) or not SOURCE.fullmatch(source) or '/../' in source + '/':
        raise PinError(f'[freebsd_sysroot."{arch}"] source {source!r} is not host:/absolute/path')
    asset = table['asset']
    if not isinstance(asset, str) or not ASSET.fullmatch(asset) or not source.endswith('/' + asset):
        raise PinError(f'[freebsd_sysroot."{arch}"] asset {asset!r} is not the source\'s file name')
    digest = table['sha256']
    if not isinstance(digest, str) or not SHA256.fullmatch(digest):
        raise PinError(f'[freebsd_sysroot."{arch}"] sha256 is not 64 lower-case hexadecimal digits')
    size = table['bytes']
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        raise PinError(f'[freebsd_sysroot."{arch}"] bytes is not a positive integer')
    members = table['members']
    if (not isinstance(members, list) or not members or len(set(members)) != len(members)
            or any(member not in ALLOWED_MEMBERS for member in members)):
        raise PinError(f'[freebsd_sysroot."{arch}"] members are not a subset of {list(ALLOWED_MEMBERS)}')
    return Pin(arch, release, build, triple, source, asset, digest, size, tuple(members))


def load_pin(lock: Path, arch: str) -> Pin:
    try:
        document = tomllib.loads(lock.read_text(encoding='utf-8'))
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise PinError(f'{lock}: {error}') from error
    tables = document.get('freebsd_sysroot')
    if not isinstance(tables, dict):
        raise PinError(f'{lock}: no [freebsd_sysroot] tables')
    return parse_pin(arch, tables.get(arch))


def sysroot_of(pin: Pin, root: str | None) -> Path:
    if root:
        base = Path(root)
    elif os.environ.get('GF_TOOLCHAIN'):
        base = Path(os.environ['GF_TOOLCHAIN']) / 'targets'
    else:
        base = HERE.parent.parent / '.toolchain' / 'targets'
    return base / f'freebsd-{pin.arch}' / 'sysroot'


def stamp_text(pin: Pin) -> str:
    return f'{pin.asset} {pin.sha256} {" ".join(pin.members)}\n'


def verify(pin: Pin, archive: Path) -> None:
    size = archive.stat().st_size
    if size != pin.bytes:
        raise PinError(f'{archive}: {size} bytes, the pin says {pin.bytes}')
    digest = hashlib.sha256()
    with archive.open('rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            digest.update(block)
    if digest.hexdigest() != pin.sha256:
        raise PinError(f'{archive}: sha256 {digest.hexdigest()}, the pin says {pin.sha256}')


def member_kept(name: str, members: tuple[str, ...]) -> bool:
    """Whether an archive path is inside one of the members, and safe."""
    path = PurePosixPath(name.removeprefix('./'))
    if path.is_absolute() or '..' in path.parts or not path.parts:
        return False
    text = str(path)
    return any(text == member or text.startswith(member + '/') for member in members)


def relative_link(name: str, target: str) -> str | None:
    """A link's target as the sysroot needs it: absolute targets become relative to the
    link's directory; a relative target that leaves the sysroot is refused (None)."""
    link = PurePosixPath(name.removeprefix('./'))
    if target.startswith('/'):
        destination = PurePosixPath(target.lstrip('/'))
    else:
        destination = link.parent / target
    depth = 0
    for part in destination.parts:
        depth = depth - 1 if part == '..' else depth + (0 if part == '.' else 1)
        if depth < 0:
            return None
    if not target.startswith('/'):
        return target
    return os.path.relpath(str(destination), str(link.parent) or '.')


def unpack(pin: Pin, archive: Path, sysroot: Path) -> None:
    verify(pin, archive)
    # Staged beside the sysroot, so the last step is one rename on one file system.
    sysroot.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix='.staging.', dir=str(sysroot.parent)))
    try:
        with tarfile.open(archive, 'r:*') as tar:
            for entry in tar:
                if not member_kept(entry.name, pin.members):
                    continue
                destination = staging / entry.name.removeprefix('./')
                if entry.isdir():
                    destination.mkdir(parents=True, exist_ok=True)
                elif entry.issym():
                    target = relative_link(entry.name, entry.linkname)
                    if target is None:
                        raise PinError(f'{archive}: {entry.name} links outside the sysroot ({entry.linkname})')
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    destination.unlink(missing_ok=True)
                    os.symlink(target, destination)
                elif entry.islnk():
                    if not member_kept(entry.linkname, pin.members):
                        raise PinError(f'{archive}: {entry.name} hard-links outside the members')
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    destination.unlink(missing_ok=True)
                    os.link(staging / entry.linkname.removeprefix('./'), destination)
                elif entry.isfile():
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    source = tar.extractfile(entry)
                    assert source is not None
                    with source, destination.open('wb') as out:
                        shutil.copyfileobj(source, out)
                    destination.chmod(entry.mode & 0o755)
        for required in ('usr/lib/crt1.o', 'usr/lib/libc++.so', 'usr/lib/libcxxrt.so', 'usr/include/sys/param.h'):
            if not (staging / required).exists():
                raise PinError(f'{archive}: unpacked without {required}')
        (staging / STAMP).write_text(stamp_text(pin), encoding='utf-8')
        if sysroot.exists():
            shutil.rmtree(sysroot)
        staging.rename(sysroot)
    finally:
        if staging.exists():
            shutil.rmtree(staging)


def stamped(pin: Pin, sysroot: Path) -> bool:
    try:
        return (sysroot / STAMP).read_text(encoding='utf-8') == stamp_text(pin)
    except OSError:
        return False


def fetch(pin: Pin, directory: Path) -> Path:
    destination = directory / pin.asset
    subprocess.run(['scp', '-q', '-o', 'BatchMode=yes', pin.source, str(destination)], check=True)
    return destination


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('command', choices=('check', 'path', 'unpack', 'source'))
    parser.add_argument('--lock', default=str(HERE / 'toolchain.lock'))
    parser.add_argument('--arch', choices=ARCHES)
    parser.add_argument('--root')
    parser.add_argument('--archive')
    options = parser.parse_args(argv)
    try:
        if options.command == 'check':
            for arch in ARCHES:
                load_pin(Path(options.lock), arch)
            print('freebsd_sysroot: both tables are well formed')
            return 0
        if not options.arch:
            parser.error('--arch is required')
        pin = load_pin(Path(options.lock), options.arch)
        if options.command == 'source':
            print(pin.source)
            return 0
        sysroot = sysroot_of(pin, options.root)
        if options.command == 'path' and stamped(pin, sysroot):
            print(sysroot)
            return 0
        with tempfile.TemporaryDirectory(prefix='freebsd-sysroot-download.') as scratch:
            archive = Path(options.archive) if options.archive else fetch(pin, Path(scratch))
            unpack(pin, archive, sysroot)
        print(sysroot)
        return 0
    except (PinError, OSError, tarfile.TarError, subprocess.CalledProcessError) as error:
        print(f'freebsd_sysroot: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
