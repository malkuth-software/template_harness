"""Unit tests for restore_local.py with gh replaced (no network)."""
from __future__ import annotations
import contextlib
import dataclasses
import hashlib
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import tarfile
import tempfile
from typing import Any
import unittest
from unittest import mock

import harness_testing
import project
import restore_local

GIT_ENVIRONMENT: dict[str, str] = {
    'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
    'GIT_AUTHOR_NAME': 'fixture', 'GIT_AUTHOR_EMAIL': 'fixture@example.invalid',
    'GIT_COMMITTER_NAME': 'fixture', 'GIT_COMMITTER_EMAIL': 'fixture@example.invalid'}
UNKNOWN: str = 'c' * 40


def git(directory: Path, *arguments: str) -> str:
    completed: subprocess.CompletedProcess[str] = subprocess.run(
        ['git', '-C', str(directory), *arguments], capture_output=True, text=True, check=True)
    return completed.stdout.strip()


def release(revision: str, created: str, asset: str, digest: str = '') -> dict[str, Any]:
    entry: dict[str, Any] = {'name': asset, 'created_at': created}
    if digest:
        entry['digest'] = 'sha256:' + digest
    return {'tag_name': 'build-' + revision, 'prerelease': True, 'assets': [entry]}


class FakeGitHub:
    """Stands in for restore_local.gh_json and gh_download: one release listing and one archive."""

    def __init__(self, releases: list[dict[str, Any]], archive: bytes) -> None:
        self.releases: list[dict[str, Any]] = releases
        self.archive: bytes = archive
        self.downloads: list[str] = []

    def json(self, path: str) -> Any:
        return self.releases

    def download(self, repository: str, tag: str, asset: str, directory: Path) -> Path:
        self.downloads.append(tag)
        directory.mkdir(parents=True, exist_ok=True)
        path: Path = directory / asset
        path.write_bytes(self.archive)
        return path


def cache_archive() -> bytes:
    """A gzip tar holding .ccache/entry and cache-manifest.json, as a published cache does."""
    buffer: io.BytesIO = io.BytesIO()
    payload: tarfile.TarFile
    with tarfile.open(fileobj=buffer, mode='w:gz') as payload:
        name: str
        for name in ('.ccache/entry', 'cache-manifest.json'):
            data: bytes = (name + '\n').encode('ascii')
            member: tarfile.TarInfo = tarfile.TarInfo(name)
            member.size = len(data)
            payload.addfile(member, io.BytesIO(data))
    return buffer.getvalue()


class CacheTests(unittest.TestCase):
    def setUp(self) -> None:
        directory: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.workspace: Path = Path(directory.name).resolve()
        environment: dict[str, str] = dict(GIT_ENVIRONMENT)
        environment['HARNESS_WORKSPACE'] = str(self.workspace)
        patched: mock._patch_dict = mock.patch.dict(os.environ, environment)
        patched.start()
        self.addCleanup(patched.stop)
        checkout: Path = self.workspace / 'gui_forms'
        subprocess.run(['git', 'init', '-q', '-b', 'main', str(checkout)], check=True)
        revisions: list[str] = []
        index: int
        for index in range(2):
            (checkout / 'file.txt').write_text(str(index) + '\n', encoding='utf-8')
            git(checkout, 'add', 'file.txt')
            git(checkout, 'commit', '-q', '-m', 'Commit ' + str(index))
            revisions.append(git(checkout, 'rev-parse', 'HEAD'))
        self.older: str = revisions[0]
        self.newer: str = revisions[1]
        self.product: project.Project = project.load(harness_testing.REFERENCE_PROJECT)
        self.asset: str = 'gui-forms-cache-linux-x64.tar.gz'
        self.archive: bytes = cache_archive()

    def restore(self, github: FakeGitHub, dry_run: bool = False) -> str | None:
        with mock.patch.object(restore_local, 'gh_json', github.json), \
             mock.patch.object(restore_local, 'gh_download', github.download), \
             contextlib.redirect_stdout(io.StringIO()):
            tag: str | None = restore_local.restore_cache(self.product, 'linux-x64', dry_run)
        return tag

    def test_the_newest_release_in_the_checkout_history_is_restored_once(self) -> None:
        digest: str = hashlib.sha256(self.archive).hexdigest()
        github: FakeGitHub = FakeGitHub([
            release(self.older, '2026-10-20T00:00:00Z', self.asset, digest),
            release(UNKNOWN, '2026-10-26T00:00:00Z', self.asset, digest),
            release(self.newer, '2026-10-24T00:00:00Z', self.asset, digest),
            release(self.newer, '2026-10-25T00:00:00Z', 'gui-forms-cache-windows-x64.tar.gz')], self.archive)
        self.assertEqual(self.restore(github), 'build-' + self.newer)
        self.assertEqual((self.workspace / '.ccache' / 'entry').read_text(encoding='ascii'), '.ccache/entry\n')
        self.assertTrue((self.workspace / restore_local.CACHE_RECORD).is_file())
        self.assertEqual(self.restore(github), 'build-' + self.newer)
        self.assertEqual(github.downloads, ['build-' + self.newer])

    def test_a_dry_run_downloads_nothing(self) -> None:
        github: FakeGitHub = FakeGitHub([release(self.older, '2026-10-20T00:00:00Z', self.asset)], self.archive)
        self.assertEqual(self.restore(github, dry_run=True), 'build-' + self.older)
        self.assertEqual(github.downloads, [])
        self.assertFalse((self.workspace / '.ccache').exists())

    def test_a_digest_mismatch_is_refused(self) -> None:
        github: FakeGitHub = FakeGitHub([release(self.newer, '2026-10-24T00:00:00Z', self.asset, '0' * 64)],
                                        self.archive)
        with self.assertRaisesRegex(restore_local.RestoreError, 'digest'):
            self.restore(github)
        self.assertFalse((self.workspace / '.ccache').exists())

    def test_no_usable_release_restores_nothing(self) -> None:
        github: FakeGitHub = FakeGitHub([release(UNKNOWN, '2026-10-26T00:00:00Z', self.asset)], self.archive)
        self.assertIsNone(self.restore(github))
        self.assertEqual(github.downloads, [])

    def test_an_escaping_member_is_refused(self) -> None:
        buffer: io.BytesIO = io.BytesIO()
        payload: tarfile.TarFile
        with tarfile.open(fileobj=buffer, mode='w:gz') as payload:
            member: tarfile.TarInfo = tarfile.TarInfo('../outside')
            member.size = 0
            payload.addfile(member, io.BytesIO(b''))
        github: FakeGitHub = FakeGitHub([release(self.newer, '2026-10-24T00:00:00Z', self.asset)], buffer.getvalue())
        with self.assertRaisesRegex(restore_local.RestoreError, 'Unexpected cache archive member'):
            self.restore(github)


