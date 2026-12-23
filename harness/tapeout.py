#!/usr/bin/env python3
"""One tapeout of GUI.Forms a target, inherited by every application and host.

A tapeout is GUI.Forms, stx and STXlib built, installed and stored. An
application's in-house build (tapeout_app.py) links it and compiles only the
application. docs/adopting.md, "One tapeout for every application", has the
configuration file and the whole path.

  tapeout.py key     [--target T] [--part sdk|tools|runtime] [--app DIR]
      Print the entry's name, and with --explain everything its key is made of.
  tapeout.py ensure  --target T [--part sdk|tools|runtime] [--app DIR]
      Print the directory of the entry on this host: its own copy, else the
      store's, else, on the target's builder, one built here and published.
  tapeout.py publish --target T [--part sdk|tools|runtime] [--app DIR]
      Send this host's copy to the store, after a build whose upload failed.
  tapeout.py compare --target T [--part sdk|tools|runtime] [--app DIR]
      Build the entry again on this host and name every file that differs from
      the store's, the headers, icons and font packs its tools wrote included.
      Exit status 1 when any does.
  tapeout.py status  [--app DIR]
      Each target's entry: here, in the store, and its builder.
  tapeout.py prune   [--store --keep N] [--apply]
      Drop the least recently used entries of this host's cache beyond its
      limit, or, where the store is a directory of this host, all but the N
      newest of each part and target.

Three parts:
  sdk      a target's: the installed SDK with every optional component, the
           C++ runtime it was built against, and its toolchain files
  tools    a building host's: the form compilers, the theme check and the icon
           and font tools that every cross build runs
  runtime  a macOS or Windows target's: the C++ runtime built from LLVM's
           source, which the SDK's build links and its entry copies. Its key
           names only the files its build is given (RUNTIME_SOURCES), so no
           other GUI.Forms commit builds it again. Linux's is configured.

The key is the SHA-256 of what decides the bytes: GUI.Forms' source tree,
which pins stx and STXlib, the target and its minimum system, the compiler's
release and patch set, the build's options, and for Linux the sysroot and the
runtime. The building host is recorded in the entry and is never in the key.
The commits follow the pins: the application's pin (--app) or the configured
GUI.Forms clone's HEAD, then stx.lock and stxlib.lock at those commits.

Each part and target is built in one folder on its builder, which is kept: a
new commit is checked out into its checkouts with git, which writes only the
files that differ, configure runs again, and Ninja rebuilds what changed and
what includes it. Everything else the key names (the compiler, the options,
the sysroot) names the folder, so a change there starts a folder of its own.
The install goes to a prefix emptied before each build, so an entry holds
exactly what the build installs. Each entry records how many files its build
compiled, from Ninja's own logs.

A tool built on a Mac is built against Apple's SDK, so the tools part of a
Mac stays in that Mac's own cache and is never sent to the store.
"""
from __future__ import annotations

import argparse
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import filecmp
import hashlib
import json
import os
from pathlib import Path
import platform as host_platform
import re
import shutil
import subprocess
import sys
import time
import tomllib
from typing import Any, BinaryIO

from tapeout_store import (CONTENT_NAME, RECORD_NAME, Copies, Store, StoreError, checked_host, file_sha256, held,
                           problems_of, read_record, remove_tree, write_record)

CONFIG_VARIABLE: str = 'HARNESS_TAPEOUT_CONFIG'
CONFIG_SCHEMA: int = 1
# Raised when this file changes what an entry holds or how it is built, in a
# way the source trees do not show.
RECIPE: int = 3
FEATURES: str = 'all'
TARGETS: tuple[str, ...] = ('linux-x64', 'linux-arm64', 'macos-arm64', 'windows-x64', 'windows-arm64')
PARTS: tuple[str, ...] = ('sdk', 'tools', 'runtime')
# The oldest system a target's programs start on; Linux's is its sysroot's.
MINIMUM_SYSTEM: dict[str, str] = {'macos': '14.0', 'windows': '10.0', 'linux': 'sysroot'}
# The toolchain file every host builds a target with (GUI.Forms tools/sdk_cross.py).
ROUTES: dict[str, str] = {'macos': 'stxlib/cmake/macos-from-linux.cmake', 'windows': 'gui_forms/cmake/llvm-windows-msvc.cmake',
                          'linux': 'gui_forms/cmake/llvm-linux.cmake'}
ANY_BUILDER: str = 'any'
SOURCES: tuple[str, ...] = ('gui_forms', 'stx', 'stxlib', 'template_harness')
FULL_COMMIT: re.Pattern[str] = re.compile(r'[0-9a-f]{40}')
SDK_NAME: str = 'gui-forms-sdk'
RUNTIME_NAME: str = 'runtime'
TOOLCHAIN_NAME: str = 'toolchain'
GENERATED_NAME: str = 'generated.json'
# In a part's folder: the build-time tools an SDK's build runs, at one path for every commit.
HOST_TOOLS_NAME: str = 'host-tools'
GIB: int = 1 << 30
# Settings of the calling shell that would reach a build, and so its bytes.
BUILD_VARIABLES: re.Pattern[str] = re.compile(
    r'(GUI_FORMS|STXMAC|HARNESS|CMAKE|CCACHE|STXLIB)_.*|CC|CXX|OBJC|OBJCXX|CFLAGS|CXXFLAGS|OBJCFLAGS|OBJCXXFLAGS|'
    r'CPPFLAGS|LDFLAGS|CPATH|C_INCLUDE_PATH|CPLUS_INCLUDE_PATH|LIBRARY_PATH|SDKROOT|LLVM_BIN|LLVM_SRC|'
    r'MACOSX_DEPLOYMENT_TARGET|PKG_CONFIG_.*|GIT_(DIR|WORK_TREE|INDEX_FILE|CONFIG_.*)')
# The locale reaches compiler messages and what some tools write; a build's is fixed (build_environment).
LOCALE_VARIABLES: re.Pattern[str] = re.compile('LANG|LANGUAGE|LC_.*')
KEPT_VARIABLES: tuple[str, ...] = ('HARNESS_TOOLCHAIN_CACHE', 'HARNESS_MACOS_SDK')
# STXlib's files that compile and link a macOS application without Apple's SDK: its toolchain file, the link by
# name, and of the generated declarations what those two read.
MACOS_FILES: tuple[tuple[str, str], ...] = (('.', 'LICENSE*'), ('cmake', 'macos-from-linux*.cmake'),
                                            ('tools/macos_api', 'link_by_name.py'),
                                            ('src/hosted/macos/api', 'install_names.json'),
                                            ('src/hosted/macos/api', 'facts.json'),
                                            ('src/hosted/macos/api', 'GENERATION.json'))
