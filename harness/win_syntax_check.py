#!/usr/bin/env python3
"""Compile the Windows sources with -fsyntax-only on a Mac, before a push.

The integrator builds on the M4's POSIX path only, so a `_WIN32` branch is
first compiled by GitHub CI once a checkpoint pull request opens
(gui_forms_tests #12: `_lock_file` undeclared). This script runs the Windows
compile lines through Homebrew's llvm@22 clang++ with -fsyntax-only, for the
x86_64-pc-windows-msvc target on STXlib's own runtime headers (GUI.Forms'
GUI_FORMS_MSVC_RUNTIME=OWN build). Nothing is linked, run or downloaded.

The flags come from CMake, never copied by hand:

  stxlib        configures an STXlib checkout for the Windows target through
                GUI.Forms' cmake/llvm22-windows-msvc.cmake (a cross wrapper
                names the Windows system and the M4's llvm@22 and lld@22) with
                CMAKE_EXPORT_COMPILE_COMMANDS=ON, linking nothing, and runs
                its compile_commands.json.
  ci-commands   takes the compile_commands.json our Windows CI exports
                (gui_forms native-platform.yml, gui_forms_tests tests.yml:
                artifact gui-forms[-tests]-compile-commands-windows-x64;
                --fetch downloads the newest with `gh run download`), or the
                compile lines of a CI log (--log, for a run before the export
                existed), and maps the CI's paths to local checkouts.

Both modes compile against a libc++ overlay: Homebrew's include/c++/v1 as
symbolic links, with STXlib's tools/windows_libcxx/__config_site (the
Windows build's) in place of Homebrew's. The compiler is replaced by llvm@22's
clang++ (ccache dropped); -o, -c and the dependency flags are removed and
-fsyntax-only added; every warning flag stays, so a warning that fails CI
(-Werror) fails here.

Files run: those changed against --base (committed, staged, unstaged and
untracked), the sources that include a changed header (by #include name,
transitively), and every source whose text contains `_WIN32` or whose path
names Windows; --all runs every entry. A summary names each failing file and
its first error; the full output of each is under <work>/logs.

Not covered: linking, running tests, the CI's ccache and packaging steps, and
STXlib's own MSYS2 CLANG64 (MinGW) CI leg. _MSC_VER is clang's default for the
target (the CI passes no -fms-compatibility-version either; our headers only
test that it is defined).
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
from typing import Callable, Iterable

LLVM_PREFIX: Path = Path('/opt/homebrew/opt/llvm@22')
LLD_PREFIX: Path = Path('/opt/homebrew/opt/lld@22')
# libc++'s version macro for the pinned release (include/c++/v1/__config).
LIBCXX_VERSION: str = '220108'
TARGET: str = 'x86_64-pc-windows-msvc'
CONFIG_SITE: str = 'tools/windows_libcxx/__config_site'
GUI_FORMS_TOOLCHAIN: str = 'cmake/llvm22-windows-msvc.cmake'
# The artifact each repository's Windows CI uploads (its workflow names it).
ARTIFACTS: dict[str, str] = {'gui_forms': 'gui-forms-compile-commands-windows-x64',
                             'gui_forms_tests': 'gui-forms-tests-compile-commands-windows-x64'}
SOURCE_SUFFIXES: frozenset[str] = frozenset({'.c', '.cc', '.cpp', '.cxx', '.c++'})
HEADER_SUFFIXES: frozenset[str] = frozenset({'.h', '.hh', '.hpp', '.hxx', '.inc', '.inl', '.ipp'})
LAUNCHERS: frozenset[str] = frozenset({'ccache', 'sccache'})
C_DRIVERS: frozenset[str] = frozenset({'clang', 'cc', 'gcc'})
CXX_DRIVERS: frozenset[str] = frozenset({'clang++', 'c++', 'g++'})
# Flags removed with the value after them, and on their own.
DROP_WITH_VALUE: frozenset[str] = frozenset({'-o', '-MF', '-MT', '-MQ'})
DROP_ALONE: frozenset[str] = frozenset({'-c', '-MD', '-MMD'})
# Flags whose separate value is a path that may map to several directories.
PATH_FLAGS: frozenset[str] = frozenset({'-I', '-isystem', '-iquote', '-idirafter', '-include', '-imacros', '-F'})
INCLUDE_DIRECTORY_FLAGS: frozenset[str] = frozenset({'-I', '-isystem', '-iquote', '-idirafter', '-F'})
ADDED: list[str] = ['-fsyntax-only', '-Wno-unused-command-line-argument']
WINDOWS_PATH: re.Pattern[str] = re.compile(r'^[A-Za-z]:[/\\]')
JOINED_PATH: re.Pattern[str] = re.compile(r'^(-I|-isystem|-iquote|-idirafter|-F|-[A-Za-z][-A-Za-z0-9_]*=)([A-Za-z]:[/\\].*)$')
INCLUDE_LINE: re.Pattern[str] = re.compile(r'^\s*#\s*(?:include|import)\s*[<"]([^>"]+)[>"]', re.MULTILINE)
# A compile line inside a CI log line: the driver (after ccache) to the end.
LOG_COMPILE: re.Pattern[str] = re.compile(r'(?:\bccache(?:\.exe)?\s+)?(?:"[^"]*clang(?:\+\+)?(?:\.exe)?"|\S*clang(?:\+\+)?(?:\.exe)?)\s+.*\s-c\s+\S+')
FIRST_ERROR: re.Pattern[str] = re.compile(r'(?:^|\s)(?:fatal )?error:')
WINDOWS_NAME: re.Pattern[str] = re.compile(r'(^|/)(windows|win32)(/|$)|_(windows|win32|win)\.[a-z+]+$')


class SetupError(Exception):
    """A missing tool, checkout or input: nothing was compiled."""


@dataclass
class Rule:
    """A CI path prefix (a regular expression over forward slashes, matched
    without regard to case) and the location key it maps to. A pattern with a
    `repo` group maps to the checkout of that repository."""
    pattern: str
    key: str
    compiled: re.Pattern[str] = field(init=False)

    def __post_init__(self) -> None:
        self.compiled = re.compile('^(?:' + self.pattern + ')(?P<rest>/.*)?$', re.IGNORECASE)


# Ordered: the first match wins. User --map rules come before these.
DEFAULT_RULES: list[Rule] = [
    Rule(r'.*/own-runtime/stxlib', 'stxlib'),
    Rule(r'.*/own-runtime/libcxx', 'libcxx'),
    Rule(r'.*/lib/clang/\d+/include', 'resource'),
    Rule(r'.*/stx-package/stx/include', 'stx-include'),
    Rule(r'.*/test-cache/[^/]+/build/generated', 'generated'),
    Rule(r'.*/\.build/[^/]+/gui-forms/generated', 'generated'),
    Rule(r'.*/test-cache/[^/]+/source', 'repo:gui_forms'),
    # A GitHub-hosted runner's workspace is <drive>:/a/<repo>/<repo>, and
    # the workflows check each repository out into a folder of its name.
    Rule(r'[a-z]:/a/(?P<repo>[^/]+)/(?P=repo)/(?P=repo)', 'repo:'),
]


class PathMap:
    """Maps the CI's absolute Windows paths to local ones."""

    def __init__(self, rules: list[Rule], locations: dict[str, list[str]]) -> None:
        self.rules: list[Rule] = rules
        self.locations: dict[str, list[str]] = locations
        self.unmapped: set[str] = set()

    def map(self, path: str) -> list[str] | None:
        """The local paths for path (several when a key names several
        directories), or None for a path that is not a Windows absolute path.
        An unmatched Windows path is returned unchanged (forward slashes) and
        recorded."""
        if not WINDOWS_PATH.match(path):
            return None
        normal: str = path.replace('\\', '/')
        rule: Rule
        for rule in self.rules:
            found: re.Match[str] | None = rule.compiled.match(normal)
            if found is None:
                continue
            key: str = rule.key
            if key == 'repo:':
                key = 'repo:' + found.group('repo')
            locals_: list[str] | None = self.locations.get(key)
            if not locals_:
                continue
            rest: str = found.group('rest') or ''
            return [local.rstrip('/') + rest for local in locals_]
        self.unmapped.add('/'.join(normal.split('/')[:7]))
        return [normal]


