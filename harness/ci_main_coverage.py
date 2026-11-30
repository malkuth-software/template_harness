#!/usr/bin/env python3
"""Skip, on a push to main, the run the merged pull request already made of the same tree.

    python3 -B ci_main_coverage.py write --kind KIND --out DIR [--source DIR]
    python3 -B ci_main_coverage.py lookup --kind KIND --workflow .github/workflows/NAME.yml
        [--job NAME]... [--needs-artifact NAME]... [--source DIR] [--repo OWNER/NAME]

A pull request merges only green, as a merge commit of a branch that is up
to date with main, so the commit a push to main builds has the tree the
pull request's run (or a merge group's) already built and checked. Building
it again on main repeated the work (owner, 2026-11-30: "it runs once on the
actual merge and once on the pr. so it is actually excess work").

write (a pull request's or a merge group's run): records DIR/receipt.json,
naming KIND, the checked-out tree and revision, and this run, and writes
its artifact name, tree-KIND-<tree>, to the step output `artifact`. The
workflow uploads it.

lookup (a push to main only): finds that receipt for main's tree and
accepts it only when:
- the producer is an older run of --workflow in this repository, of a pull
  request from a branch of it or of a merge group: never a fork's, a push's,
  a schedule's or a dispatch's;
- that whole run completed with success. A cancelled run (a pull request
  merged or closed while its run was going, which a cancel-closed-pull-
  requests workflow cancels), a failed one or one still going covers
  nothing, whatever its jobs had finished;
- every job named by --job succeeded there (not skipped);
- the receipt is intact (the artifact's digest), names KIND, this tree and
  the producer run, covered everything and was not carried from another run;
- the producer checked out this tree: its head has it, or the receipt's
  revision has it and merges its head (a pull request's test merge commit);
- every artifact named by --needs-artifact is in the producer run and has
  not expired, so the push can take what it reuses from there.
It then writes the step outputs covered=true and producer-run. Otherwise
covered=false and the work runs as before. Every other event (a pull
request, a merge group, a schedule, a dispatch, a push elsewhere) is never
covered: the pull request's run stays the gate before a merge and a
schedule the full backstop. A lookup that fails is never covered and never
fails the job.

The same file is kept in stx (tools/), STXlib (tools/) and template_harness
(harness/): it needs only Python, git and gh, so no repository depends on
another for it. The receipt has the shape of template_harness's
ci_tree_receipt.py, so a lookup here also reads that tool's receipts
(bootstrap_proof.py passes their artifact name).
"""
from __future__ import annotations
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any
import zipfile

SCHEMA: int = 1
RECEIPT_NAME: str = 'receipt.json'
RECEIPT_BOUND: int = 64 * 1024
ARTIFACTS_READ: int = 30
MAIN_REF: str = 'refs/heads/main'
# The runs whose work a push to main may take: the merged pull request's,
# and a merge group's (whose commit main becomes).
PRODUCER_EVENTS: tuple[str, ...] = ('pull_request', 'merge_group')
FULL_COVERAGE: str = 'everything'


class GitHub:
    """The repository's artifacts, runs, jobs and commits, through `gh api`."""

    def __init__(self, repository: str) -> None:
        self.repository: str = repository

    def api(self, endpoint: str) -> Any:
        return json.loads(subprocess.check_output(['gh', 'api', 'repos/' + self.repository + '/' + endpoint],
                                                  text=True))

    def artifacts(self, name: str) -> list[dict[str, Any]]:
        listing: dict[str, Any] = self.api('actions/artifacts?per_page=' + str(ARTIFACTS_READ) + '&name=' + name)
        artifacts: list[dict[str, Any]] = listing['artifacts']
        return artifacts

    def run(self, run_id: int) -> dict[str, Any]:
        run: dict[str, Any] = self.api('actions/runs/' + str(run_id))
        return run

    def jobs(self, run_id: int) -> list[dict[str, Any]]:
        listing: dict[str, Any] = self.api('actions/runs/' + str(run_id) + '/jobs?per_page=100')
        jobs: list[dict[str, Any]] = listing['jobs']
        return jobs

    def commit(self, revision: str) -> dict[str, Any]:
        commit: dict[str, Any] = self.api('git/commits/' + revision)
        return commit

    def download(self, artifact_id: int) -> bytes:
        data: bytes = subprocess.check_output(['gh', 'api', 'repos/' + self.repository + '/actions/artifacts/'
                                               + str(artifact_id) + '/zip'])
        return data

    def run_artifacts(self, run_id: int, name: str) -> list[dict[str, Any]]:
        listing: dict[str, Any] = self.api('actions/runs/' + str(run_id) + '/artifacts?per_page=100&name=' + name)
        artifacts: list[dict[str, Any]] = listing['artifacts']
        return artifacts


