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
      store's, else, waiting for a host that is building it, that host's, else
      one built here and published.
      With --trial, what the store lacks is built here from the compiler cache
      even before its check (compare --compiler-cache) has passed. Such an
      entry is named trial-..., stays on this host and is never released.
  tapeout.py publish --target T [--part sdk|tools|runtime] [--app DIR]
      Send this host's copy to the store, after a build whose upload failed.
  tapeout.py compare --target T [--part sdk|tools|runtime] [--app DIR]
      Build the entry again on this host and name every file that differs from
      the store's, the headers, icons and font packs its tools wrote included.
      Exit status 1 when any does.
  tapeout.py compare --compiler-cache --target T [--part sdk|tools|runtime]
      Build the entry on this host once from the compiler cache and once
      without it and name every file that differs. Until this has passed for a
      part and target, the entries this host builds take nothing from the
      cache.
  tapeout.py status  [--app DIR]
      Each target's entry: here, in the store, being built, compared.
  tapeout.py prune   [--store --keep N] [--apply]
      Drop the least recently used entries of this host's cache beyond its
      limit, or all but the N newest a target of the store's.

Three parts:
  sdk      a target's: the installed SDK with every optional component, the
           C++ runtime it was built against, and its toolchain files
  tools    a building host's: the form compilers, the theme check and the icon
           and font tools that every cross build runs
  runtime  a macOS or Windows target's: the C++ runtime built from LLVM's
           source, which the SDK's build links and its entry copies. Its key
           names only the files its build is given (RUNTIME_SOURCES), so no
           other GUI.Forms commit builds it again. Linux's is configured.

The key is the SHA-256 of what decides the bytes: the source trees of
STXlib, stx and GUI.Forms, the target and its minimum system, the compiler's
release and patch set, the build's options, and for Linux the sysroot and the
runtime. The building host is recorded in the entry and is never in the key.
The commits follow the pins: the application's pin (--app) or the configured
GUI.Forms clone's HEAD, then stx.lock and stxlib.lock at those commits.

Every compile of an entry goes through ccache, with one cache a host and
settings from this file alone. A part's work folder has the same path for
every commit, so the commands do too, and it is emptied before each build:
only the cache carries anything over. Each entry records how many files its
build compiled and how many the cache supplied.

