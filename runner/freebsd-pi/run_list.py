#!/usr/bin/env python3
"""Write a FreeBSD test host's job from a cross-built CMake tree: run.tsv and the files to copy.

The NUC cross-builds a product for freebsd-arm64 or freebsd-x64
(harness/cmake/llvm-freebsd-*.cmake), then

    python3 runner/freebsd-pi/run_list.py --build BUILD --job JOB [--exclude-label L]... [--timeout-max 60]

reads `ctest --show-only=json-v1` in BUILD and writes JOB/run.tsv (the format
STXlib's runtime/testhost/run_list.h reads) and a copy of every file the tests
need under JOB/ at its path relative to BUILD: each test's program, its working
directory's files when it is inside BUILD, and BUILD/.testhost-data when it
exists (the product lists test data there). A test is refused (the whole job,
exit 1) when its program or working directory is outside BUILD, its name has a
byte the run list refuses, or two tests share a name after the rules below.

Rules (the owner's: no test over a minute; the job within the 30-minute run):
  - a test's timeout is its CTest TIMEOUT, else 60 s, capped at --timeout-max
    (default 60); a test whose TIMEOUT is larger is kept with the cap and named
    on stderr;
  - a test carrying any --exclude-label (the display tests: no X server on the
    appliance) or DISABLED is left out and counted;
  - the environment is the union of the tests' ENVIRONMENT properties when they
    agree (a NAME given two values is refused), plus GF_TEST_HOST=freebsd.
A test that skips returns 77 (SKIP_RETURN_CODE), as on every other host.
Exit status: 0 written, 1 refused, 2 usage. Standard library only.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys

NAME = re.compile(r'[A-Za-z0-9._-]{1,128}')
ENV_NAME = re.compile(r'[A-Z][A-Z0-9_]*')
FIELD = re.compile(r'[ -~]+')  # printable ASCII and space, no tab
TIMEOUT_DEFAULT = 60


class Refused(Exception):
    pass


def properties(test: dict[str, object]) -> dict[str, object]:
    found: dict[str, object] = {}
    for item in test.get('properties', []) or []:
        if isinstance(item, dict) and 'name' in item:
            found[str(item['name'])] = item.get('value')
    return found


def relative_inside(path: str, build: Path) -> PurePosixPath:
    resolved = Path(path).resolve()
    try:
        relative = resolved.relative_to(build.resolve())
    except ValueError as error:
        raise Refused(f'{path} is outside the build tree {build}') from error
    posix = PurePosixPath(relative.as_posix())
    if not posix.parts or '..' in posix.parts:
        raise Refused(f'{path} is not a path inside the build tree')
    return posix


def plan(document: dict[str, object], build: Path, exclude: set[str], timeout_max: int
         ) -> tuple[list[list[str]], dict[str, str], list[str]]:
    """The run list's test lines, its environment, and the build-relative files to copy."""
    tests: list[list[str]] = []
    environment: dict[str, str] = {'GF_TEST_HOST': 'freebsd'}
    files: list[str] = []
    names: set[str] = set()
    left_out = 0
    for test in document.get('tests', []) or []:
        if not isinstance(test, dict):
            raise Refused('a test entry is not an object')
        name = str(test.get('name', ''))
        props = properties(test)
        labels = props.get('LABELS') or []
        if props.get('DISABLED') or (isinstance(labels, list) and exclude.intersection(map(str, labels))):
            left_out += 1
            continue
        command = test.get('command')
        if not isinstance(command, list) or not command:
            raise Refused(f'{name}: no command')
        if not NAME.fullmatch(name):
            raise Refused(f'{name!r}: not a run-list name ([A-Za-z0-9._-], at most 128)')
        if name in names:
            raise Refused(f'{name}: two tests share the name')
        names.add(name)
        program = relative_inside(str(command[0]), build)
        directory = props.get('WORKING_DIRECTORY')
        cwd = relative_inside(str(directory), build) if directory else program.parent
        if str(cwd) == '.':
            cwd = PurePosixPath('.')
        timeout = props.get('TIMEOUT')
        seconds = TIMEOUT_DEFAULT if timeout in (None, 0, '0') else int(float(str(timeout)))
        if seconds > timeout_max:
            print(f'run_list: {name}: TIMEOUT {seconds} s capped at {timeout_max} s', file=sys.stderr)
            seconds = timeout_max
        seconds = max(seconds, 1)
        arguments = [str(argument) for argument in command[1:]]
        for field in arguments:
            if not FIELD.fullmatch(field):
                raise Refused(f'{name}: an argument with a tab, a control byte or nothing in it')
        for entry in props.get('ENVIRONMENT') or []:
            key, _, value = str(entry).partition('=')
            if not ENV_NAME.fullmatch(key) or not FIELD.fullmatch(f'{key}={value}'):
                raise Refused(f'{name}: environment {entry!r} is not NAME=value')
            if environment.get(key, value) != value:
                raise Refused(f'{name}: {key} has two values among the tests')
            environment[key] = value
        tests.append(['test', name, str(seconds), str(cwd), str(program)] + arguments)
        files.append(str(program))
    print(f'run_list: {len(tests)} tests, {left_out} left out', file=sys.stderr)
    return tests, environment, files


def render(tests: list[list[str]], environment: dict[str, str]) -> str:
    lines = ['stxtest-run\t1']
    lines += [f'env\t{key}={value}' for key, value in sorted(environment.items())]
    lines += ['\t'.join(fields) for fields in tests]
    return '\n'.join(lines) + '\n'


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--build', required=True)
    parser.add_argument('--job', required=True)
    parser.add_argument('--exclude-label', action='append', default=[])
    parser.add_argument('--timeout-max', type=int, default=TIMEOUT_DEFAULT)
    parser.add_argument('--ctest', default='ctest')
    options = parser.parse_args(argv)
    build = Path(options.build)
    job = Path(options.job)
    try:
        shown = subprocess.run([options.ctest, '--show-only=json-v1'], cwd=build, check=True,
                               capture_output=True, text=True).stdout
        tests, environment, files = plan(json.loads(shown), build, set(options.exclude_label), options.timeout_max)
        job.mkdir(parents=True, exist_ok=True)
        for relative in sorted(set(files)):
            destination = job / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(build / relative, destination)
        for line in tests:
            # Each working directory exists in the job, files or not.
            (job / line[3]).mkdir(parents=True, exist_ok=True)
        data = build / '.testhost-data'
        if data.is_dir():
            shutil.copytree(data, job / '.testhost-data', dirs_exist_ok=True, symlinks=True)
        (job / 'run.tsv').write_text(render(tests, environment), encoding='ascii')
        return 0
    except (Refused, ValueError, OSError, subprocess.CalledProcessError) as error:
        print(f'run_list: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
