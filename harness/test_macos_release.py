#!/usr/bin/env python3
"""Tests of macos_release.py against a made-up GitHub: no network and no gh takes part.

    python3 -B harness/test_macos_release.py
"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import tempfile
from typing import Any
import unittest

import macos_package
import macos_release
import macos_worker

ARCHIVE: str = 'sample-1.0.macos-input.tar.gz'
RECORD: str = 'sample-1.0.macos.json'


class GitHub:
    """gh as macos_release calls it: a draft, and a worker that goes through `states`, one at each look."""

    def __init__(self, folder: Path, states: list[tuple[str, str]]) -> None:
        self.folder: Path = folder
        self.states: list[tuple[str, str]] = states
        self.draft: bool = True
        self.runs: list[dict[str, Any]] = []
        self.time: float = 0.0
        folder.mkdir()

    def sleep(self, seconds: float) -> None:
        self.time += seconds

    def __call__(self, arguments: list[str]) -> str:
        verb: tuple[str, str] = (arguments[0], arguments[1])
        if verb == ('release', 'view'):
            return json.dumps({'isDraft': self.draft, 'assets': [{'name': path.name} for path in self.folder.iterdir()]})
        if verb == ('release', 'upload'):
            shutil.copy2(arguments[3], self.folder)
        elif verb == ('release', 'download'):
            shutil.copy2(self.folder / arguments[arguments.index('--pattern') + 1],
                         arguments[arguments.index('--dir') + 1])
        elif verb == ('workflow', 'run'):
            fields: dict[str, str] = dict(value.split('=', 1) for value in arguments if '=' in value)
            self.runs.append({'databaseId': len(self.runs) + 1, 'url': 'the run', 'displayTitle':
                              macos_release.title_of(fields['archive'], fields['sha256'])})
        elif verb == ('run', 'list'):
            if self.runs:
                status: str
                conclusion: str
                status, conclusion = self.states.pop(0) if len(self.states) > 1 else self.states[0]
                self.runs[-1].update(status=status, conclusion=conclusion)
                if conclusion == 'success':
                    self.work()
            return json.dumps(self.runs)
        return ''

    def work(self) -> None:
        (self.folder / 'sample-1.0.zip').write_bytes(b'zip')
        (self.folder / RECORD).write_text(json.dumps({
            'made_from': {'sha256': macos_worker.file_sha256(self.folder / ARCHIVE)}, 'start': 'started',
            'packages': {'sample-1.0.zip': macos_worker.file_sha256(self.folder / 'sample-1.0.zip')}}), encoding='utf-8')


class ReleaseTests(unittest.TestCase):
    def setUp(self) -> None:
        folder: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root: Path = Path(folder.name)
        self.dist: Path = self.root / 'dist'
        self.dist.mkdir()
        app: Path = self.root / 'Sample.app'
        app.mkdir()
        macos_package.write_archive(app, {
            'schema': 1, 'app': 'Sample.app', 'sign': [], 'files': {}, 'package': None,
            'zip': {'name': 'sample-1.0.zip', 'options': []}}, self.dist / ARCHIVE)

    def make(self, github: GitHub, send: bool = True) -> None:
        release: macos_release.Release = macos_release.Release('owner/sample', 'v1.0', github, lambda: github.time,
                                                               github.sleep)
        macos_release.make_packages(release, self.dist, send, 30, 30)

    def test_the_packages_come_back_checked(self) -> None:
        github: GitHub = GitHub(self.root / 'draft', [('queued', ''), ('in_progress', ''), ('completed', 'success')])
        self.make(github)
        self.assertEqual((self.dist / 'sample-1.0.zip').read_bytes(), b'zip')
        self.assertTrue((self.dist / 'sample-1.0.zip.sha256').is_file())

    def test_a_runner_that_never_comes_is_said_and_collected_later(self) -> None:
        github: GitHub = GitHub(self.root / 'draft', [('queued', '')])
        with self.assertRaisesRegex(macos_release.NotYet, 'no runner came within 30 minutes'):
            self.make(github)
        self.assertEqual([path.name for path in github.folder.iterdir()], [ARCHIVE])
        with self.assertRaisesRegex(macos_release.ReleaseError, 'use collect'):
            self.make(github)
        github.states = [('completed', 'success')]
        self.make(github, send=False)
        self.assertEqual(len(github.runs), 1)

    def test_a_failed_run_a_changed_package_and_a_published_release_are_refused(self) -> None:
        with self.assertRaisesRegex(macos_release.ReleaseError, 'ended with failure'):
            self.make(GitHub(self.root / 'failed', [('completed', 'failure')]))
        github: GitHub = GitHub(self.root / 'changed', [('in_progress', ''), ('completed', 'success')])
        original: Any = github.work

        def work() -> None:
            original()
            (github.folder / 'sample-1.0.zip').write_bytes(b'other')

        github.work = work  # type: ignore[method-assign]
        with self.assertRaisesRegex(macos_release.ReleaseError, 'arrived with the SHA-256'):
            self.make(github)
        github = GitHub(self.root / 'published', [('completed', 'success')])
        github.draft = False
        with self.assertRaisesRegex(macos_release.ReleaseError, 'is published'):
            self.make(github)

    def test_a_trial_build_is_refused_before_anything_is_sent(self) -> None:
        github: GitHub = GitHub(self.root / 'draft', [('completed', 'success')])
        name: str
        text: str
        for name, text in ((macos_package.TRIAL_NAME, 'a trial'), ('tapeout.json', '{"tapeout": "trial-sdk-macos-arm64-0"}')):
            with self.subTest(name=name):
                (self.dist / name).write_text(text, encoding='utf-8')
                with self.assertRaisesRegex(macos_release.ReleaseError, 'never released'):
                    self.make(github)
                (self.dist / name).unlink()
        self.assertEqual(list(github.folder.iterdir()), [])



if __name__ == '__main__':
    unittest.main()