A tool built on a Mac is built against Apple's SDK, so the tools part of a
Mac stays in that Mac's own cache and is never sent to the store.
"""
from __future__ import annotations

import argparse
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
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

from tapeout_store import (BEAT_SECONDS, Beat, Client, CONTENT_NAME, LOCK_POLL_SECONDS, RECORD_NAME, STALE_SECONDS,
                           Store, StoreError, checked_host, file_sha256, problems_of, read_record, try_lock, unlock,
                           write_record)

CONFIG_VARIABLE: str = 'HARNESS_TAPEOUT_CONFIG'
CONFIG_SCHEMA: int = 1
# Raised when this file changes what an entry holds or how it is built, in a
# way the source trees do not show.
RECIPE: int = 2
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
WAIT_SECONDS: float = 15.0
GIB: int = 1 << 30
# Settings of the calling shell that would reach a build, and so its bytes.
BUILD_VARIABLES: re.Pattern[str] = re.compile(
    r'(GUI_FORMS|STXMAC|HARNESS|CMAKE|CCACHE|STXLIB)_.*|CC|CXX|OBJC|OBJCXX|CFLAGS|CXXFLAGS|OBJCFLAGS|OBJCXXFLAGS|'
    r'CPPFLAGS|LDFLAGS|CPATH|C_INCLUDE_PATH|CPLUS_INCLUDE_PATH|LIBRARY_PATH|SDKROOT|LLVM_BIN|LLVM_SRC|'
    r'MACOSX_DEPLOYMENT_TARGET|PKG_CONFIG_.*|GIT_(DIR|WORK_TREE|INDEX_FILE|CONFIG_.*)')
# The locale is part of every key in the compiler cache; a build's is fixed (build_environment).
LOCALE_VARIABLES: re.Pattern[str] = re.compile('LANG|LANGUAGE|LC_.*')
KEPT_VARIABLES: tuple[str, ...] = ('HARNESS_TOOLCHAIN_CACHE', 'HARNESS_MACOS_SDK')
# Text files of an SDK that a consumer's configure reads.
# STXlib's files that compile and link a macOS application without Apple's SDK: its toolchain file, the link by
# name, and of the generated declarations what those two read.
MACOS_FILES: tuple[tuple[str, str], ...] = (('.', 'LICENSE*'), ('cmake', 'macos-from-linux*.cmake'),
                                            ('tools/macos_api', 'link_by_name.py'),
                                            ('src/hosted/macos/api', 'install_names.json'),
                                            ('src/hosted/macos/api', 'facts.json'),
                                            ('src/hosted/macos/api', 'GENERATION.json'))
MACOS_FOLDERS: tuple[str, ...] = ('src/hosted/macos/api/include', 'src/hosted/macos/api/frameworks')
# The systems whose C++ runtime is a part of its own, and the only files its build is given: the checkouts it runs
# in hold nothing else, so an input missing here fails that build instead of missing from the key. LLVM's source is
# pinned in own_runtime.py.
RUNTIME_SOURCES: dict[str, dict[str, tuple[str, ...]]] = {
    'macos': {'gui_forms': ('tools/cross_runtime.py', 'tools/own_runtime.py'),
              'stxlib': ('cmake/macos-from-linux.cmake', 'cmake/macos-from-linux-rules.cmake', 'src/hosted/macos/api',
                         'tools/macos_runtimes')},
    'windows': {'gui_forms': ('cmake/llvm-windows-msvc-own.cmake', 'cmake/llvm-windows-msvc-rules.cmake',
                              'cmake/llvm-windows-msvc.cmake', 'tools/cross_runtime.py', 'tools/own_runtime.py'),
                'stxlib': ('include', 'src', 'tools/windows_libcxx')}}
# The compiler cache of this host, its settings and the checks it has passed, beside the entries.
CCACHE: str = 'ccache'
TRIAL_PREFIX: str = 'trial-'
CCACHE_NAME: str = 'compiler-cache'
# Room for every part and target over many commits.
CCACHE_LIMIT: str = '40G'
# How a build uses the cache: takes what it holds; compiles everything and stores it; or leaves it alone.
CACHE_READ: str = 'read'
CACHE_FILL: str = 'fill'
CACHE_OFF: str = 'off'
CACHE_VARIABLES: dict[str, dict[str, str]] = {CACHE_READ: {}, CACHE_FILL: {'CCACHE_RECACHE': '1'},
                                              CACHE_OFF: {'CCACHE_DISABLE': '1'}}
LAUNCHED_LANGUAGES: tuple[str, ...] = ('C', 'CXX', 'OBJC', 'OBJCXX')
CACHE_HITS: frozenset[str] = frozenset({'direct_cache_hit', 'preprocessed_cache_hit'})
NOT_COMPILES: frozenset[str] = frozenset({'called_for_link', 'called_for_preprocessing', 'no_input_file'})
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
    # Built from an unchecked compiler cache, to be tried out on this host alone.
    trial: bool = False

    @property
    def key(self) -> str:
        text: str = json.dumps(self.fields, sort_keys=True, separators=(',', ':'))
        result: str = hashlib.sha256(text.encode('utf-8')).hexdigest()
        return result

    @property
    def name(self) -> str:
        return f'{TRIAL_PREFIX if self.trial else ""}{self.kind}-{self.key[:24]}'

    @property
    def kind(self) -> str:
        return f'{self.part}-{self.target}'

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
    fields['trees'] = {name: pins[name].tree for name in ('stxlib', 'stx', 'gui_forms')}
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
    """How one entry is built: the finished parts it needs, and its use of the compiler cache."""
    jobs: int
    tools: Path | None = None
    runtime: Path | None = None
    cache: str = CACHE_FILL


def cache_settings(config: Config) -> str:
    """ccache's whole configuration. No direct mode: it looks up a file by the headers read last time and would not
    see a new header that now comes first. No sloppiness and no base_dir: nothing that decides the bytes is left out
    of a file's key."""
    result: str = (f'cache_dir = {(config.cache / CCACHE_NAME).as_posix()}\nmax_size = {CCACHE_LIMIT}\n'
                   'compiler_check = content\ndirect_mode = false\n')
    return result