MACOS_FOLDERS: tuple[str, ...] = ('src/hosted/macos/api/include', 'src/hosted/macos/api/frameworks')
# The systems whose C++ runtime is a part of its own, and the only files its build is given: its checkouts are
# sparse and hold nothing else, so an input missing here fails that build instead of missing from the key. LLVM's
# source is pinned in own_runtime.py.
RUNTIME_SOURCES: dict[str, dict[str, tuple[str, ...]]] = {
    'macos': {'gui_forms': ('tools/cross_runtime.py', 'tools/own_runtime.py'),
              'stxlib': ('cmake/macos-from-linux.cmake', 'cmake/macos-from-linux-rules.cmake', 'src/hosted/macos/api',
                         'tools/macos_runtimes')},
    'windows': {'gui_forms': ('cmake/llvm-windows-msvc-own.cmake', 'cmake/llvm-windows-msvc-rules.cmake',
                              'cmake/llvm-windows-msvc.cmake', 'tools/cross_runtime.py', 'tools/own_runtime.py'),
                'stxlib': ('include', 'src', 'tools/windows_libcxx')}}
# The key's fields that a part's folder follows by git checkout; every other field names the folder.
FOLLOWED_BY_GIT: tuple[str, ...] = ('tree', 'sources')
# What a build compiled: Ninja's outputs of a compile.
COMPILED_SUFFIXES: tuple[str, ...] = ('.o', '.obj', '.pch', '.gch')
# Folders of CMake's configure probes, whose Ninja logs are not the build's.
PROBE_FOLDERS: frozenset[str] = frozenset({'CMakeScratch', 'CMakeTmp'})
CONFIGURED_SUFFIXES: tuple[str, ...] = ('.cmake', '.pc', '.json', '.toml')


class TapeoutError(Exception):
    """A command that cannot proceed; the message says why."""


# --- configuration -----------------------------------------------------------------------

@dataclass(frozen=True)
class TargetConfig:
    """One target's settings on this host."""
    builder: str
    sysroot: Path | None
    runtime: Path | None


@dataclass(frozen=True)
class Config:
    host: str
    store: str
    cache: Path
    limit_bytes: int
    sources: dict[str, Path]
    llvm: Path | None
    llvm_source: Path | None
    native_runtime: Path | None
    targets: dict[str, TargetConfig]


def config_path() -> Path:
    named: str = os.environ.get(CONFIG_VARIABLE, '')
    result: Path = Path(named) if named else Path.home() / '.config/template_harness/tapeout.toml'
    return result


def table_path(table: dict[str, Any], name: str) -> Path | None:
    value: str = str(table.get(name, ''))
    result: Path | None = Path(value).expanduser() if value else None
    return result


def load_config(path: Path) -> Config:
    """The host's configuration; TapeoutError names what is missing from it."""
    if not path.is_file():
        raise TapeoutError(f'no tapeout configuration at {path}: copy docs/tapeout.example.toml there (or name one in '
                           f'{CONFIG_VARIABLE}) and fill it in')
    try:
        data: dict[str, Any] = tomllib.loads(path.read_text(encoding='utf-8'))
        if data.get('schema') != CONFIG_SCHEMA:
            raise TapeoutError(f'{path}: schema is {CONFIG_SCHEMA}')
        targets: dict[str, TargetConfig] = {}
        name: str
        table: dict[str, Any]
        for name, table in data.get('targets', {}).items():
            if name not in TARGETS:
                raise TapeoutError(f'{path}: unknown target {name}; the targets are ' + ', '.join(TARGETS))
            targets[name] = TargetConfig(str(table.get('builder', '')), table_path(table, 'sysroot'),
                                         table_path(table, 'runtime'))
        sources: dict[str, Path] = {}
        for name in SOURCES:
            source: Path | None = table_path(data.get('sources', {}), name)
            if source is not None:
                sources[name] = source
        cache: dict[str, Any] = data['cache']
        toolchain: dict[str, Any] = data.get('toolchain', {})
        cache_root: Path | None = table_path(cache, 'path')
        if cache_root is None:
            raise TapeoutError(f'{path}: [cache] path is empty')
        result: Config = Config(checked_host(str(data['host'])), str(data['store']['location']), cache_root,
                                int(float(cache.get('limit_gib', 20)) * GIB), sources, table_path(toolchain, 'llvm'),
                                table_path(toolchain, 'llvm_source'), table_path(toolchain, 'native_runtime'), targets)
    except KeyError as error:
        raise TapeoutError(f'{path}: {error.args[0]} is missing') from error
    except (tomllib.TOMLDecodeError, StoreError, ValueError) as error:
        raise TapeoutError(f'{path}: {error}') from error
    return result


def host_label() -> str:
    """This machine's own platform, as the targets are named."""
    systems: dict[str, str] = {'Darwin': 'macos', 'Linux': 'linux', 'Windows': 'windows'}
    system: str = systems.get(host_platform.system(), host_platform.system().lower())
    architecture: str = 'arm64' if host_platform.machine().lower() in ('arm64', 'aarch64') else 'x64'
    result: str = system + '-' + architecture
    return result


def system_of(target: str) -> str:
    result: str = target.partition('-')[0]
    return result


# --- pins and sources ----------------------------------------------------------------------

@dataclass(frozen=True)
class Pin:
    repository: str
    commit: str
    tree: str


Pins = dict[str, Pin]


def git(checkout: Path, *arguments: str) -> str:
    completed: subprocess.CompletedProcess[str] = subprocess.run(['git', '-C', str(checkout), *arguments],
                                                                 capture_output=True, text=True, check=False)
    if completed.returncode != 0:
        raise TapeoutError(f'git {" ".join(arguments)} in {checkout} failed: {completed.stderr.strip()}')
    result: str = completed.stdout.strip()
    return result


def clone_of(config: Config, name: str) -> Path:
    clone: Path | None = config.sources.get(name)
    if clone is None:
        raise TapeoutError(f'the tapeout configuration names no clone of {name} under [sources]')
    return clone


def pinned(config: Config, name: str, repository: str, commit: str) -> Pin:
    """Commit of name with its tree, from the configured clone; the error says which clone to fetch."""
    clone: Path = clone_of(config, name)
    if FULL_COMMIT.fullmatch(commit) is None:
        raise TapeoutError(f'the pin of {name} is {commit!r}, not a full commit')
    present: subprocess.CompletedProcess[str] = subprocess.run(
        ['git', '-C', str(clone), 'rev-parse', '--verify', '--quiet', commit + '^{tree}'], capture_output=True,
        text=True, check=False)
    if present.returncode != 0:
        raise TapeoutError(f'{clone} has no commit {commit}, which the pins name for {name}: fetch it there')
    return Pin(repository, commit, present.stdout.strip())


