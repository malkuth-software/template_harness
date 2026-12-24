#!/usr/bin/env python3
"""Fetch, verify and install the LLVM C++ runtimes harness/toolchain.lock pins; pack a new release of them.

The runtimes (build_declared_macos_runtimes.py, build_linux_runtimes.py) take ten to
twenty minutes to build cold, so CI and local machines take them from a
checksum-pinned release instead, as they take the patched ld64.lld
(pinned_lld.py): built once by the integrator, published as release assets
with SHA256SUMS, pinned in the lock, fetched and checked everywhere.

The lock pins a runtime per directory name (runtime_recipe.py directory):

  [runtime."llvm-23.1.7-macos14"]
  repository         the GitHub repository whose release holds the asset
  tag                the release tag
  asset              the .tar.xz holding <directory>/ (the prefix, with its runtime-manifest.json)
  sha256             SHA-256 of the asset (the release's SHA256SUMS must agree)
  recipe             runtime_recipe.py digest of the runtime: a pin whose recipe is not the harness's
                     current one is refused (publish a new release for the new recipe)
  c_library_version  Linux only: the C library version it was built on; a host must have it or a newer one

Actions:
  status    exit 0 and print the pin when this host's runtime is pinned, exit 3 when none is (the
            caller builds it, and says so), exit 1 when the pin is unusable
  install   --prefix DIR: the pinned asset fetched (gh, else plain HTTPS from the public release),
            checked against sha256 and SHA256SUMS, cached at <cache>/runtime/<sha256>/, unpacked,
            its payload checked against its manifest, runtime-release.json written beside it, and
            put at DIR (replacing what was there)
  ci        prints pinned=, directory=, recipe= and key= and path= (path under --workspace-prefix):
            the cache key names the asset's sha256 when pinned, else the recipe digest (and on Linux
            the C library version); nothing else moves it. An unpinned macOS runtime on a Mac is the
            Mac-host proofs' (build_macos_runtimes.py), keyed by runtime_recipe.MAC_HOST_RECIPE's digest
  pack      --prefix DIR --output OUT --repository R --tag T: writes OUT/<directory>-<arch or
            target>.tar.xz from a built runtime (reproducible: sorted, owner 0, time 0), adds it to
            OUT/SHA256SUMS, and prints the lock table to add; a macOS runtime must be the
            declaration-built one of toolchain.lock's [macos_declarations] commit

Every failure exits 1 with what to do; nothing falls back to building silently. Options: --lock FILE,
--cache DIR (HARNESS_TOOLCHAIN_CACHE, else <workspace>/.toolchain), --gh PROGRAM, --url TEMPLATE,
--directory NAME (default: this host's). Standard library only; Python 3.11 or later.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import io
import json
import lzma
import os
from pathlib import Path
import platform
import shutil
import sys
import tarfile
import tempfile

if sys.version_info < (3, 11):
    print('pinned_runtime: needs Python 3.11 or later (tomllib); this is ' + sys.version.split()[0], file=sys.stderr)
    sys.exit(2)

import tomllib  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import linux_runtime_manifest  # noqa: E402
import macos_runtime_manifest  # noqa: E402
import pinned_lld  # noqa: E402
import runtime_recipe  # noqa: E402

LOCK: Path = pinned_lld.LOCK
SUMS: str = pinned_lld.SUMS
MANIFEST: str = 'runtime-manifest.json'
RELEASE_RECORD: str = macos_runtime_manifest.RELEASE_RECORD
FIELDS: tuple[str, ...] = ('repository', 'tag', 'asset', 'sha256', 'recipe')
UNPINNED: int = 3


class PinError(Exception):
    """A fetch or verification failure; the message says what to do."""


@dataclass(frozen=True)
class RuntimePin:
    directory: str
    repository: str
    tag: str
    asset: str
    sha256: str
    recipe: str
    c_library_version: str


def load_pin(lock: Path, directory: str) -> RuntimePin | None:
    """[runtime."<directory>"] of the lock, or None when it pins none; refuses a malformed pin, and a pin made
    for another recipe than the harness's current one."""
    try:
        document: dict[str, object] = tomllib.loads(lock.read_text(encoding='utf-8'))
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise PinError(f'cannot read {lock}: {error}') from None
    runtimes: object = document.get('runtime', {})
    if not isinstance(runtimes, dict):
        raise PinError(f'{lock}: runtime must be a table of tables')
    table: object = runtimes.get(directory)
    if table is None:
        return None
    if not isinstance(table, dict):
        raise PinError(f'{lock}: [runtime."{directory}"] must be a table')
    values: dict[str, str] = {}
    field: str
    for field in FIELDS + ('c_library_version',):
        value: object = table.get(field, '' if field == 'c_library_version' else None)
        if not isinstance(value, str) or (field != 'c_library_version' and not value):
            raise PinError(f'{lock}: [runtime."{directory}"] {field} must be a non-empty string')
        if pinned_lld.PLACEHOLDER in value:
            raise PinError(f'{lock}: [runtime."{directory}"] {field} holds a placeholder; pin a published release')
        values[field] = value
    if len(values['sha256']) != 64 or any(character not in '0123456789abcdef' for character in values['sha256']):
        raise PinError(f'{lock}: [runtime."{directory}"] sha256 must be 64 lower-case hexadecimal digits')
    current: str = runtime_recipe.digest(directory)
    if values['recipe'] != current:
        raise PinError(f'{lock}: [runtime."{directory}"] was published for recipe {values["recipe"]}, but the '
                       f'harness\'s recipe is now {current} (runtime_recipe.py): build and publish the runtime '
                       'again (docs/runtime-release.md) and pin that release')
    if directory.endswith(('-glibc', '-musl')) and not values['c_library_version']:
        raise PinError(f'{lock}: [runtime."{directory}"] needs c_library_version (the C library it was built on)')
    pin: RuntimePin = RuntimePin(directory=directory, **values)
    return pin