def cache_environment(config: Config, work: Path, mode: str) -> dict[str, str]:
    """The variables that send every CMake project of a build through ccache; none on a host without it."""
    program: str | None = shutil.which(CCACHE)
    if program is None:
        return {}
    settings: Path = work / 'ccache.conf'
    settings.write_text(cache_settings(config), encoding='utf-8')
    result: dict[str, str] = {f'CMAKE_{language}_COMPILER_LAUNCHER': program for language in LAUNCHED_LANGUAGES}
    result.update({'CCACHE_CONFIGPATH': str(settings), 'CCACHE_STATSLOG': str(work / 'ccache-stats.log')},
                  **CACHE_VARIABLES[mode])
    return result


def count_compiles(log: Path) -> dict[str, int]:
    """From ccache's statistics log, how many files a build compiled and how many the cache supplied. CMake's own
    probes are left out."""
    result: dict[str, int] = {'compiled': 0, 'from_cache': 0}
    text: str = log.read_text(encoding='utf-8', errors='replace') if log.is_file() else ''
    call: str
    for call in re.split(r'^# ', text, flags=re.MULTILINE)[1:]:
        name: str
        name, *answers = call.splitlines()
        if 'CMakeFiles/CMakeScratch/' in name or 'CMakeFiles/CMakeTmp/' in name or NOT_COMPILES & set(answers):
            continue
        result['from_cache' if CACHE_HITS & set(answers) else 'compiled'] += 1
    return result


def compiles_text(record: dict[str, Any]) -> str:
    """How long an entry's build took and what it compiled, from its record."""
    seconds: int = round(float(record.get('finished') or 0) - float(record.get('started') or 0))
    counts: dict[str, int] | None = record.get('compiles')
    result: str = f'{seconds} s, '
    if counts is None:
        result += 'compiled without the compiler cache, so its files were not counted'
    else:
        result += f'{counts["compiled"]} files compiled, {counts["from_cache"]} from the compiler cache'
    return result


def checks_path(config: Config) -> Path:
    return config.cache / (CCACHE_NAME + '.json')


def cache_identity(config: Config) -> str:
    """What a check of the cache holds for: ccache's version and its settings."""
    listing: str = subprocess.run([CCACHE, '--version'], check=True, capture_output=True, text=True).stdout
    text: str = listing.splitlines()[0] + '\n' + cache_settings(config)
    result: str = hashlib.sha256(text.encode('utf-8')).hexdigest()
    return result


def passed_checks(config: Config) -> dict[str, Any]:
    """The parts and targets whose entries were equal with the cache and without it, by <part>-<target>."""
    path: Path = checks_path(config)
    if not path.is_file() or shutil.which(CCACHE) is None:
        return {}
    checks: dict[str, Any] = json.loads(path.read_text(encoding='utf-8'))
    identity: str = cache_identity(config)
    result: dict[str, Any] = {name: check for name, check in checks.items() if check['identity'] == identity}
    return result


def record_check(config: Config, spec: Spec, passed: dict[str, Any] | None) -> None:
    """Keep, or with None withdraw, spec's part and target as checked."""
    config.cache.mkdir(parents=True, exist_ok=True)
    with Store(config.cache, shared=False).lock():
        checks: dict[str, Any] = passed_checks(config)
        checks.pop(spec.kind, None)
        if passed is not None:
            checks[spec.kind] = dict(passed, identity=cache_identity(config))
        staged: Path = checks_path(config).with_suffix('.new')
        staged.write_text(json.dumps(checks, indent=1, sort_keys=True) + '\n', encoding='utf-8')
        os.replace(staged, checks_path(config))


def cache_mode(config: Config, spec: Spec) -> str:
    """An entry takes objects from the cache only once spec's part and target have passed the check."""
    if shutil.which(CCACHE) is None:
        say(f'no {CCACHE} on this host: every file of {spec.name} is compiled')
        return CACHE_OFF
    if spec.trial or spec.kind in passed_checks(config):
        return CACHE_READ
    say(f'{spec.name} takes nothing from the compiler cache, only fills it, until this has passed: tapeout.py compare '
        f'--compiler-cache --part {spec.part} --target {spec.target}')
    return CACHE_FILL