def lock_at(clone: Path, commit: str, name: str, table: str) -> dict[str, str]:
    """The table of a lock file at a commit."""
    lock: dict[str, str] = tomllib.loads(git(clone, 'show', f'{commit}:{name}'))[table]
    return lock


def pins_of(config: Config, gui_forms_commit: str = '') -> Pins:
    """Every source of a tapeout, followed from GUI.Forms' commit (default: the configured clone's HEAD)."""
    clone: Path = clone_of(config, 'gui_forms')
    commit: str = gui_forms_commit if gui_forms_commit else git(clone, 'rev-parse', 'HEAD')
    result: Pins = {'gui_forms': pinned(config, 'gui_forms', '', commit)}
    stx: dict[str, str] = lock_at(clone, commit, 'stx.lock', 'stx')
    result['stx'] = pinned(config, 'stx', stx['repository'], stx['commit'])
    stxlib: dict[str, str] = lock_at(clone_of(config, 'stx'), stx['commit'], 'stxlib.lock', 'stxlib')
    result['stxlib'] = pinned(config, 'stxlib', stxlib['repository'], stxlib['commit'])
    harness: dict[str, str] = lock_at(clone, commit, 'harness.lock', 'harness')
    result['template_harness'] = pinned(config, 'template_harness', harness['repository'], harness['commit'])
    return result


def app_pin(root: Path) -> str:
    """The GUI.Forms commit an application pins, from whichever pin file it keeps, or '' for one that keeps none."""
    toml: Path = root / 'gui_forms.lock'
    if toml.is_file():
        return str(tomllib.loads(toml.read_text(encoding='utf-8'))['commit'])
    name: str
    field: str
    for name, field in (('third_party/gui-forms.lock.json', 'commit'), ('ci/dependencies.json', 'revision')):
        path: Path = root / name
        if path.is_file():
            return str(json.loads(path.read_text(encoding='utf-8'))[field])
    return ''


# --- the key -------------------------------------------------------------------------------

def compiler_identity(llvm: Path | None) -> dict[str, str]:
    """The compiler package's release and patch set, from the toolchain.json it carries."""
    if llvm is None:
        raise TapeoutError('the tapeout configuration names no compiler: [toolchain] llvm')
    path: Path = llvm / 'toolchain.json'
    if not path.is_file():
        raise TapeoutError(f'{llvm} has no toolchain.json, so its patch set is unknown: a tapeout is built with one of '
                           "the project's own compiler packages, which carry it")
    record: dict[str, Any] = json.loads(path.read_text(encoding='utf-8'))
    result: dict[str, str] = {}
    name: str
    for name in ('release', 'patchset'):
        value: Any = record.get(name)
        if type(value) is not str or not value:
            raise TapeoutError(f'{path} names no {name}')
        result[name] = value
    return result


def folder_digest(folder: Path, parts: tuple[str, ...]) -> str:
    """One SHA-256 over the names, links and bytes of every file in the named parts of folder."""
    digest: Any = hashlib.sha256()
    part: str
    for part in parts:
        if not (folder / part).is_dir():
            raise TapeoutError(f'{folder} has no {part}/')
        path: Path
        for path in sorted((folder / part).rglob('*')):
            name: str = path.relative_to(folder).as_posix()
            if path.is_symlink():
                digest.update(f'{name} -> {os.readlink(path)}\n'.encode())
            elif path.is_file():
                digest.update(f'{name} {file_sha256(path)}\n'.encode())
    result: str = digest.hexdigest()
    return result


def linux_inputs(config: Config, target: str) -> dict[str, str]:
    """What a Linux target is built against: the sysroot's package list and the runtime's files."""
    settings: TargetConfig = config.targets.get(target, TargetConfig('', None, None))
    if settings.sysroot is None or settings.runtime is None:
        raise TapeoutError(f'the tapeout configuration needs [targets.{target}] sysroot and runtime: they decide the '
                           "entry's bytes, so its key names them")
    manifest: Path = settings.sysroot / 'sysroot.json'
    if not manifest.is_file():
        raise TapeoutError(f'{settings.sysroot} has no sysroot.json (harness/linux_sysroot.py writes one)')
    return {'sysroot': file_sha256(manifest), 'runtime': folder_digest(settings.runtime, ('include', 'lib'))}


@dataclass(frozen=True)
class Spec:
    """One entry: its part and target, the sources, and the fields its key is made of."""
    part: str
    target: str
    pins: Pins
    fields: dict[str, Any]

    @property
    def key(self) -> str:
        text: str = json.dumps(self.fields, sort_keys=True, separators=(',', ':'))
        result: str = hashlib.sha256(text.encode('utf-8')).hexdigest()
        return result

    @property
    def name(self) -> str:
        return f'{self.kind}-{self.key[:24]}'

    @property
    def kind(self) -> str:
        return f'{self.part}-{self.target}'

    @property
    def folder(self) -> str:
        """The name of the folder this host builds the entry in: its part and target, and every field of its key but
        the sources, which a checkout follows. A new compiler, option or sysroot gets a folder of its own."""
        settled: dict[str, Any] = {name: value for name, value in self.fields.items() if name not in FOLLOWED_BY_GIT}
        text: str = json.dumps(settled, sort_keys=True, separators=(',', ':'))
        return f'{self.kind}-{hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]}'

    @property
    def apple_sdk(self) -> bool:
        """Whether the entry is built against Apple's SDK: a Mac's own tools are, and no SDK is."""
        return self.part == 'tools' and system_of(self.target) == 'macos'


def runtime_sources(config: Config, system: str, pins: Pins) -> dict[str, dict[str, str]]:
    """The git object of each file and folder a system's runtime is built from."""
    result: dict[str, dict[str, str]] = {}
    name: str
    paths: tuple[str, ...]
    for name, paths in RUNTIME_SOURCES[system].items():
        objects: dict[str, str] = {}
        line: str
        for line in git(clone_of(config, name), 'ls-tree', pins[name].commit, '--', *paths).splitlines():
            described: str
            path: str
            described, _, path = line.partition('\t')
            objects[path] = described.split(' ')[2]
        missing: list[str] = [path for path in paths if path not in objects]
        if missing:
            raise TapeoutError(f'{name} {pins[name].commit[:12]} has no {", ".join(missing)}, which the C++ runtime '
                               f'for {system} is built from: move the pin to a commit that has it')
        result[name] = objects
    return result


