#!/usr/bin/env python3
"""Plan and check the bootstrap proof (.github/workflows/bootstrap.yml).

    python -B harness/bootstrap_proof.py matrix --projects DIR --output FILE --summary FILE [--only NAME ...]
        [--changed-from BASE] [--skip-passed --repo OWNER/NAME --run-id ID]
    python -B harness/bootstrap_proof.py receipt --project NAME --platform P --source DIR --out DIR --run-id ID
    python -B harness/bootstrap_proof.py snapshot --workspace DIR --checkout NAME --out FILE
    python -B harness/bootstrap_proof.py {first|again} --log FILE --workspace DIR
        --checkout NAME --notes-branch BRANCH --platform P [--before FILE]

The harness's own CI tool; products do not run it. NAME is the product's
checkout under DIR (its source_dir, "." for a product at the workspace
root); the log is the bootstrap's output.

matrix: the jobs to run, one per host for each project file in DIR that has
a [bootstrap] table and is ready. A project is ready when its notes branch
exists, the smoke command the bootstrap will run is this project file's, and
the script it runs is on the product's default branch (smoke_paths); until
then it is skipped, and the reason is written to the summary and printed as
a GitHub notice. The bootstrap runs the smoke command of the product's
pinned harness (bootstrap.pin_harness reads projects/<name>.toml at the
harness.lock commit), so a product whose pin names another smoke command
than this file's (one its default branch has moved past, such as GUI.Forms'
ci_build.py --tests) waits for its lock to move (pinned_smoke_reason). It reads GitHub through gh, so
GH_TOKEN must be set. FILE receives "matrix=<JSON>" and "count=<jobs>" lines
(GITHUB_OUTPUT); the summary is Markdown (GITHUB_STEP_SUMMARY). Each entry
names the harness the bootstrap will pin (harness_repository and
harness_commit, from the product's harness.lock; empty without one) and says
whether the job keeps a warm compiler cache (warm_cache): only when the
project file the bootstrap reads (the pinned harness's, or this one without
a lock) names no published compiler cache, so its smoke build would
otherwise compile its toolkit from nothing on every run. FILE also receives
"runtimes=<JSON>" and "runtime_count=<jobs>": one runtime job per platform
and distinct pinned harness among the macOS and Linux entries, which builds
the C++ runtime with that harness's scripts so no proof job builds it.

The proof is not repeated (owner, 2026-11-03):
- --changed-from BASE: when no path changed from BASE to HEAD is a bootstrap
  input (BOOTSTRAP_INPUTS), there are no jobs, and the summary says so. A
  BASE git cannot compare (empty, all zeros, not fetched) runs every job.
- --skip-passed (the push to main): a job whose project and platform already
  passed on this checkout's tree in an older bootstrap.yml run of a pull
  request from this repository or of a merge group is left out, with a line
  naming that run. The receipts are the artifacts
  bootstrap-receipt-<project>-<platform>-<tree> that `receipt` writes at the
  end of a passing job, checked by ci_main_coverage.covering_receipt (owner,
  2026-11-30: the push repeats only what the merged pull request's run did
  not do): that whole run completed with success (a cancelled, failed or
  unfinished run never counts, whatever its jobs had finished), its job
  succeeded, the digest matches, the receipt is full and its own, and the
  run checked this tree out. A push's, a schedule's or a dispatch's run
  never counts. A failed lookup runs the job.

receipt: writes DIR/receipt.json for a passing job (the tree and commit of
the harness checkout at --source) and its artifact name to GITHUB_OUTPUT.

snapshot: records, before a repeated run, the commits of the product and of
DIR/template_harness and the tag of the restored compiler cache
(.ci/local-cache.json), so that the check can tell an update from a repeat.

first: the run that set an empty workspace up. It cloned the product and
the notes, added the notes worktree, cloned the pinned harness (or said the
product has no harness.lock), and restored the Windows toolchain on Windows
and the compiler cache where one is published (a project that publishes
none says the restore was skipped).

again (with --before): a later run, which must be a no-op update. It updated
the product, the notes and the notes worktree and cloned nothing. It may
restore a cache only when it is not the one already restored: the product's
main moved on, and a newer build of it has a published cache. It may fetch a
harness commit and restore the Windows toolchain only when harness.lock moved
the harness. Otherwise the toolchain is "already at" its directory, the cache
"already restored" (or still not published), and on macOS the runtime the
workflow built matches its manifest. Each such move is printed as "moved:".

Both: the run finished; with a harness.lock, DIR/template_harness is
detached at the commit it pins; DIR/notes-BRANCH is on BRANCH.

Only the bootstrap's own lines are read: each pattern is anchored at the
start of a line as bootstrap.py, lock.py and restore_local.py print it, so
the smoke build's output (a dependency's "Fetching ...") cannot match.

Each check prints "ok: ..." or "FAILED: ..."; any failure exits 1, and a
missing file or an unreadable lock, snapshot or project file exits 2.
"""
from __future__ import annotations
import argparse
import base64
import binascii
from dataclasses import dataclass
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tomllib
import urllib.parse

