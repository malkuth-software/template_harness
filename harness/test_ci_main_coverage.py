#!/usr/bin/env python3
"""Tests of ci_main_coverage.py: a push to main skips only what a successful pull request run did.

The lookup must never take a cancelled, failed or unfinished run, a fork's,
a push's or a schedule's, another tree's, or a receipt carried from another
run; and outside a push to main it must cover nothing. The workflow tests
keep every job a covered push skips behind the decision, so a job or step
added later cannot run (or be skipped) by accident.
"""
from __future__ import annotations
import hashlib
import io
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any
import unittest
from unittest.mock import patch
import zipfile

import bootstrap_proof
import ci_main_coverage

REPOSITORY: str = 'owner/repository'
TREE: str = 'a' * 40
HEAD: str = 'b' * 40
MERGE: str = 'c' * 40
KIND: str = 'checks'
WORKFLOW: str = '.github/workflows/checks.yml'
JOB: str = 'build (ubuntu-24.04)'
NEEDED: str = 'objects-linux'
WORKFLOWS: Path = Path(__file__).resolve().parents[1] / '.github' / 'workflows'
JOB_START: re.Pattern[str] = re.compile(r'^  [A-Za-z0-9_-]+:\s*$', re.MULTILINE)
STEP_START: re.Pattern[str] = re.compile(r'^      - (?:name|uses):', re.MULTILINE)


def zipped(receipt: dict[str, Any]) -> bytes:
    stream: io.BytesIO = io.BytesIO()
    archive: zipfile.ZipFile
    with zipfile.ZipFile(stream, 'w') as archive:
        archive.writestr(ci_main_coverage.RECEIPT_NAME, json.dumps(receipt))
    data: bytes = stream.getvalue()
    return data


class FakeGitHub(ci_main_coverage.GitHub):
    """One pull request run (id 10) that built the tree in its test merge commit; each test changes a field."""

    def __init__(self) -> None:
        super().__init__(REPOSITORY)
        self.receipt: dict[str, Any] = ci_main_coverage.receipt_for(KIND, TREE, MERGE, '10')
        self.run_record: dict[str, Any] = {
            'path': WORKFLOW, 'event': 'pull_request', 'head_sha': HEAD,
            'status': 'completed', 'conclusion': 'success',
            'repository': {'full_name': REPOSITORY}, 'head_repository': {'full_name': REPOSITORY}}
        self.job_records: list[dict[str, Any]] = [{'name': JOB, 'conclusion': 'success'},
                                                  {'name': 'coverage', 'conclusion': 'success'}]
        # The pull request's head has an older tree; its test merge commit has main's.
        self.trees: dict[str, str] = {HEAD: 'e' * 40, MERGE: TREE}
        self.parents: dict[str, list[str]] = {MERGE: ['f' * 40, HEAD]}
        self.held: dict[str, bool] = {NEEDED: False}
        self.producer: int = 10

    def sealed(self) -> tuple[bytes, str]:
        data: bytes = zipped(self.receipt)
        digest: str = 'sha256:' + hashlib.sha256(data).hexdigest()
        return data, digest

    def artifacts(self, name: str) -> list[dict[str, Any]]:
        data: bytes
        digest: str
        data, digest = self.sealed()
        artifact: dict[str, Any] = {'id': 7, 'name': name, 'expired': False, 'size_in_bytes': len(data),
                                    'digest': digest, 'workflow_run': {'id': self.producer}}
        return [artifact]

    def run(self, run_id: int) -> dict[str, Any]:
        return self.run_record

    def jobs(self, run_id: int) -> list[dict[str, Any]]:
        return self.job_records

    def commit(self, revision: str) -> dict[str, Any]:
        parents: list[dict[str, str]] = []
        parent: str
        for parent in self.parents.get(revision, []):
            parents.append({'sha': parent})
        commit: dict[str, Any] = {'tree': {'sha': self.trees.get(revision, 'd' * 40)}, 'parents': parents}
        return commit

    def download(self, artifact_id: int) -> bytes:
        data: bytes = self.sealed()[0]
        return data

    def run_artifacts(self, run_id: int, name: str) -> list[dict[str, Any]]:
        if name not in self.held:
            return []
        artifact: dict[str, Any] = {'name': name, 'expired': self.held[name]}
        return [artifact]