def spec_of(config: Config, part: str, target: str, pins: Pins) -> Spec:
    system: str = system_of(target)
    fields: dict[str, Any] = {
        'recipe': RECIPE, 'part': part, 'target': target, 'minimum_system': MINIMUM_SYSTEM[system],
        'compiler': compiler_identity(config.llvm)}
    if part == 'runtime':
        if system not in RUNTIME_SOURCES:
            raise TapeoutError(f'the C++ runtime for {target} is not a part of its own: the configuration names it')
        fields['sources'] = runtime_sources(config, system, pins)
        return Spec(part, target, pins, fields)
    # GUI.Forms' tree, as GitHub's CI names a build (ci_reuse.py identity, `tree`): its stx.lock and harness.lock
    # pin stx and template_harness, and stx's stxlib.lock pins STXlib, so the one tree decides all four sources.
    fields['tree'] = pins['gui_forms'].tree
    if part == 'sdk':
        fields['features'] = FEATURES
        fields['toolchain_file'] = ROUTES[system]
        if system == 'macos':
            fields['macos_files'] = [f'{folder}/{pattern}' for folder, pattern in MACOS_FILES] + [*MACOS_FOLDERS]
    if system == 'linux':
        fields['inputs'] = linux_inputs(config, target)
    return Spec(part, target, pins, fields)


# --- building ---------------------------------------------------------------------------------

def say(text: str) -> None:
    """Progress goes to standard error: standard output carries what a caller reads."""
    print('tapeout: ' + text, file=sys.stderr, flush=True)


@dataclass(frozen=True)
class Job:
    """How one entry is built: the finished parts it needs."""
    jobs: int
    tools: Path | None = None
    runtime: Path | None = None


@contextmanager
def workplace(config: Config, spec: Spec) -> Iterator[Path]:
    """The one folder this host builds spec's part and target in, held for one build. It is kept between builds: its
    path is the same for every commit, so the commands are, and Ninja finds what it built before."""
    work: Path = config.cache / 'work' / spec.folder
    stream: BinaryIO
    with held(work.with_name(work.name + '.lock'),
              lambda: say(f'another build in {work.name} is running on this host; waiting for it')) as stream:
        # The build inherits it (build_entry), so its folder stays held when only this process is stopped.
        os.set_inheritable(stream.fileno(), True)
        yield work


def sync_by_content(source: Path, destination: Path) -> None:
    """Make destination hold exactly source's files and links. A file whose bytes differ is written anew, so its time
    is now and Ninja rebuilds what reads it; an equal file keeps its time, so nothing that reads it is rebuilt.
    Neither an entry's times, which are its builder's, nor its path, which names its key, reach a build."""
    destination.mkdir(parents=True, exist_ok=True)
    wanted: set[str] = set()
    folder: str
    names: list[str]
    files: list[str]
    if not source.is_dir():
        raise TapeoutError(f'{source} is gone; nothing is copied from it')
    # A folder that cannot be read (or vanished meanwhile) fails the copy: a partial walk never deletes from the copy.
    for folder, names, files in os.walk(source, onerror=walk_error):
        here: Path = Path(folder)
        relative: Path = here.relative_to(source)
        name: str
        for name in sorted(names + files):
            path: Path = here / name
            target: Path = destination / relative / name
            wanted.add((relative / name).as_posix())
            if path.is_symlink():
                link: str = os.readlink(path)
                if not (target.is_symlink() and os.readlink(target) == link):
                    remove_tree(target)
                    target.symlink_to(link)
            elif path.is_dir():
                if target.is_symlink() or (target.exists() and not target.is_dir()):
                    remove_tree(target)
                target.mkdir(exist_ok=True)
            elif target.is_symlink() or not target.is_file() or not filecmp.cmp(path, target, shallow=False):
                remove_tree(target)
                shutil.copyfile(path, target)
                shutil.copymode(path, target)
            elif (target.stat().st_mode & 0o777) != (path.stat().st_mode & 0o777):
                shutil.copymode(path, target)
        # os.walk does not enter a linked folder; the link itself was copied above.
        names[:] = [name for name in names if not (here / name).is_symlink()]
    for folder, names, files in os.walk(destination, topdown=False, onerror=walk_error):
        for name in names + files:
            path = Path(folder) / name
            if path.relative_to(destination).as_posix() not in wanted:
                remove_tree(path)


def walk_error(error: OSError) -> None:
    raise TapeoutError(f'{error.filename} could not be read: {error.strerror}') from error


def forget_configuration(tree: Path) -> None:
    """What CMake keeps from a kept tree's last configure that a fresh tree would not have: the cache, whose values
    outlive a changed default or an option no longer given, and the compiler and system it detected. Its objects and
    Ninja's log stay, so the same commands rebuild nothing. (cmake --fresh removes all of CMakeFiles/, objects too.)"""
    (tree / 'CMakeCache.txt').unlink(missing_ok=True)
    detected: Path
    for detected in sorted(tree.glob('CMakeFiles/*/CMakeSystem.cmake')):
        remove_tree(detected.parent)


def drop_dead_outputs(tree: Path) -> None:
    """Delete what Ninja built in a kept tree and its new graph no longer makes (a generated file, a renamed source's
    object, a resource copied into a bundle): run after every configure, before the build."""
    program: str = 'ninja'
    line: str
    for line in (tree / 'CMakeCache.txt').read_text(encoding='utf-8', errors='replace').splitlines():
        if line.startswith('CMAKE_MAKE_PROGRAM:'):
            program = line.partition('=')[2]
    subprocess.run([program, '-C', str(tree), '-t', 'cleandead'], check=True, capture_output=True, text=True)


def make_mirror(clone: Path, commit: str, mirror: Path) -> None:
    """A bare repository whose one branch is commit, over the clone's objects: what a build's fetch of the
    published repository is redirected to, so an unpublished commit builds and nothing is downloaded. Made again
    over an existing one, it only moves the branch."""
    subprocess.run(['git', 'init', '--quiet', '--bare', str(mirror)], check=True)
    common: str = git(clone, 'rev-parse', '--path-format=absolute', '--git-common-dir')
    (mirror / 'objects/info').mkdir(parents=True, exist_ok=True)
    (mirror / 'objects/info/alternates').write_text((Path(common) / 'objects').as_posix() + '\n', encoding='utf-8')
    git(mirror, 'update-ref', 'refs/heads/tapeout', commit)
    git(mirror, 'symbolic-ref', 'HEAD', 'refs/heads/tapeout')