import ci_main_coverage
import ci_tree_receipt
import lock
import project

RUNS: tuple[str, ...] = ('first', 'again')
PLATFORMS: tuple[str, ...] = ('windows-x64', 'windows-arm64', 'macos-arm64', 'linux-x64', 'linux-arm64')
HARNESS_DIRECTORY: str = 'template_harness'
# restore_local.CACHE_RECORD (test_bootstrap_proof checks that the two agree).
CACHE_RECORD: str = '.ci/local-cache.json'
# bootstrap.py.
FINISHED: re.Pattern[str] = re.compile(r'Bootstrap finished')
PRODUCT_CLONED: re.Pattern[str] = re.compile(r'the product: cloning ')
PRODUCT_UPDATED: re.Pattern[str] = re.compile(r'the product: updating ')
NOTES_CLONED: re.Pattern[str] = re.compile(r'the notes: cloning ')
NOTES_UPDATED: re.Pattern[str] = re.compile(r'the notes: updating ')
# A project that publishes no compiler caches (no ci.cache_asset_prefix).
CACHE_SKIPPED: re.Pattern[str] = re.compile(r'Cache restore skipped \(the project publishes no compiler caches')
HARNESS_UNLOCKED: re.Pattern[str] = re.compile(r'harness: the product has no ' + re.escape(lock.LOCK_NAME))
# lock.py: a harness clone, or a missing pinned commit fetched into an existing one.
HARNESS_CLONED: re.Pattern[str] = re.compile(r'Cloning \S+ into ')
HARNESS_FETCHED: re.Pattern[str] = re.compile(r'Fetching [0-9a-f]{12} into ')
# restore_local.py.
# Either harness's words: the pinned tools (windows_toolchain.py), or an older pinned harness's CLANG64 toolchain.
TOOLCHAIN_RESTORED: re.Pattern[str] = re.compile(r'Restored the Windows (?:tools|toolchain) ')
TOOLCHAIN_IN_PLACE: re.Pattern[str] = re.compile(
    r'The Windows tools windows-\S+ are in place|The Windows toolchain [0-9a-f]+ is already at ')
# restore_cache names the runtime it restored with the cache (' and its runtime', since b553f72);
# group 1 is the release tag either way.
CACHE_RESTORED: re.Pattern[str] = re.compile(r'Restored the cache of (\S+)(?: and its runtime)? into ')
CACHE_IN_PLACE: re.Pattern[str] = re.compile(r'The cache of \S+ is already restored')
CACHE_NOT_PUBLISHED: re.Pattern[str] = re.compile(r'No published ')
RUNTIME_IN_PLACE: re.Pattern[str] = re.compile(r'The macOS runtime at .* matches its manifest')
# The macOS toolchain step's runtime command, "<build command>; then set NAME=<runtime>", which
# bootstrap.yml runs after installing LLVM: worded so since 56821b3, and as "Build the macOS runtime
# yourself: " by an older pinned harness. bootstrap.yml's "Read the macOS runtime step" reads both.
RUNTIME_STEP: re.Pattern[str] = re.compile(
    r'(?:The macOS runtime comes with the cache, or restore_local\.py runtime builds it|'
    r'Build the macOS runtime yourself): \S.*; then set \S+=')
# The smoke command's interpreter placeholder (bootstrap.PYTHON_ARGUMENT).
PYTHON_ARGUMENT: str = '{python}'
SCRIPT_SUFFIXES: tuple[str, ...] = ('.py', '.sh', '.ps1', '.cmd', '.bat', '.cmake')


@dataclass(frozen=True)
class Host:
    runner: str
    platform: str


# restore_local's first commit that installs a project's own Ubuntu package profile; a harness
# pinned before it prints the "toolkit" profile for every project.
PROFILE_CHOICE_COMMIT: str = '7de97ea035383cfe704b70a420ddcefbc6ca700a'
HARNESS_REPOSITORY: str = 'malkuth-software/template_harness'

# The paths, relative to this repository, whose change can change a bootstrap's outcome: the entry
# scripts; the bootstrap, pin and restore code with the harness modules they import; the toolchain
# and runtime definitions; the Ubuntu package script; the products' project files; this tool; the
# workflow and its scripts. A product's own repository is not here: its own CI proves its changes.
BOOTSTRAP_INPUTS: tuple[str, ...] = (
    'bootstrap.sh', 'bootstrap.ps1',
    'harness/bootstrap.py', 'harness/bootstrap_proof.py', 'harness/lock.py', 'harness/project.py',
    'harness/restore_local.py', 'harness/windows_toolchain.py', 'harness/windows_toolchain.json',
    'harness/ci_reuse.py', 'harness/ci_tree_receipt.py',
    'harness/ci_main_coverage.py',
    'harness/install_linux_ci_packages.sh', 'harness/build_macos_runtimes.py',
    'harness/macos_runtime_manifest.py', 'harness/build_linux_runtimes.py', 'harness/linux_runtime_manifest.py',
    'harness/runtime_recipe.py', 'harness/pinned_runtime.py', 'harness/pinned_lld.py', 'harness/toolchain.lock',
    'projects/*.toml',
    '.github/workflows/bootstrap.yml', '.github/scripts/*')
