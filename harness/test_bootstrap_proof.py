"""Unit tests for bootstrap_proof.py: the log rules, the snapshot, and the workspace checks on local repositories."""
from __future__ import annotations
import argparse
import contextlib
import dataclasses
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import harness_testing
import bootstrap
import bootstrap_proof
import lock
import project
import restore_local

GIT_ENVIRONMENT: dict[str, str] = {
    'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
    'GIT_AUTHOR_NAME': 'fixture', 'GIT_AUTHOR_EMAIL': 'fixture@example.invalid',
    'GIT_COMMITTER_NAME': 'fixture', 'GIT_COMMITTER_EMAIL': 'fixture@example.invalid'}
NOTES_BRANCH: str = 'gui_forms'
PINNED: str = '0123456789abcdef0123456789abcdef01234567'
CACHE: str = 'build-e077f9d5'
BEFORE: bootstrap_proof.Before = bootstrap_proof.Before(product='aaaa', harness=PINNED, cache=CACHE)
# What bootstrap.py, lock.py and restore_local.py print, shortened, as the CI logs show them.
FIRST_WINDOWS_LOG: tuple[str, ...] = (
    'Workspace W for gui_forms (windows-x64)',
    'the product: cloning https://github.com/malkuth-software/gui_forms.git',
    'harness: malkuth-software/template_harness at ' + PINNED + ' (harness.lock) in W/template_harness',
    'Cloning https://github.com/malkuth-software/template_harness.git into W/template_harness',
    'the notes: cloning https://github.com/malkuth-software/notes.git',
    'notes branch gui_forms: adding the worktree W/notes-gui_forms',
    'Restored the Windows tools for x64 to W/.toolchain/windows-x64-0123456789abcdef',
    'Restored the cache of ' + CACHE + ' into W',
    'Smoke build skipped (--no-smoke)',
    'Bootstrap finished')
AGAIN_WINDOWS_LOG: tuple[str, ...] = (
    'Workspace W for gui_forms (windows-x64)',
    'the product: updating W/gui_forms',
    'W/template_harness is malkuth-software/template_harness at ' + PINNED,
    'the notes: updating W/notes',
    'notes branch gui_forms: updating W/notes-gui_forms',
    'The Windows tools windows-x64-0123456789abcdef are in place',
    'The cache of ' + CACHE + ' is already restored',
    '-- Fetching ninja for the smoke build, which no rule reads',
    'Fetching ninja at version:2@1.12.1.chromium.4 for platform mac-arm64',
    'Bootstrap finished')


def git(directory: Path, *arguments: str) -> str:
    completed: subprocess.CompletedProcess[str] = subprocess.run(
        ['git', '-C', str(directory), *arguments], capture_output=True, text=True, check=True)
    return completed.stdout.strip()


def again(platform: str, log: tuple[str, ...], before: bootstrap_proof.Before = BEFORE) -> tuple[list[str], list[str]]:
    moves: list[str] = []
    failures: list[str] = bootstrap_proof.again_failures(list(log), platform, NOTES_BRANCH, before, PINNED, moves)
    return failures, moves


def replaced(log: tuple[str, ...], prefix: str, line: str) -> tuple[str, ...]:
    """log with each line starting prefix replaced by line."""
    lines: list[str] = []
    entry: str
    for entry in log:
        lines.append(line if entry.startswith(prefix) else entry)
    return tuple(lines)


