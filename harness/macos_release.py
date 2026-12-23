#!/usr/bin/env python3
"""Hand a release's macOS applications to the packaging worker and collect its packages.

    python3 harness/macos_release.py send --dist dist/macos-arm64 --repository owner/example --tag v1.2.3
    python3 harness/macos_release.py collect --dist dist/macos-arm64 --repository owner/example --tag v1.2.3

`send` uploads each *.macos-input.tar.gz an in-house build left in --dist
(tapeout_app.py) to the tag's draft release, which only the repository's
writers can see, starts the repository's macos-package.yml workflow for it,
and waits. `collect` takes up the wait again without starting anything. Both
download the finished packages into --dist and check their SHA-256.

A runner that does not come within --start-within minutes, or a run that does
not finish within --finish-within more, ends the wait with exit status 3: the
draft and the queued run stay as they are, for `collect`. Nothing here
publishes a release; that is done by hand, once every asset is there and the
hand-over archives are deleted from the draft. GitHub is reached through gh,
signed in on this host.
"""
from __future__ import annotations

import argparse
from collections.abc import Callable
import json
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

import macos_package
import macos_worker

WORKFLOW: str = 'macos-package.yml'
POLL_SECONDS: float = 20.0
APPEAR_SECONDS: float = 120.0
Tool = Callable[[list[str]], str]


class ReleaseError(RuntimeError):
    """The release cannot go on; the message says why."""


class NotYet(RuntimeError):
    """The worker has not come, or not finished, in the time given."""


def gh(arguments: list[str]) -> str:
    completed: subprocess.CompletedProcess[str] = subprocess.run(['gh', *arguments], check=False, capture_output=True,
                                                                 text=True)
    if completed.returncode != 0:
        raise ReleaseError(f'gh {" ".join(arguments[:2])}: {completed.stderr.strip()}')
    return completed.stdout