BOOTSTRAP_WORKFLOW: str = '.github/workflows/bootstrap.yml'
RECEIPT_PREFIX: str = 'bootstrap-receipt-'
EMPTY_COMMIT: str = '0' * 40
# The platforms whose C++ runtime bootstrap.yml's runtime job builds (Windows uses the toolchain's).
RUNTIME_PLATFORM_PREFIXES: tuple[str, ...] = ('macos-', 'linux-')

# The hosts every ready project is bootstrapped on.
HOSTS: tuple[Host, ...] = (Host('windows-2022', 'windows-x64'), Host('macos-15', 'macos-arm64'),
                           Host('ubuntu-24.04', 'linux-x64'))


@dataclass(frozen=True)
class Before:
    """The workspace before a repeated run (None where there was nothing to record)."""
    product: str | None
    harness: str | None
    cache: str | None


class GitHub:
    """Read-only questions about public repositories, answered through gh api."""

    def answer(self, endpoint: str, query: str) -> str | None:
        """gh api endpoint --jq query's trimmed output, or None when the request fails (a 404 included)."""
        completed: subprocess.CompletedProcess[str] = subprocess.run(
            ['gh', 'api', endpoint, '--jq', query], capture_output=True, text=True, check=False)
        if completed.returncode != 0:
            return None
        output: str = completed.stdout.strip()
        return output

    def default_branch(self, repository: str) -> str | None:
        branch: str | None = self.answer('repos/' + repository, '.default_branch')
        return branch or None

    def has_path(self, repository: str, path: str, ref: str) -> bool:
        endpoint: str = ('repos/' + repository + '/contents/' + urllib.parse.quote(path) + '?ref='
                         + urllib.parse.quote(ref))
        found: bool = self.answer(endpoint, '.path') is not None
        return found

    def has_branch(self, repository: str, branch: str) -> bool:
        found: bool = self.answer('repos/' + repository + '/branches/' + urllib.parse.quote(branch), '.name') is not None
        return found

    def text(self, repository: str, path: str, ref: str) -> str | None:
        """A file's text at ref, or None when it is absent or unreadable."""
        endpoint: str = ('repos/' + repository + '/contents/' + urllib.parse.quote(path) + '?ref='
                         + urllib.parse.quote(ref))
        encoded: str | None = self.answer(endpoint, '.content')
        if not encoded:
            return None
        try:
            decoded: str = base64.b64decode(encoded).decode('utf-8')
        except (binascii.Error, UnicodeDecodeError):
            return None
        return decoded

    def contains(self, repository: str, ancestor: str, commit: str) -> bool:
        """Whether commit's history includes ancestor (the compare API: commit is ahead of or at it)."""
        status: str | None = self.answer('repos/' + repository + '/compare/' + ancestor + '...' + commit, '.status')
        found: bool = status in ('ahead', 'identical')
        return found


def smoke_paths(smoke: tuple[str, ...]) -> list[str]:
    """The files in the product's checkout the smoke command runs, as far as its form shows them.

    {python} SCRIPT ...: SCRIPT. {python} -m unittest discover -s DIR -p FILE: DIR/FILE when FILE
    is a plain name. {python} -m another module: nothing to check. Any other program: each argument
    that is a relative path ending in a script suffix.
    """
    paths: list[str] = []
    if not smoke:
        return paths
    if smoke[0] != PYTHON_ARGUMENT:
        argument: str
        for argument in smoke[1:]:
            if not argument.startswith('-') and argument.endswith(SCRIPT_SUFFIXES):
                paths.append(argument)
        return paths
    arguments: list[str] = list(smoke[1:])
    index: int = 0
    while index < len(arguments):
        current: str = arguments[index]
        if current == '-m':
            module: str = arguments[index + 1] if index + 1 < len(arguments) else ''
            if module == 'unittest' and 'discover' in arguments:
                start: str = option_value(arguments, '-s') or '.'
                pattern: str | None = option_value(arguments, '-p')
                if pattern is not None and '*' not in pattern and '?' not in pattern:
                    paths.append(str(PurePosixPath(start) / pattern))
            return paths
        if not current.startswith('-'):
            paths.append(current)
            return paths
        index = index + 1
    return paths


def option_value(arguments: list[str], option: str) -> str | None:
    """The argument after option, or None when option is absent or last."""
    if option not in arguments:
        return None
    index: int = arguments.index(option)
    value: str | None = arguments[index + 1] if index + 1 < len(arguments) else None
    return value