class LogTests(unittest.TestCase):
    def test_a_first_and_a_repeated_windows_run_pass(self) -> None:
        self.assertEqual(bootstrap_proof.first_failures(list(FIRST_WINDOWS_LOG), 'windows-x64', NOTES_BRANCH, True), [])
        self.assertEqual(again('windows-x64', AGAIN_WINDOWS_LOG), ([], []))

    def test_a_dependency_fetch_in_the_smoke_build_is_not_a_harness_fetch(self) -> None:
        fetched: tuple[str, ...] = AGAIN_WINDOWS_LOG + ('Fetching 0123456789ab into W/template_harness',)
        self.assertEqual(again('windows-x64', fetched)[0],
                         ["the log has a line starting 'Fetching [0-9a-f]{12} into '"])

    def test_a_repeated_run_that_clones_fails(self) -> None:
        recloned: tuple[str, ...] = AGAIN_WINDOWS_LOG + ('Cloning https://example.invalid/h.git into W/h',)
        self.assertEqual(again('windows-x64', recloned)[0], ["the log has a line starting 'Cloning \\\\S+ into '"])

    def test_restoring_the_same_cache_again_fails_and_a_newer_one_is_a_move(self) -> None:
        same: tuple[str, ...] = replaced(AGAIN_WINDOWS_LOG, 'The cache of ', 'Restored the cache of ' + CACHE + ' into W')
        self.assertEqual(again('windows-x64', same)[0], ['the run restored the cache of ' + CACHE + ' again'])
        newer: tuple[str, ...] = replaced(AGAIN_WINDOWS_LOG, 'The cache of ', 'Restored the cache of build-62d8 into W')
        failures: list[str]
        moves: list[str]
        failures, moves = again('windows-x64', newer)
        self.assertEqual(failures, [])
        self.assertEqual(moves, ['the cache moved from ' + CACHE + ' to build-62d8 (the product was at aaaa)'])

    def test_a_moved_harness_may_fetch_and_restore_the_toolchain(self) -> None:
        moved: tuple[str, ...] = replaced(AGAIN_WINDOWS_LOG, 'The Windows tools ',
                                          'Restored the Windows tools for x64 to W/.toolchain/windows-x64-fedcba9876543210')
        moved = moved + ('Fetching 0123456789ab into W/template_harness',)
        self.assertEqual(len(again('windows-x64', moved)[0]), 3)
        earlier: bootstrap_proof.Before = bootstrap_proof.Before(product='aaaa', harness='f' * 40, cache=CACHE)
        failures: list[str]
        moves: list[str]
        failures, moves = again('windows-x64', moved, earlier)
        self.assertEqual(failures, [])
        self.assertEqual(moves, ['harness.lock moved the harness from ' + 'f' * 40 + ' to ' + PINNED])

    def test_the_first_run_log_is_not_a_no_op(self) -> None:
        failures: list[str] = again('windows-x64', FIRST_WINDOWS_LOG)[0]
        self.assertIn("the log has no line starting 'the product: updating '", failures)
        self.assertIn("the log has a line starting 'the product: cloning '", failures)
        self.assertIn('the run restored the cache of ' + CACHE + ' again', failures)

    def test_an_unpublished_cache_satisfies_both_runs(self) -> None:
        first: tuple[str, ...] = replaced(FIRST_WINDOWS_LOG, 'Restored the cache', 'No published gui-forms-cache-x')
        self.assertEqual(bootstrap_proof.first_failures(list(first), 'windows-x64', NOTES_BRANCH, True), [])
        repeated: tuple[str, ...] = replaced(AGAIN_WINDOWS_LOG, 'The cache of ', 'No published gui-forms-cache-x')
        self.assertEqual(again('windows-x64', repeated), ([], []))

    def test_a_project_without_caches_satisfies_both_runs(self) -> None:
        # bootstrap.py's line for a project with no ci.cache_asset_prefix (SwiftEdit, File Manager).
        skipped: str = 'Cache restore skipped (the project publishes no compiler caches: no ci.cache_asset_prefix)'
        first: tuple[str, ...] = replaced(FIRST_WINDOWS_LOG, 'Restored the cache', skipped)
        self.assertEqual(bootstrap_proof.first_failures(list(first), 'windows-x64', NOTES_BRANCH, True), [])
        repeated: tuple[str, ...] = replaced(AGAIN_WINDOWS_LOG, 'The cache of ', skipped)
        self.assertEqual(again('windows-x64', repeated), ([], []))
        silent: tuple[str, ...] = replaced(AGAIN_WINDOWS_LOG, 'The cache of ', 'nothing about the cache')
        self.assertEqual(again('windows-x64', silent)[0],
                         ['the log shows no cache outcome: restored, already restored, unpublished, or none '
                          'published by the project'])

    def test_a_run_that_did_not_finish_fails(self) -> None:
        unfinished: tuple[str, ...] = AGAIN_WINDOWS_LOG[:-1]
        self.assertEqual(again('windows-x64', unfinished)[0], ["the log has no line starting 'Bootstrap finished'"])

    def test_an_older_pinned_harness_toolchain_lines_count_too(self) -> None:
        # A product whose harness.lock pins a harness from before windows_toolchain.json's tool pins.
        older_first: tuple[str, ...] = replaced(
            FIRST_WINDOWS_LOG, 'Restored the Windows tools ',
            'Restored the Windows toolchain 0123456789ab to W/.toolchain/x/msys64; put msys64/clang64/bin first')
        self.assertEqual(bootstrap_proof.first_failures(list(older_first), 'windows-x64', NOTES_BRANCH, True), [])
        older_again: tuple[str, ...] = replaced(AGAIN_WINDOWS_LOG, 'The Windows tools ',
                                                'The Windows toolchain 0123456789ab is already at W/.toolchain/x/msys64')
        self.assertEqual(again('windows-x64', older_again)[0], [])

    def test_macos_needs_the_runtime_and_linux_needs_no_toolchain_line(self) -> None:
        unix: list[str] = []
        line: str
        for line in AGAIN_WINDOWS_LOG:
            if 'Windows tool' not in line:
                unix.append(line)
        self.assertEqual(again('linux-x64', tuple(unix)), ([], []))
        self.assertEqual(again('macos-arm64', tuple(unix))[0],
                         ["the log has no line starting 'The macOS runtime at .* matches its manifest'"])
        unix.append('The macOS runtime at W/.build/toolchain/llvm matches its manifest')
        self.assertEqual(again('macos-arm64', tuple(unix)), ([], []))

    def test_a_cache_restored_with_its_runtime_is_an_outcome(self) -> None:
        # restore_cache's line when the release carries the platform's runtime too (Linux, Windows).
        unix: tuple[str, ...] = tuple(line for line in FIRST_WINDOWS_LOG if 'Windows tool' not in line)
        with_runtime: tuple[str, ...] = replaced(unix, 'Restored the cache',
                                                 'Restored the cache of ' + CACHE + ' and its runtime into W')
        self.assertEqual(bootstrap_proof.first_failures(list(with_runtime), 'linux-x64', NOTES_BRANCH, True), [])
        same: tuple[str, ...] = replaced(AGAIN_WINDOWS_LOG, 'The cache of ',
                                         'Restored the cache of ' + CACHE + ' and its runtime into W')
        self.assertEqual(again('windows-x64', same)[0], ['the run restored the cache of ' + CACHE + ' again'])
        newer: tuple[str, ...] = replaced(AGAIN_WINDOWS_LOG, 'The cache of ',
                                          'Restored the cache of build-62d8 and its runtime into W')
        self.assertEqual(again('windows-x64', newer),
                         ([], ['the cache moved from ' + CACHE + ' to build-62d8 (the product was at aaaa)']))

    def test_a_first_macos_run_names_the_runtime_step(self) -> None:
        unix: tuple[str, ...] = tuple(line for line in FIRST_WINDOWS_LOG if 'Windows tool' not in line)
        self.assertEqual(bootstrap_proof.first_failures(list(unix), 'macos-arm64', NOTES_BRANCH, True),
                         ['the log names no macOS runtime step (' + repr(bootstrap_proof.RUNTIME_STEP.pattern)
                          + ') and no runtime in place'])
        step: str = 'python3 H/build_macos_runtimes.py --work <scratch> --prefix R; then set GUI_FORMS_LLVM_RUNTIME=R'
        prefix: str
        for prefix in ('The macOS runtime comes with the cache, or restore_local.py runtime builds it: ',
                       'Build the macOS runtime yourself: '):
            named: list[str] = list(unix) + [prefix + step]
            self.assertEqual(bootstrap_proof.first_failures(named, 'macos-arm64', NOTES_BRANCH, True), [])
        self.assertEqual(bootstrap_proof.first_failures(list(unix), 'linux-x64', NOTES_BRANCH, True), [])

    def test_the_runtime_step_is_restore_locals(self) -> None:
        # The line this harness's macOS toolchain step prints is the one the proof and bootstrap.yml read.
        product: project.Project = project.load(harness_testing.REFERENCE_PROJECT)
        printed: io.StringIO = io.StringIO()
        directory: str
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.dict(os.environ, {project.WORKSPACE_VARIABLE: directory}), \
             contextlib.redirect_stdout(printed):
            restore_local.restore_toolchain(product, 'macos-arm64', False)
        lines: list[str] = printed.getvalue().splitlines()
        self.assertTrue(bootstrap_proof.any_matching(lines, (bootstrap_proof.RUNTIME_STEP,)), lines)

    def test_the_cache_record_is_restore_locals(self) -> None:
        self.assertEqual(bootstrap_proof.CACHE_RECORD, restore_local.CACHE_RECORD)
        self.assertEqual(bootstrap_proof.PYTHON_ARGUMENT, bootstrap.PYTHON_ARGUMENT)

    def test_an_unlocked_product_says_so_instead_of_cloning_a_harness(self) -> None:
        unlocked: tuple[str, ...] = replaced(FIRST_WINDOWS_LOG, 'Cloning ',
                                             'harness: the product has no harness.lock; using this harness, H')
        self.assertEqual(bootstrap_proof.first_failures(list(unlocked), 'windows-x64', NOTES_BRANCH, False), [])
        self.assertEqual(bootstrap_proof.first_failures(list(unlocked), 'windows-x64', NOTES_BRANCH, True),
                         ['the log has no line starting ' + repr(bootstrap_proof.HARNESS_CLONED.pattern)])
        unpinned: bootstrap_proof.Before = bootstrap_proof.Before(product='aaaa', harness=None, cache=CACHE)
        moves: list[str] = []
        failures: list[str] = bootstrap_proof.again_failures(list(AGAIN_WINDOWS_LOG), 'windows-x64', NOTES_BRANCH,
                                                             unpinned, None, moves)
        self.assertEqual((failures, moves), ([], []))