@contextmanager
def workplace(config: Config, spec: Spec) -> Iterator[Path]:
    """The one folder this host builds spec's part and target in, held for one build. Its path is the same for every
    commit, since every compile command, and so every object's key in the compiler cache, names it."""
    work: Path = config.cache / 'work' / spec.kind
    work.parent.mkdir(parents=True, exist_ok=True)
    stream: BinaryIO
    with open(work.with_name(work.name + '.lock'), 'a+b') as stream:
        told: bool = False
        while not try_lock(stream):
            if not told:
                say(f'another build of {spec.kind} is running on this host; waiting for it')
                told = True
            time.sleep(LOCK_POLL_SECONDS)
        # The build inherits it (build_entry), so its folder stays held when only this process is stopped.
        os.set_inheritable(stream.fileno(), True)
        try:
            yield work
        finally:
            unlock(stream)


def make_mirror(clone: Path, commit: str, mirror: Path) -> None:
    """A bare repository whose one branch is commit, over the clone's objects: what a build's fetch of the
    published repository is redirected to, so an unpublished commit builds and nothing is downloaded."""
    subprocess.run(['git', 'init', '--quiet', '--bare', str(mirror)], check=True)
    common: str = git(clone, 'rev-parse', '--path-format=absolute', '--git-common-dir')
    (mirror / 'objects/info').mkdir(parents=True, exist_ok=True)
    (mirror / 'objects/info/alternates').write_text((Path(common) / 'objects').as_posix() + '\n', encoding='utf-8')
    git(mirror, 'update-ref', 'refs/heads/tapeout', commit)
    git(mirror, 'symbolic-ref', 'HEAD', 'refs/heads/tapeout')


def check_out(mirror: Path, checkout: Path, paths: tuple[str, ...] = ()) -> None:
    """A checkout of the mirror's commit, or of the named paths alone."""
    command: list[str] = ['git', '-c', 'core.autocrlf=false', 'clone', '--quiet', '--shared']
    if paths:
        command.append('--no-checkout')
    completed: subprocess.CompletedProcess[str] = subprocess.run([*command, str(mirror), str(checkout)],
                                                                 capture_output=True, text=True, check=False)
    if completed.returncode != 0:
        raise TapeoutError(f'checking out {checkout.name}: {completed.stderr.strip()}')
    if paths:
        git(checkout, '-c', 'core.autocrlf=false', 'checkout', '--quiet', 'HEAD', '--', *paths)


def place_runtime_sources(config: Config, spec: Spec, work: Path) -> None:
    """Checkouts that hold what the runtime's key names and nothing else."""
    name: str
    paths: tuple[str, ...]
    for name, paths in RUNTIME_SOURCES[system_of(spec.target)].items():
        mirror: Path = work / 'mirrors' / (name + '.git')
        make_mirror(clone_of(config, name), spec.pins[name].commit, mirror)
        check_out(mirror, work / name, paths)


def place_sources(config: Config, pins: Pins, work: Path) -> None:
    """work/mirrors/<name>.git for every source, and checkouts of what a build runs from, side by side."""
    name: str
    for name in SOURCES:
        make_mirror(clone_of(config, name), pins[name].commit, work / 'mirrors' / (name + '.git'))
    for name in ('gui_forms', 'template_harness', 'stxlib'):
        check_out(work / 'mirrors' / (name + '.git'), work / name)


def build_environment(config: Config, pins: Pins, work: Path, cache: str) -> dict[str, str]:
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
    result.update(cache_environment(config, work, cache))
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
                    str(job.tools)]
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