def covered(github: FakeGitHub, needed: list[str] | None = None, jobs: list[str] | None = None) -> int | None:
    wanted: list[str] = [NEEDED] if needed is None else needed
    named: list[str] = [JOB] if jobs is None else jobs
    receipt: dict[str, Any] | None = ci_main_coverage.covering_receipt(github, KIND, TREE, 20, WORKFLOW, named,
                                                                       wanted)
    if receipt is None:
        return None
    producer: int = int(receipt['run_id'])
    return producer


class CoveringReceiptTests(unittest.TestCase):
    def setUp(self) -> None:
        printing: Any = patch('builtins.print')
        printing.start()
        self.addCleanup(printing.stop)

    def test_takes_the_merged_pull_requests_successful_run_of_this_tree(self) -> None:
        self.assertEqual(covered(FakeGitHub()), 10)

    def test_takes_a_merge_group_run_whose_head_is_this_tree(self) -> None:
        github: FakeGitHub = FakeGitHub()
        github.run_record['event'] = 'merge_group'
        github.trees[HEAD] = TREE
        github.receipt['revision'] = HEAD
        self.assertEqual(covered(github), 10)

    def test_never_takes_a_cancelled_run_even_when_its_jobs_had_passed(self) -> None:
        # A pull request merged while its run was going: the run was
        # cancelled after the named job had already passed.
        github: FakeGitHub = FakeGitHub()
        github.run_record['conclusion'] = 'cancelled'
        self.assertIsNone(covered(github))

    def test_never_takes_a_failed_skipped_or_unfinished_run(self) -> None:
        conclusion: str
        for conclusion in ('failure', 'timed_out', 'skipped', 'neutral', 'action_required', 'stale'):
            github: FakeGitHub = FakeGitHub()
            github.run_record['conclusion'] = conclusion
            self.assertIsNone(covered(github), conclusion)
        going: FakeGitHub = FakeGitHub()
        going.run_record['status'] = 'in_progress'
        going.run_record['conclusion'] = None
        self.assertIsNone(covered(going))

    def test_never_takes_a_push_schedule_or_dispatch_run(self) -> None:
        event: str
        for event in ('push', 'schedule', 'workflow_dispatch', 'pull_request_target'):
            github: FakeGitHub = FakeGitHub()
            github.run_record['event'] = event
            self.assertIsNone(covered(github), event)

    def test_never_takes_a_fork_or_another_workflow(self) -> None:
        fork: FakeGitHub = FakeGitHub()
        fork.run_record['head_repository'] = {'full_name': 'someone/repository'}
        self.assertIsNone(covered(fork))
        other: FakeGitHub = FakeGitHub()
        other.run_record['path'] = '.github/workflows/other.yml'
        self.assertIsNone(covered(other))

    def test_never_takes_this_run_or_a_newer_one(self) -> None:
        github: FakeGitHub = FakeGitHub()
        github.producer = 20
        github.receipt['run_id'] = '20'
        self.assertIsNone(covered(github))

    def test_needs_every_named_job_to_have_succeeded(self) -> None:
        failed: FakeGitHub = FakeGitHub()
        failed.job_records[0]['conclusion'] = 'failure'
        self.assertIsNone(covered(failed))
        skipped: FakeGitHub = FakeGitHub()
        skipped.job_records[0]['conclusion'] = 'skipped'
        self.assertIsNone(covered(skipped))
        missing: FakeGitHub = FakeGitHub()
        missing.job_records = [{'name': 'coverage', 'conclusion': 'success'}]
        self.assertIsNone(covered(missing))
        self.assertEqual(covered(FakeGitHub(), jobs=[]), 10)

    def test_needs_this_tree_checked_out(self) -> None:
        # The test merge commit was made on an older main: another tree.
        github: FakeGitHub = FakeGitHub()
        github.trees[MERGE] = 'd' * 40
        self.assertIsNone(covered(github))
        # A commit with this tree that does not merge the run's head.
        stranger: FakeGitHub = FakeGitHub()
        stranger.parents[MERGE] = ['f' * 40]
        self.assertIsNone(covered(stranger))

    def test_needs_a_full_receipt_of_its_own_work(self) -> None:
        partial: FakeGitHub = FakeGitHub()
        partial.receipt['coverage'] = 'selected'
        self.assertIsNone(covered(partial))
        carried: FakeGitHub = FakeGitHub()
        carried.receipt['carried_from'] = '5'
        self.assertIsNone(covered(carried))
        other_kind: FakeGitHub = FakeGitHub()
        other_kind.receipt['kind'] = 'other'
        self.assertIsNone(covered(other_kind))

    def test_needs_an_intact_receipt(self) -> None:
        github: FakeGitHub = FakeGitHub()
        original: Any = github.artifacts

        def tampered(name: str) -> list[dict[str, Any]]:
            artifacts: list[dict[str, Any]] = original(name)
            artifacts[0]['digest'] = 'sha256:' + '0' * 64
            return artifacts

        github.artifacts = tampered  # type: ignore[method-assign]
        self.assertIsNone(covered(github))

    def test_needs_every_named_artifact_unexpired(self) -> None:
        expired: FakeGitHub = FakeGitHub()
        expired.held[NEEDED] = True
        self.assertIsNone(covered(expired))
        absent: FakeGitHub = FakeGitHub()
        absent.held = {}
        self.assertIsNone(covered(absent))
        self.assertEqual(covered(FakeGitHub(), []), 10)