class FakeGitHub(bootstrap_proof.GitHub):
    """Answers from fixed sets instead of gh."""

    def __init__(self, paths: set[str], branches: set[str], files: dict[str, str] | None = None,
                 contained: set[str] | None = None) -> None:
        self.paths: set[str] = paths
        self.branches: set[str] = branches
        # "<repository>:<ref>:<path>" -> text, and the harness commits that contain PROFILE_CHOICE_COMMIT.
        self.files: dict[str, str] = {} if files is None else files
        self.contained: set[str] = set() if contained is None else contained

    def answer(self, endpoint: str, query: str) -> str | None:
        raise AssertionError('no gh in tests: ' + endpoint)

    def default_branch(self, repository: str) -> str | None:
        branch: str | None = None if repository.endswith('/private') else 'main'
        return branch

    def has_path(self, repository: str, path: str, ref: str) -> bool:
        found: bool = repository + ':' + ref + ':' + path in self.paths
        return found

    def has_branch(self, repository: str, branch: str) -> bool:
        found: bool = repository + ':' + branch in self.branches
        return found

    def text(self, repository: str, path: str, ref: str) -> str | None:
        found: str | None = self.files.get(repository + ':' + ref + ':' + path)
        return found

    def contains(self, repository: str, ancestor: str, commit: str) -> bool:
        if ancestor != bootstrap_proof.PROFILE_CHOICE_COMMIT or repository != bootstrap_proof.HARNESS_REPOSITORY:
            raise AssertionError('unexpected comparison: ' + repository + ' ' + ancestor)
        found: bool = commit in self.contained
        return found


def plan_arguments(projects: Path, output: Path, summary: Path, only: list[str], changed_from: str = '',
                   skip_passed: bool = False) -> argparse.Namespace:
    """matrix's arguments as main parses them."""
    arguments: argparse.Namespace = argparse.Namespace(projects=projects, output=output, summary=summary, only=only,
                                                       changed_from=changed_from, skip_passed=skip_passed,
                                                       repo='owner/template_harness', run_id=20)
    return arguments