def check_out(mirror: Path, checkout: Path, commit: str, paths: tuple[str, ...] = ()) -> None:
    """Move a checkout of the mirror to commit, or make it. Git writes only the files that differ, removes those the
    commit lacks, and leaves the rest with their times, so a build in the folder rebuilds only what changed. With
    paths the checkout is sparse and holds those alone."""
    if not (checkout / '.git').exists():
        remove_tree(checkout)
        completed: subprocess.CompletedProcess[str] = subprocess.run(
            ['git', 'clone', '--quiet', '--shared', '--no-checkout', str(mirror), str(checkout)], capture_output=True,
            text=True, check=False)
        if completed.returncode != 0:
            raise TapeoutError(f'checking out {checkout.name}: {completed.stderr.strip()}')
    if paths:
        # Set at every checkout: a folder keeps its checkout when the list changes, and git then adds what is newly
        # listed and removes what is no longer.
        git(checkout, 'sparse-checkout', 'set', '--no-cone', *('/' + path for path in paths))
    # A file whose time changed and whose bytes did not is taken as it is, so the checkout leaves it and its time.
    git(checkout, 'update-index', '-q', '--refresh')
    git(checkout, '-c', 'core.autocrlf=false', 'checkout', '--quiet', '--force', '--detach', commit)
    # What a build wrote into a checkout and git does not ignore is not the commit's.
    git(checkout, 'clean', '-ffdq')


def place_sources(config: Config, spec: Spec, work: Path) -> None:
    """work/mirrors/<name>.git for every source, and checkouts at the pins of what a build runs from, side by side.
    A runtime's checkouts hold what its key names and nothing else."""
    sparse: dict[str, tuple[str, ...]] = RUNTIME_SOURCES[system_of(spec.target)] if spec.part == 'runtime' else {}
    names: tuple[str, ...] = tuple(sparse) if sparse else SOURCES
    name: str
    for name in names:
        make_mirror(clone_of(config, name), spec.pins[name].commit, work / 'mirrors' / (name + '.git'))
    for name in tuple(sparse) if sparse else ('gui_forms', 'template_harness', 'stxlib'):
        check_out(work / 'mirrors' / (name + '.git'), work / name, spec.pins[name].commit, sparse.get(name, ()))


def build_environment(config: Config, pins: Pins, work: Path) -> dict[str, str]:
    """The environment of an entry's build: the caller's without what would reach the bytes, and git's fetches
    of the sources redirected to work/mirrors, with every other protocol refused."""
    result: dict[str, str] = {name: value for name, value in os.environ.items()
                              if name in KEPT_VARIABLES or (BUILD_VARIABLES.fullmatch(name) is None
                                                            and LOCALE_VARIABLES.fullmatch(name) is None)}
    settings: list[tuple[str, str]] = [('core.autocrlf', 'false')]
    name: str
    for name in ('stx', 'stxlib'):
        settings.append((f'url.{(work / "mirrors" / name).as_posix()}.insteadOf',
                         'https://github.com/' + pins[name].repository))
    index: int
    for index in range(len(settings)):
        result[f'GIT_CONFIG_KEY_{index}'], result[f'GIT_CONFIG_VALUE_{index}'] = settings[index]
    result.update({'GIT_CONFIG_COUNT': str(len(settings)), 'GIT_ALLOW_PROTOCOL': 'file', 'LC_ALL': 'C',
                   'PYTHONUTF8': '1', 'PYTHONDONTWRITEBYTECODE': '1',
                   'GUI_FORMS_LOCAL_STX': str(work / 'mirrors/stx.git')})
    if config.llvm_source is not None:
        result['GUI_FORMS_LLVM_SOURCE_ARCHIVE'] = str(config.llvm_source)
    return result


def refuse_host(spec: Spec) -> None:
    """Raise with the reason this host cannot build the entry."""
    if system_of(host_label()) == 'windows':
        raise TapeoutError(f'{spec.name} is not in the store, and a Windows host only inherits: tapeouts are built on '
                           'Linux or macOS, where every target has its cross toolchain')
    if spec.part == 'tools' and spec.target != host_label():
        raise TapeoutError(f'the tools for {spec.target} are built on such a host, and this is {host_label()}')


def check_build_inputs(config: Config, spec: Spec) -> None:
    refuse_host(spec)
    if spec.part == 'runtime':
        if config.llvm_source is None or not config.llvm_source.is_file():
            raise TapeoutError(f"building {spec.target} compiles its C++ runtime from LLVM's source: name the "
                               "release's llvm-project-<release>.src.tar.xz in [toolchain] llvm_source (nothing is "
                               'downloaded)')
    clone: Path = clone_of(config, 'gui_forms')
    commit: str = spec.pins['gui_forms'].commit
    if not git(clone, 'ls-tree', '--name-only', commit, 'tools/cross_runtime.py'):
        raise TapeoutError(f'GUI.Forms {commit[:12]} has no tools/cross_runtime.py, so its tools/build_sdk.py cannot '
                           'build a tapeout: move the pin to a commit that has it')


def build_command(config: Config, spec: Spec, work: Path, prefix: Path, job: Job) -> list[str]:
    if spec.part == 'runtime':
        return [sys.executable, '-B', str(work / 'gui_forms/tools/cross_runtime.py'), '--target', spec.target,
                '--llvm-bin', str(config.llvm / 'bin'), '--stxlib', str(work / 'stxlib'), '--prefix', str(prefix),
                '--work', str(work / 'build'), '--jobs', str(job.jobs)]
    settings: TargetConfig = config.targets.get(spec.target, TargetConfig('', None, None))
    command: list[str] = [sys.executable, '-B', str(work / 'gui_forms/tools/build_sdk.py'), '--part', spec.part,
                          '--target', spec.target, '--prefix', str(prefix), '--work', str(work / 'build'), '--jobs',
                          str(job.jobs), '--llvm-bin', str(config.llvm / 'bin'), '--stxlib', str(work / 'stxlib')]
    if spec.part == 'sdk':
        command += ['--cross', '--features', FEATURES, '--revision', spec.pins['gui_forms'].commit, '--host-tools',
                    str(work / HOST_TOOLS_NAME)]
        if job.runtime is not None:
            command += ['--target-runtime', str(work / 'build' / RUNTIME_NAME)]
    if system_of(spec.target) == 'linux':
        command += ['--sysroot', str(settings.sysroot), '--runtime', str(settings.runtime)]
    elif spec.part == 'tools' and config.native_runtime is not None:
        command += ['--runtime', str(config.native_runtime)]
    return command


def copy_files(source: Path, destination: Path, patterns: tuple[str, ...]) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    pattern: str
    for pattern in patterns:
        found: list[Path] = sorted(source.glob(pattern))
        if not found:
            raise TapeoutError(f'{source} has no {pattern}')
        path: Path
        for path in found:
            shutil.copy2(path, destination / path.name)