def build_entry(config: Config, spec: Spec, work: Path, job: Job) -> Path:
    """Build spec under work; the finished entry directory, with its record."""
    check_build_inputs(config, spec)
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    # Resolved, so a mapped path is the one the compiler sees.
    work = work.resolve()
    started: float = time.time()
    if spec.part == 'runtime':
        place_runtime_sources(config, spec, work)
    else:
        place_sources(config, spec.pins, work)
    if job.runtime is not None:
        # A copy at a fixed path: the runtime's headers are named in every compile command.
        shutil.copytree(job.runtime, work / 'build' / RUNTIME_NAME, symlinks=True)
    entry: Path = work / 'entry'
    content: Path = entry / CONTENT_NAME
    prefix: Path = content / SDK_NAME if spec.part == 'sdk' else content
    prefix.mkdir(parents=True)
    log: Path = work / 'build.log'
    say(f'building {spec.name}; log {log}')
    with log.open('w', encoding='utf-8') as output:
        completed: subprocess.CompletedProcess[str] = subprocess.run(
            build_command(config, spec, work, prefix, job), cwd=work,
            env=build_environment(config, spec.pins, work, job.cache), stdout=output, stderr=subprocess.STDOUT,
            text=True, check=False, close_fds=False)
    if completed.returncode != 0:
        tail: list[str] = log.read_text(encoding='utf-8', errors='replace').splitlines()[-40:]
        raise TapeoutError(f'{spec.name} did not build (exit status {completed.returncode}); the end of {log}:\n'
                           + '\n'.join(tail))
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
    counted: bool = job.cache != CACHE_OFF and shutil.which(CCACHE) is not None
    record: dict[str, Any] = write_record(entry, {
        'name': spec.name, 'key': spec.key, 'part': spec.part, 'target': spec.target, 'made_of': spec.fields,
        'apple_sdk': spec.apple_sdk, 'trial': spec.trial, 'source': {name: spec.pins[name].commit for name in SOURCES},
        'built_by': config.host, 'started': started, 'finished': time.time(),
        'compiles': count_compiles(work / 'ccache-stats.log') if counted else None})
    say(f'{spec.name}: {compiles_text(record)}')
    return entry


# --- ensure ---------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Options:
    """How a command waits and builds; the times are the tests' to shorten."""
    jobs: int
    may_build: bool = True
    stale: float = STALE_SECONDS
    beat: float = BEAT_SECONDS
    wait: float = WAIT_SECONDS


Builder = Callable[[Config, Spec, Path, Job], Path]


def take_in(config: Config, name: str, fill: Callable[[Path], None], options: Options) -> None:
    """Put an entry into this host's cache, one process at a time."""
    cache: Store = Store(config.cache, shared=False)
    while True:
        answer: dict[str, Any] = cache.claim(name, config.host, options.stale)
        if answer['state'] == 'entry':
            return
        if answer['state'] == 'claimed':
            break
        time.sleep(min(options.wait, 1.0))
    token: str = answer['token']
    try:
        with Beat(cache, name, token, options.beat):
            cache.receive(name, token, fill)
    except BaseException:
        cache.release(name, token)
        raise


def cached(config: Config, name: str) -> Path | None:
    """This host's copy, every byte checked; a damaged one is set aside and None returned."""
    cache: Store = Store(config.cache, shared=False)
    entry: Path = cache.entry(name)
    if not entry.exists():
        return None
    problems: list[str] = problems_of(entry, name)
    if problems:
        say(f"this host's copy of {name} is damaged ({'; '.join(problems[:3])}); it is set aside")
        with cache.lock():
            if entry.exists():
                cache.set_aside(name)
        return None
    # The record's time is when the entry was last used; prune reads it.
    os.utime(entry / RECORD_NAME)
    return entry / CONTENT_NAME


def copy_entry(source: Path, destination: Path) -> None:
    shutil.copy2(source / RECORD_NAME, destination / RECORD_NAME)
    shutil.copytree(source / CONTENT_NAME, destination / CONTENT_NAME, symlinks=True, dirs_exist_ok=True)


def store_of(config: Config, spec: Spec) -> Store | Client:
    """Where spec is claimed and published: the shared store, or for what stays on this host, its own cache."""
    own: bool = spec.apple_sdk or spec.trial
    result: Store | Client = Store(config.cache, shared=False) if own else Client(config.store)
    return result


def refuse_to_build(config: Config, spec: Spec, options: Options) -> None:
    """Raise unless this host is the one to build spec."""
    if not options.may_build:
        raise TapeoutError(f'there is no {spec.name} ({spec.part} for {spec.target}, GUI.Forms '
                           f'{spec.pins["gui_forms"].commit[:12]}): run tapeout.py ensure --part {spec.part} --target '
                           f'{spec.target}{" --trial" if spec.trial else ""} first')
    if spec.part == 'tools':
        return
    settings: TargetConfig | None = config.targets.get(spec.target)
    builder: str = settings.builder if settings is not None else ''
    if builder not in (config.host, ANY_BUILDER):
        raise TapeoutError(f'{spec.name} is not in the store, and this host does not build {spec.target}: '
                           + (f'{builder} does' if builder else f'[targets.{spec.target}] names no builder'))


