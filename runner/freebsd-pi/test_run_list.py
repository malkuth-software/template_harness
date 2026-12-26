"""Unit tests for run_list.py, by class: whatever CTest reports, the run list a job carries to a
FreeBSD test host names only files inside the build tree and only lines STXlib's run_list.h accepts.

  R1  every test's program and working directory are inside the build tree, as relative paths; a
      test with either outside (absolute elsewhere, or through "..") refuses the whole job;
  R2  every timeout is 1..--timeout-max, whatever TIMEOUT says (absent, 0, fractional, huge);
  R3  every rendered line is tab-separated printable fields with none empty, and the first is the
      magic line; a name, argument or environment entry that would break that refuses the job;
  R4  excluded labels and DISABLED tests never reach the list; duplicate names and an
      environment variable given two values refuse the job.
"""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import run_list  # noqa: E402


def test_entry(name: str, command: list[str], **props: object) -> dict[str, object]:
    return {'name': name, 'command': command,
            'properties': [{'name': key, 'value': value} for key, value in props.items()]}


class RunListPlan(unittest.TestCase):
    def setUp(self) -> None:
        self.scratch = tempfile.TemporaryDirectory()
        self.build = Path(self.scratch.name) / 'build'
        (self.build / 'tests').mkdir(parents=True)
        self.addCleanup(self.scratch.cleanup)

    def plan(self, tests: list[dict[str, object]], timeout_max: int = 60):
        return run_list.plan({'tests': tests}, self.build, {'display'}, timeout_max)

    def test_paths_inside(self) -> None:  # R1
        inside = str(self.build / 'tests' / 'unit')
        lines, _, files = self.plan([test_entry('a', [inside, '--x'])])
        self.assertEqual(lines[0][3:5], ['tests', 'tests/unit'])
        self.assertEqual(files, ['tests/unit'])
        for outside in ('/usr/bin/true', str(self.build / '..' / 'escape'), str(self.build.parent / 'other')):
            with self.assertRaises(run_list.Refused, msg=outside):
                self.plan([test_entry('a', [outside])])
        with self.assertRaises(run_list.Refused):
            self.plan([test_entry('a', [inside], WORKING_DIRECTORY='/tmp')])

    def test_timeouts(self) -> None:  # R2
        inside = str(self.build / 'tests' / 'unit')
        for value, expected in ((None, 60), (0, 60), ('0', 60), (0.4, 1), (12.9, 12), (90, 60), (100000, 60)):
            props = {} if value is None else {'TIMEOUT': value}
            lines, _, _ = self.plan([test_entry('a', [inside], **props)])
            self.assertEqual(int(lines[0][2]), expected, value)
            self.assertTrue(1 <= int(lines[0][2]) <= 60)

    def test_rendered_lines(self) -> None:  # R3
        inside = str(self.build / 'tests' / 'unit')
        lines, environment, _ = self.plan([test_entry('gui.layout_1', [inside, '--filter=A B'],
                                                      ENVIRONMENT=['LANG=C.UTF-8'])])
        text = run_list.render(lines, environment)
        rows = text.split('\n')
        self.assertEqual(rows[0], 'stxtest-run\t1')
        self.assertEqual(rows[-1], '')
        for row in rows[1:-1]:
            fields = row.split('\t')
            self.assertTrue(all(fields) and all(run_list.FIELD.fullmatch(field) for field in fields), row)
        for bad in (test_entry('a b', [inside]), test_entry('a\tb', [inside]), test_entry('', [inside]),
                    test_entry('a', [inside, 'x\ty']), test_entry('a', [inside, '']),
                    test_entry('a', [inside], ENVIRONMENT=['lower=1']),
                    test_entry('a', [inside], ENVIRONMENT=['A=b\tc'])):
            with self.assertRaises(run_list.Refused, msg=bad):
                self.plan([bad])

    def test_selection(self) -> None:  # R4
        inside = str(self.build / 'tests' / 'unit')
        lines, _, _ = self.plan([test_entry('a', [inside]), test_entry('b', [inside], LABELS=['display']),
                                 test_entry('c', [inside], DISABLED=True)])
        self.assertEqual([line[1] for line in lines], ['a'])
        with self.assertRaises(run_list.Refused):
            self.plan([test_entry('a', [inside]), test_entry('a', [inside])])
        with self.assertRaises(run_list.Refused):
            self.plan([test_entry('a', [inside], ENVIRONMENT=['X=1']), test_entry('b', [inside], ENVIRONMENT=['X=2'])])


if __name__ == '__main__':
    unittest.main()