def assemble_sdk(config: Config, spec: Spec, work: Path, content: Path) -> None:
    """Put beside the installed SDK what an application's compile and link need: the runtime and the
    toolchain files, laid out as the checkouts they come from."""
    system: str = system_of(spec.target)
    runtime: Path = content / RUNTIME_NAME
    built: Path = work / 'build' / RUNTIME_NAME
    if system == 'linux':
        shutil.copytree(config.targets[spec.target].runtime, runtime, symlinks=True)
    elif system == 'macos':
        shutil.copytree(built, runtime, symlinks=True)
    else:
        shutil.copytree(built, runtime, symlinks=True)
        name: str
        for name in ('stxlib/src/hosted/windows/crt/include', 'stxlib/src/hosted/windows/api/include'):
            shutil.copytree(work / name, runtime / name, symlinks=True)
        copy_files(work / 'stxlib', runtime / 'stxlib', ('LICENSE*',))
    toolchain: Path = content / TOOLCHAIN_NAME
    copy_files(work / 'gui_forms/cmake', toolchain / 'gui_forms/cmake', ('llvm*.cmake',))
    if system == 'macos':
        folder: str
        pattern: str
        for folder, pattern in MACOS_FILES:
            copy_files(work / 'stxlib' / folder, toolchain / 'stxlib' / folder, (pattern,))
        for folder in MACOS_FOLDERS:
            shutil.copytree(work / 'stxlib' / folder, toolchain / 'stxlib' / folder, symlinks=True)
    harness: Path = work / 'template_harness/harness'
    copy_files(harness / 'cmake', toolchain / 'template_harness/harness/cmake', ('*.cmake',))
    copy_files(harness, toolchain / 'template_harness/harness', ('pinned_lld.py', 'toolchain.lock'))
    shutil.copy2(work / 'build' / GENERATED_NAME, content / GENERATED_NAME)


def machine_paths(content: Path, folders: list[Path]) -> list[str]:
    """Files a consumer's configure reads that name a folder of the building machine."""
    needles: list[str] = sorted({name for folder in folders for name in (str(folder), folder.as_posix())})
    result: list[str] = []
    path: Path
    for path in sorted(content.rglob('*')):
        if path.suffix not in CONFIGURED_SUFFIXES or not path.is_file():
            continue
        text: str = path.read_text(encoding='utf-8', errors='replace')
        needle: str
        for needle in needles:
            if needle in text:
                result.append(f'{path.relative_to(content).as_posix()} names {needle}')
                break
    return result


def ninja_outputs(tree: Path) -> dict[str, str]:
    """What the Ninja logs under tree say of each output they built last: its time and its command's hash, by the
    output's path. CMake's configure probes are left out."""
    result: dict[str, str] = {}
    log: Path
    for log in sorted(tree.rglob('.ninja_log')) if tree.is_dir() else []:
        if PROBE_FOLDERS & set(log.relative_to(tree).parts):
            continue
        line: str
        for line in log.read_text(encoding='utf-8', errors='replace').splitlines():
            parts: list[str] = line.split('\t')
            if len(parts) >= 5:
                # A later line of an output is a later build of it.
                result[(log.parent / parts[3]).as_posix()] = parts[2] + ' ' + parts[4]
    return result


def compiled_since(before: dict[str, str], after: dict[str, str]) -> int:
    """How many files a build compiled: its compile outputs that Ninja's logs record anew."""
    result: int = sum(1 for output, mark in after.items()
                      if output.endswith(COMPILED_SUFFIXES) and before.get(output) != mark)
    return result


def build_entry(config: Config, spec: Spec, work: Path, job: Job) -> Path:
    """Build spec in its folder, work, which keeps what earlier builds made; the finished entry directory, with its
    record. Only the install is made afresh: an entry holds what this build installs and nothing an earlier one
    left. The caller checked its inputs (check_build_inputs)."""
    work.mkdir(parents=True, exist_ok=True)
    # Resolved, so a mapped path is the one the compiler sees.
    work = work.resolve()
    started: float = time.time()
    place_sources(config, spec, work)
    if job.tools is not None:
        sync_by_content(job.tools, work / HOST_TOOLS_NAME)
    if job.runtime is not None:
        # At a fixed path: the runtime's headers are named in every compile command.
        sync_by_content(job.runtime, work / 'build' / RUNTIME_NAME)
    entry: Path = work / 'entry'
    remove_tree(entry)
    content: Path = entry / CONTENT_NAME
    prefix: Path = content / SDK_NAME if spec.part == 'sdk' else content
    prefix.mkdir(parents=True)
    log: Path = work / 'build.log'
    say(f'building {spec.name} in {work}; log {log}')
    before: dict[str, str] = ninja_outputs(work / 'build')
    with log.open('w', encoding='utf-8') as output:
        completed: subprocess.CompletedProcess[str] = subprocess.run(
            build_command(config, spec, work, prefix, job), cwd=work, env=build_environment(config, spec.pins, work),
            stdout=output, stderr=subprocess.STDOUT, text=True, check=False, close_fds=False)
    if completed.returncode != 0:
        tail: list[str] = log.read_text(encoding='utf-8', errors='replace').splitlines()[-40:]
        raise TapeoutError(f'{spec.name} did not build (exit status {completed.returncode}); the end of {log}:\n'
                           + '\n'.join(tail))
    compiled: int = compiled_since(before, ninja_outputs(work / 'build'))
    if spec.part == 'sdk':
        assemble_sdk(config, spec, work, content)
    if spec.part != 'tools':
        folders: list[Path] = [work, config.cache, config.llvm]
        settings: TargetConfig = config.targets.get(spec.target, TargetConfig('', None, None))
        folders.extend(folder for folder in (settings.sysroot, settings.runtime) if folder is not None)
        named: list[str] = machine_paths(content, folders)
        if named:
            raise TapeoutError(f'{spec.name} is tied to this machine, so no other host could use it: '
                               + '; '.join(named[:10]))
    record: dict[str, Any] = write_record(entry, {
        'name': spec.name, 'key': spec.key, 'part': spec.part, 'target': spec.target, 'made_of': spec.fields,
        'apple_sdk': spec.apple_sdk, 'source': {name: spec.pins[name].commit for name in SOURCES},
        'built_by': config.host, 'started': started, 'finished': time.time(), 'compiled': compiled})
    say(f'{spec.name}: {compiles_text(record)}')
    return entry


def compiles_text(record: dict[str, Any]) -> str:
    """How long an entry's build took and how many files it compiled, from its record."""
    seconds: int = round(float(record.get('finished') or 0) - float(record.get('started') or 0))
    result: str = f'{seconds} s, {record.get("compiled")} files compiled'
    return result