def readiness(product: project.Project, github: GitHub) -> str | None:
    """None when the project can be bootstrapped now, else why not."""
    if product.bootstrap is None:
        return 'it has no [bootstrap] table'
    if not product.bootstrap.smoke:
        return 'its [bootstrap] table names no smoke command yet'
    branch: str | None = github.default_branch(product.repository)
    if branch is None:
        return product.repository + ' cannot be read (missing or private)'
    if not github.has_branch(product.bootstrap.notes_repository, product.bootstrap.notes_branch):
        return product.bootstrap.notes_repository + ' has no branch ' + product.bootstrap.notes_branch + ' yet'
    stale: str | None = pinned_smoke_reason(product, branch, github)
    if stale is not None:
        return stale
    path: str
    for path in smoke_paths(product.bootstrap.smoke):
        inside: str | None = repository_path(product, path)
        if inside is not None and not github.has_path(product.repository, inside, branch):
            return 'its smoke script ' + inside + ' is not on ' + product.repository + ' ' + branch + ' yet'
    return None


def pinned_smoke_reason(product: project.Project, branch: str, github: GitHub) -> str | None:
    """None when the bootstrap will run this project file's smoke command, else why the product waits.

    A product with a harness.lock is bootstrapped with its pinned harness's projects/<name>.toml
    (bootstrap.pin_harness), so it runs that file's [bootstrap] smoke against its current checkout.
    This project file names the product's current smoke command; a pinned one that differs is one the
    product's default branch has moved past, and the product waits for its lock to move. Without a
    lock, or when the pinned harness has no project file for it, the bootstrap keeps this file.
    """
    assert product.bootstrap is not None
    text: str | None = github.text(product.repository, lock.LOCK_NAME, branch)
    if text is None:
        return None
    try:
        pinned: lock.Lock = lock.parse(text, product.repository + ' ' + lock.LOCK_NAME)
    except lock.LockError as error:
        return str(error)
    pinned_file: str = 'projects/' + product.name + '.toml'
    pinned_text: str | None = github.text(pinned.repository, pinned_file, pinned.commit)
    if pinned_text is None:
        return None
    try:
        document: dict[str, object] = tomllib.loads(pinned_text)
    except tomllib.TOMLDecodeError as error:
        return 'its pinned harness\'s ' + pinned_file + ' does not parse: ' + str(error)
    table: object = document.get('bootstrap')
    smoke: object = table.get('smoke') if type(table) is dict else None
    pinned_smoke: tuple[str, ...] = tuple(str(part) for part in smoke) if type(smoke) is list else ()
    if pinned_smoke == product.bootstrap.smoke:
        return None
    reason: str = ('its ' + lock.LOCK_NAME + ' pins the harness at ' + pinned.commit[:12] + ', whose ' + pinned_file
                   + ' runs the smoke build ' + ' '.join(pinned_smoke or ('(none)',)) + ', not this file\'s '
                   + ' '.join(product.bootstrap.smoke) + '; its lock must move to a harness that runs this one')
    return reason


def repository_path(product: project.Project, path: str) -> str | None:
    """A smoke path (relative to the workspace, where the smoke runs) as a path in the product's
    repository, or None when it lies outside the product's checkout (the harness's, say)."""
    if product.at_workspace_root():
        return path
    prefix: str = product.source_dir.rstrip('/') + '/'
    inside: str | None = path[len(prefix):] if path.startswith(prefix) else None
    return inside


def host_readiness(product: project.Project, host: Host, github: GitHub) -> str | None:
    """None when the project can be bootstrapped on host, else why not. On Linux the bootstrap must
    know which Ubuntu package profile to install (Project.workspace_linux_profile), and a product that
    pins the harness in its harness.lock must pin one that installs that profile."""
    if not host.platform.startswith('linux-') or not product.linux_packages:
        return None
    profile: str = product.workspace_linux_profile()
    if profile not in product.linux_packages:
        reason: str = ('its project file has several Ubuntu package profiles ('
                       + ', '.join(sorted(product.linux_packages)) + '), none named '
                       + project.LINUX_WORKSPACE_PROFILE
                       + '; [bootstrap] linux_packages must name the one a workspace installs')
        return reason
    if profile == project.LINUX_WORKSPACE_PROFILE:
        return None
    branch: str | None = github.default_branch(product.repository)
    text: str | None = None if branch is None else github.text(product.repository, lock.LOCK_NAME, branch)
    if text is None:
        return None
    try:
        pinned: lock.Lock = lock.parse(text, product.repository + ' ' + lock.LOCK_NAME)
    except lock.LockError as error:
        return str(error)
    if github.contains(HARNESS_REPOSITORY, PROFILE_CHOICE_COMMIT, pinned.commit):
        return None
    late: str = ('its ' + lock.LOCK_NAME + ' pins the harness at ' + pinned.commit[:12] + ', whose restore_local '
                 'names the toolkit profile for every project; ' + product.name + ' needs "' + profile
                 + '", so its lock must move past ' + PROFILE_CHOICE_COMMIT[:12])
    return late


def pinned_harness(product: project.Project, github: GitHub) -> lock.Lock | None:
    """The harness the product's harness.lock pins on its default branch, or None (no lock, or unreadable)."""
    branch: str | None = github.default_branch(product.repository)
    text: str | None = None if branch is None else github.text(product.repository, lock.LOCK_NAME, branch)
    if text is None:
        return None
    try:
        pinned: lock.Lock = lock.parse(text, product.repository + ' ' + lock.LOCK_NAME)
    except lock.LockError:
        return None
    return pinned


