"""Unit tests for recorded model-checker runs: ic_record_run.py records them, ic_declarations.py merges them.

Properties:
  R1  a run ends as pass (exit 0 and the passing text), fail (the failing
      status when one is named, and one of the failing texts) or error
      (anything else, the right text with another status included);
  R2  record runs each listed command, writes what it ended as with the
      declaration's and the sources' hashes, keeps records of checks it did
      not run, and exits 1 when a run did not end as expected;
  R3  a run expected to fail that names no failing text is a usage error
      (exit 2), and so is a project file without model_checks;
  R4  the merge counts a record only when every run ended as expected, and
      discharges its obligation only while the declaration's and the
      sources' hashes are current; a changed source reopens it; a project
      without deductions still merges model checks;
  R5  the source hashes ignore CRLF line endings, on both sides.
"""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import textwrap
import unittest
from contextlib import redirect_stderr, redirect_stdout

import ic_declarations as ic
import ic_record_run as record_run

DECLARATION: str = textwrap.dedent('''\
    schema = 1
    component = "Slot"
    namespace = "demo"
    header = "slot.hpp"
    anchor = "class Slot final {"
    thread = "owner"

    [[call]]
    name = "close"
    declarations = ["void close() noexcept;"]
    ''')

PROJECT: str = textwrap.dedent('''\
    schema = 1
    declarations = ["d.ic.toml"]
    manifest_column = "m.json"
    blocks = "blocks"
    obligations = "proofs"
    model_checks = "checks.json"
    ''')


def spec_text(runs: str, failing_text: str = '["VIOLATION"]') -> str:
    python: str = json.dumps(sys.executable)
    text: str = textwrap.dedent('''\
        schema = 1

        [[check]]
        id = "x.check"
        declaration = "d.ic.toml"
        tool = "fake"
        sources = ["model.c"]
        passing_text = "No errors"
        failing_text = FAILING
        runs = [
        RUNS
        ]
        ''').replace('FAILING', failing_text).replace('RUNS', runs.replace('PY', python))
    return text


class EndedAsTests(unittest.TestCase):
    def test_r1_outcomes(self) -> None:
        self.assertEqual(record_run.ended_as(0, 'No errors were detected', 'No errors', ['VIOLATION']), 'pass')
        self.assertEqual(record_run.ended_as(1, 'No errors', 'No errors', ['VIOLATION']), 'error')
        self.assertEqual(record_run.ended_as(42, 'VIOLATION here', 'No errors', ['VIOLATION']), 'fail')
        self.assertEqual(record_run.ended_as(42, 'VIOLATION here', 'No errors', ['VIOLATION'], 42), 'fail')
        self.assertEqual(record_run.ended_as(1, 'VIOLATION here', 'No errors', ['VIOLATION'], 42), 'error')
        self.assertEqual(record_run.ended_as(1, 'unknown option', 'No errors', ['VIOLATION']), 'error')
        self.assertEqual(record_run.texts_of('a'), ['a'])
        self.assertEqual(record_run.texts_of(['a', 'b']), ['a', 'b'])


class RecordTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        (self.root / 'd.ic.toml').write_text(DECLARATION, encoding='utf-8')
        (self.root / 'model.c').write_text('int main(void) { return 0; }\n', encoding='utf-8')
        (self.root / 'project.toml').write_text(PROJECT, encoding='utf-8')

    def tearDown(self) -> None:
        self.directory.cleanup()

    def run_tool(self, spec: str, *extra: str) -> int:
        (self.root / 'spec.toml').write_text(spec, encoding='utf-8')
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            status: int = record_run.main(['--config', 'project.toml', '--root', str(self.root),
                                           '--spec', 'spec.toml', *extra, 'record'])
        return status

    def test_r2_record_and_merge(self) -> None:
        runs: str = ('  { command = [PY, "-c", "print(\'No errors\')"], expect = "pass" },\n'
                     '  { command = [PY, "-c", "import sys; print(\'VIOLATION\'); sys.exit(42)"], expect = "fail" },')
        self.assertEqual(self.run_tool(spec_text(runs)), 0)
        written = json.loads((self.root / 'checks.json').read_text(encoding='utf-8'))
        check = written['checks'][0]
        self.assertEqual(check['id'], 'x.check')
        self.assertEqual([run['ended'] for run in check['runs']], ['pass', 'fail'])
        self.assertEqual(check['declaration_sha256'], hashlib.sha256(DECLARATION.encode('utf-8')).hexdigest())
        self.assertEqual(check['sources']['model.c'],
                         hashlib.sha256((self.root / 'model.c').read_bytes()).hexdigest())
        project = ic.load_project(self.root / 'project.toml', self.root)
        self.assertEqual(project.model_checks, 'checks.json')
        self.assertEqual(project.deductions, '')
        declaration = ic.load_declaration(self.root, 'd.ic.toml')
        obligations: str = json.dumps({'obligations': [{'id': 'x.check', 'status': 'open'},
                                                       {'id': 'x.other', 'status': 'open'}]})
        merged = json.loads(ic.deduced(project, declaration, obligations))
        status = {item['id']: item['status'] for item in merged['obligations']}
        self.assertEqual(status, {'x.check': 'discharged', 'x.other': 'open'})
        self.assertEqual(merged['obligations'][0]['tool'], 'fake')
        self.assertIn('runs', merged['obligations'][0])
        (self.root / 'model.c').write_text('int main(void) { return 0; }\r\n', encoding='utf-8', newline='')
        merged = json.loads(ic.deduced(project, declaration, obligations))
        self.assertEqual(merged['obligations'][0]['status'], 'discharged', 'CRLF alone changes nothing (R5)')
        (self.root / 'model.c').write_text('int main(void) { return 1; }\n', encoding='utf-8')
        merged = json.loads(ic.deduced(project, declaration, obligations))
        self.assertEqual(merged['obligations'][0]['status'], 'open', 'a changed source reopens it (R4)')

    def test_r2_broken_variant_that_passes(self) -> None:
        runs: str = '  { command = [PY, "-c", "print(\'No errors\')"], expect = "fail" },'
        self.assertEqual(self.run_tool(spec_text(runs)), 1)
        written = json.loads((self.root / 'checks.json').read_text(encoding='utf-8'))
        self.assertEqual(written['checks'][0]['runs'][0]['ended'], 'pass')
        project = ic.load_project(self.root / 'project.toml', self.root)
        self.assertEqual(ic.model_check_records(project), [])

    def test_r2_keeps_other_records(self) -> None:
        kept = {'id': 'y.kept', 'runs': [{'command': 'c', 'expect': 'pass', 'ended': 'pass'}]}
        (self.root / 'checks.json').write_text(json.dumps({'schema': 1, 'checks': [kept]}), encoding='utf-8')
        runs: str = '  { command = [PY, "-c", "print(\'No errors\')"], expect = "pass" },'
        self.assertEqual(self.run_tool(spec_text(runs)), 0)
        written = json.loads((self.root / 'checks.json').read_text(encoding='utf-8'))
        self.assertEqual([check['id'] for check in written['checks']], ['x.check', 'y.kept'])

    def test_r3_usage_errors(self) -> None:
        runs: str = '  { command = [PY, "-c", "pass"], expect = "fail" },'
        self.assertEqual(self.run_tool(spec_text(runs, '[]')), 2)
        (self.root / 'project.toml').write_text(PROJECT.replace('model_checks = "checks.json"\n', ''),
                                                encoding='utf-8')
        runs = '  { command = [PY, "-c", "pass"], expect = "pass" },'
        self.assertEqual(self.run_tool(spec_text(runs)), 2)


class MergeTests(unittest.TestCase):
    def test_r4_only_records_whose_runs_all_ended_as_expected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'model.c').write_text('int main(void) { return 0; }\n', encoding='utf-8')
            source_hash: str = hashlib.sha256((root / 'model.c').read_bytes()).hexdigest()
            (root / 'd.ic.toml').write_text(DECLARATION, encoding='utf-8')
            declaration = ic.load_declaration(root, 'd.ic.toml')
            declaration_hash: str = hashlib.sha256(declaration.text.encode('utf-8')).hexdigest()

            def record(identifier: str, runs: list[tuple[str, str]],
                       sources: dict[str, str] | None = None) -> dict[str, object]:
                return {'id': identifier, 'declaration': 'd.ic.toml', 'declaration_sha256': declaration_hash,
                        'sources': sources if sources is not None else {'model.c': source_hash},
                        'level': 'model-checked', 'tool': 'GenMC', 'method': 'm', 'premises': ['p'],
                        'runs': [{'command': 'c', 'expect': wanted, 'ended': ended} for wanted, ended in runs]}

            checks = [record('x.good', [('pass', 'pass'), ('fail', 'fail')]),
                      record('x.broken_passed', [('pass', 'pass'), ('fail', 'pass')]),
                      record('x.failed', [('pass', 'error')]),
                      record('x.stale', [('pass', 'pass')], {'model.c': '0' * 64})]
            (root / 'checks.json').write_text(json.dumps({'schema': 1, 'checks': checks}), encoding='utf-8')
            project = ic.Project(root, ('d.ic.toml',), 'm.json', 'blocks', 'proofs', 'gen', 120,
                                 model_checks='checks.json')
            counted = {str(item['id']) for item in ic.model_check_records(project)}
            self.assertEqual(counted, {'x.good', 'x.stale'})
            obligations: str = json.dumps({'obligations': [{'id': name, 'status': 'open'} for name in
                                                           ('x.good', 'x.broken_passed', 'x.failed', 'x.stale')]})
            merged = json.loads(ic.deduced(project, declaration, obligations))
            status = {item['id']: item['status'] for item in merged['obligations']}
            self.assertEqual(status, {'x.good': 'discharged', 'x.broken_passed': 'open', 'x.failed': 'open',
                                      'x.stale': 'open'})
            (root / 'checks.json').write_text(json.dumps({'schema': 1, 'checks': [{'id': 'x.empty'}]}),
                                              encoding='utf-8')
            with self.assertRaises(ic.DeclarationError):
                ic.model_check_records(project)


if __name__ == '__main__':
    unittest.main()