# --- ensure ---------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Options:
    """How a command builds: with how many jobs, and whether it may build at all."""
    jobs: int
    may_build: bool = True


Builder = Callable[[Config, Spec, Path, Job], Path]


def copies_of(config: Config) -> Copies:
    return Copies(config.cache)


def cached(config: Config, name: str) -> Path | None:
    """This host's copy, every byte checked; a damaged one is removed and None returned."""
    copies: Copies = copies_of(config)
    entry: Path = copies.entry(name)
    if not entry.exists():
        return None
    problems: list[str] = problems_of(entry, name)
    if problems:
        say(f"this host's copy of {name} is damaged ({'; '.join(problems[:3])}); it is removed")
        copies.remove(name)
        return None
    # The record's time is when the entry was last used; prune reads it.
    os.utime(entry / RECORD_NAME)
    return entry / CONTENT_NAME


def refuse_to_build(config: Config, spec: Spec, options: Options) -> None:
    """Raise unless this host is the one to build spec."""
    if not options.may_build:
        raise TapeoutError(f'there is no {spec.name} ({spec.part} for {spec.target}, GUI.Forms '
                           f'{spec.pins["gui_forms"].commit[:12]}): run tapeout.py ensure --part {spec.part} --target '
                           f'{spec.target} first')
    if spec.part == 'tools':
        return
    settings: TargetConfig | None = config.targets.get(spec.target)
    builder: str = settings.builder if settings is not None else ''
    if builder not in (config.host, ANY_BUILDER):
        raise TapeoutError(f'{spec.name} is not in the store, and this host does not build {spec.target}: '
                           + (f'{builder} does; run tapeout.py ensure --part {spec.part} --target {spec.target} there'
                              if builder else f'[targets.{spec.target}] names no builder'))


def job_of(config: Config, spec: Spec, options: Options, build: Builder) -> Job:
    """The parts spec's build needs, each made first when it is missing."""
    if spec.part != 'sdk':
        return Job(options.jobs)
    tools: Path = ensure(config, spec_of(config, 'tools', host_label(), spec.pins), options, build)
    runtime: Path | None = None
    if system_of(spec.target) in RUNTIME_SOURCES:
        runtime = ensure(config, spec_of(config, 'runtime', spec.target, spec.pins), options, build)
    return Job(options.jobs, tools, runtime)


def ensure(config: Config, spec: Spec, options: Options, build: Builder = build_entry) -> Path:
    """The entry's files on this host: its own copy, the store's, or, on the target's builder, one built here and
    published. Builds on one host wait for each other at the folder's lock."""
    found: Path | None = cached(config, spec.name)
    if found is not None:
        return found
    store: Store = Store(config.store)
    if not spec.apple_sdk and store.present([spec.name]):
        say(f'fetching {spec.name}')
        copies_of(config).place(spec.name, lambda destination: store.fetch(spec.name, destination))
        return copies_of(config).entry(spec.name) / CONTENT_NAME
    refuse_to_build(config, spec, options)
    check_build_inputs(config, spec)
    job: Job = job_of(config, spec, options, build)
    with workplace(config, spec) as work:
        # Another build on this host may have made it while this one waited.
        found = cached(config, spec.name)
        if found is not None:
            return found
        entry: Path = build(config, spec, work, job)
        placed: Path = copies_of(config).place(spec.name, lambda destination: os.replace(entry, destination))
    if not spec.apple_sdk:
        try:
            store.publish(spec.name, placed)
        except StoreError as error:
            raise TapeoutError(f'{spec.name} is built and kept on this host, and could not be published ({error}): '
                               f'run tapeout.py publish --part {spec.part} --target {spec.target}') from error
    return placed / CONTENT_NAME


def publish(config: Config, spec: Spec) -> str:
    """Send this host's copy of spec to the store; what the store answered."""
    if spec.apple_sdk:
        raise TapeoutError(f"{spec.name} was built against Apple's SDK: it stays on this Mac")
    if cached(config, spec.name) is None:
        raise TapeoutError(f'this host has no {spec.name}')
    answer: str = Store(config.store).publish(spec.name, copies_of(config).entry(spec.name))
    return 'already in the store' if answer == 'present' else answer


# --- compare ------------------------------------------------------------------------------------------

def generated_of(entry: Path) -> dict[str, str]:
    """The hashes of what an entry's build-time tools wrote (GUI.Forms tools/sdk_cross.py, write_generated);
    only an SDK has them."""
    path: Path = entry / CONTENT_NAME / GENERATED_NAME
    result: dict[str, str] = {}
    if path.is_file():
        result = json.loads(path.read_text(encoding='utf-8'))['files']
    return result


def differences(first: dict[str, Any], second: dict[str, Any]) -> list[str]:
    result: list[str] = [name for name in sorted(set(first) | set(second)) if first.get(name) != second.get(name)]
    return result


def compare_entries(stored: Path, built: Path) -> dict[str, list[str]]:
    """The files that differ between two builds of one entry, and the generated ones among their inputs."""
    files: list[str] = differences(read_record(stored)['files'], read_record(built)['files'])
    result: dict[str, list[str]] = {
        'files': [name for name in files if name != GENERATED_NAME],
        'generated': differences(generated_of(stored), generated_of(built))}
    return result


def compare(config: Config, spec: Spec, options: Options, build: Builder = build_entry) -> dict[str, Any]:
    """Build the store's entry again on this host, from the entry's own commits, and say what differs. A build that
    differs is left in its folder's entry/."""
    if not Store(config.store).present([spec.name]):
        raise TapeoutError(f'the store has no {spec.name} to compare with')
    stored: Path = ensure(config, spec, Options(options.jobs, may_build=False), build).parent
    record: dict[str, Any] = read_record(stored)
    # The commit is in the SDK (docs/api/REVISION), and two commits may have one tree.
    again: Spec = Spec(spec.part, spec.target, pins_of(config, record['source']['gui_forms']), spec.fields)
    check_build_inputs(config, again)
    job: Job = job_of(config, again, options, build)
    with workplace(config, again) as work:
        built: Path = build(config, again, work, job)
        found: dict[str, Any] = dict(compare_entries(stored, built), host=config.host, against=record['built_by'])
        if not found['files'] and not found['generated']:
            remove_tree(built)
    return found


def compare_report(name: str, found: dict[str, Any]) -> list[str]:
    if not found['files'] and not found['generated']:
        return [f'{name}: every file is the same on {found["host"]} and {found["against"]}']
    lines: list[str] = [f'{name}: {len(found["files"])} files and {len(found["generated"])} generated inputs differ '
                        f'between {found["host"]} and {found["against"]}']
    lines.extend('  generated ' + path for path in found['generated'])
    lines.extend('  ' + path for path in found['files'])
    return lines