def publishes_cache(product: project.Project, pinned: lock.Lock | None, github: GitHub) -> bool:
    """Whether the project file the bootstrap reads names a published compiler cache (ci.cache_asset_prefix):
    the pinned harness's projects/<name>.toml (bootstrap.pin_harness), or this one without a lock or when
    the pinned harness has none for it. restore_local restores a cache only when that file names one."""
    if pinned is None:
        return product.cache_asset_prefix is not None
    pinned_text: str | None = github.text(pinned.repository, 'projects/' + product.name + '.toml', pinned.commit)
    if pinned_text is None:
        return product.cache_asset_prefix is not None
    try:
        document: dict[str, object] = tomllib.loads(pinned_text)
    except tomllib.TOMLDecodeError:
        return product.cache_asset_prefix is not None
    table: object = document.get('ci')
    prefix: object = table.get('cache_asset_prefix') if type(table) is dict else None
    published: bool = type(prefix) is str and prefix != ''
    return published


def matrix_entries(projects: list[project.Project], github: GitHub) -> tuple[list[dict[str, str]], list[str]]:
    """The ready projects' jobs, one per host, and one line per skipped project or host."""
    entries: list[dict[str, str]] = []
    skipped: list[str] = []
    product: project.Project
    for product in projects:
        if product.bootstrap is None:
            continue
        reason: str | None = readiness(product, github)
        if reason is not None:
            skipped.append(product.name + ': skipped, because ' + reason)
            continue
        pinned: lock.Lock | None = pinned_harness(product, github)
        warm: str = 'false' if publishes_cache(product, pinned, github) else 'true'
        host: Host
        for host in HOSTS:
            host_reason: str | None = host_readiness(product, host, github)
            if host_reason is not None:
                skipped.append(product.name + ' on ' + host.runner + ': skipped, because ' + host_reason)
                continue
            entries.append({'project': product.name, 'runner': host.runner, 'platform': host.platform,
                            'checkout': product.source_dir, 'notes_branch': product.bootstrap.notes_branch,
                            'warm_cache': warm,
                            'harness_repository': '' if pinned is None else pinned.repository,
                            'harness_commit': '' if pinned is None else pinned.commit})
    return entries, skipped


def runtime_entries(entries: list[dict[str, str]]) -> list[dict[str, str]]:
    """One runtime job per platform and distinct pinned harness among the macOS and Linux entries, in
    matrix order: the runtime job builds the C++ runtime those entries restore."""
    runtimes: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    entry: dict[str, str]
    for entry in entries:
        if not entry['platform'].startswith(RUNTIME_PLATFORM_PREFIXES):
            continue
        harness: tuple[str, str, str] = (entry['platform'], entry.get('harness_repository', ''),
                                         entry.get('harness_commit', ''))
        if harness in seen:
            continue
        seen.add(harness)
        runtimes.append({'runner': entry['runner'], 'platform': harness[0], 'harness_repository': harness[1],
                         'harness_commit': harness[2]})
    return runtimes


def bootstrap_input(path: str) -> bool:
    """Whether a changed path (relative, with forward slashes) is a bootstrap input."""
    pattern: str
    for pattern in BOOTSTRAP_INPUTS:
        # PurePosixPath.match anchors a relative pattern at the right; equal depth anchors it at the left.
        if PurePosixPath(path).match(pattern) and path.count('/') == pattern.count('/'):
            return True
    return False


def changed_paths(base: str, source: Path) -> list[str] | None:
    """The paths changed from base to HEAD in source, or None when git cannot compare them."""
    if not base or base == EMPTY_COMMIT:
        return None
    completed: subprocess.CompletedProcess[str] = subprocess.run(
        ['git', '-C', str(source), 'diff', '--name-only', base, 'HEAD'], capture_output=True, text=True, check=False)
    if completed.returncode != 0:
        return None
    paths: list[str] = completed.stdout.split()
    return paths


def job_name(entry: dict[str, str]) -> str:
    """The bootstrap job's name as the run lists it (bootstrap.yml's jobs.bootstrap.name)."""
    name: str = 'bootstrap (' + entry['project'] + ', ' + entry['runner'] + ')'
    return name


def receipt_kind(project_name: str, platform: str) -> str:
    kind: str = 'bootstrap-' + project_name + '-' + platform
    return kind


def receipt_artifact(project_name: str, platform: str, tree: str) -> str:
    name: str = RECEIPT_PREFIX + project_name + '-' + platform + '-' + tree
    return name


def passed_entries(entries: list[dict[str, str]], github: ci_main_coverage.GitHub, tree: str,
                   current_run: int) -> tuple[list[dict[str, str]], list[str]]:
    """The entries still to run, and one line per entry an older run already passed on this tree."""
    remaining: list[dict[str, str]] = []
    passed: list[str] = []
    entry: dict[str, str]
    for entry in entries:
        found: dict[str, object] | None = None
        try:
            found = ci_main_coverage.covering_receipt(
                github, receipt_kind(entry['project'], entry['platform']), tree, current_run, BOOTSTRAP_WORKFLOW,
                [job_name(entry)], [], name=receipt_artifact(entry['project'], entry['platform'], tree))
        except (subprocess.CalledProcessError, KeyError, ValueError, TypeError) as error:
            print('Receipt lookup failed for ' + job_name(entry) + ' (' + str(error) + '); running it', flush=True)
            found = None
        if found is None:
            remaining.append(entry)
            continue
        passed.append(entry['project'] + ' on ' + entry['runner'] + ': not repeated, because run '
                      + str(found['run_id']) + ' passed it on tree ' + tree)
    return remaining, passed


