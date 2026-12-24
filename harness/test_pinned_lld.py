"""Unit tests for pinned_lld.py: the patched ld64.lld is fetched, checked and cached, or the configure stops.

Properties (a stand-in gh serves a release from a directory; only the opt-in P9 touches the network):
  P1  a lock with a placeholder, a missing field or a malformed checksum is refused, naming it;
  P2  a bare asset is fetched once, checked against sha256 and SHA256SUMS, cached at
      <cache>/lld/<sha256>/ld64.lld, and reused without gh afterwards;
  P3  an archive asset is unpacked and its member checked against program_sha256;
  P4  a wrong asset checksum, a SHA256SUMS that disagrees or lacks the asset, a missing
      asset, and a download that fails both through gh and over HTTPS each exit 1 with a
      message, and nothing is cached;
  P5  a cached copy that changed is refused, not refetched silently;
  P6  an override matching program_sha256 is used; one that does not is refused, unless
      HARNESS_LLD_UNPINNED=1, which accepts it with a warning; it must be named ld64.lld;
  P8  without gh, or when gh cannot (not logged in), the asset and SHA256SUMS come over plain
      HTTPS from the public release, under the same checks;
  P7  ci-outputs prints the cache key (the asset's sha256) and the directory relative to
      the workspace;
  P9  (opt-in, HARNESS_NETWORK_TESTS=1) the shipped lock fetches the published
      lld-23.1.7-gf1 over plain HTTPS and both checksums verify.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import os
from pathlib import Path
import sys
import tarfile
import tempfile
import textwrap
import unittest
from unittest import mock

import pinned_lld

PROGRAM_BYTES: bytes = b'#!/bin/sh\necho "LLD 23.1.7 (patched: llvm/llvm-project#225055)"\n'
PROGRAM_SHA: str = hashlib.sha256(PROGRAM_BYTES).hexdigest()


def lock_text(asset: str, sha256: str, member: str = '', program_sha256: str = PROGRAM_SHA,
              tag: str = 'lld-23.1.7-gf1') -> str:
    return textwrap.dedent(f'''\
        schema = 1

        [lld]
        repository = "malkuth-software/toolchain-cache"
        tag = "{tag}"
        asset = "{asset}"
        sha256 = "{sha256}"
        member = "{member}"
        program_sha256 = "{program_sha256}"
        release = "23.1.7"
        patches = ["llvm/llvm-project#225055"]
        ''')


class Release:
    """A scratch tree: a release directory a stand-in gh copies from, a lock, a cache."""

    def __init__(self, root: Path) -> None:
        self.root: Path = root
        self.assets: Path = root / 'release'
        self.assets.mkdir()
        self.cache: Path = root / 'workspace' / '.toolchain'
        self.lock: Path = root / 'toolchain.lock'
        self.calls: Path = root / 'gh-calls'
        self.gh: Path = root / 'gh'
        self.gh.write_text(textwrap.dedent(f'''\
            #!{sys.executable}
            import shutil, sys
            from pathlib import Path
            with open({str(self.calls)!r}, 'a') as calls:
                calls.write(' '.join(sys.argv[1:]) + '\\n')
            failure = Path({str(root / 'gh-fails')!r})
            if failure.exists():
                sys.stderr.write(failure.read_text())
                sys.exit(1)
            arguments = sys.argv[1:]
            patterns = [arguments[i + 1] for i, a in enumerate(arguments) if a == '--pattern']
            destination = Path(arguments[arguments.index('--dir') + 1])
            for name in patterns:
                source = Path({str(self.assets)!r}) / name
                if source.exists():
                    shutil.copyfile(source, destination / name)
            '''), encoding='utf-8')
        self.gh.chmod(0o755)

    def publish(self, name: str, data: bytes, listed: str | None = None) -> str:
        (self.assets / name).write_bytes(data)
        digest: str = hashlib.sha256(data).hexdigest()
        (self.assets / 'SHA256SUMS').write_text(f'{listed or digest}  {name}\n', encoding='utf-8')
        return digest

    def calls_made(self) -> int:
        return len(self.calls.read_text(encoding='utf-8').splitlines()) if self.calls.exists() else 0

    def run(self, *arguments: str, gh: str | None = None, url: str | None = None) -> tuple[int, str, str]:
        """pinned_lld.main with the stand-in gh, and file: URLs into the release directory for the HTTPS path."""
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status: int = pinned_lld.main([*arguments, '--lock', str(self.lock), '--cache', str(self.cache),
                                           '--gh', gh or str(self.gh),
                                           '--url', url or self.assets.as_uri() + '/{name}'])
        return status, out.getvalue().strip(), ' '.join(err.getvalue().split())


def with_release(method):
    def run(self: unittest.TestCase) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            environment: dict[str, str] = {key: value for key, value in os.environ.items()
                                           if key not in ('HARNESS_LLD_OVERRIDE', 'HARNESS_LLD_UNPINNED',
                                                          'HARNESS_TOOLCHAIN_CACHE')}
            with mock.patch.dict(os.environ, environment, clear=True):
                method(self, Release(Path(scratch).resolve()))
    run.__name__ = method.__name__
    return run


class LockTests(unittest.TestCase):
    @with_release
    def test_p1_placeholders_and_malformed_locks(self, release: Release) -> None:
        release.lock.write_text(lock_text('PLACEHOLDER', 'PLACEHOLDER', tag='PLACEHOLDER'), encoding='utf-8')
        status, _, error = release.run('path')
        self.assertEqual(status, 1)
        self.assertIn('placeholders (tag, asset, sha256)', error)
        self.assertEqual(release.calls_made(), 0)
        release.lock.write_text(lock_text('ld64.lld', 'abc'), encoding='utf-8')
        self.assertIn('sha256 must be 64', release.run('path')[2])
        release.lock.write_text(lock_text('ld64.lld', '0' * 64), encoding='utf-8')
        self.assertIn('must be equal', release.run('path')[2])
        release.lock.write_text('schema = 1\n', encoding='utf-8')
        self.assertIn('no [lld] table', release.run('path')[2])

    def test_p1_the_shipped_lock_names_the_published_gf1_release(self) -> None:
        pin: pinned_lld.Pin = pinned_lld.load_pin(pinned_lld.LOCK)
        self.assertEqual(pin, pinned_lld.Pin(
            repository='malkuth-software/toolchain-cache', tag='lld-23.1.7-gf1',
            asset='lld-23.1.7-gf1-macos-arm64.tar.xz',
            sha256='3db42dea36a5060c82c0665d149c92ea749828b78d12cfc9e561caaaf479bb23',
            member='lld-23.1.7-gf1/bin/ld64.lld',
            program_sha256='f77a78f00b25762d5b361dd0adba1bc9dcc2a3c9ac3b595a45cd6503fa325571', release='23.1.7'))


class HostTests(unittest.TestCase):
    """Every host that links for macOS reads its own table and fails while it holds placeholders: the class
    of bug is a cross build that silently links with a stock ld64.lld."""

    @with_release
    def test_p10_a_host_reads_its_own_table_and_never_the_macos_one(self, release: Release) -> None:
        text: str = lock_text('ld64.lld', PROGRAM_SHA)
        release.lock.write_text(text, encoding='utf-8')
        status, _, error = release.run('path', '--host', 'linux-x64')
        self.assertEqual(status, 1)
        self.assertIn('no [lld_host."linux-x64"] table', error)
        self.assertEqual(release.calls_made(), 0)
        hosted: str = text + textwrap.dedent('''\
            [lld_host."linux-x64"]
            repository = "malkuth-software/toolchain-cache"
            tag = "lld-23.1.7-gf1"
            asset = "lld-23.1.7-gf1-linux-x64.tar.xz"
            sha256 = "PLACEHOLDER"
            member = "lld-23.1.7-gf1/bin/ld64.lld"
            program_sha256 = "PLACEHOLDER"
            release = "23.1.7"
            ''')
        release.lock.write_text(hosted, encoding='utf-8')
        status, _, error = release.run('path', '--host', 'linux-x64')
        self.assertEqual(status, 1)
        self.assertIn('[lld_host."linux-x64"] still holds placeholders', error)
        self.assertEqual(release.calls_made(), 0)
        self.assertEqual(pinned_lld.load_pin(release.lock).asset, 'ld64.lld')

    def test_p10_unknown_hosts_are_refused(self) -> None:
        with self.assertRaises(pinned_lld.PinError):
            pinned_lld.load_pin(pinned_lld.LOCK, 'windows-x64')

    def test_p10_the_shipped_lock_has_a_linux_x64_table(self) -> None:
        try:
            pin: pinned_lld.Pin = pinned_lld.load_pin(pinned_lld.LOCK, 'linux-x64')
        except pinned_lld.PinError as error:
            self.assertIn('placeholders', str(error))
            return
        self.assertEqual(pin.asset, 'lld-23.1.7-gf1-linux-x64.tar.xz')


@unittest.skipUnless(os.environ.get('HARNESS_NETWORK_TESTS') == '1',
                     'downloads the published release; set HARNESS_NETWORK_TESTS=1')
class PublishedReleaseTests(unittest.TestCase):
    """P9 (network, opt-in): the shipped lock fetches and verifies the real release over plain HTTPS."""

    def test_p9_the_shipped_lock_fetches_the_published_release(self) -> None:
        pin: pinned_lld.Pin = pinned_lld.load_pin(pinned_lld.LOCK)
        with tempfile.TemporaryDirectory() as scratch:
            program: Path = pinned_lld.fetch(pin, Path(scratch), gh=str(Path(scratch) / 'no-gh'))
            self.assertEqual(program, Path(scratch) / 'lld' / pin.sha256 / 'ld64.lld')
            self.assertEqual(pinned_lld.file_sha256(program), pin.program_sha256)


class FetchTests(unittest.TestCase):
    @with_release
    def test_p2_bare_asset_fetched_once_then_cached(self, release: Release) -> None:
        digest: str = release.publish('ld64.lld', PROGRAM_BYTES)
        release.lock.write_text(lock_text('ld64.lld', digest), encoding='utf-8')
        status, output, error = release.run('path')
        self.assertEqual(status, 0, error)
        program: Path = release.cache / 'lld' / digest / 'ld64.lld'
        self.assertEqual(Path(output), program)
        self.assertEqual(program.read_bytes(), PROGRAM_BYTES)
        self.assertTrue(os.access(program, os.X_OK))
        self.assertEqual(release.calls_made(), 1)
        self.assertIn('release download lld-23.1.7-gf1 --repo malkuth-software/toolchain-cache',
                      release.calls.read_text(encoding='utf-8'))
        status, output, _ = release.run('path', gh=str(release.root / 'no-such-gh'))
        self.assertEqual((status, Path(output)), (0, program), 'the cache is used without gh')
        self.assertEqual([path.name for path in release.cache.iterdir()], ['lld'], 'no scratch left behind')

    @with_release
    def test_p3_archive_asset(self, release: Release) -> None:
        archive: Path = release.root / 'lld.tar.gz'
        member: Path = release.root / 'ld64.lld'
        member.write_bytes(PROGRAM_BYTES)
        with tarfile.open(archive, 'w:gz') as tar:
            tar.add(member, arcname='lld-23.1.7-gf1/bin/ld64.lld')
        digest: str = release.publish('lld-23.1.7-gf1-macos-arm64.tar.gz', archive.read_bytes())
        release.lock.write_text(lock_text('lld-23.1.7-gf1-macos-arm64.tar.gz', digest,
                                          member='lld-23.1.7-gf1/bin/ld64.lld'), encoding='utf-8')
        status, output, error = release.run('path')
        self.assertEqual(status, 0, error)
        self.assertEqual(Path(output).read_bytes(), PROGRAM_BYTES)
        self.assertEqual(sorted(path.name for path in Path(output).parent.iterdir()), ['ld64.lld'])
        release.lock.write_text(lock_text('lld-23.1.7-gf1-macos-arm64.tar.gz', digest, member='bin/ld64.lld'),
                                encoding='utf-8')
        (release.cache / 'lld' / digest / 'ld64.lld').unlink()
        self.assertIn('holds no bin/ld64.lld', release.run('path')[2])

    @with_release
    def test_p4_failures_cache_nothing(self, release: Release) -> None:
        digest: str = release.publish('ld64.lld', PROGRAM_BYTES)
        release.lock.write_text(lock_text('ld64.lld', digest), encoding='utf-8')
        (release.assets / 'ld64.lld').write_bytes(PROGRAM_BYTES + b'# tampered\n')
        status, _, error = release.run('path')
        self.assertEqual(status, 1)
        self.assertIn('not the pinned', error)
        (release.assets / 'ld64.lld').write_bytes(PROGRAM_BYTES)
        (release.assets / 'SHA256SUMS').write_text(f'{"1" * 64}  ld64.lld\n', encoding='utf-8')
        status, _, error = release.run('path')
        self.assertEqual(status, 1)
        self.assertIn('release and harness/toolchain.lock disagree', error)
        (release.assets / 'SHA256SUMS').write_text(f'{digest}  other\n', encoding='utf-8')
        self.assertIn('lists ld64.lld as None', release.run('path')[2])
        (release.assets / 'SHA256SUMS').unlink()
        self.assertIn('has no SHA256SUMS', release.run('path')[2])
        (release.assets / 'ld64.lld').unlink()
        self.assertIn('has no asset ld64.lld', release.run('path')[2])
        (release.root / 'gh-fails').write_text('HTTP 404: Not Found\n', encoding='utf-8')
        status, _, error = release.run('path')
        self.assertEqual(status, 1)
        self.assertIn('HTTP 404', error, 'what gh said')
        self.assertIn('over HTTPS', error, 'and what the plain download said')
        status, _, error = release.run('path', gh=str(release.root / 'no-such-gh'))
        self.assertEqual(status, 1)
        self.assertIn('is not installed', error)
        self.assertFalse((release.cache / 'lld' / digest).exists())
        self.assertEqual(list((release.cache).iterdir()) if release.cache.exists() else [], [],
                         'no scratch left behind')

    @with_release
    def test_p5_a_changed_cache_is_refused(self, release: Release) -> None:
        digest: str = release.publish('ld64.lld', PROGRAM_BYTES)
        release.lock.write_text(lock_text('ld64.lld', digest), encoding='utf-8')
        self.assertEqual(release.run('path')[0], 0)
        (release.cache / 'lld' / digest / 'ld64.lld').write_bytes(b'changed')
        status, _, error = release.run('path')
        self.assertEqual(status, 1)
        self.assertIn('the cache was changed', error)
        self.assertEqual(release.calls_made(), 1)


class HttpsTests(unittest.TestCase):
    @with_release
    def test_p8_plain_download_without_gh_or_when_gh_cannot(self, release: Release) -> None:
        digest: str = release.publish('ld64.lld', PROGRAM_BYTES)
        release.lock.write_text(lock_text('ld64.lld', digest), encoding='utf-8')
        status, output, error = release.run('path', gh=str(release.root / 'no-such-gh'))
        self.assertEqual(status, 0, error)
        self.assertEqual(Path(output).read_bytes(), PROGRAM_BYTES)
        Path(output).unlink()
        (release.root / 'gh-fails').write_text('gh: To get started with GitHub CLI, please run: gh auth login\n',
                                               encoding='utf-8')
        status, output, error = release.run('path')
        self.assertEqual(status, 0, error)
        self.assertEqual(Path(output).read_bytes(), PROGRAM_BYTES)
        Path(output).unlink()
        (release.assets / 'ld64.lld').write_bytes(PROGRAM_BYTES + b'# served wrong\n')
        status, _, error = release.run('path', gh=str(release.root / 'no-such-gh'))
        self.assertEqual(status, 1, 'the checksum decides, whatever the transport')
        self.assertIn('not the pinned', error)

    def test_p8_the_default_address_is_githubs(self) -> None:
        self.assertEqual(pinned_lld.RELEASE_URL.format(repository='malkuth-software/toolchain-cache',
                                                       tag='lld-23.1.7-gf1', name='SHA256SUMS'),
                         'https://github.com/malkuth-software/toolchain-cache/releases/download/lld-23.1.7-gf1/'
                         'SHA256SUMS')


class OverrideTests(unittest.TestCase):
    @with_release
    def test_p6_override(self, release: Release) -> None:
        release.lock.write_text(lock_text('ld64.lld', PROGRAM_SHA), encoding='utf-8')
        local: Path = release.root / 'build' / 'bin' / 'ld64.lld'
        local.parent.mkdir(parents=True)
        local.write_bytes(PROGRAM_BYTES)
        status, output, error = release.run('path', '--override', str(local))
        self.assertEqual((status, Path(output)), (0, local), error)
        self.assertEqual(release.calls_made(), 0)
        local.write_bytes(PROGRAM_BYTES + b'# my change\n')
        status, _, error = release.run('path', '--override', str(local))
        self.assertEqual(status, 1)
        self.assertIn('HARNESS_LLD_UNPINNED=1', error)
        with mock.patch.dict(os.environ, {'HARNESS_LLD_UNPINNED': '1'}):
            status, output, error = release.run('path', '--override', str(local))
        self.assertEqual((status, Path(output)), (0, local))
        self.assertIn('UNPINNED LINKER', error)
        with mock.patch.dict(os.environ, {'HARNESS_LLD_OVERRIDE': str(local)}):
            self.assertEqual(release.run('path')[0], 1, 'the environment variable is the same override')
        renamed: Path = local.with_name('lld')
        local.rename(renamed)
        self.assertIn('must be named ld64.lld', release.run('path', '--override', str(renamed))[2])


class CiOutputTests(unittest.TestCase):
    @with_release
    def test_p7_ci_outputs(self, release: Release) -> None:
        release.lock.write_text(lock_text('ld64.lld', PROGRAM_SHA), encoding='utf-8')
        with mock.patch.dict(os.environ, {'HARNESS_WORKSPACE': str(release.root / 'workspace')}):
            status, output, _ = release.run('ci-outputs')
        self.assertEqual(status, 0)
        self.assertEqual(output.splitlines(), ['sha256=' + PROGRAM_SHA, f'directory=.toolchain/lld/{PROGRAM_SHA}'])


if __name__ == '__main__':
    unittest.main()