class MatrixTests(unittest.TestCase):
    def test_the_smoke_paths_follow_the_command_form(self) -> None:
        self.assertEqual(bootstrap_proof.smoke_paths(('{python}', 'scripts/smoke-build.py')),
                         ['scripts/smoke-build.py'])
        self.assertEqual(bootstrap_proof.smoke_paths(('{python}', '-B', 'tools/x.py', '--smoke')), ['tools/x.py'])
        self.assertEqual(bootstrap_proof.smoke_paths(
            ('{python}', '-B', '-m', 'unittest', 'discover', '-s', 'tests', '-p', 'test_publication.py')),
            ['tests/test_publication.py'])
        self.assertEqual(bootstrap_proof.smoke_paths(('{python}', '-m', 'unittest', 'discover', '-p', 'test_*.py')),
                         [])
        self.assertEqual(bootstrap_proof.smoke_paths(('{python}', '-m', 'compileall', 'src')), [])
        self.assertEqual(bootstrap_proof.smoke_paths(('sh', 'build.sh', 'all')), ['build.sh'])
        self.assertEqual(bootstrap_proof.smoke_paths(()), [])

    def test_a_project_waits_for_its_notes_branch_and_smoke_script(self) -> None:
        reference: project.Project = project.load(harness_testing.REFERENCE_PROJECT)
        # The smoke runs gui_forms/tools/ci_build.py from the workspace: tools/ci_build.py in the repository.
        script: str = 'tools/ci_build.py'
        ready: FakeGitHub = FakeGitHub({reference.repository + ':main:' + script},
                                       {'malkuth-software/notes:gui_forms'})
        self.assertIsNone(bootstrap_proof.readiness(reference, ready))
        no_script: FakeGitHub = FakeGitHub(set(), {'malkuth-software/notes:gui_forms'})
        self.assertEqual(bootstrap_proof.readiness(reference, no_script),
                         'its smoke script ' + script + ' is not on ' + reference.repository + ' main yet')
        no_notes: FakeGitHub = FakeGitHub({reference.repository + ':main:' + script}, set())
        self.assertEqual(bootstrap_proof.readiness(reference, no_notes),
                         'malkuth-software/notes has no branch gui_forms yet')
        assert reference.bootstrap is not None
        silent: project.Project = dataclasses.replace(
            reference, bootstrap=dataclasses.replace(reference.bootstrap, smoke=()))
        self.assertEqual(bootstrap_proof.readiness(silent, ready), 'its [bootstrap] table names no smoke command yet')
        hidden: project.Project = dataclasses.replace(reference, repository='owner/private')
        self.assertEqual(bootstrap_proof.readiness(hidden, ready), 'owner/private cannot be read (missing or private)')

    def test_a_project_waits_for_a_lock_whose_harness_runs_its_smoke_command(self) -> None:
        reference: project.Project = project.load(harness_testing.REFERENCE_PROJECT)
        assert reference.bootstrap is not None
        script: str = 'tools/ci_build.py'
        old: str = 'a' * 40
        lock_text: str = '[harness]\nrepository = "malkuth-software/template_harness"\ncommit = "' + old + '"\n'
        current: str = ', '.join('"' + part + '"' for part in reference.bootstrap.smoke)
        stale: str = '"{python}", "gui_forms/tools/ci_build.py", "--tests", "^gui_forms_core_tests$"'
        pinned_file: str = 'malkuth-software/template_harness:' + old + ':projects/gui_forms.toml'

        def github(pinned_project: str | None) -> FakeGitHub:
            files: dict[str, str] = {reference.repository + ':main:harness.lock': lock_text}
            if pinned_project is not None:
                files[pinned_file] = pinned_project
            result: FakeGitHub = FakeGitHub({reference.repository + ':main:' + script},
                                            {'malkuth-software/notes:gui_forms'}, files)
            return result

        self.assertIsNone(bootstrap_proof.readiness(reference, github('[bootstrap]\nsmoke = [' + current + ']\n')))
        # A pinned harness without the product's project file leaves the bootstrap on this one.
        self.assertIsNone(bootstrap_proof.readiness(reference, github(None)))
        self.assertEqual(bootstrap_proof.readiness(reference, github('[bootstrap]\nsmoke = [' + stale + ']\n')),
                         'its harness.lock pins the harness at aaaaaaaaaaaa, whose projects/gui_forms.toml runs the '
                         'smoke build {python} gui_forms/tools/ci_build.py --tests ^gui_forms_core_tests$, not this '
                         'file\'s ' + ' '.join(reference.bootstrap.smoke)
                         + '; its lock must move to a harness that runs this one')
        self.assertEqual(bootstrap_proof.readiness(reference, github('[project]\n')),
                         'its harness.lock pins the harness at aaaaaaaaaaaa, whose projects/gui_forms.toml runs the '
                         'smoke build (none), not this file\'s ' + ' '.join(reference.bootstrap.smoke)
                         + '; its lock must move to a harness that runs this one')
        self.assertTrue(bootstrap_proof.readiness(reference, github('[bootstrap\n')).startswith(
            "its pinned harness's projects/gui_forms.toml does not parse: "))

    def test_smoke_paths_are_read_relative_to_the_product_checkout(self) -> None:
        reference: project.Project = project.load(harness_testing.REFERENCE_PROJECT)
        self.assertEqual(bootstrap_proof.repository_path(reference, 'gui_forms/tools/ci_build.py'), 'tools/ci_build.py')
        self.assertIsNone(bootstrap_proof.repository_path(reference, 'template_harness/harness/x.py'))
        root: project.Project = dataclasses.replace(reference, source_dir='.')
        self.assertEqual(bootstrap_proof.repository_path(root, 'scripts/smoke-build.py'), 'scripts/smoke-build.py')

    def test_linux_is_skipped_until_the_bootstrap_names_a_package_profile(self) -> None:
        reference: project.Project = project.load(harness_testing.REFERENCE_PROJECT)
        assert reference.bootstrap is not None
        several: project.Project = dataclasses.replace(
            reference, name='games', linux_packages={'core': ('cmake',), 'application': ('cmake',)})
        github: FakeGitHub = FakeGitHub({reference.repository + ':main:tools/ci_build.py'},
                                        {'malkuth-software/notes:gui_forms'})
        entries: list[dict[str, str]]
        skipped: list[str]
        entries, skipped = bootstrap_proof.matrix_entries([several], github)
        self.assertEqual(len(entries), len(bootstrap_proof.HOSTS) - 1)
        self.assertEqual(skipped, ['games on ubuntu-24.04: skipped, because its project file has several Ubuntu '
                                   'package profiles (application, core), none named toolkit; [bootstrap] '
                                   'linux_packages must name the one a workspace installs'])
        named: project.Project = dataclasses.replace(
            several, bootstrap=dataclasses.replace(reference.bootstrap, linux_packages='application'))
        entries, skipped = bootstrap_proof.matrix_entries([named], github)
        self.assertEqual((len(entries), skipped), (len(bootstrap_proof.HOSTS), []))
        unpackaged: project.Project = dataclasses.replace(reference, linux_packages={})
        self.assertIsNone(bootstrap_proof.host_readiness(unpackaged, bootstrap_proof.HOSTS[2], FakeGitHub(set(), set())))

    def test_linux_waits_for_a_lock_whose_harness_installs_the_projects_profile(self) -> None:
        reference: project.Project = project.load(harness_testing.REFERENCE_PROJECT)
        native: project.Project = dataclasses.replace(reference, name='file_manager', repository='owner/fm',
                                                      linux_packages={'native': ('cmake',)})
        linux: bootstrap_proof.Host = bootstrap_proof.HOSTS[2]
        old: str = 'a' * 40
        new: str = 'b' * 40
        unlocked: FakeGitHub = FakeGitHub(set(), set())
        self.assertIsNone(bootstrap_proof.host_readiness(native, linux, unlocked))
        lock_text: str = '[harness]\nrepository = "malkuth-software/template_harness"\ncommit = "' + old + '"\n'
        pinned_old: FakeGitHub = FakeGitHub(set(), set(), {'owner/fm:main:harness.lock': lock_text})
        self.assertEqual(bootstrap_proof.host_readiness(native, linux, pinned_old),
                         'its harness.lock pins the harness at aaaaaaaaaaaa, whose restore_local names the toolkit '
                         'profile for every project; file_manager needs "native", so its lock must move past '
                         + bootstrap_proof.PROFILE_CHOICE_COMMIT[:12])
        pinned_new: FakeGitHub = FakeGitHub(set(), set(), {'owner/fm:main:harness.lock': lock_text.replace(old, new)},
                                            {new})
        self.assertIsNone(bootstrap_proof.host_readiness(native, linux, pinned_new))
        self.assertIsNone(bootstrap_proof.host_readiness(native, bootstrap_proof.HOSTS[0], pinned_old))
        self.assertIsNone(bootstrap_proof.host_readiness(reference, linux, pinned_old))

    def test_the_matrix_has_each_host_of_each_ready_project(self) -> None:
        reference: project.Project = project.load(harness_testing.REFERENCE_PROJECT)
        waiting: project.Project = dataclasses.replace(reference, name='waiting', repository='owner/waiting')
        unbooted: project.Project = dataclasses.replace(reference, name='plain', bootstrap=None)
        github: FakeGitHub = FakeGitHub({reference.repository + ':main:tools/ci_build.py'},
                                        {'malkuth-software/notes:gui_forms'})
        entries: list[dict[str, str]]
        skipped: list[str]
        entries, skipped = bootstrap_proof.matrix_entries([reference, waiting, unbooted], github)
        self.assertEqual(len(entries), len(bootstrap_proof.HOSTS))
        self.assertEqual(entries[0], {'project': 'gui_forms', 'runner': 'windows-2022', 'platform': 'windows-x64',
                                      'checkout': 'gui_forms', 'notes_branch': 'gui_forms',
                                      'warm_cache': 'false', 'harness_repository': '', 'harness_commit': ''})
        self.assertEqual(skipped, ['waiting: skipped, because its smoke script tools/ci_build.py is not on '
                                   'owner/waiting main yet'])

    def test_plan_writes_the_matrix_and_the_summary(self) -> None:
        directory: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        output: Path = Path(directory.name) / 'output'
        summary: Path = Path(directory.name) / 'summary'
        projects: Path = harness_testing.REPOSITORY / 'projects'
        github: FakeGitHub = FakeGitHub({'malkuth-software/gui_forms:main:tools/ci_build.py'},
                                        {'malkuth-software/notes:gui_forms'})
        arguments: argparse.Namespace = plan_arguments(projects, output, summary, ['gui_forms', 'plan-paint'])
        printed: io.StringIO = io.StringIO()
        with contextlib.redirect_stdout(printed):
            status: int = bootstrap_proof.plan(arguments, github)
        self.assertEqual(status, 0)
        lines: list[str] = output.read_text(encoding='utf-8').splitlines()
        self.assertEqual(lines[1], 'count=' + str(len(bootstrap_proof.HOSTS)))
        matrix: dict[str, list[dict[str, str]]] = json.loads(lines[0][len('matrix='):])
        self.assertEqual(matrix['include'][0]['project'], 'gui_forms')
        # One runtime job each for macOS and Linux, for this harness (gui_forms has no lock in the fake).
        self.assertEqual(json.loads(lines[2][len('runtimes='):]), {'include': [
            {'runner': 'macos-15', 'platform': 'macos-arm64', 'harness_repository': '', 'harness_commit': ''},
            {'runner': 'ubuntu-24.04', 'platform': 'linux-x64', 'harness_repository': '', 'harness_commit': ''}]})
        self.assertEqual(lines[3], 'runtime_count=2')
        self.assertIn('- plan-paint: skipped, because malkuth-software/notes has no branch plan-paint yet',
                      summary.read_text(encoding='utf-8'))
        self.assertIn('::notice title=Bootstrap proof::plan-paint: skipped', printed.getvalue())