def plan(args: argparse.Namespace, github: GitHub) -> int:
    """Writes the matrix and the summary; the exit status."""
    projects: list[project.Project] = []
    try:
        path: Path
        for path in sorted(args.projects.glob('*.toml')):
            loaded: project.Project = project.load(path)
            if not args.only or loaded.name in args.only:
                projects.append(loaded)
    except (OSError, ValueError) as error:
        print('bootstrap_proof: ' + str(error), file=sys.stderr)
        return 2
    entries: list[dict[str, str]] = []
    skipped: list[str] = []
    source: Path = Path.cwd()
    changed: list[str] | None = None
    if args.changed_from:
        changed = changed_paths(args.changed_from, source)
    inputs: list[str] = []
    path_text: str
    for path_text in changed or []:
        if bootstrap_input(path_text):
            inputs.append(path_text)
    if changed is not None and not inputs:
        skipped.append('every project: not run, because no bootstrap input changed since '
                       + args.changed_from[:12])
    else:
        entries, skipped = matrix_entries(projects, github)
    if entries and args.skip_passed:
        tree: str = ci_tree_receipt.git_field('%T', source)
        passed: list[str]
        entries, passed = passed_entries(entries, ci_main_coverage.GitHub(args.repo), tree, args.run_id)
        skipped.extend(passed)
    # Each ready project's runners, in matrix order.
    runners: dict[str, list[str]] = {}
    entry: dict[str, str]
    for entry in entries:
        runners.setdefault(entry['project'], []).append(entry['runner'])
    summary: list[str] = ['### Bootstrap proof plan', '']
    name: str
    for name in runners:
        summary.append('- ' + name + ': bootstrapped on ' + ', '.join(runners[name]))
    line: str
    for line in skipped:
        summary.append('- ' + line)
        print('::notice title=Bootstrap proof::' + line, flush=True)
    summary.append('')
    runtimes: list[dict[str, str]] = runtime_entries(entries)
    output: str = ('matrix=' + json.dumps({'include': entries}) + '\ncount=' + str(len(entries))
                   + '\nruntimes=' + json.dumps({'include': runtimes}) + '\nruntime_count=' + str(len(runtimes)) + '\n')
    with args.output.open('a', encoding='utf-8') as handle:
        handle.write(output)
    with args.summary.open('a', encoding='utf-8') as handle:
        handle.write('\n'.join(summary) + '\n')
    print('\n'.join(summary), flush=True)
    return 0


def worktree_pattern(notes_branch: str, action: str) -> re.Pattern[str]:
    pattern: re.Pattern[str] = re.compile(re.escape('notes branch ' + notes_branch + ': ' + action + ' '))
    return pattern


def matching(lines: list[str], pattern: re.Pattern[str]) -> list[re.Match[str]]:
    """The matches of pattern at the start of each line, in order."""
    matches: list[re.Match[str]] = []
    line: str
    for line in lines:
        found: re.Match[str] | None = pattern.match(line)
        if found is not None:
            matches.append(found)
    return matches


def any_matching(lines: list[str], patterns: tuple[re.Pattern[str], ...]) -> bool:
    """Whether any line starts with any of patterns."""
    pattern: re.Pattern[str]
    for pattern in patterns:
        if matching(lines, pattern):
            return True
    return False


def require(lines: list[str], pattern: re.Pattern[str], failures: list[str]) -> None:
    if not matching(lines, pattern):
        failures.append('the log has no line starting ' + repr(pattern.pattern))


def forbid(lines: list[str], pattern: re.Pattern[str], failures: list[str]) -> None:
    if matching(lines, pattern):
        failures.append('the log has a line starting ' + repr(pattern.pattern))


def first_failures(lines: list[str], platform: str, notes_branch: str, locked: bool) -> list[str]:
    """What the run that set an empty workspace up must show."""
    failures: list[str] = []
    harness: re.Pattern[str] = HARNESS_CLONED if locked else HARNESS_UNLOCKED
    pattern: re.Pattern[str]
    for pattern in (PRODUCT_CLONED, NOTES_CLONED, worktree_pattern(notes_branch, 'adding the worktree'),
                    harness, FINISHED):
        require(lines, pattern, failures)
    if platform.startswith('windows-'):
        require(lines, TOOLCHAIN_RESTORED, failures)
    if platform.startswith('macos-') and not any_matching(lines, (RUNTIME_STEP, RUNTIME_IN_PLACE)):
        failures.append('the log names no macOS runtime step (' + repr(RUNTIME_STEP.pattern) + ') and no runtime in '
                        'place')
    if not any_matching(lines, (CACHE_RESTORED, CACHE_NOT_PUBLISHED, CACHE_SKIPPED)):
        failures.append('the log shows no cache outcome: restored, unpublished, or none published by the project')
    return failures


