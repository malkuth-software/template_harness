"""Unit tests for pinned_toolchain.py: every host imports our own LLVM package by SHA-256.

Properties (packages come from file:// addresses; nothing touches the network):
  T1  the shipped lock has a [toolchain."<host>"] table for every host, all from
      malkuth-software/toolchain-cache, named llvm-<release>-<vendor>-<host>.tar.zst, for the
      release compiler_identity.VERSION names; macos-arm64 is published (it loads, its patch-set digest
      well formed), every other host still holds PLACEHOLDER and loads as None;
  T2  a table that is missing (when required), mistyped, has a malformed sha256 or patch-set digest, a
      misnamed asset or no size is refused, naming it; an absent table not required is None;
  T3  a published package is fetched, verified, unpacked and stamped; a second call reuses it without
      a download; a changed tree, a manifest naming another host or patch set, or a download of other
      bytes is refused or fetched again;
  T4  host_of maps every platform.system()/machine()/C-library combination we build on, and refuses others;
  T5  linux_llvm.py takes the published package for its host for every command (cache-key keys on its
      SHA-256), and keeps the official archive while the table is a placeholder;
  T6  every workflow job of this checkout that installs a pinned package (`pinned_toolchain.py ... path`)
      restores the pinned-toolchain cache before it and saves it after, and no workflow installs
      Homebrew's llvm@23 or lld@23 any more.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import compiler_identity  # noqa: E402
import linux_llvm  # noqa: E402
import pinned_toolchain  # noqa: E402

PATCHSET: str = 'ab' * 32
PUBLISHED: frozenset[str] = frozenset({'macos-arm64'})


def table(host: str, sha256: str, size: int, **overrides: object) -> str:
    fields: dict[str, object] = {'repository': 'malkuth-software/toolchain-cache', 'tag': 'llvm-23.1.7-gf1',
                                 'asset': f'llvm-23.1.7-gf1-{host}.tar.zst', 'sha256': sha256, 'bytes': size,
                                 'release': '23.1.7', 'vendor': 'gf1', 'patchset': PATCHSET}
    fields.update(overrides)
    lines: list[str] = [f'[toolchain."{host}"]']
    key: str
    value: object
    for key, value in fields.items():
        lines.append(f'{key} = {value}' if isinstance(value, int) else f'{key} = "{value}"')
    return '\n'.join(lines) + '\n'


def make_package(directory: Path, host: str, manifest: dict[str, object] | None = None) -> Path:
    """A tiny package: one top directory with toolchain.json and bin/clang, as tar.zst."""
    top: str = f'llvm-23.1.7-gf1-{host}'
    tree: Path = directory / 'tree' / top
    (tree / 'bin').mkdir(parents=True)
    (tree / 'bin' / 'clang').write_text('#!/bin/sh\n', encoding='utf-8')
    record: dict[str, object] = manifest or {'host': host, 'release': '23.1.7', 'patchset': PATCHSET}
    (tree / 'toolchain.json').write_text(json.dumps(record), encoding='utf-8')
    tar_path: Path = directory / f'{top}.tar'
    with tarfile.open(tar_path, 'w') as archive:
        archive.add(tree, arcname=top)
    package: Path = directory / f'{top}.tar.zst'
    subprocess.run(['zstd', '-q', '-f', str(tar_path), '-o', str(package)], check=True)
    shutil.rmtree(directory / 'tree')
    tar_path.unlink()
    return package


def published(lock: Path, host: str, package: Path) -> pinned_toolchain.Package:
    data: bytes = package.read_bytes()
    lock.write_text(table(host, hashlib.sha256(data).hexdigest(), len(data)), encoding='utf-8')
    loaded: pinned_toolchain.Package | None = pinned_toolchain.load(lock, host)
    assert loaded is not None
    return loaded


@unittest.skipUnless(shutil.which('zstd'), 'zstd is not installed')
class PackageCase(unittest.TestCase):
    def setUp(self) -> None:
        self.scratch = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.scratch, True)
        self.url_patch = contextlib.ExitStack()
        self.addCleanup(self.url_patch.close)

    def serve(self, package_path: Path) -> None:
        """Make every Package.url the file:// address of package_path."""
        original = pinned_toolchain.Package.url
        pinned_toolchain.Package.url = property(lambda _self: package_path.as_uri())  # type: ignore[assignment]
        self.url_patch.callback(setattr, pinned_toolchain.Package, 'url', original)