def wait_for(claim: dict[str, Any], name: str, announced: str, options: Options) -> str:
    """Wait a while for the host that holds the claim, naming it once."""
    holder: str = str(claim.get('host'))
    if holder != announced:
        since: str = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(float(claim.get('started') or 0)))
        say(f'{holder} is building {name} since {since}; waiting for it')
    time.sleep(options.wait)
    return holder


def job_of(config: Config, spec: Spec, options: Options, build: Builder) -> Job:
    """The parts spec's build needs, each made first when it is missing."""
    if spec.part != 'sdk':
        return Job(options.jobs)
    tools: Path = ensure(config, replace(spec_of(config, 'tools', host_label(), spec.pins), trial=spec.trial), options,
                         build)
    runtime: Path | None = None
    if system_of(spec.target) in RUNTIME_SOURCES:
        runtime = ensure(config, replace(spec_of(config, 'runtime', spec.target, spec.pins), trial=spec.trial), options,
                         build)
    return Job(options.jobs, tools, runtime)


def ensure(config: Config, spec: Spec, options: Options, build: Builder = build_entry) -> Path:
    """The entry's files on this host; built here only when no host has it or is building it. A trial is made only
    when there is no real entry to use."""
    if spec.trial:
        real: Spec = replace(spec, trial=False)
        if cached(config, real.name) is not None or store_of(config, real).look(real.name)['entry'] is not None:
            return ensure(config, real, options, build)
    announced: str = ''
    refused: bool = False
    while True:
        found: Path | None = cached(config, spec.name)
        if found is not None:
            return found
        store: Store | Client = store_of(config, spec)
        seen: dict[str, Any] = store.look(spec.name)
        if seen['entry'] is not None and isinstance(store, Client):
            say(f'fetching {spec.name}, built by {seen["entry"].get("built_by")}')
            try:
                take_in(config, spec.name, lambda destination: store.fetch(spec.name, destination), options)
            except StoreError as error:
                if refused:
                    raise
                refused = True
                say(f'{error}; fetching it once more')
            continue
        if seen['claim'] is not None and seen['claim']['age'] < options.stale:
            announced = wait_for(seen['claim'], spec.name, announced, options)
            continue
        refuse_to_build(config, spec, options)
        check_build_inputs(config, spec)
        # What it needs first: a claim is held only while its own entry is built.
        job: Job = job_of(config, spec, options, build)
        claim: dict[str, Any] = store.claim(spec.name, config.host, options.stale)
        if claim['state'] == 'held':
            announced = wait_for(claim, spec.name, announced, options)
            continue
        if claim['state'] == 'entry':
            continue
        if claim['took_over']:
            say(f'{claim["took_over"]} stopped building {spec.name}; taking over')
        make(config, spec, options, build, job, store, claim['token'])


def make(config: Config, spec: Spec, options: Options, build: Builder, job: Job, store: Store | Client,
         token: str) -> None:
    """Build spec under the claim token, keep it here and publish it."""
    try:
        with Beat(store, spec.name, token, options.beat), workplace(config, spec) as work:
            entry: Path = build(config, spec, work, replace(job, cache=cache_mode(config, spec)))
            if isinstance(store, Store):
                store.receive(spec.name, token, lambda destination: copy_entry(entry, destination))
            else:
                take_in(config, spec.name, lambda destination: copy_entry(entry, destination), options)
                try:
                    answer: dict[str, Any] = store.publish(spec.name, token, entry)
                except StoreError as error:
                    raise TapeoutError(f'{spec.name} is built and kept on this host, and could not be published '
                                       f'({error}): run tapeout.py publish --part {spec.part} --target {spec.target}'
                                       ) from error
                if answer['state'] != 'published':
                    # Another host finished it first; every host uses the store's.
                    say(f'another host published {spec.name} meanwhile; using that one')
                    Store(config.cache, shared=False).remove(spec.name)
            shutil.rmtree(work, ignore_errors=True)
    except BaseException:
        try:
            store.release(spec.name, token)
        except (StoreError, OSError) as error:
            say(f'the claim on {spec.name} could not be released and expires by itself: {error}')
        raise