class ToolchainTests(unittest.TestCase):
    def test_linux_prints_the_package_installation(self) -> None:
        printed: io.StringIO = io.StringIO()
        product: project.Project = project.load(harness_testing.REFERENCE_PROJECT)
        with contextlib.redirect_stdout(printed):
            restore_local.restore_toolchain(product, 'linux-x64', False)
        # The script needs the project file, so the command names it.
        script: Path = harness_testing.HARNESS / 'install_linux_ci_packages.sh'
        expected: str = (project.PROJECT_VARIABLE + '=' + shlex.quote(str(product.path)) + ' sh '
                         + shlex.quote(str(script)) + ' toolkit <apt archive directory>')
        self.assertIn(expected, printed.getvalue())

    def test_the_linux_profile_is_toolkit_or_the_only_one(self) -> None:
        product: project.Project = project.load(harness_testing.REFERENCE_PROJECT)
        self.assertEqual(project.Project.workspace_linux_profile(product), 'toolkit')
        paint: project.Project = dataclasses.replace(product, linux_packages={'paint': ('cmake',)})
        self.assertEqual(project.Project.workspace_linux_profile(paint), 'paint')
        several: project.Project = dataclasses.replace(product, linux_packages={'b': ('x',), 'a': ('y',)})
        self.assertEqual(project.Project.workspace_linux_profile(several), '<profile: a | b>')
        assert several.bootstrap is not None
        chosen: project.Project = dataclasses.replace(
            several, bootstrap=dataclasses.replace(several.bootstrap, linux_packages='b'))
        self.assertEqual(project.Project.workspace_linux_profile(chosen), 'b')
        printed: io.StringIO = io.StringIO()
        with contextlib.redirect_stdout(printed):
            restore_local.restore_toolchain(paint, 'linux-x64', False)
        self.assertIn(' paint <apt archive directory>', printed.getvalue())
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            restore_local.restore_toolchain(dataclasses.replace(product, linux_packages={}), 'linux-x64', False)
        self.assertIn('names no Ubuntu packages', printed.getvalue())

    def test_windows_tools_are_restored_only_on_a_windows_host(self) -> None:
        product: project.Project = project.load(harness_testing.REFERENCE_PROJECT)
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.dict(os.environ, {'HARNESS_WORKSPACE': directory}), \
             mock.patch.object(restore_local.windows_target, 'windows_host_arch', return_value=None):
            with self.assertRaisesRegex(restore_local.RestoreError, 'on a Windows host'):
                restore_local.restore_toolchain(product, 'windows-x64', True)

    def test_windows_tools_dry_run_changes_nothing_and_a_restore_records_the_path(self) -> None:
        product: project.Project = project.load(harness_testing.REFERENCE_PROJECT)
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.dict(os.environ, {'HARNESS_WORKSPACE': directory}), \
             mock.patch.object(restore_local.windows_target, 'windows_host_arch', return_value='arm64'):
            workspace: Path = product.workspace_root()
            spec: dict[str, Any] = restore_local.windows_toolchain.load_spec()
            destination: Path = restore_local.windows_toolchain.host_destination(workspace, spec, 'arm64')
            printed: io.StringIO = io.StringIO()
            with contextlib.redirect_stdout(printed), \
                 mock.patch.object(restore_local.windows_toolchain, 'restore_tools') as restore:
                restore_local.restore_toolchain(product, 'windows-arm64', True)
            restore.assert_not_called()
            self.assertIn('would be downloaded from their releases', printed.getvalue())
            self.assertFalse((workspace / restore_local.TOOLCHAIN_PATH_RECORD).exists())
            record: dict[str, Any] = {'root': str(destination), 'path': []}
            with contextlib.redirect_stdout(io.StringIO()), \
                 mock.patch.object(restore_local.windows_toolchain, 'restore_tools', return_value=record):
                restore_local.restore_toolchain(product, 'windows-arm64', False)
            recorded: list[str] = (workspace / restore_local.TOOLCHAIN_PATH_RECORD).read_text(
                encoding='utf-8').splitlines()
            self.assertEqual(recorded[0], str(destination / 'llvm' / 'bin'))
            self.assertEqual(len(recorded), len(restore_local.windows_toolchain.TOOL_NAMES))


