#!/usr/bin/env python3
"""Fetch, verify and cache the patched ld64.lld that harness/toolchain.lock pins.

Every macOS link runs LLVM 23.1.7's ld64.lld with llvm/llvm-project PR
#225055 applied (docs/patched-linker.md), published as a release asset of a
public repository. This tool:

  - reads the host's table from harness/toolchain.lock: [lld] for
    macos-arm64, [lld_host."<host>"] for a host that links for macOS from
    elsewhere (linux-x64: the NUC's macOS cross builds, owner ruling
    2026-12-23; the recipe is toolchain-cache's llvm/23.1.7/lld/build.sh),
    each with repository, tag, asset, sha256, member, program_sha256, release;
  - downloads the asset and the release's SHA256SUMS with
    `gh release download` when gh is installed and can, else over plain
    HTTPS from the release's download URLs (no token needed: the release is
    public, and the checksums, not the transport, are the protection);
    checks the asset against the lock's sha256 and SHA256SUMS
    against the lock, unpacks it when it is an archive, and checks ld64.lld
    against program_sha256;
  - keeps it at <cache>/lld/<sha256>/ld64.lld, where <cache> is
    HARNESS_TOOLCHAIN_CACHE, else <workspace>/.toolchain (the workspace is
    HARNESS_WORKSPACE, else the directory holding the harness checkout);
    a cached copy is checked again on every use and never downloaded twice.

Every failure (no network, no such release, a wrong checksum, a lock still holding
placeholders) exits 1 with a message saying what to do; nothing falls back
to another linker. HARNESS_LLD_OVERRIDE (or --override) names a local build
instead of the download: it must match program_sha256, unless
HARNESS_LLD_UNPINNED=1, which accepts it and says loudly that the link is
unpinned.

Usage:
  python3 harness/pinned_lld.py path [--override FILE]   prints the program's path
  python3 harness/pinned_lld.py path --host linux-x64    the Linux x64 host's build
  python3 harness/pinned_lld.py ci-outputs               prints sha256=<asset sha256>
                                                         and directory=<cache dir, relative
                                                         to the workspace when inside it>
Options: --host HOST (macos-arm64, the default, or linux-x64), --lock FILE
(harness/toolchain.lock), --cache DIR, --gh PROGRAM (gh), --url TEMPLATE
(the release download address, {repository}, {tag} and {name}).
Exit status: 0 done, 1 a fetch or verification failure, 2 a usage error.
Standard library only; Python 3.11 or later (tomllib).
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

if sys.version_info < (3, 11):
    print('pinned_lld: needs Python 3.11 or later (tomllib); this is ' + sys.version.split()[0], file=sys.stderr)
    sys.exit(2)

import tomllib  # noqa: E402

HARNESS: Path = Path(__file__).resolve().parent
LOCK: Path = HARNESS / 'toolchain.lock'
PROGRAM: str = 'ld64.lld'
SUMS: str = 'SHA256SUMS'
PLACEHOLDER: str = 'PLACEHOLDER'
# The public release's download address (GitHub's), filled per file.
RELEASE_URL: str = 'https://github.com/{repository}/releases/download/{tag}/{name}'
ARCHIVE_SUFFIXES: tuple[str, ...] = ('.tar.gz', '.tgz', '.tar.xz', '.tar.zst', '.tar')
OVERRIDE_VARIABLE: str = 'HARNESS_LLD_OVERRIDE'
UNPINNED_VARIABLE: str = 'HARNESS_LLD_UNPINNED'
CACHE_VARIABLE: str = 'HARNESS_TOOLCHAIN_CACHE'
FIELDS: tuple[str, ...] = ('repository', 'tag', 'asset', 'sha256', 'member', 'program_sha256', 'release')
# The hosts a pinned ld64.lld exists for: macos-arm64 in [lld], the others in [lld_host."<host>"].
HOSTS: tuple[str, ...] = ('macos-arm64', 'linux-x64')
DEFAULT_HOST: str = 'macos-arm64'


class PinError(Exception):
    """A fetch or verification failure; the message says what to do."""


@dataclass(frozen=True)
class Pin:
    repository: str
    tag: str
    asset: str
    sha256: str
    member: str
    program_sha256: str
    release: str


def table_name(host: str) -> str:
    return 'lld' if host == DEFAULT_HOST else f'lld_host."{host}"'


def load_pin(lock: Path, host: str = DEFAULT_HOST) -> Pin:
    """The host's table of the lock file ([lld] for macos-arm64, else [lld_host."<host>"]), refusing a
    missing table, a missing field or a placeholder: nothing falls back to a stock ld64.lld."""
    if host not in HOSTS:
        raise PinError(f'no pinned ld64.lld for host {host}; the hosts are {", ".join(HOSTS)}')
    try:
        document: dict[str, object] = tomllib.loads(lock.read_text(encoding='utf-8'))
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise PinError(f'cannot read {lock}: {error}') from None
    name: str = table_name(host)
    table: object = document.get('lld')
    if host != DEFAULT_HOST:
        hosts: object = document.get('lld_host')
        table = hosts.get(host) if isinstance(hosts, dict) else None
    if not isinstance(table, dict):
        raise PinError(f'{lock} has no [{name}] table')
    values: dict[str, str] = {}
    field: str
    for field in FIELDS:
        value: object = table.get(field, '' if field == 'member' else None)
        if not isinstance(value, str):
            raise PinError(f'{lock}: [{name}] {field} must be a string')
        values[field] = value
    pending: list[str] = [field for field in FIELDS if PLACEHOLDER in values[field]]
    if pending:
        raise PinError(f'{lock} [{name}] still holds placeholders ({", ".join(pending)}): the patched ld64.lld '
                       f'for {host} is not published yet. Write the release tag and checksums the integrator '
                       'published there (docs/patched-linker.md); no other linker is used meanwhile')
    for field in ('sha256', 'program_sha256'):
        if len(values[field]) != 64 or any(character not in '0123456789abcdef' for character in values[field]):
            raise PinError(f'{lock}: [{name}] {field} must be 64 lower-case hexadecimal digits')
    if not values['member'] and values['sha256'] != values['program_sha256']:
        raise PinError(f'{lock}: [{name}] with no member the asset is ld64.lld itself, so sha256 and program_sha256 '
                       'must be equal')
    pin: Pin = Pin(**values)
    return pin


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        block: bytes
        for block in iter(lambda: stream.read(1 << 20), b''):
            digest.update(block)
    result: str = digest.hexdigest()
    return result


def cache_root(given: str | None) -> Path:
    """--cache, else HARNESS_TOOLCHAIN_CACHE, else <workspace>/.toolchain."""
    if given:
        return Path(given).resolve()
    if os.environ.get(CACHE_VARIABLE):
        return Path(os.environ[CACHE_VARIABLE]).resolve()
    workspace: Path = Path(os.environ['HARNESS_WORKSPACE']) if os.environ.get('HARNESS_WORKSPACE') \
        else HARNESS.parent.parent
    return (workspace / '.toolchain').resolve()


def directory_of(pin: Pin, root: Path) -> Path:
    return root / 'lld' / pin.sha256


def sums_entry(text: str, asset: str) -> str | None:
    """The checksum SHA256SUMS lists for asset (`<sha256>  <name>` or `<sha256> *<name>`), or None."""
    line: str
    for line in text.splitlines():
        parts: list[str] = line.split()
        if len(parts) == 2 and parts[1].lstrip('*') == asset:
            return parts[0].lower()
    return None


def download_with_gh(pin: Pin, gh: str, destination: Path) -> str:
    """The asset and SHA256SUMS through gh into destination; '' when done, else why not."""
    command: list[str] = [gh, 'release', 'download', pin.tag, '--repo', pin.repository, '--pattern', pin.asset,
                          '--pattern', SUMS, '--dir', str(destination), '--clobber']
    try:
        completed = subprocess.run(command, capture_output=True, text=True, check=False, timeout=900)
    except FileNotFoundError:
        return f'{gh} is not installed'
    except subprocess.TimeoutExpired:
        return f'{gh} release download timed out'
    if completed.returncode != 0:
        return f'{gh} release download failed: {(completed.stderr or completed.stdout).strip()}'
    return ''


def download_over_https(pin: Pin, url: str, destination: Path) -> str:
    """The asset and SHA256SUMS from the public release URLs; '' when done, else why not."""
    name: str
    for name in (pin.asset, SUMS):
        address: str = url.format(repository=pin.repository, tag=pin.tag, name=name)
        try:
            with urllib.request.urlopen(address, timeout=900) as response, (destination / name).open('wb') as out:
                shutil.copyfileobj(response, out)
        except (OSError, ValueError) as error:
            return f'{address}: {error}'
    return ''


def download(pin: Pin, gh: str, url: str, destination: Path) -> None:
    """The asset and SHA256SUMS into destination: through gh when it is installed and can, else over plain
    HTTPS from the public release. Neither is trusted: the checksums decide."""
    through_gh: str = download_with_gh(pin, gh, destination)
    if not through_gh:
        return
    over_https: str = download_over_https(pin, url, destination)
    if over_https:
        raise PinError(f'cannot download release {pin.tag} of {pin.repository}: {through_gh}; and over HTTPS, '
                       f'{over_https}. Check the network and that the release exists, or set HARNESS_LLD_OVERRIDE '
                       'to a local build (docs/patched-linker.md)')


def unpack(pin: Pin, asset: Path, destination: Path) -> Path:
    """ld64.lld from the asset, placed in destination; returns its path there."""
    program: Path = destination / PROGRAM
    if not pin.member:
        shutil.copyfile(asset, program)
    else:
        if not asset.name.endswith(ARCHIVE_SUFFIXES):
            raise PinError(f'{pin.asset} names a member ({pin.member}) but is not a .tar archive')
        unpacked: Path = destination / 'unpacked'
        unpacked.mkdir()
        try:
            with tarfile.open(asset) as archive:
                archive.extractall(unpacked, filter='data')
        except (tarfile.TarError, OSError) as error:
            raise PinError(f'cannot unpack {pin.asset}: {error}') from None
        found: Path = unpacked / pin.member
        if not found.is_file():
            raise PinError(f'{pin.asset} holds no {pin.member}')
        # A copy, not a link: lld picks its flavour by the name it is run as,
        # and the copy is what program_sha256 names.
        shutil.copyfile(found, program)
        shutil.rmtree(unpacked)
    program.chmod(0o755)
    return program


def fetch(pin: Pin, root: Path, gh: str, url: str = RELEASE_URL) -> Path:
    """The verified ld64.lld in the cache, downloading it once."""
    directory: Path = directory_of(pin, root)
    program: Path = directory / PROGRAM
    if program.is_file():
        found: str = file_sha256(program)
        if found == pin.program_sha256:
            return program
        raise PinError(f'the cached {program} has SHA-256 {found}, not the pinned {pin.program_sha256}: the cache '
                       f'was changed. Remove {directory} and configure again')
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root, prefix='.lld-') as scratch_name:
        scratch: Path = Path(scratch_name)
        download(pin, gh, url, scratch)
        asset: Path = scratch / pin.asset
        if not asset.is_file():
            raise PinError(f'release {pin.tag} of {pin.repository} has no asset {pin.asset}')
        found = file_sha256(asset)
        if found != pin.sha256:
            raise PinError(f'{pin.asset} from release {pin.tag} has SHA-256 {found}, not the pinned {pin.sha256} '
                           '(harness/toolchain.lock): refusing it')
        sums: Path = scratch / SUMS
        if not sums.is_file():
            raise PinError(f'release {pin.tag} of {pin.repository} has no {SUMS}')
        listed: str | None = sums_entry(sums.read_text(encoding='utf-8'), pin.asset)
        if listed != pin.sha256:
            raise PinError(f'the release\'s {SUMS} lists {pin.asset} as {listed}, not the pinned {pin.sha256}: the '
                           'release and harness/toolchain.lock disagree')
        staged: Path = scratch / 'staged'
        staged.mkdir()
        program_staged: Path = unpack(pin, asset, staged)
        found = file_sha256(program_staged)
        if found != pin.program_sha256:
            raise PinError(f'{PROGRAM} in {pin.asset} has SHA-256 {found}, not the pinned {pin.program_sha256}')
        directory.parent.mkdir(parents=True, exist_ok=True)
        if directory.exists():
            shutil.rmtree(directory)
        staged.rename(directory)
    return program


def check_override(pin: Pin, override: str) -> Path:
    """A local build in place of the download: pinned when it matches, else only with HARNESS_LLD_UNPINNED=1."""
    program: Path = Path(override).resolve()
    if not program.is_file():
        raise PinError(f'{OVERRIDE_VARIABLE} names {override}, which is not a file')
    if program.name != PROGRAM:
        raise PinError(f'{OVERRIDE_VARIABLE} names {override}; the program must be named {PROGRAM} (lld picks its '
                       'flavour by its name)')
    found: str = file_sha256(program)
    if found == pin.program_sha256:
        return program
    if os.environ.get(UNPINNED_VARIABLE) == '1':
        print(f'pinned_lld: WARNING: UNPINNED LINKER {program} (SHA-256 {found}, the pin is '
              f'{pin.program_sha256}); accepted because {UNPINNED_VARIABLE}=1. Do not publish what it links',
              file=sys.stderr)
        return program
    raise PinError(f'{OVERRIDE_VARIABLE} names {program}, whose SHA-256 {found} is not the pinned '
                   f'{pin.program_sha256} (harness/toolchain.lock). Use the pinned build, or set '
                   f'{UNPINNED_VARIABLE}=1 to link with it unpinned')


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description='Fetch, verify and cache the pinned, patched ld64.lld.')
    parser.add_argument('action', choices=('path', 'ci-outputs'))
    parser.add_argument('--host', choices=HOSTS, default=DEFAULT_HOST)
    parser.add_argument('--lock', default=str(LOCK))
    parser.add_argument('--cache', default=None)
    parser.add_argument('--gh', default='gh')
    parser.add_argument('--url', default=RELEASE_URL, help='the release download address, with {repository}, '
                        '{tag} and {name} (default: GitHub\'s)')
    parser.add_argument('--override', default=None)
    arguments = parser.parse_args(argv)
    try:
        pin: Pin = load_pin(Path(arguments.lock), arguments.host)
        root: Path = cache_root(arguments.cache)
        if arguments.action == 'ci-outputs':
            directory: Path = directory_of(pin, root)
            workspace: str = os.environ.get('HARNESS_WORKSPACE', '')
            shown: str = str(directory)
            if workspace and directory.is_relative_to(Path(workspace).resolve()):
                shown = directory.relative_to(Path(workspace).resolve()).as_posix()
            print('sha256=' + pin.sha256)
            print('directory=' + shown)
            return 0
        override: str = arguments.override if arguments.override is not None else \
            os.environ.get(OVERRIDE_VARIABLE, '')
        program: Path = check_override(pin, override) if override else fetch(pin, root, arguments.gh, arguments.url)
    except PinError as error:
        print('pinned_lld: ' + str(error), file=sys.stderr)
        return 1
    print(program)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