def again_failures(lines: list[str], platform: str, notes_branch: str, before: Before, pinned: str | None,
                   moves: list[str]) -> list[str]:
    """What a repeated run must show (pinned: the locked harness commit, None without a lock);
    appends to moves each legitimate change since before."""
    failures: list[str] = []
    pattern: re.Pattern[str]
    for pattern in (PRODUCT_UPDATED, NOTES_UPDATED, worktree_pattern(notes_branch, 'updating'), FINISHED):
        require(lines, pattern, failures)
    for pattern in (PRODUCT_CLONED, NOTES_CLONED, worktree_pattern(notes_branch, 'adding the worktree'),
                    HARNESS_CLONED):
        forbid(lines, pattern, failures)
    if pinned is not None and before.harness != pinned:
        moves.append('harness.lock moved the harness from ' + str(before.harness) + ' to ' + pinned)
    else:
        forbid(lines, HARNESS_FETCHED, failures)
        forbid(lines, TOOLCHAIN_RESTORED, failures)
        if platform.startswith('windows-'):
            require(lines, TOOLCHAIN_IN_PLACE, failures)
    if platform.startswith('macos-'):
        require(lines, RUNTIME_IN_PLACE, failures)
    restored: list[re.Match[str]] = matching(lines, CACHE_RESTORED)
    found: re.Match[str]
    for found in restored:
        if found.group(1) == before.cache:
            failures.append('the run restored the cache of ' + found.group(1) + ' again')
        else:
            moves.append('the cache moved from ' + str(before.cache) + ' to ' + found.group(1)
                         + ' (the product was at ' + str(before.product) + ')')
    if not restored and not any_matching(lines, (CACHE_IN_PLACE, CACHE_NOT_PUBLISHED, CACHE_SKIPPED)):
        failures.append('the log shows no cache outcome: restored, already restored, unpublished, or none '
                        'published by the project')
    return failures


def git_output(directory: Path, *arguments: str) -> str | None:
    """A git command's trimmed standard output, or None when it fails."""
    completed: subprocess.CompletedProcess[str] = subprocess.run(
        ['git', '-C', str(directory), *arguments], capture_output=True, text=True, check=False)
    if completed.returncode != 0:
        return None
    output: str = completed.stdout.strip()
    return output


def snapshot(workspace: Path, checkout: str) -> Before:
    """The product's and the harness's commits and the restored cache's tag, as they are now."""
    cache: str | None = None
    record: Path = workspace / CACHE_RECORD
    if record.is_file():
        recorded: object = json.loads(record.read_text(encoding='utf-8')).get('tag')
        if type(recorded) is str:
            cache = recorded
    harness: Path = workspace / HARNESS_DIRECTORY
    before: Before = Before(product=git_output(workspace / checkout, 'rev-parse', 'HEAD'),
                            harness=git_output(harness, 'rev-parse', 'HEAD') if harness.is_dir() else None,
                            cache=cache)
    return before


def load_before(path: Path) -> Before:
    """A snapshot file; a field that is not text reads as None."""
    fields: dict[str, object] = json.loads(path.read_text(encoding='utf-8'))
    values: list[str | None] = []
    name: str
    for name in ('product', 'harness', 'cache'):
        value: object = fields.get(name)
        values.append(value if type(value) is str else None)
    before: Before = Before(product=values[0], harness=values[1], cache=values[2])
    return before


def workspace_failures(workspace: Path, checkout: str, notes_branch: str, pinned: lock.Lock | None) -> list[str]:
    """One message per workspace check that fails: the product clone, the pinned harness (with a lock),
    the notes worktree."""
    failures: list[str] = []
    product: Path = workspace / checkout
    if git_output(product, 'rev-parse', '--is-inside-work-tree') != 'true':
        failures.append(str(product) + ' is not a git checkout')
    if pinned is not None:
        harness: Path = workspace / HARNESS_DIRECTORY
        head: str | None = git_output(harness, 'rev-parse', 'HEAD')
        if head != pinned.commit:
            failures.append(str(harness) + ' is at ' + str(head) + ', not the locked ' + pinned.commit)
        if git_output(harness, 'symbolic-ref', '--quiet', 'HEAD') is not None:
            failures.append(str(harness) + ' is on a branch, not detached at the locked commit')
    worktree: Path = workspace / ('notes-' + notes_branch)
    branch: str | None = git_output(worktree, 'rev-parse', '--abbrev-ref', 'HEAD')
    if branch != notes_branch:
        failures.append(str(worktree) + ' is on ' + str(branch) + ', not ' + notes_branch)
    return failures