class PagedGitHub(FakeGitHub):
    """Lists the releases RELEASES_PER_PAGE at a time, as the API pages them."""

    def __init__(self, releases: list[dict[str, Any]], archive: bytes) -> None:
        super().__init__(releases, archive)
        self.paths: list[str] = []

    def json(self, path: str) -> Any:
        self.paths.append(path)
        page: int = int(path.rpartition('page=')[2])
        size: int = restore_local.RELEASES_PER_PAGE
        return self.releases[(page - 1) * size:page * size]


class ReleaseListingTests(CacheTests):
    def test_a_cache_past_the_first_page_is_found(self) -> None:
        filler: list[dict[str, Any]] = [release(UNKNOWN, '2026-10-30T00:00:00Z', 'other.tar.gz')
                                        for _ in range(restore_local.RELEASES_PER_PAGE)]
        github: PagedGitHub = PagedGitHub(filler + [release(self.newer, '2026-10-24T00:00:00Z', self.asset)],
                                          self.archive)
        self.assertEqual(self.restore(github), 'build-' + self.newer)
        self.assertEqual(len(github.paths), 2)

    def test_a_named_older_revision_is_restored_instead_of_the_newest(self) -> None:
        github: FakeGitHub = FakeGitHub([release(self.older, '2026-10-20T00:00:00Z', self.asset),
                                         release(self.newer, '2026-10-24T00:00:00Z', self.asset)], self.archive)
        with mock.patch.object(restore_local, 'gh_json', github.json), \
             mock.patch.object(restore_local, 'gh_download', github.download), \
             contextlib.redirect_stdout(io.StringIO()):
            tag: str | None = restore_local.restore_cache(self.product, 'linux-x64', False, self.older[:12])
            missing: str | None = restore_local.restore_cache(self.product, 'linux-x64', False, UNKNOWN[:12])
        self.assertEqual(tag, 'build-' + self.older)
        self.assertIsNone(missing)


class RuntimeAssetTests(CacheTests):
    def test_the_release_runtime_is_restored_with_the_cache(self) -> None:
        runtime: str | None = self.product.runtime_asset('linux-x64')
        assert runtime is not None
        entry: dict[str, Any] = release(self.newer, '2026-10-24T00:00:00Z', self.asset)
        entry['assets'].append({'name': runtime, 'created_at': '2026-10-24T00:00:00Z'})
        github: FakeGitHub = FakeGitHub([entry], self.archive)
        self.assertEqual(self.restore(github), 'build-' + self.newer)
        self.assertEqual(github.downloads, ['build-' + self.newer, 'build-' + self.newer])
        record: dict[str, Any] = json.loads((self.workspace / restore_local.CACHE_RECORD).read_text(encoding='utf-8'))
        self.assertEqual(record['runtime'], runtime)

    def test_a_release_without_a_runtime_restores_the_cache_alone(self) -> None:
        github: FakeGitHub = FakeGitHub([release(self.newer, '2026-10-24T00:00:00Z', self.asset)], self.archive)
        self.assertEqual(self.restore(github), 'build-' + self.newer)
        self.assertEqual(github.downloads, ['build-' + self.newer])