class ShippedLock(unittest.TestCase):
    def test_t1_every_host_pinned_unpublished(self) -> None:
        document: dict[str, object] = tomllib.loads(linux_llvm.LOCK.read_text(encoding='utf-8'))
        tables: dict[str, dict[str, object]] = document['toolchain']  # type: ignore[assignment]
        self.assertEqual(sorted(tables), sorted(pinned_toolchain.HOSTS))
        host: str
        for host in pinned_toolchain.HOSTS:
            entry: dict[str, object] = tables[host]
            self.assertEqual(entry['repository'], 'malkuth-software/toolchain-cache')
            self.assertEqual(entry['release'], compiler_identity.VERSION)
            self.assertEqual(entry['asset'], f'llvm-{entry["release"]}-{entry["vendor"]}-{host}.tar.zst')
            self.assertEqual(entry['tag'], f'llvm-{entry["release"]}-{entry["vendor"]}')
            loaded: pinned_toolchain.Package | None = pinned_toolchain.load(linux_llvm.LOCK, host)
            if host in PUBLISHED:
                self.assertIsNotNone(loaded, host)
            else:
                self.assertIsNone(loaded, host)


class Refusals(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.lock = self.directory / 'toolchain.lock'

    def refused(self, text: str, host: str = 'linux-x64-gnu') -> str:
        self.lock.write_text(text, encoding='utf-8')
        with self.assertRaises(linux_llvm.PinError) as caught:
            pinned_toolchain.load(self.lock, host)
        return str(caught.exception)

    def test_t2_malformed_tables_refused(self) -> None:
        good: str = 'cd' * 32
        self.assertIn('no [toolchain."linux-x64-gnu"]', self.refused(''))
        self.assertIn('sha256', self.refused(table('linux-x64-gnu', 'CD' * 32, 10)))
        self.assertIn('sha256', self.refused(table('linux-x64-gnu', good[:-1], 10)))
        self.assertIn('patchset', self.refused(table('linux-x64-gnu', good, 10, patchset='xyz')))
        self.assertIn('asset', self.refused(table('linux-x64-gnu', good, 10, asset='llvm.tar.zst')))
        self.assertIn('asset', self.refused(table('linux-x64-gnu', good, 0)))
        self.assertIn('bytes', self.refused(table('linux-x64-gnu', good, 10).replace('bytes = 10', 'bytes = "10"')))
        self.assertIn('unknown toolchain host', self.refused(table('linux-x64-gnu', good, 10), host='linux-x86'))

    def test_t2_placeholder_and_absent(self) -> None:
        self.lock.write_text(table('windows-x64', 'PLACEHOLDER', 0, patchset='PLACEHOLDER'), encoding='utf-8')
        self.assertIsNone(pinned_toolchain.load(self.lock, 'windows-x64'))
        self.assertIsNone(pinned_toolchain.load(self.lock, 'macos-arm64', required=False))
        good: str = 'cd' * 32
        self.lock.write_text(table('macos-arm64', good, 10), encoding='utf-8')
        loaded = pinned_toolchain.load(self.lock, 'macos-arm64')
        assert loaded is not None
        self.assertEqual(loaded.url, 'https://github.com/malkuth-software/toolchain-cache/releases/download/'
                                     'llvm-23.1.7-gf1/llvm-23.1.7-gf1-macos-arm64.tar.zst')
        self.assertEqual(pinned_toolchain.cache_key(loaded), 'toolchain-v1-macos-arm64-' + good[:16])


class Fetch(PackageCase):
    def test_t3_fetch_unpack_reuse_and_tamper(self) -> None:
        host: str = 'windows-x64'
        package_path: Path = make_package(self.scratch / 'serve', host)
        self.serve(package_path)
        package = published(self.scratch / 'toolchain.lock', host, package_path)
        root: Path = self.scratch / 'cache'
        prefix: Path = pinned_toolchain.ensure(package, root, None)
        self.assertEqual(prefix, pinned_toolchain.prefix_of(package, root))
        self.assertTrue((prefix / 'bin' / 'clang').is_file())
        self.assertTrue(pinned_toolchain.stamped(prefix, package))
        # Reuse: with the served file gone, a stamped prefix needs no download.
        moved: Path = package_path.with_suffix('.away')
        package_path.rename(moved)
        self.assertEqual(pinned_toolchain.ensure(package, root, None), prefix)
        # A changed tree is fetched again (and fails while nothing is served).
        (prefix / 'bin' / 'clang').write_text('changed', encoding='utf-8')
        self.assertFalse(pinned_toolchain.stamped(prefix, package))
        with self.assertRaises(linux_llvm.PinError):
            pinned_toolchain.ensure(package, root, None)
        moved.rename(package_path)
        self.assertTrue(pinned_toolchain.stamped(pinned_toolchain.ensure(package, root, None), package))
        # Other bytes under the pinned name are refused.
        package_path.write_bytes(package_path.read_bytes() + b'\0')
        shutil.rmtree(prefix)
        with self.assertRaises(linux_llvm.PinError):
            pinned_toolchain.ensure(package, root, None)
        self.assertFalse(prefix.exists())

    def test_t3_manifest_must_match(self) -> None:
        host: str = 'macos-arm64'
        package_path: Path = make_package(self.scratch / 'serve', host,
                                          {'host': host, 'release': '23.1.7', 'patchset': 'ef' * 32})
        self.serve(package_path)
        package = published(self.scratch / 'toolchain.lock', host, package_path)
        with self.assertRaises(linux_llvm.PinError) as caught:
            pinned_toolchain.ensure(package, self.scratch / 'cache', None)
        self.assertIn('patch set', str(caught.exception))
        self.assertFalse(pinned_toolchain.prefix_of(package, self.scratch / 'cache').exists())


class Hosts(unittest.TestCase):
    def test_t4_host_of(self) -> None:
        cases: list[tuple[str, str, bool, str]] = [
            ('Darwin', 'arm64', False, 'macos-arm64'), ('Linux', 'x86_64', False, 'linux-x64-gnu'),
            ('Linux', 'aarch64', False, 'linux-arm64-gnu'), ('Linux', 'x86_64', True, 'linux-x64-musl'),
            ('Linux', 'aarch64', True, 'linux-arm64-musl'), ('Linux', 'x64', False, 'linux-x64-gnu'),
            ('Windows', 'AMD64', False, 'windows-x64'), ('Windows', 'ARM64', False, 'windows-arm64')]
        system: str
        machine: str
        musl: bool
        expected: str
        for system, machine, musl, expected in cases:
            self.assertEqual(pinned_toolchain.host_of(system, machine, musl), expected)
            self.assertIn(expected, pinned_toolchain.HOSTS)
        for system, machine in (('Darwin', 'x86_64'), ('Linux', 'riscv64'), ('FreeBSD', 'amd64')):
            with self.assertRaises(linux_llvm.PinError):
                pinned_toolchain.host_of(system, machine, False)


class Delegation(PackageCase):
    def run_linux_llvm(self, lock: Path, *arguments: str) -> tuple[int, str]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            status: int = linux_llvm.main([*arguments, '--lock', str(lock), '--arch', 'x64',
                                           '--cache', str(self.scratch / 'cache')])
        return status, output.getvalue()

    def test_t5_linux_llvm_takes_published_package(self) -> None:
        host: str = pinned_toolchain.linux_host('x64')
        lock: Path = self.scratch / 'toolchain.lock'
        good: str = 'cd' * 32
        lock.write_text(linux_llvm.LOCK.read_text(encoding='utf-8').split('[toolchain.')[0], encoding='utf-8')
        fallback_status, fallback = self.run_linux_llvm(lock, 'cache-key')
        self.assertEqual(fallback_status, 0)
        self.assertNotIn('toolchain-v1-', fallback)
        lock.write_text(lock.read_text(encoding='utf-8') + '\n' + table(host, good, 10), encoding='utf-8')
        status, output = self.run_linux_llvm(lock, 'cache-key')
        self.assertEqual(status, 0)
        self.assertIn(f'key=toolchain-v1-{host}-{good[:16]}', output)
        package_path: Path = make_package(self.scratch / 'serve', host)
        self.serve(package_path)
        data: bytes = package_path.read_bytes()
        lock.write_text(lock.read_text(encoding='utf-8').replace(good, hashlib.sha256(data).hexdigest())
                        .replace('bytes = 10', f'bytes = {len(data)}'), encoding='utf-8')
        status, output = self.run_linux_llvm(lock, 'path')
        self.assertEqual(status, 0)
        self.assertTrue((Path(output.strip()) / 'bin' / 'clang').is_file())


class Workflows(unittest.TestCase):
    def test_t6_installing_jobs_restore_and_save_the_cache(self) -> None:
        root: Path = linux_llvm.HARNESS.parent
        # The harness's own workflows, or (a copy inside a product, as in the devkit) the product's
        # workflows and composite actions.
        github: Path = root / '.github' if (root / '.github' / 'workflows').is_dir() else root.parent / '.github'
        files: list[Path] = sorted((github / 'workflows').glob('*.yml')) + sorted(github.glob('actions/*/action.yml'))
        if not files:
            self.skipTest('no workflows in this checkout')
        installs: re.Pattern[str] = re.compile(r'pinned_toolchain\.py"? path ')
        jobs: re.Pattern[str] = re.compile(r'^  [A-Za-z0-9_-]+:\n', re.MULTILINE)
        found: int = 0
        path: Path
        for path in files:
            text: str = path.read_text(encoding='utf-8')
            self.assertIsNone(re.search(r'brew install[^\n]*\b(llvm|lld)@23\b', text),
                              f'{path.name} installs Homebrew\'s LLVM; CI uses the pinned package')
            groups: list[list[str]]
            if path.name == 'action.yml':
                groups = [re.split(r'\n    - ', text.split('\n  steps:\n', 1)[-1])]
            elif '\njobs:\n' in text:
                groups = [re.split(r'\n      - ', job) for job in jobs.split(text.split('\njobs:\n', 1)[1])]
            else:
                continue
            steps: list[str]
            for steps in groups:
                index: int
                step: str
                for index, step in enumerate(steps):
                    run: str = step.split('run:', 1)[1] if 'run:' in step else ''
                    if not installs.search(run):
                        continue
                    found += 1
                    first: str = step.strip().splitlines()[0]
                    self.assertTrue(any('actions/cache/restore' in earlier and re.search(r'id: pinned-toolchain\n', earlier)
                                        for earlier in steps[:index]),
                                    f'{path.name}: a job installs the pinned toolchain without restoring its cache '
                                    f'first: {first}')
                    self.assertTrue(any('actions/cache/save' in later and 'steps.pinned-toolchain-key.outputs.key' in later
                                        for later in steps[index + 1:]),
                                    f'{path.name}: a job installs the pinned toolchain without saving its cache on a '
                                    f'miss: {first}')
        self.assertGreater(found, 0)


if __name__ == '__main__':
    unittest.main()