def check_c_library(pin: RuntimePin) -> None:
    """A Linux runtime needs the C library it was built on, or a newer one, on this host."""
    if not pin.c_library_version:
        return
    library: str = linux_runtime_manifest.c_library()
    here: str = runtime_recipe.c_library_version(library)
    if not here or runtime_recipe.version_tuple(here) < runtime_recipe.version_tuple(pin.c_library_version):
        raise PinError(f'{pin.directory} was built on {library} {pin.c_library_version}; this host has '
                       f'{here or "an unknown version"}. Build the runtime here instead (harness/'
                       'build_linux_runtimes.py)')


def fetch_asset(pin: RuntimePin, root: Path, gh: str, url: str) -> Path:
    """The verified asset in the cache, downloading it once (pinned_lld's transport and checks)."""
    directory: Path = root / 'runtime' / pin.sha256
    asset: Path = directory / pin.asset
    if asset.is_file():
        found: str = pinned_lld.file_sha256(asset)
        if found == pin.sha256:
            return asset
        raise PinError(f'the cached {asset} has SHA-256 {found}, not the pinned {pin.sha256}: the cache was '
                       f'changed. Remove {directory} and install again')
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root, prefix='.runtime-') as scratch_name:
        scratch: Path = Path(scratch_name)
        through_gh: str = pinned_lld.download_with_gh(pin, gh, scratch)  # type: ignore[arg-type]
        if through_gh:
            over_https: str = pinned_lld.download_over_https(pin, url, scratch)  # type: ignore[arg-type]
            if over_https:
                raise PinError(f'cannot download release {pin.tag} of {pin.repository}: {through_gh}; and over '
                               f'HTTPS, {over_https}. Check the network and that the release exists')
        downloaded: Path = scratch / pin.asset
        if not downloaded.is_file():
            raise PinError(f'release {pin.tag} of {pin.repository} has no asset {pin.asset}')
        found = pinned_lld.file_sha256(downloaded)
        if found != pin.sha256:
            raise PinError(f'{pin.asset} from release {pin.tag} has SHA-256 {found}, not the pinned {pin.sha256} '
                           '(harness/toolchain.lock): refusing it')
        sums: Path = scratch / SUMS
        if not sums.is_file():
            raise PinError(f'release {pin.tag} of {pin.repository} has no {SUMS}')
        listed: str | None = pinned_lld.sums_entry(sums.read_text(encoding='utf-8'), pin.asset)
        if listed != pin.sha256:
            raise PinError(f'the release\'s {SUMS} lists {pin.asset} as {listed}, not the pinned {pin.sha256}: the '
                           'release and harness/toolchain.lock disagree')
        directory.mkdir(parents=True, exist_ok=True)
        downloaded.rename(asset)
    return asset


def payload_of(directory: str, prefix: Path) -> dict[str, str]:
    """The payload hashes of a runtime prefix, by its manifest module."""
    if runtime_recipe.is_macos_directory(directory):
        return macos_runtime_manifest.payload_hashes(prefix)
    return linux_runtime_manifest.payload_hashes(prefix)