class RuntimeTests(unittest.TestCase):
    def setUp(self) -> None:
        directory: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.workspace: Path = Path(directory.name).resolve()
        patched: mock._patch_dict = mock.patch.dict(os.environ, {'HARNESS_WORKSPACE': str(self.workspace)})
        patched.start()
        self.addCleanup(patched.stop)
        self.product: project.Project = project.load(harness_testing.REFERENCE_PROJECT)

    def test_a_restored_runtime_is_verified_and_kept(self) -> None:
        prefix: Path = self.workspace / '.build/toolchain/llvm-23.1.7-linux'
        prefix.mkdir(parents=True)
        (prefix / 'runtime-manifest.json').write_text('{}', encoding='utf-8')
        with mock.patch.object(restore_local.linux_runtime_manifest, 'verify') as verify, \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(restore_local.restore_runtime(self.product, 'linux-x64', False), prefix)
        verify.assert_called_once_with(prefix)

    def test_a_runtime_that_does_not_verify_is_set_aside_and_rebuilt(self) -> None:
        prefix: Path = self.workspace / '.build/toolchain/llvm-23.1.7-linux'
        prefix.mkdir(parents=True)
        (prefix / 'runtime-manifest.json').write_text('{}', encoding='utf-8')
        # No pinned runtime: the host's own pin (toolchain.lock) would fetch one instead of building.
        with mock.patch.object(restore_local.linux_runtime_manifest, 'verify', side_effect=RuntimeError('mismatch')), \
             mock.patch.object(restore_local.pinned_runtime, 'load_pin', return_value=None), \
             mock.patch.object(restore_local, 'has_clang_23', return_value=False), \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(restore_local.restore_runtime(self.product, 'linux-x64', False))
        self.assertFalse(prefix.exists())
        self.assertTrue((prefix.parent / 'llvm-23.1.7-linux.unverified' / 'runtime-manifest.json').is_file())

    def test_a_pinned_runtime_is_fetched_not_built(self) -> None:
        pin = restore_local.pinned_runtime.RuntimePin(directory='d', repository='r', tag='t', asset='a.tar.xz',
                                                      sha256='0' * 64, recipe='0' * 16, c_library_version='2.39')
        target: Path = restore_local.runtime_target(self.workspace, 'linux-x64')
        with mock.patch.object(restore_local.pinned_runtime, 'load_pin', return_value=pin), \
             mock.patch.object(restore_local.pinned_runtime, 'install', return_value=target) as install, \
             mock.patch.object(restore_local, 'has_clang_23', return_value=True), \
             mock.patch.object(restore_local.linux_runtime_manifest, 'verify') as verify, \
             mock.patch.object(restore_local.subprocess, 'run') as run, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(restore_local.restore_runtime(self.product, 'linux-x64', False), target)
        self.assertEqual(install.call_args.args[:2], (pin, target))
        verify.assert_called_once_with(target)
        run.assert_not_called()
        output: io.StringIO = io.StringIO()
        with mock.patch.object(restore_local.pinned_runtime, 'load_pin',
                               side_effect=restore_local.pinned_runtime.PinError('stale recipe')), \
             mock.patch.object(restore_local.subprocess, 'run') as run, contextlib.redirect_stdout(output):
            self.assertIsNone(restore_local.restore_runtime(self.product, 'linux-x64', False))
        run.assert_not_called()
        self.assertIn('stale recipe', output.getvalue())

    def test_without_clang_22_nothing_is_built(self) -> None:
        output: io.StringIO = io.StringIO()
        with mock.patch.object(restore_local.pinned_runtime, 'load_pin', return_value=None), \
             mock.patch.object(restore_local, 'has_clang_23', return_value=False), \
             mock.patch.object(restore_local.subprocess, 'run') as run, contextlib.redirect_stdout(output):
            self.assertIsNone(restore_local.restore_runtime(self.product, 'linux-x64', False))
        run.assert_not_called()
        self.assertIn('build_linux_runtimes.py', output.getvalue())


class FakeResponse(io.BytesIO):
    """urlopen's response: a readable context manager."""

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *arguments: object) -> None:
        self.close()


class FakeOpener:
    """Stands in for urllib.request.urlopen: records each address and answers an empty listing."""

    def __init__(self) -> None:
        self.opened: list[str] = []

    def open(self, request: Any, timeout: int) -> FakeResponse:
        self.opened.append(request.full_url)
        return FakeResponse(b'[]')


class PublicEndpointTests(unittest.TestCase):
    def test_without_gh_the_public_api_is_read(self) -> None:
        opener: FakeOpener = FakeOpener()
        with mock.patch.object(restore_local.shutil, 'which', return_value=None), \
             mock.patch.object(restore_local.urllib.request, 'urlopen', opener.open):
            self.assertEqual(restore_local.gh_json('repos/o/r/releases?per_page=1'), [])
        self.assertEqual(opener.opened, ['https://api.github.com/repos/o/r/releases?per_page=1'])


if __name__ == '__main__':
    unittest.main()