def publish(config: Config, spec: Spec, options: Options) -> str:
    """Send this host's copy of spec to the store; what the store answered."""
    if spec.apple_sdk:
        raise TapeoutError(f"{spec.name} was built against Apple's SDK: it stays on this Mac")
    if spec.trial:
        raise TapeoutError(f'{spec.name} is a trial: it stays on this host')
    if cached(config, spec.name) is None:
        raise TapeoutError(f'this host has no {spec.name}')
    client: Client = Client(config.store)
    claim: dict[str, Any] = client.claim(spec.name, config.host, options.stale)
    if claim['state'] != 'claimed':
        return 'already in the store' if claim['state'] == 'entry' else f'{claim["host"]} is building it'
    with Beat(client, spec.name, claim['token'], options.beat):
        answer: dict[str, Any] = client.publish(spec.name, claim['token'],
                                                Store(config.cache, shared=False).entry(spec.name))
    return str(answer['state'])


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


def build_apart(config: Config, spec: Spec, build: Builder, job: Job, kept: Path) -> Path:
    """Build spec without claiming or storing it, and move the finished entry to kept."""
    with workplace(config, spec) as work:
        entry: Path = build(config, spec, work, job)
        shutil.rmtree(kept, ignore_errors=True)
        os.replace(entry, kept)
        shutil.rmtree(work, ignore_errors=True)
    return kept


def compare(config: Config, spec: Spec, options: Options, build: Builder = build_entry) -> dict[str, Any]:
    """Build the store's entry again on this host, from the entry's own commits, and record what differs."""
    client: Client = Client(config.store)
    record: dict[str, Any] | None = client.look(spec.name)['entry']
    if record is None:
        raise TapeoutError(f'the store has no {spec.name} to compare with')
    ensure(config, spec, options, build)
    # The commit is in the SDK (docs/api/REVISION), and two commits may have one tree.
    again: Spec = Spec(spec.part, spec.target, pins_of(config, record['source']['gui_forms']), spec.fields)
    job: Job = replace(job_of(config, again, options, build), cache=cache_mode(config, spec))
    built: Path = build_apart(config, again, build, job, config.cache / 'work' / ('compare-' + spec.name))
    found: dict[str, Any] = dict(compare_entries(Store(config.cache, shared=False).entry(spec.name), built),
                                 host=config.host, against=record['built_by'], compared=time.time())
    client.note(spec.name, config.host, json.dumps(found))
    if not found['files'] and not found['generated']:
        shutil.rmtree(built, ignore_errors=True)
    return found


def compare_cache(config: Config, spec: Spec, options: Options, build: Builder = build_entry) -> dict[str, Any]:
    """Build spec from the compiler cache and without it on this host. Equal bytes let this host's entries of the
    part and target take from the cache; a difference withdraws that, and both builds stay under work/."""
    if shutil.which(CCACHE) is None:
        raise TapeoutError(f'this host has no {CCACHE}, so no entry is built from a cache here')
    check_build_inputs(config, spec)
    job: Job = job_of(config, spec, options, build)
    kept: Path = config.cache / 'work' / ('compare-' + spec.name)
    warm: Path = build_apart(config, spec, build, replace(job, cache=CACHE_READ), kept.with_name(kept.name + '-cached'))
    if read_record(warm)['compiles']['compiled']:
        # The first build filled the cache where it was cold, so what it compiled is now read from it.
        warm = build_apart(config, spec, build, replace(job, cache=CACHE_READ), warm)
    counts: dict[str, int] = read_record(warm)['compiles']
    if not counts['from_cache']:
        raise TapeoutError(f'{spec.name}: a second build took nothing from the compiler cache, so there is nothing to '
                           'compare: the cache does not work on this host')
    plain: Path = build_apart(config, spec, build, replace(job, cache=CACHE_OFF), kept)
    found: dict[str, Any] = dict(compare_entries(plain, warm), compiles=counts, compared=time.time())
    equal: bool = not found['files'] and not found['generated']
    passed: dict[str, Any] = {'entry': spec.name, 'compared': found['compared'], 'compiles': counts}
    record_check(config, spec, passed if equal else None)
    if equal:
        shutil.rmtree(plain, ignore_errors=True)
        shutil.rmtree(warm, ignore_errors=True)
    return found