def install(pin: RuntimePin, prefix: Path, root: Path, gh: str, url: str) -> Path:
    """The pinned runtime at prefix: fetched, checked, unpacked, its payload checked against its manifest."""
    check_c_library(pin)
    asset: Path = fetch_asset(pin, root, gh, url)
    prefix = prefix.resolve()
    prefix.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=prefix.parent, prefix='.runtime-') as scratch_name:
        scratch: Path = Path(scratch_name)
        try:
            with tarfile.open(asset, 'r:xz') as archive:
                names: list[str] = archive.getnames()
                outside: list[str] = [name for name in names if name.split('/')[0] != pin.directory]
                if outside:
                    raise PinError(f'{pin.asset} holds {outside[0]}, outside {pin.directory}/')
                archive.extractall(scratch, filter='data')
        except (tarfile.TarError, OSError, lzma.LZMAError) as error:
            raise PinError(f'cannot unpack {pin.asset}: {error}') from None
        staged: Path = scratch / pin.directory
        manifest: Path = staged / MANIFEST
        if not manifest.is_file():
            raise PinError(f'{pin.asset} holds no {pin.directory}/{MANIFEST}')
        recorded: object = json.loads(manifest.read_text(encoding='utf-8'))
        try:
            payload: dict[str, str] = payload_of(pin.directory, staged)
        except RuntimeError as error:
            raise PinError(f'{pin.asset}: {error}') from None
        if not isinstance(recorded, dict) or recorded.get('payload_sha256') != payload:
            raise PinError(f'{pin.asset}: the payload does not match its {MANIFEST}')
        record: dict[str, str] = {'repository': pin.repository, 'tag': pin.tag, 'asset': pin.asset,
                                  'sha256': pin.sha256, 'recipe': pin.recipe}
        (staged / RELEASE_RECORD).write_text(json.dumps(record, indent=2) + '\n', encoding='utf-8')
        if prefix.exists():
            shutil.rmtree(prefix)
        staged.rename(prefix)
    return prefix


def asset_name(directory: str) -> str:
    """The release asset of a runtime: its directory name, with the macOS architecture added."""
    if runtime_recipe.is_macos_directory(directory):
        return directory + '-' + runtime_recipe.MACOS_ARCHITECTURE + '.tar.xz'
    return directory + '.tar.xz'


def reproducible(info: tarfile.TarInfo) -> tarfile.TarInfo:
    """An archive entry without the packer's owner or times."""
    info.uid = 0
    info.gid = 0
    info.uname = ''
    info.gname = ''
    info.mtime = 0
    return info


def listed_name(line: str) -> str:
    """The file a SHA256SUMS line names."""
    result: str = line.split()[-1]
    return result


def pack(prefix: Path, output: Path, repository: str, tag: str) -> str:
    """OUT/<asset> from a built runtime, listed in OUT/SHA256SUMS; returns the lock table to add."""
    prefix = prefix.resolve()
    directory: str = prefix.name
    recipe: str = runtime_recipe.digest(directory)
    if (prefix / RELEASE_RECORD).exists():
        raise PinError(f'{prefix} came from a release ({RELEASE_RECORD}); pack a runtime built here')
    if directory == runtime_recipe.MACOS_DIRECTORY:
        # What ships for macOS is the declaration-built runtime of the lock's STXlib commit (the recipe).
        if not macos_runtime_manifest.declared(prefix):
            raise PinError(f'{prefix} was built on a Mac (the Mac-host recipe); pack the declaration-built runtime '
                           '(build_declared_macos_runtimes.py)')
        commit: str = runtime_recipe.macos_declarations()[1]
        built: str = macos_runtime_manifest.declared_sdk(prefix)
        if built != macos_runtime_manifest.DECLARED_SDK_PREFIX + commit:
            raise PinError(f'{prefix} was built from {built}, not toolchain.lock\'s [macos_declarations] {commit}')
    recorded: object = json.loads((prefix / MANIFEST).read_text(encoding='utf-8'))
    if not isinstance(recorded, dict) or recorded.get('payload_sha256') != payload_of(directory, prefix):
        raise PinError(f'{prefix}: the payload does not match its {MANIFEST}; build it again')
    output.mkdir(parents=True, exist_ok=True)
    name: str = asset_name(directory)
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w', format=tarfile.PAX_FORMAT) as archive:
        path: Path
        for path in [prefix] + sorted(prefix.rglob('*')):
            archive.add(path, arcname=(Path(directory) / path.relative_to(prefix)).as_posix(), recursive=False,
                        filter=reproducible)
    (output / name).write_bytes(lzma.compress(buffer.getvalue(), preset=9))
    sha256: str = pinned_lld.file_sha256(output / name)
    sums: Path = output / SUMS
    lines: list[str] = [line for line in (sums.read_text(encoding='utf-8').splitlines() if sums.is_file() else [])
                        if not line.endswith('  ' + name)]
    lines.append(sha256 + '  ' + name)
    sums.write_text('\n'.join(sorted(lines, key=listed_name)) + '\n', encoding='utf-8')
    table: list[str] = [f'[runtime."{directory}"]', f'repository = "{repository}"', f'tag = "{tag}"',
                        f'asset = "{name}"', f'sha256 = "{sha256}"', f'recipe = "{recipe}"']
    if directory.endswith(('-glibc', '-musl')):
        library: str = directory.rsplit('-', 1)[1]
        table.append(f'c_library_version = "{runtime_recipe.c_library_version(library)}"')
    return '\n'.join(table) + '\n'