class WorkspaceTests(unittest.TestCase):
    def setUp(self) -> None:
        environment: mock._patch_dict = mock.patch.dict(os.environ, GIT_ENVIRONMENT)
        environment.start()
        self.addCleanup(environment.stop)
        directory: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.workspace: Path = Path(directory.name)
        self.harness: Path = self.workspace / bootstrap_proof.HARNESS_DIRECTORY
        self.harness.mkdir()
        git(self.harness, 'init', '--quiet', '--initial-branch=main')
        git(self.harness, 'commit', '--quiet', '--allow-empty', '-m', 'one')
        self.locked: str = git(self.harness, 'rev-parse', 'HEAD')
        git(self.harness, 'commit', '--quiet', '--allow-empty', '-m', 'two')
        git(self.harness, 'checkout', '--quiet', '--detach', self.locked)
        self.product: Path = self.workspace / 'gui_forms'
        self.product.mkdir()
        git(self.product, 'init', '--quiet', '--initial-branch=main')
        git(self.product, 'commit', '--quiet', '--allow-empty', '-m', 'product')
        notes: Path = self.workspace / 'notes'
        notes.mkdir()
        git(notes, 'init', '--quiet', '--initial-branch=main')
        git(notes, 'commit', '--quiet', '--allow-empty', '-m', 'notes')
        git(notes, 'worktree', 'add', '--quiet', '-b', NOTES_BRANCH, str(self.workspace / ('notes-' + NOTES_BRANCH)))

    def failures(self, commit: str) -> list[str]:
        pinned: lock.Lock = lock.Lock('owner/template_harness', commit)
        failures: list[str] = bootstrap_proof.workspace_failures(self.workspace, 'gui_forms', NOTES_BRANCH, pinned)
        return failures

    def test_the_pinned_harness_and_the_notes_worktree_pass(self) -> None:
        self.assertEqual(self.failures(self.locked), [])

    def test_another_commit_or_a_branch_fails(self) -> None:
        self.assertEqual(len(self.failures('f' * 40)), 1)
        git(self.harness, 'checkout', '--quiet', 'main')
        failures: list[str] = self.failures(git(self.harness, 'rev-parse', 'HEAD'))
        self.assertEqual(len(failures), 1)
        self.assertIn('is on a branch', failures[0])

    def test_the_snapshot_records_the_commits_and_the_cache(self) -> None:
        record: Path = self.workspace / bootstrap_proof.CACHE_RECORD
        record.parent.mkdir(parents=True)
        record.write_text(json.dumps({'tag': CACHE, 'asset': 'a'}), encoding='utf-8')
        before: bootstrap_proof.Before = bootstrap_proof.snapshot(self.workspace, 'gui_forms')
        self.assertEqual(before, bootstrap_proof.Before(product=git(self.product, 'rev-parse', 'HEAD'),
                                                        harness=self.locked, cache=CACHE))

    def test_main_snapshots_then_reports_each_failure(self) -> None:
        (self.product / lock.LOCK_NAME).write_text(
            '[harness]\nrepository = "owner/template_harness"\ncommit = "' + self.locked + '"\n', encoding='utf-8')
        snapshot_file: Path = self.workspace / 'before.json'
        output: io.StringIO = io.StringIO()
        with contextlib.redirect_stdout(output):
            status: int = bootstrap_proof.main(['snapshot', '--workspace', str(self.workspace), '--checkout',
                                                'gui_forms', '--out', str(snapshot_file)])
        self.assertEqual(status, 0)
        log: Path = self.workspace / 'again.log'
        log.write_text('\n'.join(FIRST_WINDOWS_LOG) + '\n', encoding='utf-8')
        arguments: list[str] = ['again', '--log', str(log), '--workspace', str(self.workspace),
                                '--checkout', 'gui_forms', '--notes-branch', NOTES_BRANCH, '--platform', 'linux-x64',
                                '--before', str(snapshot_file)]
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = bootstrap_proof.main(arguments)
        self.assertEqual(status, 1)
        self.assertIn('FAILED: the log has no line starting', output.getvalue())
        log.write_text('\n'.join(AGAIN_WINDOWS_LOG).replace(PINNED, self.locked) + '\n', encoding='utf-8')
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = bootstrap_proof.main(arguments)
        self.assertEqual(status, 0, output.getvalue())