class Release:
    """One repository's draft release, reached through gh."""

    def __init__(self, repository: str, tag: str, tool: Tool = gh, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.repository: str = repository
        self.tag: str = tag
        self.tool: Tool = tool
        self.clock: Callable[[], float] = clock
        self.sleep: Callable[[float], None] = sleep

    def assets(self) -> list[str]:
        """The draft's assets; ReleaseError when the tag has no release or a published one."""
        found: dict[str, Any] = json.loads(self.tool(
            ['release', 'view', self.tag, '--repo', self.repository, '--json', 'isDraft,assets']))
        if not found['isDraft']:
            raise ReleaseError(f'{self.tag} of {self.repository} is published; its packages are made on a draft')
        return [asset['name'] for asset in found['assets']]

    def runs(self, title: str) -> list[dict[str, Any]]:
        """The workflow's runs with this title, the newest first."""
        found: list[dict[str, Any]] = json.loads(self.tool(
            ['run', 'list', '--repo', self.repository, '--workflow', WORKFLOW, '--limit', '50', '--json',
             'databaseId,displayTitle,status,conclusion,url']))
        return sorted((run for run in found if run['displayTitle'] == title), key=lambda run: -run['databaseId'])

    def start(self, archive: Path, digest: str) -> int:
        """Upload an archive and start the worker for it; the run's number."""
        if archive.name in self.assets():
            raise ReleaseError(f'{self.tag} has {archive.name} already: use collect, or delete the asset to send again')
        earlier: set[int] = {run['databaseId'] for run in self.runs(title_of(archive.name, digest))}
        self.tool(['release', 'upload', self.tag, str(archive), '--repo', self.repository])
        self.tool(['workflow', 'run', WORKFLOW, '--repo', self.repository, '--field', 'tag=' + self.tag, '--field',
                   'archive=' + archive.name, '--field', 'sha256=' + digest])
        limit: float = self.clock() + APPEAR_SECONDS
        while True:
            new: list[int] = [run['databaseId'] for run in self.runs(title_of(archive.name, digest))
                              if run['databaseId'] not in earlier]
            if new:
                return new[0]
            if self.clock() >= limit:
                raise NotYet(f'GitHub lists no run for {archive.name} yet')
            self.sleep(POLL_SECONDS / 4)

    def wait(self, number: int, title: str, start_within: float, finish_within: float) -> None:
        """Return once the run succeeded. The time to finish counts from when a runner took it."""
        limit: float = self.clock() + start_within * 60
        started: bool = False
        while True:
            run: dict[str, Any] | None = next((run for run in self.runs(title) if run['databaseId'] == number), None)
            if run is None:
                raise ReleaseError(f'{self.repository} no longer lists run {number}')
            if run['status'] == 'completed':
                if run['conclusion'] != 'success':
                    raise ReleaseError(f'the worker ended with {run["conclusion"]}: {run["url"]}')
                return
            if run['status'] == 'in_progress' and not started:
                started, limit = True, self.clock() + finish_within * 60
            if self.clock() >= limit:
                raise NotYet(f'the run has not finished after {finish_within:g} minutes: {run["url"]}' if started else
                             f'no runner came within {start_within:g} minutes: {run["url"]}')
            self.sleep(POLL_SECONDS)

    def download(self, archive: Path, digest: str, output: Path) -> list[Path]:
        """The worker's packages, checked against its record of this archive."""
        record_name: str = archive.name.removesuffix(macos_worker.ARCHIVE_SUFFIX) + macos_worker.RECORD_SUFFIX
        names: list[str] = macos_worker.output_names(macos_worker.read_description(archive))
        missing: list[str] = sorted({record_name, *names} - set(self.assets()))
        if missing:
            raise ReleaseError(f'{self.tag} lacks ' + ', '.join(missing))
        name: str
        for name in (record_name, *names):
            self.tool(['release', 'download', self.tag, '--repo', self.repository, '--pattern', name, '--dir',
                       str(output), '--clobber'])
        record: dict[str, Any] = json.loads((output / record_name).read_text(encoding='utf-8'))
        if record['made_from']['sha256'] != digest:
            raise ReleaseError(f'{record_name} is about another {archive.name}')
        for name in names:
            found: str = macos_worker.file_sha256(output / name)
            if found != record['packages'][name]:
                raise ReleaseError(f'{name} arrived with the SHA-256 {found}, not {record["packages"][name]}')
            (output / (name + '.sha256')).write_text(f'{found}  {name}\n', encoding='utf-8')
        print(f'{", ".join(names)}: {record["start"]}')
        return [output / name for name in names]


def title_of(archive: str, digest: str) -> str:
    """The run-name of macos-package.yml, by which a run is found again."""
    return f'macOS package: {archive} {digest}'


def archives_in(dist: Path) -> list[tuple[Path, str]]:
    # tapeout_app.py's receipt names the entry the application was built from.
    receipt: Path = dist / 'tapeout.json'
    made_from: str = json.loads(receipt.read_text(encoding='utf-8'))['tapeout'] if receipt.is_file() else ''
    if macos_package.trial_text(dist) or made_from.startswith('trial-'):
        raise ReleaseError(f'{dist} is a trial build, which is never released: build it again without --trial')
    result: list[tuple[Path, str]] = [(path, macos_worker.file_sha256(path))
                                      for path in sorted(dist.glob('*' + macos_worker.ARCHIVE_SUFFIX))]
    if not result:
        raise ReleaseError(f'{dist} holds no *{macos_worker.ARCHIVE_SUFFIX}; an in-house macOS build writes them')
    return result


def make_packages(release: Release, dist: Path, send: bool, start_within: float, finish_within: float) -> None:
    archives: list[tuple[Path, str]] = archives_in(dist)
    present: list[str] = release.assets()
    waiting: list[tuple[Path, str, int]] = []
    archive: Path
    digest: str
    number: int
    if send:
        again: list[str] = [archive.name for archive, digest in archives if archive.name in present]
        if again:
            raise ReleaseError(f'{release.tag} already has ' + ', '.join(again)
                               + ': use collect, or delete them to send again')
    for archive, digest in archives:
        if send:
            waiting.append((archive, digest, release.start(archive, digest)))
            continue
        runs: list[dict[str, Any]] = release.runs(title_of(archive.name, digest))
        if not runs:
            raise ReleaseError(f'the worker was not started for this {archive.name}: use send')
        waiting.append((archive, digest, runs[0]['databaseId']))
    for archive, digest, number in waiting:
        release.wait(number, title_of(archive.name, digest), start_within, finish_within)
        release.download(archive, digest, dist)
    print(f'{release.tag} is still a draft. Before it is published, delete from it: '
          + ', '.join(archive.name for archive, digest in archives))


def main(arguments: list[str]) -> int:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(description='macOS packages made by the GitHub worker.')
    parser.add_argument('command', choices=('send', 'collect'))
    parser.add_argument('--dist', type=Path, required=True, help='the output folder of the in-house build')
    parser.add_argument('--repository', required=True, help='owner/name')
    parser.add_argument('--tag', required=True, help="the draft release's tag")
    parser.add_argument('--start-within', type=float, default=30.0, help='minutes to wait for a runner')
    parser.add_argument('--finish-within', type=float, default=30.0, help='minutes to wait once it runs')
    options: argparse.Namespace = parser.parse_args(arguments)
    try:
        make_packages(Release(options.repository, options.tag), options.dist, options.command == 'send',
                      options.start_within, options.finish_within)
    except NotYet as error:
        print(f'macos_release: {error}\nThe draft is as it was. Take it up again with collect.', file=sys.stderr)
        return 3
    except (ReleaseError, macos_worker.WorkerError, OSError, KeyError, ValueError) as error:
        print(f'macos_release: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