def check(run: str, args: argparse.Namespace) -> int:
    """The first or again check of one run's log and the workspace; the exit status."""
    try:
        lines: list[str] = args.log.read_text(encoding='utf-8', errors='replace').splitlines()
        lock_path: Path = args.workspace / args.checkout / lock.LOCK_NAME
        pinned: lock.Lock | None = lock.load(lock_path) if lock_path.is_file() else None
        before: Before | None = None if args.before is None else load_before(args.before)
    except (OSError, ValueError, AttributeError, lock.LockError) as error:
        print('bootstrap_proof: ' + str(error), file=sys.stderr)
        return 2
    pinned_commit: str | None = None if pinned is None else pinned.commit
    moves: list[str] = []
    failures: list[str]
    if run == 'first':
        failures = first_failures(lines, args.platform, args.notes_branch, pinned is not None)
    elif before is None:
        print('bootstrap_proof: again needs --before, a snapshot taken before the run', file=sys.stderr)
        return 2
    else:
        failures = again_failures(lines, args.platform, args.notes_branch, before, pinned_commit, moves)
    failures.extend(workspace_failures(args.workspace, args.checkout, args.notes_branch, pinned))
    move: str
    for move in moves:
        print('moved: ' + move, flush=True)
    failure: str
    for failure in failures:
        print('FAILED: ' + failure, flush=True)
    if failures:
        return 1
    harness: str = ('the harness is at ' + pinned_commit if pinned_commit is not None
                    else 'the product has no ' + lock.LOCK_NAME)
    print('ok: the ' + run + ' run on ' + args.platform + ' cloned, updated and restored as it should; '
          + harness + ', and the notes worktree is on ' + args.notes_branch, flush=True)
    return 0


def record(args: argparse.Namespace) -> int:
    """Writes the snapshot file; the exit status."""
    try:
        before: Before = snapshot(args.workspace, args.checkout)
    except (OSError, ValueError, AttributeError) as error:
        print('bootstrap_proof: ' + str(error), file=sys.stderr)
        return 2
    fields: dict[str, str | None] = {'product': before.product, 'harness': before.harness, 'cache': before.cache}
    text: str = json.dumps(fields, indent=2) + '\n'
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding='utf-8')
    print('snapshot: ' + json.dumps(fields), flush=True)
    return 0


def write_receipt(args: argparse.Namespace) -> int:
    """Writes a passing job's receipt; the exit status."""
    tree: str = ci_tree_receipt.git_field('%T', args.source)
    revision: str = ci_tree_receipt.git_field('%H', args.source)
    kind: str = receipt_kind(args.project, args.platform)
    receipt: dict[str, object] = ci_tree_receipt.receipt_for(kind, tree, revision, args.run_id, 'everything')
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / ci_tree_receipt.RECEIPT_NAME).write_text(json.dumps(receipt, indent=1) + '\n', encoding='utf-8')
    name: str = receipt_artifact(args.project, args.platform, tree)
    ci_tree_receipt.write_output('artifact', name)
    print('Receipt ' + name + ' for run ' + args.run_id, flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands: argparse._SubParsersAction = parser.add_subparsers(dest='command', required=True)
    planning: argparse.ArgumentParser = commands.add_parser('matrix')
    planning.add_argument('--projects', required=True, type=Path)
    planning.add_argument('--output', required=True, type=Path)
    planning.add_argument('--summary', required=True, type=Path)
    planning.add_argument('--only', nargs='*', default=[])
    planning.add_argument('--changed-from', default='', help='run only when a bootstrap input changed since BASE')
    planning.add_argument('--skip-passed', action='store_true',
                          help='leave out the jobs an older run passed on this tree')
    planning.add_argument('--repo', default='', help='with --skip-passed: the repository whose runs are read')
    planning.add_argument('--run-id', type=int, default=0, help="with --skip-passed: this run's id")
    receipting: argparse.ArgumentParser = commands.add_parser('receipt')
    receipting.add_argument('--project', required=True)
    receipting.add_argument('--platform', required=True, choices=PLATFORMS)
    receipting.add_argument('--source', required=True, type=Path, help='the harness checkout the job ran')
    receipting.add_argument('--out', required=True, type=Path)
    receipting.add_argument('--run-id', required=True)
    recording: argparse.ArgumentParser = commands.add_parser('snapshot')
    recording.add_argument('--workspace', required=True, type=Path)
    recording.add_argument('--checkout', required=True)
    recording.add_argument('--out', required=True, type=Path)
    run: str
    for run in RUNS:
        checking: argparse.ArgumentParser = commands.add_parser(run)
        checking.add_argument('--log', required=True, type=Path)
        checking.add_argument('--workspace', required=True, type=Path)
        checking.add_argument('--checkout', required=True)
        checking.add_argument('--notes-branch', required=True)
        checking.add_argument('--platform', required=True, choices=PLATFORMS)
        checking.add_argument('--before', type=Path)
    args: argparse.Namespace = parser.parse_args(argv)
    status: int
    if args.command == 'matrix':
        status = plan(args, GitHub())
    elif args.command == 'snapshot':
        status = record(args)
    elif args.command == 'receipt':
        status = write_receipt(args)
    else:
        status = check(args.command, args)
    return status


if __name__ == '__main__':
    sys.exit(main())
