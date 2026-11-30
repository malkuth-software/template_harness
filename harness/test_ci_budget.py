"""The CI budget's job limit in the harness's workflows and the app template.

docs/ci.md, "The CI budget": a run takes 30 minutes, and a job over 50
minutes is a problem (owner, 2026-11-30). A job that no longer fits is
split or cached, never given a longer timeout. So no job here may set a
timeout over 50 minutes: neither a job's `timeout-minutes`, nor a
`timeout_minutes` passed to a reusable workflow, nor a reusable workflow's
`timeout_minutes` input default. The app template is read as text, since
its `{{...}}` fields are filled in by new_app.
"""
from __future__ import annotations
from pathlib import Path
import re
import unittest

import harness_testing

ROOT: Path = harness_testing.REPOSITORY
LIMIT_MINUTES: int = 50
WORKFLOW_DIRECTORIES: tuple[str, ...] = ('.github/workflows', 'templates/app/.github/workflows')
# A job's timeout-minutes, or a timeout_minutes passed with `with:`.
SET_TIMEOUT: re.Pattern[str] = re.compile(r'^\s*timeout[-_]minutes:\s*(\S.*?)\s*$')
# A reusable workflow's input: `timeout_minutes:` with nothing after it.
INPUT_TIMEOUT: re.Pattern[str] = re.compile(r'^(\s*)timeout_minutes:\s*$')
DEFAULT: re.Pattern[str] = re.compile(r'^\s*default:\s*(\S+)\s*$')


def workflow_files() -> list[Path]:
    """Every workflow file the harness ships or new_app writes."""
    files: list[Path] = []
    for directory in WORKFLOW_DIRECTORIES:
        files.extend(sorted((ROOT / directory).glob('*.yml')))
    return files


def timeouts(text: str) -> list[tuple[int, str]]:
    """(line number, value) of every timeout the text sets, an input's default among them."""
    found: list[tuple[int, str]] = []
    lines: list[str] = text.splitlines()
    for index, line in enumerate(lines):
        match = SET_TIMEOUT.match(line)
        if match:
            found.append((index + 1, match.group(1)))
            continue
        match = INPUT_TIMEOUT.match(line)
        if not match:
            continue
        indent: int = len(match.group(1))
        for following in range(index + 1, len(lines)):
            inner: str = lines[following]
            if inner.strip() and len(inner) - len(inner.lstrip()) <= indent:
                break
            default = DEFAULT.match(inner)
            if default:
                found.append((following + 1, default.group(1)))
                break
    return found


def over_limit(text: str) -> list[str]:
    """Each literal timeout over the limit, as 'line N: value'; expressions are the input's to bound."""
    return ['line {}: {}'.format(number, value) for number, value in timeouts(text)
            if value.isdigit() and int(value) > LIMIT_MINUTES]


class TimeoutScanTest(unittest.TestCase):
    def test_finds_job_passed_and_default_timeouts(self) -> None:
        text: str = '\n'.join([
            'on:',
            '  workflow_call:',
            '    inputs:',
            '      timeout_minutes:',
            '        type: number',
            '        default: 70',
            'jobs:',
            '  build:',
            '    timeout-minutes: ${{ inputs.timeout_minutes }}',
            '  native:',
            '    with:',
            '      timeout_minutes: 90',
            '  docs:',
            '    timeout-minutes: 10',
        ])
        self.assertEqual(timeouts(text), [(6, '70'), (9, '${{ inputs.timeout_minutes }}'), (12, '90'), (14, '10')])
        self.assertEqual(over_limit(text), ['line 6: 70', 'line 12: 90'])

    def test_an_input_without_a_default_sets_nothing(self) -> None:
        text: str = '\n'.join([
            '    inputs:',
            '      timeout_minutes:',
            '        type: number',
            '      other:',
            '        default: 99',
        ])
        self.assertEqual(timeouts(text), [])


class CiBudgetTest(unittest.TestCase):
    def test_the_workflows_exist(self) -> None:
        names: set[str] = {path.relative_to(ROOT).as_posix() for path in workflow_files()}
        self.assertIn('.github/workflows/example.yml', names)
        self.assertIn('.github/workflows/harness-native.yml', names)
        self.assertIn('templates/app/.github/workflows/ci.yml', names)

    def test_no_timeout_is_over_the_limit(self) -> None:
        for path in workflow_files():
            with self.subTest(workflow=path.relative_to(ROOT).as_posix()):
                self.assertEqual(over_limit(path.read_text(encoding='utf-8')), [])


if __name__ == '__main__':
    unittest.main()