def split_windows_command(text: str) -> list[str]:
    """Split a Windows command line as CommandLineToArgvW does: whitespace
    outside double quotes separates; backslashes are literal except before a
    double quote (2n backslashes and a quote: n backslashes and a toggle;
    2n+1: n backslashes and a literal quote)."""
    arguments: list[str] = []
    current: list[str] = []
    quoted: bool = False
    present: bool = False
    index: int = 0
    length: int = len(text)
    while index < length:
        character: str = text[index]
        if character == '\\':
            end: int = index
            while end < length and text[end] == '\\':
                end += 1
            count: int = end - index
            present = True
            if end < length and text[end] == '"':
                current.append('\\' * (count // 2))
                if count % 2:
                    current.append('"')
                    index = end + 1
                else:
                    index = end
            else:
                current.append('\\' * count)
                index = end
            continue
        if character == '"':
            quoted = not quoted
            present = True
        elif character in ' \t' and not quoted:
            if present:
                arguments.append(''.join(current))
                current = []
                present = False
        else:
            current.append(character)
            present = True
        index += 1
    if present:
        arguments.append(''.join(current))
    return arguments


def entry_arguments(entry: dict[str, object], windows: bool) -> list[str]:
    """An entry's argument list: its `arguments`, or its `command` split as
    the platform that wrote it splits."""
    arguments: object = entry.get('arguments')
    if isinstance(arguments, list):
        return [str(argument) for argument in arguments]
    command: str = str(entry.get('command', ''))
    return split_windows_command(command) if windows else shlex.split(command)


def driver_name(argument: str) -> str:
    name: str = argument.replace('\\', '/').rsplit('/', 1)[-1].lower()
    return name[:-4] if name.endswith('.exe') else name


def rewrite_arguments(arguments: list[str], clang: str, clangxx: str, paths: PathMap) -> list[str] | None:
    """The syntax-only form of one compile line, or None when its driver is
    not a C or C++ compiler (a resource compiler, say)."""
    remaining: list[str] = list(arguments)
    while remaining and driver_name(remaining[0]) in LAUNCHERS:
        remaining.pop(0)
    if not remaining:
        return None
    driver: str = driver_name(remaining[0])
    compiler: str
    if driver in CXX_DRIVERS or driver.endswith('clang++'):
        compiler = clangxx
    elif driver in C_DRIVERS or driver.endswith('clang'):
        compiler = clang
    else:
        return None
    result: list[str] = [compiler]
    index: int = 1
    while index < len(remaining):
        argument: str = remaining[index]
        following: str | None = remaining[index + 1] if index + 1 < len(remaining) else None
        if argument in DROP_WITH_VALUE:
            index += 2
            continue
        if argument in DROP_ALONE or (argument[:3] in DROP_WITH_VALUE and len(argument) > 3):
            index += 1
            continue
        # A precompiled header that this host never built; CMake's
        # cmake_pch.hxx is still force-included by the -include beside it.
        if argument == '-Xclang' and following in ('-include-pch', '-emit-pch'):
            index += 4 if following == '-include-pch' else 2
            continue
        if argument.startswith('@') and argument.endswith('.modmap'):
            index += 1
            continue
        if argument in PATH_FLAGS and following is not None:
            mapped: list[str] = paths.map(following) or [following]
            if argument not in INCLUDE_DIRECTORY_FLAGS:
                mapped = mapped[:1]
            value: str
            for value in mapped:
                result += [argument, value]
            index += 2
            continue
        joined: re.Match[str] | None = JOINED_PATH.match(argument)
        if joined is not None:
            flag: str = joined.group(1)
            values: list[str] = paths.map(joined.group(2)) or [joined.group(2)]
            if flag not in INCLUDE_DIRECTORY_FLAGS:
                values = values[:1]
            result += [flag + value for value in values]
            index += 1
            continue
        bare: list[str] | None = paths.map(argument)
        result.append(bare[0] if bare else argument)
        index += 1
    return result + ADDED


def source_argument(arguments: list[str]) -> int | None:
    """The index of the compiled file: the value after -c."""
    index: int
    for index in range(len(arguments) - 1):
        if arguments[index] == '-c':
            return index + 1
    return None


def log_entries(text: str) -> list[dict[str, object]]:
    """The compile lines of a CI log (Ninja prints a failed edge's command;
    a verbose build prints all) as compile_commands entries, one per file."""
    entries: dict[str, dict[str, object]] = {}
    line: str
    for line in text.splitlines():
        found: re.Match[str] | None = LOG_COMPILE.search(line)
        if found is None:
            continue
        arguments: list[str] = split_windows_command(found.group(0))
        position: int | None = source_argument(arguments)
        if position is None:
            continue
        entries.setdefault(arguments[position], {'directory': '', 'file': arguments[position], 'arguments': arguments})
    return list(entries.values())


def template_entry(entry: dict[str, object], recorded_file: str, file: str) -> dict[str, object]:
    """entry's compile line for another file of the same target (a log names
    only the files it compiled; the others take the nearest one's flags)."""
    arguments: list[str] = [str(argument) for argument in entry['arguments']]  # type: ignore[union-attr]
    position: int | None = source_argument(arguments)
    if position is not None:
        arguments[position] = file
    return {'directory': entry.get('directory', ''), 'file': file, 'arguments': arguments,
            'templated': recorded_file}


def common_prefix_length(first: str, second: str) -> int:
    count: int = 0
    left: str
    right: str
    for left, right in zip(first.split('/'), second.split('/')):
        if left != right:
            break
        count += 1
    return count


def nearest_entry(candidates: list[tuple[str, dict[str, object]]], relative: str) -> tuple[str, dict[str, object]] | None:
    """The recorded entry whose file shares the most leading directories with
    relative, sharing at least the first."""
    best: tuple[str, dict[str, object]] | None = None
    best_length: int = 0
    candidate: tuple[str, dict[str, object]]
    for candidate in candidates:
        length: int = common_prefix_length(candidate[0], relative)
        if length > best_length:
            best, best_length = candidate, length
    return best


def include_closure(changed: Iterable[str], includes: dict[str, list[str]]) -> set[str]:
    """Files (repository-relative) that include a changed header, directly or
    through other headers, matched by #include name: an include string names
    a header when it equals the header's path or ends one of its folders."""
    seen: set[str] = {path for path in changed if Path(path).suffix in HEADER_SUFFIXES}
    frontier: set[str] = set(seen)
    headers: set[str] = set(seen)
    while frontier:
        by_name: dict[str, list[str]] = {}
        header: str
        for header in frontier:
            by_name.setdefault(header.rsplit('/', 1)[-1], []).append(header)
        found: set[str] = set()
        path: str
        names: list[str]
        for path, names in includes.items():
            if path in seen:
                continue
            name: str
            for name in names:
                hit: bool = any(header == name or header.endswith('/' + name)
                                for header in by_name.get(name.rsplit('/', 1)[-1], []))
                if hit:
                    found.add(path)
                    break
        seen |= found
        frontier = found
    return seen - headers


def selection_reason(relative: str | None, text: str, changed: set[str], included: set[str]) -> str | None:
    """Why a file is run, or None."""
    if relative is not None and relative in changed:
        return 'changed'
    if relative is not None and relative in included:
        return 'includes a changed header'
    if '_WIN32' in text:
        return '_WIN32'
    if relative is not None and WINDOWS_NAME.search(relative.lower()):
        return 'Windows path'
    return None


@dataclass
class Job:
    file: str
    arguments: list[str]
    reason: str
    templated: str | None = None


def select_jobs(entries: list[dict[str, object]], windows: bool, paths: PathMap, clang: str, clangxx: str,
                source: Path, changed: set[str], included: set[str], every: bool,
                read: Callable[[Path], str], missing: list[str]) -> tuple[list[Job], int]:
    """The jobs to run (one per file, the first entry's flags) and how many
    entries were considered; files with no local copy go to missing."""
    jobs: list[Job] = []
    done: set[str] = set()
    considered: int = 0
    entry: dict[str, object]
    for entry in entries:
        raw_file: str = str(entry.get('file', ''))
        mapped: list[str] | None = paths.map(raw_file)
        local: str = mapped[0] if mapped else raw_file
        if not Path(local).is_absolute():
            local = str(Path(str(entry.get('directory', ''))) / local)
        suffix: str = Path(local).suffix.lower()
        if suffix not in SOURCE_SUFFIXES or 'cmake_pch' in Path(local).name or local in done:
            continue
        if not Path(local).is_file():
            missing.append(local)
            continue
        arguments: list[str] | None = rewrite_arguments(entry_arguments(entry, windows), clang, clangxx, paths)
        if arguments is None:
            continue
        considered += 1
        relative: str | None = None
        try:
            relative = Path(local).resolve().relative_to(source.resolve()).as_posix()
        except ValueError:
            relative = None
        reason: str | None = 'all' if every else selection_reason(relative, read(Path(local)), changed, included)
        if reason is None:
            continue
        done.add(local)
        templated: object = entry.get('templated')
        jobs.append(Job(local, arguments, reason, str(templated) if templated else None))
    return jobs, considered


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return ''


def git(repository: Path, *arguments: str) -> str:
    completed: subprocess.CompletedProcess[str] = subprocess.run(['git', '-C', str(repository), *arguments],
                                                                 capture_output=True, text=True, check=False)
    if completed.returncode != 0:
        raise SetupError(f'git {" ".join(arguments)} in {repository}: {completed.stderr.strip()}')
    return completed.stdout


def changed_files(repository: Path, base: str) -> set[str]:
    """Paths (repository-relative) that differ from base's merge base with
    HEAD: committed, staged, unstaged and untracked."""
    merge_base: str = git(repository, 'merge-base', base, 'HEAD').strip()
    listed: str = git(repository, 'diff', '--name-only', merge_base)
    untracked: str = git(repository, 'ls-files', '--others', '--exclude-standard')
    return {line for line in (listed + untracked).splitlines() if line}


def repository_includes(repository: Path) -> dict[str, list[str]]:
    """Every tracked C or C++ file's #include names."""
    includes: dict[str, list[str]] = {}
    path: str
    for path in git(repository, 'ls-files').splitlines():
        if Path(path).suffix.lower() in SOURCE_SUFFIXES | HEADER_SUFFIXES:
            includes[path] = INCLUDE_LINE.findall(read_text(repository / path))
    return includes


def make_overlay(homebrew_v1: Path, config_site: Path, prefix: Path) -> Path:
    """A libc++ prefix: include/c++/v1 holds symbolic links to every entry of
    homebrew_v1 but __config_site, which is a copy of config_site."""
    if not (homebrew_v1 / '__config_site').is_file():
        raise SetupError(f'no libc++ headers at {homebrew_v1}')
    if not config_site.is_file():
        raise SetupError(f'no Windows __config_site at {config_site} (STXlib with tools/windows_libcxx/__config_site)')
    version: re.Match[str] | None = re.search(r'#\s*define _LIBCPP_VERSION (\d+)', read_text(homebrew_v1 / '__config'))
    if version is None or version.group(1) != LIBCXX_VERSION:
        raise SetupError(f'{homebrew_v1} is libc++ {version.group(1) if version else "unknown"}, '
                         f'not {LIBCXX_VERSION} (22.1.8), which the __config_site describes')
    v1: Path = prefix / 'include/c++/v1'
    shutil.rmtree(prefix, ignore_errors=True)
    v1.mkdir(parents=True)
    entry: Path
    for entry in sorted(homebrew_v1.iterdir()):
        if entry.name != '__config_site':
            (v1 / entry.name).symlink_to(entry)
    shutil.copyfile(config_site, v1 / '__config_site')
    return prefix


def cross_wrapper(path: Path, toolchain: Path, llvm: Path, lld: Path) -> Path:
    """A toolchain file naming the Windows system and this host's llvm@22 and
    lld@22, then reading GUI.Forms' toolchain. The tools are cache entries set
    here, not on the command line: every try_compile project rereads this file
    with a fresh cache, and the toolchain looks for lld-link beside clang."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('# Written by template_harness harness/win_syntax_check.py.\n'
                    'set(CMAKE_SYSTEM_NAME Windows)\n'
                    'set(CMAKE_SYSTEM_PROCESSOR AMD64)\n'
                    f'set(_gf_clang "{(llvm / "bin/clang").as_posix()}" CACHE FILEPATH "LLVM C driver")\n'
                    f'set(_gf_clangxx "{(llvm / "bin/clang++").as_posix()}" CACHE FILEPATH "LLVM C++ driver")\n'
                    f'set(_gf_lld_link "{(lld / "bin/lld-link").as_posix()}" CACHE FILEPATH "LLVM COFF linker")\n'
                    'set(CMAKE_TRY_COMPILE_TARGET_TYPE STATIC_LIBRARY)\n'
                    f'include("{toolchain.as_posix()}")\n', encoding='utf-8')
    return path


def stxlib_configure_command(stxlib: Path, build: Path, wrapper: Path, overlay: Path,
                             definitions: list[str]) -> list[str]:
    """CMake's configure line for STXlib's Windows compile commands."""
    return ['cmake', '-S', str(stxlib), '-B', str(build), '-G', 'Ninja', '-DCMAKE_BUILD_TYPE=Release',
            f'-DCMAKE_TOOLCHAIN_FILE={wrapper}', '-DGUI_FORMS_MSVC_RUNTIME=OWN',
            f'-DGUI_FORMS_OWN_RUNTIME_SOURCE={stxlib}', f'-DGUI_FORMS_LIBCXX_PREFIX={overlay}',
            '-DCMAKE_EXPORT_COMPILE_COMMANDS=ON', '-DCMAKE_TRY_COMPILE_TARGET_TYPE=STATIC_LIBRARY',
            '-DFETCHCONTENT_FULLY_DISCONNECTED=ON', '-DCMAKE_C_COMPILER_LAUNCHER=',
            '-DCMAKE_CXX_COMPILER_LAUNCHER=', *[f'-D{definition}' for definition in definitions]]


def configure_stxlib(stxlib: Path, gui_forms: Path, work: Path, overlay: Path, llvm: Path, lld: Path,
                     definitions: list[str]) -> Path:
    toolchain: Path = gui_forms / GUI_FORMS_TOOLCHAIN
    if not toolchain.is_file():
        raise SetupError(f'no {GUI_FORMS_TOOLCHAIN} in {gui_forms} (--gui-forms)')
    wrapper: Path = cross_wrapper(work / 'windows-cross.cmake', toolchain, llvm, lld)
    build: Path = work / 'stxlib-build'
    command: list[str] = stxlib_configure_command(stxlib, build, wrapper, overlay, definitions)
    log: Path = work / 'configure.log'
    with log.open('w', encoding='utf-8') as stream:
        status: int = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, check=False).returncode
    commands: Path = build / 'compile_commands.json'
    if status != 0 or not commands.is_file():
        tail: list[str] = read_text(log).splitlines()[-25:]
        raise SetupError(f'STXlib configure failed (rc={status}; {log}):\n' + '\n'.join(tail))
    return commands


def github_repository(repository: Path) -> str:
    """owner/name from a checkout's origin URL."""
    url: str = git(repository, 'remote', 'get-url', 'origin').strip()
    found: re.Match[str] | None = re.search(r'github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$', url)
    if found is None:
        raise SetupError(f'origin of {repository} is not a GitHub repository ({url})')
    return found.group(1)


def fetch_compile_commands(slug: str, artifact: str, branch: str | None, destination: Path) -> Path:
    """The newest unexpired artifact of that name (on branch, when given),
    through gh, read-only."""
    listed: subprocess.CompletedProcess[str] = subprocess.run(
        ['gh', 'api', '-X', 'GET', f'repos/{slug}/actions/artifacts', '-f', f'name={artifact}', '-f', 'per_page=50'],
        capture_output=True, text=True, check=False)
    if listed.returncode != 0:
        raise SetupError(f'gh api artifacts for {slug}: {listed.stderr.strip()}')
    candidates: list[dict[str, object]] = json.loads(listed.stdout).get('artifacts', [])
    chosen: dict[str, object] | None = None
    candidate: dict[str, object]
    for candidate in candidates:
        run: dict[str, object] = candidate.get('workflow_run') or {}  # type: ignore[assignment]
        if not candidate.get('expired') and (branch is None or run.get('head_branch') == branch):
            chosen = candidate
            break
    if chosen is None:
        raise SetupError(f'no unexpired {artifact} artifact in {slug}' + (f' on {branch}' if branch else ''))
    run_info: dict[str, object] = chosen['workflow_run']  # type: ignore[assignment]
    shutil.rmtree(destination, ignore_errors=True)
    destination.mkdir(parents=True)
    downloaded: subprocess.CompletedProcess[str] = subprocess.run(
        ['gh', 'run', 'download', str(run_info['id']), '--repo', slug, '--name', artifact, '--dir', str(destination)],
        capture_output=True, text=True, check=False)
    if downloaded.returncode != 0:
        raise SetupError(f'gh run download {run_info["id"]}: {downloaded.stderr.strip()}')
    print(f'win_syntax_check: {artifact} from run {run_info["id"]} '
          f'({run_info.get("head_branch")} {str(run_info.get("head_sha", ""))[:10]}, {chosen.get("created_at")})')
    found: list[Path] = sorted(destination.rglob('compile_commands.json'))
    if not found:
        raise SetupError(f'{artifact} holds no compile_commands.json')
    return found[0]


def resource_include(clang: Path) -> str:
    completed: subprocess.CompletedProcess[str] = subprocess.run([str(clang), f'--target={TARGET}', '-print-resource-dir'],
                                                                 capture_output=True, text=True, check=False)
    directory: str = completed.stdout.strip()
    if completed.returncode != 0 or not (Path(directory) / 'include/stddef.h').is_file():
        raise SetupError(f'{clang} reports no resource directory ({directory})')
    return (Path(directory) / 'include').as_posix()


def first_error(output: str) -> str:
    line: str
    for line in output.splitlines():
        if FIRST_ERROR.search(line):
            return line.strip()
    lines: list[str] = [line.strip() for line in output.splitlines() if line.strip()]
    return lines[-1] if lines else 'failed with no output'


@dataclass
class Outcome:
    job: Job
    status: int
    output: str


def run_job(job: Job, directory: Path, timeout: int) -> Outcome:
    try:
        completed: subprocess.CompletedProcess[str] = subprocess.run(job.arguments, cwd=directory, capture_output=True,
                                                                     text=True, check=False, timeout=timeout)
    except subprocess.TimeoutExpired:
        return Outcome(job, 124, f'error: timed out after {timeout} s')
    return Outcome(job, completed.returncode, completed.stdout + completed.stderr)


def log_name(path: str) -> str:
    return re.sub(r'[^A-Za-z0-9._-]+', '_', path.strip('/'))[-150:] + '.log'


def default_checkout(source: Path, name: str, given: Path | None) -> Path | None:
    if given is not None:
        return given.resolve()
    if source.name == name:
        return source
    sibling: Path = source.parent / name
    return sibling.resolve() if sibling.is_dir() else None


def warn_gui_forms_pin(source: Path, gui_forms: Path) -> None:
    """A test cache's sources are the commit gui_forms.lock names; warn when
    the local gui_forms is another."""
    lock: Path = source / 'gui_forms.lock'
    if not lock.is_file():
        return
    pinned: re.Match[str] | None = re.search(r'^commit\s*=\s*"([0-9a-f]+)"', read_text(lock), re.MULTILINE)
    try:
        head: str = git(gui_forms, 'rev-parse', 'HEAD').strip()
    except SetupError:
        return
    if pinned is not None and not head.startswith(pinned.group(1)) and not pinned.group(1).startswith(head):
        print(f'win_syntax_check: warning: gui_forms.lock pins {pinned.group(1)[:12]}, '
              f'--gui-forms is at {head[:12]}; the test cache\'s sources map to that checkout')


def parse_arguments(argv: list[str] | None) -> argparse.Namespace:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('mode', choices=['stxlib', 'ci-commands'])
    parser.add_argument('--source', type=Path, help='the checkout under test (default: this directory\'s repository)')
    parser.add_argument('--stxlib', type=Path, help='STXlib checkout (default: --source, or its sibling stxlib)')
    parser.add_argument('--gui-forms', type=Path, help='GUI.Forms checkout (default: --source, or its sibling gui_forms)')
    parser.add_argument('--base', default='origin/main', help='changed files are those since this ref (default origin/main)')
    parser.add_argument('--all', action='store_true', help='run every entry')
    parser.add_argument('--jobs', type=int, default=os.cpu_count() or 4)
    parser.add_argument('--timeout', type=int, default=600, help='seconds per file')
    parser.add_argument('--work', type=Path, help='scratch folder (default <source>/.build/win-syntax)')
    parser.add_argument('--llvm', type=Path, default=LLVM_PREFIX)
    parser.add_argument('--lld', type=Path, default=LLD_PREFIX)
    parser.add_argument('-D', dest='definitions', action='append', default=[], metavar='NAME=VALUE',
                        help='stxlib: an extra CMake cache definition')
    parser.add_argument('--compile-commands', type=Path, help='ci-commands: a compile_commands.json from Windows CI')
    parser.add_argument('--fetch', action='store_true',
                        help='ci-commands: download the newest compile_commands artifact with gh (read-only)')
    parser.add_argument('--branch', help='ci-commands --fetch: only artifacts of runs on this branch')
    parser.add_argument('--log', type=Path, help='ci-commands: a CI log whose compile lines stand in for the export')
    parser.add_argument('--generated', type=Path,
                        help='ci-commands: <Mac gui_forms build>/generated for the generated headers')
    parser.add_argument('--stx-include', type=Path, action='append', default=[],
                        help='ci-commands: the stx package include folder (default <--generated>/../stx-package/stx/include)')
    parser.add_argument('--map', action='append', default=[], metavar='CI_PREFIX=LOCAL',
                        help='ci-commands: an extra path rule (a regular expression over the CI path), first')
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    arguments: argparse.Namespace = parse_arguments(argv)
    try:
        return check(arguments)
    except SetupError as error:
        print(f'win_syntax_check: {error}', file=sys.stderr)
        return 2


def check(arguments: argparse.Namespace) -> int:
    source: Path
    if arguments.source is not None:
        source = arguments.source.resolve()
    elif arguments.mode == 'stxlib' and arguments.stxlib is not None:
        source = arguments.stxlib.resolve()
    else:
        source = Path(git(Path.cwd(), 'rev-parse', '--show-toplevel').strip())
    stxlib: Path | None = default_checkout(source, 'stxlib', arguments.stxlib)
    gui_forms: Path | None = default_checkout(source, 'gui_forms', arguments.gui_forms)
    if stxlib is None:
        raise SetupError('no STXlib checkout: pass --stxlib')
    clang: Path = arguments.llvm / 'bin/clang'
    clangxx: Path = arguments.llvm / 'bin/clang++'
    if not clangxx.is_file():
        raise SetupError(f'no clang++ at {clangxx} (--llvm)')
    work: Path = (arguments.work or source / '.build/win-syntax').resolve()
    work.mkdir(parents=True, exist_ok=True)
    overlay: Path = make_overlay(arguments.llvm / 'include/c++/v1', stxlib / CONFIG_SITE, work / 'libcxx-overlay')

    windows: bool
    entries: list[dict[str, object]]
    locations: dict[str, list[str]] = {'stxlib': [stxlib.as_posix()], 'libcxx': [overlay.as_posix()],
                                       'repo:stxlib': [stxlib.as_posix()]}
    rules: list[Rule] = []
    if arguments.mode == 'stxlib':
        if gui_forms is None:
            raise SetupError('stxlib mode reads GUI.Forms\' toolchain: pass --gui-forms')
        if not (arguments.lld / 'bin/lld-link').is_file():
            raise SetupError(f'no lld-link at {arguments.lld}/bin (--lld)')
        commands: Path = configure_stxlib(stxlib, gui_forms, work, overlay, arguments.llvm, arguments.lld,
                                          arguments.definitions)
        entries = json.loads(commands.read_text(encoding='utf-8'))
        windows = False
    else:
        if gui_forms is not None:
            locations['repo:gui_forms'] = [gui_forms.as_posix()]
            warn_gui_forms_pin(source, gui_forms)
        try:
            locations['repo:' + github_repository(source).split('/')[1]] = [source.as_posix()]
        except SetupError:
            locations['repo:' + source.name] = [source.as_posix()]
        locations['resource'] = [resource_include(clang)]
        if arguments.generated is not None:
            generated: Path = arguments.generated.resolve()
            locations['generated'] = [generated.as_posix()]
            if not arguments.stx_include and (generated.parent / 'stx-package/stx/include').is_dir():
                arguments.stx_include = [generated.parent / 'stx-package/stx/include']
        if arguments.stx_include:
            locations['stx-include'] = [path.resolve().as_posix() for path in arguments.stx_include]
        index: int
        rule_text: str
        for index, rule_text in enumerate(arguments.map):
            pattern, _, local = rule_text.partition('=')
            locations[f'user:{index}'] = [Path(local).resolve().as_posix()]
            rules.append(Rule(pattern, f'user:{index}'))
        windows = True
        if arguments.log is not None:
            entries = log_entries(read_text(arguments.log))
        elif arguments.compile_commands is not None:
            entries = json.loads(arguments.compile_commands.read_text(encoding='utf-8'))
        elif arguments.fetch:
            slug: str = github_repository(source)
            artifact: str | None = ARTIFACTS.get(slug.split('/')[1])
            if artifact is None:
                raise SetupError(f'no compile_commands artifact is known for {slug}')
            entries = json.loads(fetch_compile_commands(slug, artifact, arguments.branch, work / 'artifact')
                                 .read_text(encoding='utf-8'))
        else:
            raise SetupError('ci-commands needs --compile-commands, --fetch or --log')
    paths: PathMap = PathMap(rules + DEFAULT_RULES, locations)

    changed: set[str] = set()
    included: set[str] = set()
    if not arguments.all:
        changed = changed_files(source, arguments.base)
        included = include_closure(changed, repository_includes(source))
    if windows:
        entries = entries + missing_entries(entries, paths, source, changed | included)
    jobs: list[Job]
    considered: int
    missing: list[str] = []
    jobs, considered = select_jobs(entries, windows, paths, clang.as_posix(), clangxx.as_posix(), source, changed,
                                   included, arguments.all, read_text, missing)
    if missing:
        print(f'win_syntax_check: {len(missing)} entries name files not here (skipped), e.g. {missing[0]}')
    if paths.unmapped:
        print('win_syntax_check: CI paths with no local folder (pass --generated, --stx-include or --map):')
        prefix: str
        for prefix in sorted(paths.unmapped)[:12]:
            print(f'  {prefix}')
    print(f'win_syntax_check: {len(jobs)} of {considered} files for {TARGET} '
          f'({arguments.mode}, {"all" if arguments.all else "changed since " + arguments.base + " or Windows"}), '
          f'{arguments.jobs} jobs')
    return run_jobs(jobs, work, arguments.jobs, arguments.timeout)


def missing_entries(entries: list[dict[str, object]], paths: PathMap, source: Path,
                    wanted: set[str]) -> list[dict[str, object]]:
    """Entries for the wanted sources the CI's commands do not name (a log
    names only what it printed; an export predates files added since), each
    on the flags of the named file nearest it in the tree."""
    recorded: list[tuple[str, dict[str, object]]] = []
    named: set[str] = set()
    entry: dict[str, object]
    for entry in entries:
        mapped: list[str] | None = paths.map(str(entry['file']))
        local: Path = Path(mapped[0] if mapped else str(entry['file']))
        try:
            relative: str = local.relative_to(source).as_posix()
        except ValueError:
            continue
        recorded.append((relative, entry))
        named.add(relative)
    extra: list[dict[str, object]] = []
    relative_path: str
    for relative_path in sorted(wanted - named):
        if Path(relative_path).suffix.lower() not in SOURCE_SUFFIXES or not (source / relative_path).is_file():
            continue
        nearest: tuple[str, dict[str, object]] | None = nearest_entry(recorded, relative_path)
        if nearest is not None:
            extra.append(template_entry(nearest[1], nearest[0], (source / relative_path).as_posix()))
    return extra


def run_jobs(jobs: list[Job], work: Path, parallel: int, timeout: int) -> int:
    logs: Path = work / 'logs'
    shutil.rmtree(logs, ignore_errors=True)
    logs.mkdir(parents=True)
    directory: Path = work / 'cwd'
    directory.mkdir(exist_ok=True)
    outcomes: list[Outcome]
    with ThreadPoolExecutor(max_workers=max(1, parallel)) as pool:
        outcomes = list(pool.map(lambda job: run_job(job, directory, timeout), jobs))
    failed: list[Outcome] = [outcome for outcome in outcomes if outcome.status != 0]
    outcome: Outcome
    for outcome in outcomes:
        (logs / log_name(outcome.job.file)).write_text(
            f'# {outcome.job.reason}' + (f'; flags of {outcome.job.templated}' if outcome.job.templated else '')
            + f'\n# {shlex.join(outcome.job.arguments)}\n# rc={outcome.status}\n{outcome.output}', encoding='utf-8')
    for outcome in failed:
        note: str = f' [flags of {outcome.job.templated}]' if outcome.job.templated else ''
        print(f'{outcome.job.file}{note}: {first_error(outcome.output)}')
    print(f'win_syntax_check: {len(failed)} failed, {len(outcomes) - len(failed)} passed; logs in {logs}')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