def compare_cache_report(name: str, found: dict[str, Any]) -> list[str]:
    counts: dict[str, int] = found['compiles']
    taken: str = f'{counts["from_cache"]} files from the compiler cache and {counts["compiled"]} compiled'
    if not found['files'] and not found['generated']:
        return [f'{name}: every file is the same with {taken} as with every file compiled']
    lines: list[str] = [f'{name}: {len(found["files"])} files and {len(found["generated"])} generated inputs differ '
                        f'between a build with {taken} and one with every file compiled']
    lines.extend('  generated ' + path for path in found['generated'])
    lines.extend('  ' + path for path in found['files'])
    return lines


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
    listing: dict[str, Any] = Client(config.store).listing()
    entries: dict[str, dict[str, Any]] = {entry['name']: entry for entry in listing['entries']}
    claims: dict[str, dict[str, Any]] = {claim['name']: claim for claim in listing['claims']}
    cache: Store = Store(config.cache, shared=False)
    lines: list[str] = ['GUI.Forms ' + pins['gui_forms'].commit]
    checks: dict[str, Any] = passed_checks(config)
    wanted: list[tuple[str, str]] = [('tools', host_label())]
    wanted += [('runtime', target) for target in TARGETS if system_of(target) in RUNTIME_SOURCES]
    wanted += [('sdk', target) for target in TARGETS]
    part: str
    target: str
    for part, target in wanted:
        try:
            spec: Spec = spec_of(config, part, target, pins)
        except TapeoutError as error:
            lines.append(f'{part} {target}: no key here: {error}')
            continue
        states: list[str] = []
        if cache.record(spec.name) is not None:
            states.append('here')
        if cache.record(replace(spec, trial=True).name) is not None:
            states.append('a trial here, never released')
        entry: dict[str, Any] | None = entries.get(spec.name)
        if entry is not None:
            states.append(f'in the store, built by {entry["built_by"]}, {moment(entry["finished"])}, '
                          f'{entry["bytes"] / GIB:.2f} GiB, in {compiles_text(entry)}')
        claim: dict[str, Any] | None = claims.get(spec.name)
        if claim is not None:
            gone: str = ', not heard from' if claim['age'] >= STALE_SECONDS else ''
            states.append(f'being built by {claim["host"]} since {moment(claim["started"])}{gone}')
        host: str
        found: dict[str, Any]
        for host, found in sorted(listing['comparisons'].get(spec.name, {}).items()):
            count: int = len(found['files']) + len(found['generated'])
            states.append(f'{host}: equal' if count == 0 else f'{host}: {count} differences')
        if spec.kind in checks:
            states.append('equal with the compiler cache and without it')
        if part != 'tools':
            settings: TargetConfig | None = config.targets.get(target)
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
    store: Store | Client = Client(config.store) if shared else Store(config.cache, shared=False)
    entries: list[dict[str, Any]] = store.listing()['entries']
    names: list[str] = beyond_newest(entries, keep) if shared else beyond_limit(entries, config.limit_bytes)
    name: str
    for name in names if apply else []:
        store.remove(name)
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
        if name in ('ensure', 'publish'):
            command.add_argument('--trial', action='store_true',
                                 help='an entry from the unchecked compiler cache, for this host alone')
        if name == 'compare':
            command.add_argument('--compiler-cache', action='store_true',
                                 help="compare this host's builds with its compiler cache and without it")
        if name == 'key':
            command.add_argument('--explain', action='store_true', help='print the fields the key is made of')
        if name == 'prune':
            command.add_argument('--store', action='store_true', help="the shared store, not this host's cache")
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
    spec = replace(spec, trial=getattr(arguments, 'trial', False))
    if arguments.command == 'key':
        print(spec.name)
        if arguments.explain:
            print(json.dumps(spec.fields, indent=2, sort_keys=True))
        return 0
    options: Options = Options(getattr(arguments, 'jobs', 1))
    if arguments.command == 'publish':
        print(f'{spec.name}: {publish(config, spec, options)}')
        return 0
    if arguments.command == 'compare':
        found: dict[str, Any]
        if arguments.compiler_cache:
            found = compare_cache(config, spec, options)
            print('\n'.join(compare_cache_report(spec.name, found)))
        else:
            found = compare(config, spec, options)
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