def ci_lines(pin: RuntimePin | None, directory: str, workspace_prefix: str) -> list[str]:
    """The CI outputs: the cache key names only what goes into the runtime (the module's note)."""
    mac_host: bool = pin is None and directory == runtime_recipe.MACOS_DIRECTORY and platform.system() == 'Darwin'
    recipe: str = runtime_recipe.digest(runtime_recipe.MAC_HOST_RECIPE if mac_host else directory)
    if pin is not None:
        key: str = 'llvm-runtime-' + directory + '-' + pin.sha256[:16]
    else:
        key = 'llvm-runtime-' + directory + ('-mac-host' if mac_host else '') + '-r' + recipe
        if directory.endswith(('-glibc', '-musl')):
            library: str = directory.rsplit('-', 1)[1]
            key += '-' + library + (runtime_recipe.c_library_version(library) or 'unknown')
    path: str = (workspace_prefix.rstrip('/') + '/' if workspace_prefix else '') + '.build/toolchain/' + directory
    result: list[str] = ['pinned=' + ('true' if pin is not None else 'false'), 'directory=' + directory,
                         'recipe=' + recipe, 'key=' + key, 'path=' + path]
    return result


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description='Fetch, verify and install the pinned LLVM runtimes.')
    parser.add_argument('action', choices=('status', 'install', 'ci', 'pack'))
    parser.add_argument('--lock', default=str(LOCK))
    parser.add_argument('--cache', default=None)
    parser.add_argument('--gh', default='gh')
    parser.add_argument('--url', default=pinned_lld.RELEASE_URL)
    parser.add_argument('--directory', default=None)
    parser.add_argument('--prefix', default=None)
    parser.add_argument('--workspace-prefix', default='')
    parser.add_argument('--output', default=None)
    parser.add_argument('--repository', default='malkuth-software/toolchain-cache')
    parser.add_argument('--tag', default=None)
    arguments = parser.parse_args(argv)
    try:
        if arguments.action == 'pack':
            if not arguments.prefix or not arguments.output or not arguments.tag:
                parser.error('pack needs --prefix, --output and --tag')
            print(pack(Path(arguments.prefix), Path(arguments.output), arguments.repository, arguments.tag), end='')
            return 0
        directory: str = arguments.directory or runtime_recipe.host_directory()
        pin: RuntimePin | None = load_pin(Path(arguments.lock), directory)
        if arguments.action == 'ci':
            print('\n'.join(ci_lines(pin, directory, arguments.workspace_prefix)))
            return 0
        if pin is None:
            print(f'pinned_runtime: harness/toolchain.lock pins no runtime {directory}; it is built here '
                  '(build_macos_runtimes.py or build_linux_runtimes.py)', file=sys.stderr)
            return UNPINNED
        if arguments.action == 'status':
            print(f'{directory}: release {pin.tag} of {pin.repository}, {pin.asset} {pin.sha256}')
            return 0
        if not arguments.prefix:
            parser.error('install needs --prefix')
        installed: Path = install(pin, Path(arguments.prefix), pinned_lld.cache_root(arguments.cache), arguments.gh,
                                  arguments.url)
    except PinError as error:
        print('pinned_runtime: ' + str(error), file=sys.stderr)
        return 1
    print(installed)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