if __name__ == '__main__':
    unittest.main()


class ReceiptLookup:
    """Stands in for ci_main_coverage.covering_receipt: one passing run (11) for gui_forms on Windows."""

    def __init__(self, test: unittest.TestCase) -> None:
        self.test: unittest.TestCase = test
        self.looked_up: list[tuple[str, str, str | None]] = []

    def lookup(self, github: object, kind: str, tree: str, current_run: int, workflow: str, jobs: list[str],
               needed: list[str], name: str | None = None) -> dict[str, object] | None:
        self.test.assertEqual(len(jobs), 1)
        self.test.assertEqual(needed, [])
        self.looked_up.append((kind, jobs[0], workflow))
        self.test.assertEqual((tree, current_run), ('t' * 40, 20))
        self.test.assertEqual(name, 'bootstrap-receipt-' + kind[len('bootstrap-'):] + '-' + tree)
        if kind == 'bootstrap-gui_forms-windows-x64':
            return {'run_id': '11'}
        return None


class RepetitionTests(unittest.TestCase):
    """The proof runs only for changed bootstrap inputs, and once per tree."""

    def plan_files(self) -> tuple[Path, Path]:
        directory: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return Path(directory.name) / 'output', Path(directory.name) / 'summary'

    def ready(self) -> FakeGitHub:
        github: FakeGitHub = FakeGitHub({'malkuth-software/gui_forms:main:tools/ci_build.py'},
                                        {'malkuth-software/notes:gui_forms'})
        return github

    def test_the_bootstrap_inputs_are_the_bootstrap_paths(self) -> None:
        inputs: list[str] = ['bootstrap.sh', 'bootstrap.ps1', 'harness/bootstrap.py', 'harness/restore_local.py',
                             'harness/lock.py', 'harness/windows_toolchain.json', 'projects/file_manager.toml',
                             '.github/workflows/bootstrap.yml', '.github/scripts/proof_step.sh',
                             'harness/install_linux_ci_packages.sh', 'harness/macos_runtime_manifest.py']
        others: list[str] = ['harness/check_state_machines.py', 'harness/test_bootstrap.py', 'docs/workflow.md',
                             'checkpoint/checkpoint.py', '.github/workflows/tests.yml', 'projects/notes/x.toml',
                             'example_app/projects/a.toml', 'README.md']
        path: str
        for path in inputs:
            self.assertTrue(bootstrap_proof.bootstrap_input(path), path)
        for path in others:
            self.assertFalse(bootstrap_proof.bootstrap_input(path), path)
        repository: Path = harness_testing.REPOSITORY
        pattern: str
        for pattern in bootstrap_proof.BOOTSTRAP_INPUTS:
            self.assertTrue(list(repository.glob(pattern)), pattern + ' names no file of this repository')

    def test_no_changed_bootstrap_input_runs_nothing(self) -> None:
        output: Path
        summary: Path
        output, summary = self.plan_files()
        arguments: argparse.Namespace = plan_arguments(harness_testing.REPOSITORY / 'projects', output, summary,
                                                       ['gui_forms'], changed_from='a' * 40)
        with mock.patch.object(bootstrap_proof, 'changed_paths', return_value=['harness/check_state_machines.py']):
            with contextlib.redirect_stdout(io.StringIO()):
                status: int = bootstrap_proof.plan(arguments, self.ready())
        self.assertEqual(status, 0)
        self.assertEqual(output.read_text(encoding='utf-8').splitlines()[1], 'count=0')
        self.assertIn('every project: not run, because no bootstrap input changed since aaaaaaaaaaaa',
                      summary.read_text(encoding='utf-8'))

    def test_a_changed_input_or_an_unknown_base_runs_every_job(self) -> None:
        answer: list[str] | None
        for answer in (['harness/check_state_machines.py', 'harness/restore_local.py'], None):
            output: Path
            summary: Path
            output, summary = self.plan_files()
            arguments: argparse.Namespace = plan_arguments(harness_testing.REPOSITORY / 'projects', output, summary,
                                                           ['gui_forms'], changed_from='a' * 40)
            with mock.patch.object(bootstrap_proof, 'changed_paths', return_value=answer):
                with contextlib.redirect_stdout(io.StringIO()):
                    bootstrap_proof.plan(arguments, self.ready())
            self.assertEqual(output.read_text(encoding='utf-8').splitlines()[1],
                             'count=' + str(len(bootstrap_proof.HOSTS)))

    def test_an_unreadable_base_compares_nothing(self) -> None:
        self.assertIsNone(bootstrap_proof.changed_paths('', harness_testing.REPOSITORY))
        self.assertIsNone(bootstrap_proof.changed_paths('0' * 40, harness_testing.REPOSITORY))
        self.assertIsNone(bootstrap_proof.changed_paths('f' * 40, harness_testing.REPOSITORY))

    def test_a_tree_that_passed_is_not_repeated_on_main(self) -> None:
        output: Path
        summary: Path
        output, summary = self.plan_files()
        arguments: argparse.Namespace = plan_arguments(harness_testing.REPOSITORY / 'projects', output, summary,
                                                       ['gui_forms'], skip_passed=True)
        receipts: ReceiptLookup = ReceiptLookup(self)
        with mock.patch.object(bootstrap_proof.ci_main_coverage, 'covering_receipt', side_effect=receipts.lookup):
            with mock.patch.object(bootstrap_proof.ci_tree_receipt, 'git_field', return_value='t' * 40):
                with contextlib.redirect_stdout(io.StringIO()):
                    bootstrap_proof.plan(arguments, self.ready())
        lines: list[str] = output.read_text(encoding='utf-8').splitlines()
        self.assertEqual(lines[1], 'count=' + str(len(bootstrap_proof.HOSTS) - 1))
        self.assertNotIn('windows-2022', lines[0])
        self.assertIn('gui_forms on windows-2022: not repeated, because run 11 passed it on tree ' + 't' * 40,
                      summary.read_text(encoding='utf-8'))
        self.assertEqual(receipts.looked_up[0], ('bootstrap-gui_forms-windows-x64',
                                                 'bootstrap (gui_forms, windows-2022)',
                                                 '.github/workflows/bootstrap.yml'))

    def test_a_failed_lookup_runs_the_job(self) -> None:
        entry: dict[str, str] = {'project': 'file_manager', 'runner': 'macos-15', 'platform': 'macos-arm64'}
        remaining: list[dict[str, str]]
        passed: list[str]
        with mock.patch.object(bootstrap_proof.ci_main_coverage, 'covering_receipt',
                               side_effect=subprocess.CalledProcessError(1, ['gh'])):
            with contextlib.redirect_stdout(io.StringIO()):
                remaining, passed = bootstrap_proof.passed_entries(
                    [entry], bootstrap_proof.ci_main_coverage.GitHub('o/r'), 't' * 40, 20)
        self.assertEqual((remaining, passed), ([entry], []))

    def test_a_project_without_published_caches_keeps_a_warm_one(self) -> None:
        reference: project.Project = project.load(harness_testing.REFERENCE_PROJECT)
        unpublished: project.Project = dataclasses.replace(reference, cache_asset_prefix=None)
        entries: list[dict[str, str]]
        skipped: list[str]
        entries, skipped = bootstrap_proof.matrix_entries([unpublished], self.ready())
        self.assertEqual(sorted(set(entry['warm_cache'] for entry in entries)), ['true'])
        entries, skipped = bootstrap_proof.matrix_entries([reference], self.ready())
        self.assertEqual(sorted(set(entry['warm_cache'] for entry in entries)), ['false'])

    def test_the_warm_cache_follows_the_project_file_the_bootstrap_reads(self) -> None:
        reference: project.Project = project.load(harness_testing.REFERENCE_PROJECT)
        commit: str = 'c' * 40
        lock_text: str = '[harness]\nrepository = "malkuth-software/template_harness"\ncommit = "' + commit + '"\n'
        pinned_file: str = 'malkuth-software/template_harness:' + commit + ':projects/gui_forms.toml'
        lock_file: str = reference.repository + ':main:harness.lock'
        # The pinned project file is this one, with and without its published cache.
        published_text: str = harness_testing.REFERENCE_PROJECT.read_text(encoding='utf-8')
        unpublished_text: str = '\n'.join(line for line in published_text.splitlines()
                                          if not line.startswith('cache_asset_prefix')) + '\n'
        files: dict[str, str] = {lock_file: lock_text, pinned_file: unpublished_text}
        github: FakeGitHub = FakeGitHub(self.ready().paths, self.ready().branches, files)
        pinned: lock.Lock | None = bootstrap_proof.pinned_harness(reference, github)
        assert pinned is not None
        self.assertEqual((pinned.repository, pinned.commit), ('malkuth-software/template_harness', commit))
        # The pinned file names no published cache: warm, though this file names one.
        self.assertFalse(bootstrap_proof.publishes_cache(reference, pinned, github))
        files[pinned_file] = published_text
        self.assertTrue(bootstrap_proof.publishes_cache(reference, pinned, github))
        unpublished: project.Project = dataclasses.replace(reference, cache_asset_prefix=None)
        self.assertTrue(bootstrap_proof.publishes_cache(unpublished, pinned, github))
        # Without a pinned project file, or one that does not parse, this file decides.
        del files[pinned_file]
        self.assertFalse(bootstrap_proof.publishes_cache(unpublished, pinned, github))
        files[pinned_file] = '[ci\n'
        self.assertTrue(bootstrap_proof.publishes_cache(reference, pinned, github))
        self.assertTrue(bootstrap_proof.publishes_cache(reference, None, github))
        self.assertFalse(bootstrap_proof.publishes_cache(unpublished, None, github))
        files[pinned_file] = unpublished_text
        entries: list[dict[str, str]]
        entries, _ = bootstrap_proof.matrix_entries([reference], github)
        self.assertEqual(sorted(set(entry['warm_cache'] for entry in entries)), ['true'])
        self.assertEqual(sorted(set(entry['harness_commit'] for entry in entries)), [commit])

    def test_one_runtime_job_per_platform_and_pinned_harness(self) -> None:
        def entry(name: str, platform: str, commit: str) -> dict[str, str]:
            runners: dict[str, str] = {'macos-arm64': 'macos-15', 'linux-x64': 'ubuntu-24.04',
                                       'windows-x64': 'windows-2022'}
            return {'project': name, 'runner': runners[platform], 'platform': platform,
                    'harness_repository': 'o/h' if commit else '', 'harness_commit': commit}
        entries: list[dict[str, str]] = [entry('a', 'linux-x64', 'a' * 40), entry('a', 'macos-arm64', 'a' * 40),
                                         entry('b', 'macos-arm64', 'a' * 40), entry('c', 'macos-arm64', ''),
                                         entry('d', 'macos-arm64', 'd' * 40), entry('e', 'linux-x64', 'a' * 40),
                                         entry('f', 'windows-x64', 'f' * 40)]
        self.assertEqual(bootstrap_proof.runtime_entries(entries), [
            {'runner': 'ubuntu-24.04', 'platform': 'linux-x64', 'harness_repository': 'o/h', 'harness_commit': 'a' * 40},
            {'runner': 'macos-15', 'platform': 'macos-arm64', 'harness_repository': 'o/h', 'harness_commit': 'a' * 40},
            {'runner': 'macos-15', 'platform': 'macos-arm64', 'harness_repository': '', 'harness_commit': ''},
            {'runner': 'macos-15', 'platform': 'macos-arm64', 'harness_repository': 'o/h', 'harness_commit': 'd' * 40}])
        self.assertEqual(bootstrap_proof.runtime_entries([entries[6]]), [])

    def test_the_receipt_names_the_checkout_tree(self) -> None:
        directory: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        out: Path = Path(directory.name) / 'receipt'
        github_output: Path = Path(directory.name) / 'github_output'
        arguments: argparse.Namespace = argparse.Namespace(project='file_manager', platform='linux-x64',
                                                           source=Path('.'), out=out, run_id='31')
        fields: dict[str, str] = {'%T': 't' * 40, '%H': 'h' * 40}
        with mock.patch.object(bootstrap_proof.ci_tree_receipt, 'git_field', side_effect=fields.get):
            with mock.patch.dict(os.environ, {'GITHUB_OUTPUT': str(github_output)}):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(bootstrap_proof.write_receipt(arguments), 0)
        receipt: dict[str, object] = json.loads((out / 'receipt.json').read_text(encoding='utf-8'))
        self.assertEqual(receipt, bootstrap_proof.ci_tree_receipt.receipt_for(
            'bootstrap-file_manager-linux-x64', 't' * 40, 'h' * 40, '31', 'everything'))
        self.assertEqual(github_output.read_text(encoding='utf-8'),
                         'artifact=bootstrap-receipt-file_manager-linux-x64-' + 't' * 40 + '\n')