def git_field(format_code: str, source: Path) -> str:
    """A field of HEAD in source."""
    # git show --format, not rev-parse HEAD^{tree}: MSYS2's argument
    # conversion can turn the braces into HEAD^tree.
    field: str = subprocess.check_output(
        ['git', '-C', str(source), 'show', '-s', '--format=' + format_code, 'HEAD'], text=True).strip()
    return field


def artifact_name(kind: str, tree: str) -> str:
    name: str = 'tree-' + kind + '-' + tree
    return name


def receipt_for(kind: str, tree: str, revision: str, run_id: str) -> dict[str, Any]:
    receipt: dict[str, Any] = {'schema': SCHEMA, 'kind': kind, 'tree': tree, 'revision': revision,
                               'run_id': run_id, 'coverage': FULL_COVERAGE, 'carried_from': ''}
    return receipt


def write_output(name: str, value: str) -> None:
    path: str = os.environ.get('GITHUB_OUTPUT', '')
    if path:
        with open(path, 'a', encoding='utf-8') as stream:
            stream.write(name + '=' + value + '\n')


def on_main_push(event: str, ref: str) -> bool:
    """Whether this run is a push to main, the only run a pull request's work can cover."""
    result: bool = event == 'push' and ref == MAIN_REF
    return result


def producer_run(run: dict[str, Any], repository: str, workflow: str) -> bool:
    """Whether run is this workflow's run of a pull request from this repository, or of a merge group."""
    result: bool = (run.get('path') == workflow
                    and run.get('repository', {}).get('full_name') == repository
                    and run.get('head_repository', {}).get('full_name') == repository
                    and run.get('event') in PRODUCER_EVENTS)
    return result


def completed_with_success(run: dict[str, Any]) -> bool:
    """Whether the whole run finished and succeeded (not cancelled, failed, skipped or still going)."""
    result: bool = run.get('status') == 'completed' and run.get('conclusion') == 'success'
    return result


def jobs_succeeded(jobs: list[dict[str, Any]], names: list[str]) -> bool:
    """Whether each name is exactly one job of the run and that job succeeded."""
    name: str
    for name in names:
        named: list[dict[str, Any]] = []
        job: dict[str, Any]
        for job in jobs:
            if job.get('name') == name:
                named.append(job)
        if len(named) != 1 or named[0].get('conclusion') != 'success':
            print('Job ' + name + ' did not succeed there', flush=True)
            return False
    return True


def receipt_from_zip(data: bytes, digest: str) -> dict[str, Any] | None:
    """The receipt in an artifact's zip, or None when the digest, member or contents are wrong."""
    if 'sha256:' + hashlib.sha256(data).hexdigest() != digest:
        return None
    try:
        archive: zipfile.ZipFile
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if archive.namelist() != [RECEIPT_NAME]:
                return None
            entry: zipfile.ZipInfo = archive.getinfo(RECEIPT_NAME)
            if entry.file_size > RECEIPT_BOUND:
                return None
            receipt: Any = json.loads(archive.read(entry))
    except (zipfile.BadZipFile, ValueError):
        return None
    if not isinstance(receipt, dict):
        return None
    return receipt


def full_receipt(receipt: dict[str, Any], kind: str, tree: str, producer: int) -> bool:
    """Whether a receipt records its own run's full work of kind on tree."""
    result: bool = (receipt.get('schema') == SCHEMA and receipt.get('kind') == kind and receipt.get('tree') == tree
                    and receipt.get('run_id') == str(producer) and receipt.get('coverage') == FULL_COVERAGE
                    and not receipt.get('carried_from'))
    return result


def checked_out_tree(github: GitHub, run: dict[str, Any], receipt: dict[str, Any], tree: str) -> bool:
    """Whether the producer checked out tree: its head has it, or the receipt's revision merges its head."""
    if github.commit(str(run['head_sha']))['tree']['sha'] == tree:
        return True
    revision: Any = receipt.get('revision')
    if not isinstance(revision, str) or not revision:
        return False
    commit: dict[str, Any] = github.commit(revision)
    if commit['tree']['sha'] != tree:
        return False
    parent: dict[str, Any]
    for parent in commit.get('parents', []):
        if parent.get('sha') == run['head_sha']:
            return True
    return False


def artifacts_present(github: GitHub, run_id: int, names: list[str]) -> bool:
    """Whether the run holds an unexpired artifact of every name in names."""
    name: str
    for name in names:
        found: bool = False
        artifact: dict[str, Any]
        for artifact in github.run_artifacts(run_id, name):
            if artifact.get('name') == name and not artifact.get('expired'):
                found = True
        if not found:
            print('Run ' + str(run_id) + ' has no unexpired artifact ' + name, flush=True)
            return False
    return True