# --- status and prune ------------------------------------------------------------------------------------

def moment(seconds: Any) -> str:
    result: str = time.strftime('%Y-%m-%d %H:%M', time.localtime(float(seconds or 0)))
    return result


def status_lines(config: Config, pins: Pins) -> list[str]:
    lines: list[str] = ['GUI.Forms ' + pins['gui_forms'].commit]
    wanted: list[tuple[str, str]] = [('tools', host_label())]
    wanted += [('runtime', target) for target in TARGETS if system_of(target) in RUNTIME_SOURCES]
    wanted += [('sdk', target) for target in TARGETS]
    specs: list[Spec] = []
    part: str
    target: str
    for part, target in wanted:
        try:
            specs.append(spec_of(config, part, target, pins))
        except TapeoutError as error:
            lines.append(f'{part} {target}: no key here: {error}')
    stored: set[str] = Store(config.store).present([spec.name for spec in specs])
    copies: Copies = copies_of(config)
    spec: Spec
    for spec in specs:
        states: list[str] = []
        record: dict[str, Any] | None = copies.record(spec.name)
        if record is not None:
            states.append(f'here, built by {record.get("built_by")}, {moment(record.get("finished"))}, in '
                          f'{compiles_text(record)}')
        if spec.name in stored:
            states.append('in the store')
        if spec.part != 'tools':
            settings: TargetConfig | None = config.targets.get(spec.target)
            states.append('builder ' + (settings.builder if settings is not None and settings.builder else 'not named'))
        lines.append(f'{spec.name}: ' + '; '.join(states or ['not built']))
    return lines


def beyond_limit(entries: list[dict[str, Any]], limit: int) -> list[str]:
    """The entries to drop for the rest to fit: least recently used first, and this Mac's own tools, which no
    store has, only when nothing else is left."""
    total: int = sum(entry['bytes'] for entry in entries)
    order: list[dict[str, Any]] = sorted(entries, key=lambda entry: (entry['name'].startswith('tools-macos'),
                                                                     entry['used']))
    result: list[str] = []
    entry: dict[str, Any]
    for entry in order:
        if total <= limit:
            break
        result.append(entry['name'])
        total -= entry['bytes']
    return result


def beyond_newest(entries: list[dict[str, Any]], keep: int) -> list[str]:
    """All but the keep newest entries of each part and target."""
    result: list[str] = []
    counts: dict[tuple[str, str], int] = {}
    entry: dict[str, Any]
    for entry in sorted(entries, key=lambda item: -float(item['finished'] or 0)):
        kind: tuple[str, str] = (entry['part'], entry['target'])
        counts[kind] = counts.get(kind, 0) + 1
        if counts[kind] > keep:
            result.append(entry['name'])
    return sorted(result)


def prune(config: Config, shared: bool, keep: int, apply: bool) -> list[str]:
    copies: Copies = copies_of(config)
    if shared:
        store: Store = Store(config.store)
        if store.host:
            raise TapeoutError(f'the store is on {store.host}: run tapeout.py prune --store there')
        copies = Copies(Path(store.path))
    entries: list[dict[str, Any]] = copies.listing()
    names: list[str] = beyond_newest(entries, keep) if shared else beyond_limit(entries, config.limit_bytes)
    name: str
    for name in names if apply else []:
        copies.remove(name)
    return names


# --- the command --------------------------------------------------------------------------------------------

def parser_of() -> argparse.ArgumentParser:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(description=__doc__,
                                                              formatter_class=argparse.RawDescriptionHelpFormatter)
    commands: argparse._SubParsersAction = parser.add_subparsers(dest='command', required=True)
    name: str
    for name in ('key', 'ensure', 'publish', 'compare', 'status', 'prune'):
        command: argparse.ArgumentParser = commands.add_parser(name)
        if name != 'prune':
            command.add_argument('--app', type=Path, help="an application's checkout, whose GUI.Forms pin is used "
                                                          "(default: the configured GUI.Forms clone's HEAD)")
        if name in ('key', 'ensure', 'publish', 'compare'):
            command.add_argument('--target', choices=TARGETS, default=host_label(),
                                 help="default: this host's own platform")
            command.add_argument('--part', choices=PARTS, default='sdk')
        if name in ('ensure', 'compare'):
            command.add_argument('--jobs', type=int, default=os.cpu_count() or 4)
        if name == 'key':
            command.add_argument('--explain', action='store_true', help='print the fields the key is made of')
        if name == 'prune':
            command.add_argument('--store', action='store_true',
                                 help="the shared store, where it is a directory of this host, not this host's cache")
            command.add_argument('--keep', type=int, default=3, help='entries a target the store keeps (default 3)')
            command.add_argument('--apply', action='store_true', help='remove them; without it they are only named')
    return parser


def pins_for(config: Config, app: Path | None) -> Pins:
    commit: str = ''
    if app is not None:
        commit = app_pin(app)
        if not commit:
            raise TapeoutError(f'{app} keeps no GUI.Forms pin this tool knows')
    return pins_of(config, commit)


def run(arguments: argparse.Namespace) -> int:
    config: Config = load_config(config_path())
    if arguments.command == 'prune':
        names: list[str] = prune(config, arguments.store, arguments.keep, arguments.apply)
        print('\n'.join(('removed ' if arguments.apply else 'would remove ') + name for name in names) or
              'nothing to remove')
        return 0
    pins: Pins = pins_for(config, arguments.app)
    if arguments.command == 'status':
        print('\n'.join(status_lines(config, pins)))
        return 0
    spec: Spec = spec_of(config, arguments.part, arguments.target, pins)
    if arguments.command == 'key':
        print(spec.name)
        if arguments.explain:
            print(json.dumps(spec.fields, indent=2, sort_keys=True))
        return 0
    if arguments.command == 'publish':
        print(f'{spec.name}: {publish(config, spec)}')
        return 0
    options: Options = Options(arguments.jobs)
    if arguments.command == 'compare':
        found: dict[str, Any] = compare(config, spec, options)
        print('\n'.join(compare_report(spec.name, found)))
        return 1 if found['files'] or found['generated'] else 0
    print(ensure(config, spec, options))
    return 0


def main(argv: list[str] | None = None) -> int:
    arguments: argparse.Namespace = parser_of().parse_args(argv)
    try:
        return run(arguments)
    except (TapeoutError, StoreError, subprocess.CalledProcessError) as error:
        print('tapeout: ' + str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