def outputs_of(output: Path) -> dict[str, str]:
    pairs: dict[str, str] = {}
    line: str
    for line in output.read_text(encoding='utf-8').splitlines():
        name: str
        value: str
        name, _, value = line.partition('=')
        pairs[name] = value
    return pairs


class MainTests(unittest.TestCase):
    def outputs(self, event: str, ref: str) -> dict[str, str]:
        with tempfile.TemporaryDirectory() as directory:
            output: Path = Path(directory) / 'output'
            environment: dict[str, str] = {'GITHUB_EVENT_NAME': event, 'GITHUB_REF': ref,
                                           'GITHUB_OUTPUT': str(output), 'GITHUB_RUN_ID': '20',
                                           'GITHUB_REPOSITORY': REPOSITORY}
            with patch.dict(os.environ, environment), patch('builtins.print'):
                with patch.object(ci_main_coverage, 'covering_receipt',
                                  return_value=ci_main_coverage.receipt_for(KIND, TREE, MERGE, '10')):
                    with patch.object(ci_main_coverage, 'git_field', return_value=TREE):
                        ci_main_coverage.main(['lookup', '--kind', KIND, '--workflow', WORKFLOW, '--job', JOB])
            pairs: dict[str, str] = outputs_of(output)
        return pairs

    def test_a_push_to_main_takes_the_covering_run(self) -> None:
        self.assertEqual(self.outputs('push', 'refs/heads/main'), {'covered': 'true', 'producer-run': '10'})

    def test_nothing_else_is_ever_covered(self) -> None:
        event: str
        ref: str
        for event, ref in (('pull_request', 'refs/pull/5/merge'), ('merge_group', 'refs/heads/main'),
                           ('schedule', 'refs/heads/main'), ('workflow_dispatch', 'refs/heads/main'),
                           ('push', 'refs/heads/checkpoint/2026-11-30')):
            self.assertEqual(self.outputs(event, ref), {'covered': 'false', 'producer-run': ''}, event + ' ' + ref)

    def test_a_failed_lookup_runs_in_full(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output: Path = Path(directory) / 'output'
            environment: dict[str, str] = {'GITHUB_EVENT_NAME': 'push', 'GITHUB_REF': 'refs/heads/main',
                                           'GITHUB_OUTPUT': str(output), 'GITHUB_RUN_ID': '20',
                                           'GITHUB_REPOSITORY': REPOSITORY}
            with patch.dict(os.environ, environment), patch('builtins.print'):
                with patch.object(ci_main_coverage, 'git_field', side_effect=ValueError('no tree')):
                    self.assertEqual(ci_main_coverage.main(['lookup', '--kind', KIND, '--workflow', WORKFLOW]), 0)
            self.assertEqual(outputs_of(output), {'covered': 'false', 'producer-run': ''})

    def test_write_records_the_tree_this_run_checked_out(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output: Path = Path(directory) / 'output'
            receipt_directory: Path = Path(directory) / 'receipt'
            environment: dict[str, str] = {'GITHUB_OUTPUT': str(output), 'GITHUB_RUN_ID': '10'}
            fields: dict[str, str] = {'%T': TREE, '%H': MERGE}
            with patch.dict(os.environ, environment), patch('builtins.print'):
                with patch.object(ci_main_coverage, 'git_field', side_effect=lambda code, source: fields[code]):
                    ci_main_coverage.main(['write', '--kind', KIND, '--out', str(receipt_directory)])
            receipt: dict[str, Any] = json.loads((receipt_directory / 'receipt.json').read_text(encoding='utf-8'))
            self.assertEqual(receipt, ci_main_coverage.receipt_for(KIND, TREE, MERGE, '10'))
            self.assertTrue(ci_main_coverage.full_receipt(receipt, KIND, TREE, 10))
            self.assertEqual(outputs_of(output), {'artifact': 'tree-' + KIND + '-' + TREE})


def job_text(workflow: str, name: str) -> str:
    """The text of the top-level job `name` in workflow."""
    start: int = workflow.index('\n  ' + name + ':\n')
    following: re.Match[str] | None = JOB_START.search(workflow, start + 2)
    end: int = following.start() if following is not None else len(workflow)
    return workflow[start:end]


def job_names(workflow: str) -> list[str]:
    """The top-level job ids of workflow."""
    jobs: str = workflow[workflow.index('\njobs:\n'):]
    names: list[str] = []
    match: re.Match[str]
    for match in JOB_START.finditer(jobs):
        names.append(match.group(0).strip().rstrip(':'))
    return names


def first_line(step: str) -> str:
    line: str = step.strip().splitlines()[0]
    return line


SKIP: str = "if: ${{ !cancelled() && needs.coverage.outputs.covered != 'true' }}"
# harness-native.yml's jobs run in a CI freeze (org variable CI_FREEZE=1)
# only on ubuntu-24.04, the runner the self-hosted NUC takes.
FROZEN_OUT: str = "(vars.CI_FREEZE != '1' || inputs.runner == 'ubuntu-24.04')"
OBJECTS_SAVE_KEY: str = ('${{ steps.project.outputs.name }}-objects-v1-${{ inputs.platform }}-'
                         '${{ steps.compiler.outputs.identity }}-')
INSTALLS_KEY: str = ('${{ steps.project.outputs.name }}-installs-v1-${{ inputs.platform }}-'
                     '${{ steps.compiler.outputs.identity }}-${{ hashFiles(inputs.install_cache_key_files) }}')


class BootstrapTests(unittest.TestCase):
    """bootstrap.yml's push to main leaves a job out only for a pull request's run that completed with success."""

    def setUp(self) -> None:
        printing: Any = patch('builtins.print')
        printing.start()
        self.addCleanup(printing.stop)
        self.entry: dict[str, str] = {'project': 'gui_forms', 'runner': 'windows-2022', 'platform': 'windows-x64'}
        self.github: FakeGitHub = FakeGitHub()
        self.github.receipt = ci_main_coverage.receipt_for('bootstrap-gui_forms-windows-x64', TREE, MERGE, '10')
        self.github.run_record['path'] = bootstrap_proof.BOOTSTRAP_WORKFLOW
        self.github.job_records = [{'name': 'bootstrap (gui_forms, windows-2022)', 'conclusion': 'success'}]

    def remaining(self) -> list[dict[str, str]]:
        remaining: list[dict[str, str]]
        remaining, _ = bootstrap_proof.passed_entries([self.entry], self.github, TREE, 20)
        return remaining

    def test_a_successful_pull_request_run_leaves_the_job_out(self) -> None:
        self.assertEqual(self.remaining(), [])

    def test_a_cancelled_or_failed_run_or_a_push_leaves_it_in(self) -> None:
        self.github.run_record['conclusion'] = 'cancelled'
        self.assertEqual(self.remaining(), [self.entry])
        self.github.run_record['conclusion'] = 'failure'
        self.assertEqual(self.remaining(), [self.entry])
        self.github.run_record['conclusion'] = 'success'
        self.github.run_record['event'] = 'push'
        self.assertEqual(self.remaining(), [self.entry])


class WorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.example: str = (WORKFLOWS / 'example.yml').read_text(encoding='utf-8')
        self.native: str = (WORKFLOWS / 'harness-native.yml').read_text(encoding='utf-8')
        self.coverage: str = job_text(self.example, 'coverage')

    def test_every_check_waits_for_the_decision_and_native_always_runs(self) -> None:
        names: list[str] = job_names(self.example)
        self.assertEqual(names[0], 'coverage')
        name: str
        for name in names[1:]:
            job: str = job_text(self.example, name)
            self.assertIn('    needs: coverage\n', job, name)
            if name in ('native', 'native-macos-arm64'):
                self.assertIn('    if: ${{ !cancelled() }}\n', job)
                self.assertIn('      actions: read\n', job)
                self.assertIn('      hand_cache_to_main: true\n', job)
                self.assertIn('      main_cache_run: ${{ needs.coverage.outputs.producer-run }}\n', job)
            elif name == 'native-windows-arm64':
                # The coverage skip, then D7's gate (checkpoint pull requests, the
                # schedule and dispatch) until windows-arm64 is green.
                gate: str = SKIP[:-len(' }}')] + " && (github.event_name == 'schedule'"
                self.assertIn('    ' + gate, job, name)
                self.assertIn("startsWith(github.head_ref, 'checkpoint/')) }}\n", job, name)
            else:
                self.assertIn('    ' + SKIP + '\n', job, name)

    def test_only_a_push_to_main_looks_up_and_only_a_pull_request_records(self) -> None:
        lookup: str = self.coverage[self.coverage.index('id: lookup'):]
        self.assertIn("github.event_name == 'push' && github.ref == 'refs/heads/main'", lookup.splitlines()[1])
        self.assertIn('lookup --kind example --workflow .github/workflows/example.yml', lookup)
        record: str = self.coverage[self.coverage.index('id: record'):]
        self.assertIn("github.event_name == 'pull_request' || github.event_name == 'merge_group'",
                      record.splitlines()[1])

    def test_the_lookup_names_every_job_and_every_handed_cache(self) -> None:
        native: str = job_text(self.example, 'native')
        legs: list[tuple[str, str, str]] = re.findall(
            r"- runner: (\S+)\n +platform: (\S+)\n +shell: '?([^'\n]+)'?\n", native)
        self.assertEqual(len(legs), 3)
        expected: list[str] = ['python-tests', 'house-style / house-style', 'state-machines / state-machine-gate']
        platforms: list[str] = []
        runner: str
        platform: str
        shell: str
        for runner, platform, shell in legs:
            expected.append('native (' + runner + ', ' + platform + ', ' + shell + ') / build')
            platforms.append(platform)
            if platform == 'windows-x64':
                # macos-arm64, built on the Linux build host and run on a Mac (owner ruling, 2026-12-23):
                # both jobs, and the build's handed cache.
                macos: str = job_text(self.example, 'native-macos-arm64')
                name: str = re.search(r'\n    name: (.+)\n', macos).group(1)  # type: ignore[union-attr]
                expected += [name + ' / build', name + ' / macos-run']
                platforms.append('macos-arm64')
        self.assertEqual(re.findall(r'--job "([^"]+)"', self.coverage), expected)
        self.assertEqual(re.findall(r'--needs-artifact harness-objects-(\S+)', self.coverage), platforms)
        self.assertIn('  state-machines:\n    name: state-machine-gate\n',
                      (WORKFLOWS / 'harness-state-machines.yml').read_text(encoding='utf-8'))

    def test_build_runs_unless_main_cache_took_the_pull_requests_build(self) -> None:
        names: list[str] = job_names(self.native)
        self.assertEqual(names, ['main-cache', 'runtime', 'build', 'macos-run'])
        main_cache: str = job_text(self.native, 'main-cache')
        runtime: str = job_text(self.native, 'runtime')
        build: str = job_text(self.native, 'build')
        # Each job's condition ends with the CI freeze's term (FROZEN_OUT).
        self.assertIn("    if: inputs.main_cache_run != '' && " + FROZEN_OUT + "\n", main_cache)
        # A called job asking for more than a caller grants fails every caller's run at start.
        self.assertNotIn('    permissions:', main_cache)
        self.assertNotIn('    permissions:', runtime)
        self.assertNotIn('    permissions:', build)
        self.assertIn('    needs: main-cache\n', runtime)
        self.assertIn("needs.main-cache.outputs.handed != 'true'", runtime)
        self.assertIn('    needs: [main-cache, runtime]\n', build)
        self.assertIn("    if: ${{ !cancelled() && needs.main-cache.outputs.handed != 'true' && "
                      "needs.runtime.result != 'failure' && " + FROZEN_OUT + " }}\n", build)

    def test_only_the_runtime_job_builds_the_runtime(self) -> None:
        runtime: str = job_text(self.native, 'runtime')
        build: str = job_text(self.native, 'build')
        self.assertIn('build_declared_macos_runtimes.py" --stxlib', runtime)
        self.assertIn('build_linux_runtimes.py" --work', runtime)
        self.assertNotIn('build_declared_macos_runtimes.py', build)
        self.assertNotIn('build_macos_runtimes.py', runtime + build, 'the Mac-host recipe is the proofs\' only')
        self.assertNotIn('build_linux_runtimes.py" --work', build)
        # The key, the path and the identity are computed once, in the runtime job, and build restores
        # under exactly those (actions/cache versions an entry by its paths).
        self.assertIn('      key: ${{ steps.name.outputs.key }}\n', runtime)
        self.assertIn('      path: ${{ steps.name.outputs.path }}\n', runtime)
        self.assertIn('      identity: ${{ steps.compiler.outputs.identity }}\n', runtime)
        self.assertIn('          lookup-only: true\n', runtime)
        restore: str = build[build.index('          path: ${{ needs.runtime.outputs.path }}\n'):]
        restore = restore[:restore.index('      - name:')]
        self.assertIn('          key: ${{ needs.runtime.outputs.key }}\n', restore)
        self.assertIn('          fail-on-cache-miss: true\n', restore)
        self.assertIn('RUNTIME_IDENTITY: ${{ needs.runtime.outputs.identity }}', build)
        # The key names only what goes into the runtime (pinned_runtime.py ci): not the product, the
        # compiler identity (which carries the pinned linker) or the scripts' text.
        self.assertIn('python "$HARNESS_ROOT/harness/pinned_runtime.py" ci "${directory[@]}" | tee -a "$GITHUB_OUTPUT"',
                      runtime)
        self.assertNotIn('$IDENTITY', runtime)
        self.assertNotIn('$NAME', runtime)
        # A pinned runtime is fetched, an unpinned one built and said so.
        self.assertIn('pinned_runtime.py" install --directory "$(basename "$RUNTIME_PATH")" --prefix "$runtime"',
                      runtime)
        self.assertIn('::warning title=Runtime not pinned::', runtime)

    def test_the_state_machine_gate_only_restores_the_runtime(self) -> None:
        gate_workflow: str = (WORKFLOWS / 'harness-state-machines.yml').read_text(encoding='utf-8')
        self.assertEqual(job_names(gate_workflow), ['runtime', 'state-machines'])
        runtime: str = job_text(gate_workflow, 'runtime')
        gate: str = job_text(gate_workflow, 'state-machines')
        self.assertIn('build_linux_runtimes.py" --work', runtime)
        self.assertNotIn('build_linux_runtimes.py" --work', gate)
        self.assertIn('    needs: runtime\n', gate)
        self.assertIn('          key: ${{ needs.runtime.outputs.key }}\n', gate)
        self.assertIn('          fail-on-cache-miss: true\n', gate)
        # The native runtime job's Linux key (pinned_runtime.py ci), so the two share one cache.
        self.assertIn('python3 "$HARNESS_ROOT/harness/pinned_runtime.py" ci | tee -a "$GITHUB_OUTPUT"', runtime)
        self.assertIn('pinned_runtime.py" install --prefix', runtime)

    def test_a_pull_request_hands_on_installs_main_lacks_and_main_saves_them_first(self) -> None:
        build: str = job_text(self.native, 'build')
        hand: str = build[build.index("name: Hand this build's installs to main when main lacks them"):]
        hand = hand[:hand.index('      - uses: actions/upload-artifact@v4')]
        self.assertIn("if: steps.hand.outcome == 'success' && inputs.install_cache_paths != ''", hand)
        self.assertIn('continue-on-error: true', hand)
        self.assertIn('actions/caches?ref=refs/heads/main&key=$INSTALLS_KEY', hand)
        self.assertIn('tar -czf .ci/handed-installs.tar.gz', hand)
        self.assertIn('INSTALLS_KEY: ${{ ' + "format('{0}-installs-v1-{1}-{2}-{3}', steps.project.outputs.name, "
                      'inputs.platform, steps.compiler.outputs.identity, hashFiles(inputs.install_cache_key_files))'
                      ' }}', hand)
        self.assertIn('            .ci/handed-installs.tar.gz\n', build)
        main_cache: str = job_text(self.native, 'main-cache')
        self.assertIn("grep -qx 'installs_handed=true' .ci/handed.keys", main_cache)
        self.assertIn('tar -xzf .ci/handed-installs.tar.gz', main_cache)
        # Saved under build's key, then looked up before the decision counts them.
        self.assertLess(main_cache.index('id: saved-installs'), main_cache.index('id: decide'))
        self.assertIn("steps.saved-installs.outputs.cache-hit == 'true'", main_cache)
        self.assertLess(main_cache.index('          key: ${{ steps.keys.outputs.installs }}\n          lookup-only'),
                        main_cache.index('id: decide'))

    def test_main_cache_saves_under_the_key_build_saves(self) -> None:
        build: str = job_text(self.native, 'build')
        self.assertIn('          key: ' + OBJECTS_SAVE_KEY + '${{ github.sha }}\n', build)
        self.assertIn('          OBJECTS_PREFIX: ' + OBJECTS_SAVE_KEY + '\n', build)
        self.assertIn('          key: ' + INSTALLS_KEY + '\n', build)
        self.assertIn("format('{0}-installs-v1-{1}-{2}-{3}', steps.project.outputs.name, inputs.platform, "
                      'steps.compiler.outputs.identity, hashFiles(inputs.install_cache_key_files))', build)
        main_cache: str = job_text(self.native, 'main-cache')
        self.assertIn('          key: ${{ steps.keys.outputs.objects }}${{ github.sha }}\n', main_cache)
        self.assertIn('          path: .ccache\n', main_cache)
        self.assertIn('          path: ${{ inputs.install_cache_paths }}\n', main_cache)
        self.assertIn('          lookup-only: true\n', main_cache)
        self.assertIn('          name: harness-objects-${{ inputs.platform }}\n', main_cache)
        self.assertIn('          name: harness-objects-${{ inputs.platform }}\n', build)

    def test_only_a_passing_pull_request_or_merge_group_hands_its_cache_on(self) -> None:
        build: str = job_text(self.native, 'build')
        hand: str = build[build.index("name: Hand this build's compiler cache to main"):]
        self.assertIn("if: success() && inputs.hand_cache_to_main && (github.event_name == 'pull_request' || "
                      "github.event_name == 'merge_group')", hand.splitlines()[2])
        self.assertIn('continue-on-error: true', hand.splitlines()[3])
        self.assertIn("if: steps.hand.outcome == 'success'", hand)
        # The clock starts before anything is restored, so the eviction keeps what the job used.
        self.assertLess(build.index('HARNESS_JOB_START=$(date +%s)'), build.index('actions/cache'))


class BootstrapRuntimeTests(unittest.TestCase):
    """bootstrap.yml: the runtime job builds the macOS and Linux runtimes; a proof job only restores them."""

    def setUp(self) -> None:
        self.bootstrap: str = (WORKFLOWS / 'bootstrap.yml').read_text(encoding='utf-8')

    def test_the_proof_job_never_builds_a_runtime(self) -> None:
        self.assertEqual(job_names(self.bootstrap), ['plan', 'runtime', 'bootstrap'])
        runtime: str = job_text(self.bootstrap, 'runtime')
        proof: str = job_text(self.bootstrap, 'bootstrap')
        self.assertIn('build_macos_runtimes.py" --work', runtime)
        self.assertIn('build_linux_runtimes.py" --work', runtime)
        self.assertNotIn('runtimes.py" --work', proof)
        self.assertNotIn('macos-runtime sh -c', proof)
        self.assertNotIn('linux-runtime sh -c', proof)
        self.assertIn('    needs: [plan, runtime]\n', proof)
        self.assertEqual(proof.count('          fail-on-cache-miss: true\n'), 2)
        self.assertIn('      matrix: ${{ fromJSON(needs.plan.outputs.runtimes) }}\n', runtime)

    def test_both_jobs_name_the_runtime_caches_alike(self) -> None:
        runtime: str = job_text(self.bootstrap, 'runtime')
        proof: str = job_text(self.bootstrap, 'bootstrap')
        line: str
        # One script names both (.github/scripts/runtime_key.sh), from the same pinned harness.
        for line in ['sh harness/.github/scripts/runtime_key.sh "$scripts" ws',
                     "PINNED: ${{ matrix.harness_commit != '' }}"]:
            self.assertIn(line, runtime)
            self.assertIn(line, proof)
        self.assertEqual(proof.count('runtime_key.sh'), 2, 'the Linux and the macOS restore')
        self.assertIn('          path: ${{ steps.runtime-key.outputs.path }}\n', proof)
        script: str = (WORKFLOWS.parent / 'scripts' / 'runtime_key.sh').read_text(encoding='utf-8')
        # A harness with pinned_runtime.py names only what goes into the runtime; an older pinned
        # harness keeps the key it had, so its cache still hits.
        for line in ['python3 -B "$scripts/pinned_runtime.py" ci --workspace-prefix "$prefix"',
                     'digest=$(cat "$scripts/build_macos_runtimes.py" "$scripts/macos_runtime_manifest.py" '
                     '| shasum -a 256 | cut -c1-16)',
                     'key="bootstrap-macos-runtime-v2-$digest"',
                     'key="bootstrap-linux-runtime-v2-$RUNNER_ARCH-$ImageOS-$ImageVersion-$digest"',
                     'then key="$key-run$GITHUB_RUN_ID"; fi']:
            self.assertIn(line, script)
        self.assertIn('scripts=pinned/harness', runtime)
        self.assertIn('scripts=ws/template_harness/harness', proof)


if __name__ == '__main__':
    unittest.main()