def covering_receipt(github: GitHub, kind: str, tree: str, current_run: int, workflow: str,
                     jobs: list[str], needed: list[str], name: str | None = None) -> dict[str, Any] | None:
    """The receipt of a successful pull-request or merge-group run that covers this tree, or None.

    name is the receipt artifact's name; artifact_name(kind, tree) by default.
    """
    wanted: str = artifact_name(kind, tree) if name is None else name
    artifact: dict[str, Any]
    for artifact in github.artifacts(wanted):
        producer: int = int(artifact['workflow_run']['id'])
        # Older runs only: a rerun of this run, or a newer one, proves nothing here.
        if producer >= current_run or artifact.get('expired') or artifact.get('name') != wanted:
            continue
        if int(artifact.get('size_in_bytes', RECEIPT_BOUND + 1)) > RECEIPT_BOUND:
            continue
        run: dict[str, Any] = github.run(producer)
        if not producer_run(run, github.repository, workflow):
            print('Run ' + str(producer) + ' is not a pull request or merge group run of ' + workflow, flush=True)
            continue
        if not completed_with_success(run):
            print('Run ' + str(producer) + ' ended ' + str(run.get('status')) + '/' + str(run.get('conclusion'))
                  + '; only a run that completed with success covers a tree', flush=True)
            continue
        if jobs and not jobs_succeeded(github.jobs(producer), jobs):
            print('Run ' + str(producer) + ' did not pass every named job', flush=True)
            continue
        receipt: dict[str, Any] | None = receipt_from_zip(github.download(int(artifact['id'])),
                                                          str(artifact.get('digest', '')))
        if receipt is None or not full_receipt(receipt, kind, tree, producer):
            print('Run ' + str(producer) + "'s receipt does not record its own full " + kind + ' on this tree',
                  flush=True)
            continue
        if not checked_out_tree(github, run, receipt, tree):
            print('Run ' + str(producer) + ' did not check out this tree', flush=True)
            continue
        if not artifacts_present(github, producer, needed):
            continue
        print('Run ' + str(producer) + ' (' + str(run.get('event')) + ') passed ' + kind + ' on tree ' + tree
              + '; this push takes its work', flush=True)
        return receipt
    print('No successful pull request run passed ' + kind + ' on tree ' + tree + '; running it', flush=True)
    return None


def main(argv: list[str] | None = None) -> int:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands: Any = parser.add_subparsers(dest='command', required=True)
    write_parser: argparse.ArgumentParser = commands.add_parser('write', help="record this run's tree")
    write_parser.add_argument('--kind', required=True)
    write_parser.add_argument('--out', type=Path, required=True, help='directory to write receipt.json into')
    write_parser.add_argument('--source', type=Path, default=Path('.'), help='the checkout (default: here)')
    lookup_parser: argparse.ArgumentParser = commands.add_parser(
        'lookup', help="find the merged pull request's receipt for this tree")
    lookup_parser.add_argument('--kind', required=True, help='the receipt kind the producer run writes')
    lookup_parser.add_argument('--workflow', required=True, help="the producer workflow's path, as runs report it")
    lookup_parser.add_argument('--job', action='append', default=[],
                               help="a job that must have succeeded in the producer run, as it reports it")
    lookup_parser.add_argument('--needs-artifact', action='append', default=[],
                               help='an artifact the producer run must still hold (repeatable)')
    lookup_parser.add_argument('--source', type=Path, default=Path('.'), help='the checkout (default: here)')
    lookup_parser.add_argument('--repo', default=os.environ.get('GITHUB_REPOSITORY'))
    args: argparse.Namespace = parser.parse_args(argv)
    if args.command == 'write':
        tree: str = git_field('%T', args.source)
        receipt: dict[str, Any] = receipt_for(args.kind, tree, git_field('%H', args.source),
                                              os.environ['GITHUB_RUN_ID'])
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / RECEIPT_NAME).write_text(json.dumps(receipt, indent=1) + '\n', encoding='utf-8')
        write_output('artifact', artifact_name(args.kind, tree))
        print('Receipt for ' + args.kind + ' on tree ' + tree, flush=True)
        return 0
    found: dict[str, Any] | None = None
    if not on_main_push(os.environ.get('GITHUB_EVENT_NAME', ''), os.environ.get('GITHUB_REF', '')):
        print('Not a push to main: ' + args.kind + ' runs in full', flush=True)
    elif not args.repo:
        print('No repository named: ' + args.kind + ' runs in full', flush=True)
    else:
        try:
            main_tree: str = git_field('%T', args.source)
            found = covering_receipt(GitHub(args.repo), args.kind, main_tree, int(os.environ['GITHUB_RUN_ID']),
                                     args.workflow, args.job, args.needs_artifact)
        except (subprocess.CalledProcessError, KeyError, ValueError, TypeError, OSError) as error:
            print('Coverage lookup failed (' + str(error) + '); running in full', flush=True)
            found = None
    if found is None:
        write_output('covered', 'false')
        write_output('producer-run', '')
        return 0
    write_output('covered', 'true')
    write_output('producer-run', str(found['run_id']))
    return 0


if __name__ == '__main__':
    sys.exit(main())
