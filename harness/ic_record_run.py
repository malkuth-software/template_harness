#!/usr/bin/env python3
"""Records model-checker runs that discharge IC obligations (STXC F2).

A deducer (STXlib's tools/ic_deduce.py) discharges what follows from the
source; a property of every weak-memory execution is a model checker's to
decide. This tool runs the checks a project's spec (tools/ic/model_checks.toml
by default) lists and writes what each run ended as, with the hashes of the
declaration and the sources it ran against, to the file the project file's
model_checks key names (proofs/ic/model_checks.json, say).
harness/ic_declarations.py generate then discharges an obligation whose runs
all ended as expected (a run expected to pass printed the check's passing
text and exited 0; a run expected to fail did neither) while those hashes
are current, exactly as it merges deductions. Ported from STXlib's
tools/ic_record_run.py so every product records and merges the same way.

A run ends as one of three:
  pass   it exited 0 and its output holds the check's passing_text;
  fail   it exited with the check's failing_status (when the check names
         one) and its output holds one of the run's failing_text: the
         tool's own report of the violation the broken variant exists to
         show, such as GenMC's "Assertion violation: live == 0". A run's
         own failing_text (a string or a list) replaces the check's, so a
         broken variant can name the one assertion it must trip;
  error  anything else: a usage error, an unknown option, a crash, a
         missing tool, a timeout, a different violation than the one
         named, or the right text with another exit status.
An error matches no expectation, so a broken variant expected to fail is
satisfied only by the tool finding that violation, never by the tool not
running. A run expected to fail with no failing_text (its own or the
check's) is a usage error.

Standard library only; Python 3.11 or later (tomllib, as
harness/ic_declarations.py).

Usage (from the product's root, through its tools/ shim or directly):
  python3 -B tools/ic_record_run.py --config tools/ic/project.toml record [--spec FILE] [--only ID]
  python3 -B tools/ic_record_run.py --config tools/ic/project.toml show
Exit status: 0 when every recorded check ended as expected (record) or
the file reads (show); 1 when a check did not; 2 on a usage error.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
from pathlib import Path
import subprocess
import sys

if sys.version_info < (3, 11):
    print('ic_record_run: needs Python 3.11 or later (tomllib); this is ' + sys.version.split()[0], file=sys.stderr)
    sys.exit(2)

import tomllib  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ic_declarations as ic  # noqa: E402


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b'\r\n', b'\n')).hexdigest()


def ended_as(returncode: int, output: str, passing_text: str, failing_text: list[str],
             failing_status: int | None = None) -> str:
    """pass, fail or error (the module's docstring)."""
    if returncode == 0 and passing_text and passing_text in output:
        return 'pass'
    status_matches = failing_status is None or returncode == failing_status
    if status_matches and any(text and text in output for text in failing_text):
        return 'fail'
    return 'error'


def texts_of(value: object) -> list[str]:
    """A failing_text value, a string or a list of strings, as a list."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [str(item) for item in value]
    return []


def run_one(root: Path, command: list[str], passing_text: str, failing_text: list[str],
            failing_status: int | None) -> tuple[str, str]:
    """What the run ended as (pass, fail or error) and its last line of output."""
    try:
        result = subprocess.run(command, cwd=root, capture_output=True, text=True, check=False, timeout=3600)
    except (OSError, subprocess.TimeoutExpired) as error:
        return 'error', str(error)[:300]
    output = (result.stdout + result.stderr).strip()
    last = output.splitlines()[-1] if output else ''
    ended = ended_as(result.returncode, output, passing_text, failing_text, failing_status)
    return ended, last[:300]


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description='Record model-checker runs for IC obligations.')
    parser.add_argument('--config', required=True)
    parser.add_argument('--root', default='.')
    parser.add_argument('--spec', default='tools/ic/model_checks.toml')
    parser.add_argument('--only', default='')
    parser.add_argument('action', choices=('record', 'show'))
    arguments = parser.parse_args(argv)
    root = Path(arguments.root).resolve()
    project = ic.load_project(root / arguments.config, root)
    if not project.model_checks:
        print('ic_record_run: the project file names no model_checks file', file=sys.stderr)
        return 2
    output_path = root / project.model_checks
    if arguments.action == 'show':
        loaded = json.loads(output_path.read_text(encoding='utf-8')) if output_path.is_file() else {'checks': []}
        for check in loaded.get('checks', []):
            runs = check.get('runs', [])
            good = all(run.get('ended') == run.get('expect') for run in runs)
            print(f"{'AS EXPECTED' if good else 'NOT AS EXPECTED'} {check.get('id')} ({len(runs)} runs, "
                  f"{check.get('recorded', '')})")
        return 0
    spec = tomllib.loads((root / arguments.spec).read_text(encoding='utf-8'))
    if spec.get('schema') != 1:
        print('ic_record_run: the spec\'s schema must be 1', file=sys.stderr)
        return 2
    existing: dict[str, dict[str, object]] = {}
    if output_path.is_file():
        for check in json.loads(output_path.read_text(encoding='utf-8')).get('checks', []):
            existing[str(check.get('id'))] = check
    status = 0
    for check in spec.get('check', []):
        identifier = str(check['id'])
        if arguments.only and identifier != arguments.only:
            continue
        declaration = ic.load_declaration(root, str(check['declaration']))
        sources = {str(name): file_hash(root / str(name)) for name in check.get('sources', [])}
        passing_text = str(check.get('passing_text', ''))
        check_failing = texts_of(check.get('failing_text', []))
        status_value = check.get('failing_status')
        failing_status = int(status_value) if isinstance(status_value, int) else None
        for run in check.get('runs', []):
            if run.get('expect') == 'fail' and not (texts_of(run.get('failing_text')) or check_failing):
                print(f"ic_record_run: {identifier}: {' '.join(str(part) for part in run['command'])} expects a "
                      'failure but names no failing_text', file=sys.stderr)
                return 2
        runs: list[dict[str, object]] = []
        for run in check.get('runs', []):
            command = [str(part) for part in run['command']]
            failing_text = texts_of(run.get('failing_text')) or check_failing
            ended, last = run_one(root, command, passing_text, failing_text, failing_status)
            runs.append({'command': ' '.join(command), 'expect': run['expect'], 'ended': ended, 'last_line': last})
            print(f"{'ok  ' if ended == run['expect'] else 'BAD '} {identifier}: {' '.join(command)} -> {ended} "
                  f"(expected {run['expect']})", flush=True)
        good = bool(runs) and all(run['ended'] == run['expect'] for run in runs)
        if not good:
            status = 1
        existing[identifier] = {
            'id': identifier,
            'declaration': declaration.path,
            'declaration_sha256': hashlib.sha256(declaration.text.encode('utf-8')).hexdigest(),
            'sources': sources,
            'level': str(check.get('level', 'model-checked')),
            'tool': str(check.get('tool', '')),
            'method': str(check.get('method', '')),
            'premises': [str(item) for item in check.get('premises', [])],
            'recorded': datetime.date.today().isoformat(),
            'runs': runs,
        }
    document = {
        'schema': 1,
        'generated_by': 'harness/ic_record_run.py',
        'record': 'each check holds while its declaration and sources hash as recorded and every run ended as '
                  'expected; harness/ic_declarations.py merges it into the obligation then, and only then',
        'checks': [existing[key] for key in sorted(existing)],
    }
    output_path.write_text(json.dumps(document, indent=2) + '\n', encoding='utf-8')
    return status


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
