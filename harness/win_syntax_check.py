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

CMake's precompile headers: the CI's -Xclang -include-pch is dropped (no
binary is ever made here) and its force-included <target>.dir/cmake_pch.hxx
is regenerated under <work>/pch/<target>/ as CMake writes it, from the
target's list in the source tree's CMake files (target_precompile_headers,
REUSE_FROM; a list set through a variable target applies to every target
without a literal one). A file uses its own target's header: the one its own
compile line names, or for a file that borrows a neighbour's line, the target
Ninja's progress line or the CMake source lists give it. A list that cannot be
resolved is a setup error for that file (exit 2), never a pass.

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
import hashlib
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
# libc++'s version macro for the pinned release (include/c++/v1/__config).
LIBCXX_VERSION: str = '220108'
TARGET: str = 'x86_64-pc-windows-msvc'
# --arch: the triple and CMAKE_SYSTEM_PROCESSOR of each Windows target (template_harness
# windows_target.py; windows-arm64, owner 2026-12-05).
ARCHES: dict[str, tuple[str, str]] = {'x64': (TARGET, 'AMD64'), 'arm64': ('aarch64-pc-windows-msvc', 'ARM64')}
CONFIG_SITE: str = 'tools/windows_libcxx/__config_site'
GUI_FORMS_TOOLCHAIN: str = 'cmake/llvm22-windows-msvc.cmake'
# The artifact each repository's Windows CI uploads (its workflow names it).
ARTIFACTS: dict[str, str] = {'gui_forms': 'gui-forms-compile-commands-windows-x64',
                             'gui_forms_tests': 'gui-forms-tests-compile-commands-windows-x64'}


def artifact_name(repository: str, arch: str) -> str | None:
    """The compile_commands artifact of a repository's Windows CI for an architecture, or None."""
    base: str | None = ARTIFACTS.get(repository)
    if base is None:
        return None
    result: str = base.removesuffix('-x64') + '-' + arch
    return result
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
LOG_COMPILE: re.Pattern[str] = re.compile(r'(?:"[^"]*clang(?:\+\+)?(?:\.exe)?"|\S*clang(?:\+\+)?(?:\.exe)?)\s+.*\s-c\s+\S+',
                                          re.IGNORECASE)
# Ninja's progress line: the object's target (CMakeFiles/<target>.dir/) and
# the source's path relative to the project's source folder.
LOG_PROGRESS: re.Pattern[str] = re.compile(r'Building (?:C|CXX) object CMakeFiles/(?P<target>[^/\s]+)\.dir/(?P<source>\S+)\.obj\b')
# A launcher's KEY=VALUE settings before the compiler (ccache 4.8 and later).
LAUNCHER_SETTING: re.Pattern[str] = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*=')
# CMake's precompile header: <build>/CMakeFiles/<target>.dir/cmake_pch[_<arch>].<h|hxx>.
PCH_HEADER: re.Pattern[str] = re.compile(r'/CMakeFiles/(?P<target>[^/]+)\.dir/(?P<name>cmake_pch(?:_[A-Za-z0-9]+)?\.(?:hxx|h))$',
                                         re.IGNORECASE)
# What CMake writes before the includes for a Clang compiler (CMAKE_PCH_PROLOGUE).
PCH_PROLOGUE: str = '#pragma clang system_header'
FIRST_ERROR: re.Pattern[str] = re.compile(r'(?:^|\s)(?:fatal )?error:')
WINDOWS_NAME: re.Pattern[str] = re.compile(r'(^|/)(windows|win32)(/|$)|_(windows|win32|win)\.[a-z+]+$')


class SetupError(Exception):
    """A missing tool, checkout or input: nothing was compiled."""


class PchError(Exception):
    """A target's precompile header list that the CMake sources do not give."""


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
    # The rest of a GUI.Forms build tree (gui_forms_forms/, gui_forms_controls/,
    # gui_forms_themes/: headers its host tools generate): the Mac build's.
    Rule(r'.*/\.build/[^/]+/gui-forms', 'build-root'),
    Rule(r'.*/test-cache/[^/]+/build', 'build-root'),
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


def rewrite_arguments(arguments: list[str], clang: str, clangxx: str, paths: PathMap,
                      pch: Callable[[str], str] | None = None) -> list[str] | None:
    """The syntax-only form of one compile line, or None when its driver is
    not a C or C++ compiler (a resource compiler, say). pch gives the local
    stand-in for a CI path to CMake's cmake_pch.hxx (it may raise PchError);
    without it such a path is mapped like any other."""
    remaining: list[str] = list(arguments)
    while remaining and driver_name(remaining[0]) in LAUNCHERS:
        remaining.pop(0)
        while remaining and LAUNCHER_SETTING.match(remaining[0]):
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
        # A precompiled header that this host never built. CMake's
        # cmake_pch.hxx is still force-included by the -include beside it,
        # regenerated here (pch) since the CI's build tree is not.
        if argument == '-Xclang' and following in ('-include-pch', '-emit-pch'):
            index += 4 if following == '-include-pch' else 2
            continue
        if argument.startswith('@') and argument.endswith('.modmap'):
            index += 1
            continue
        if pch is not None and argument == '-include' and following is not None and is_pch_header(following):
            result += [argument, pch(following)]
            index += 2
            continue
        if pch is not None and is_pch_header(argument):
            result.append(pch(argument))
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


def is_pch_header(path: str) -> bool:
    return WINDOWS_PATH.match(path) is not None and PCH_HEADER.search(path.replace('\\', '/')) is not None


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


def log_targets(text: str) -> dict[str, str]:
    """Each compiled source's own target, from Ninja's progress lines:
    source path (relative to the project's source folder) -> target."""
    targets: dict[str, str] = {}
    found: re.Match[str]
    for found in LOG_PROGRESS.finditer(text):
        source: str = found.group('source')
        if not source.startswith('__/'):
            targets.setdefault(source, found.group('target'))
    return targets


def template_entry(entry: dict[str, object], recorded_file: str, file: str, target: str | None) -> dict[str, object]:
    """entry's compile line for another file (a log names only the files it
    compiled; the others take the nearest one's flags). target is the file's
    own target, whose precompile header it takes; None when unknown."""
    arguments: list[str] = entry_arguments(entry, windows=True)
    position: int | None = source_argument(arguments)
    if position is not None:
        arguments[position] = file
    return {'directory': entry.get('directory', ''), 'file': file, 'arguments': arguments,
            'templated': recorded_file, 'target': target, 'target_unknown': target is None}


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
    relative; the first one when none shares a directory (a top-level folder
    the log names no file of, such as fuzz/)."""
    best: tuple[str, dict[str, object]] | None = candidates[0] if candidates else None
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
    # A setup error found for this file (its target's precompile header
    # list): reported, never compiled, and the run exits 2.
    error: str | None = None
    # Include folders on its line that are not on this machine (a build
    # tree's generated or fetched headers the Mac build lacks).
    missing_directories: list[str] = field(default_factory=list)

    @property
    def advisory(self) -> bool:
        """Compiled on a neighbour's flags, not its own CI line: its result
        is listed apart and never counts."""
        return self.templated is not None


# Generator expressions the flag model keeps (condition -> true), for the
# Windows target in Release; any other condition is false and its value
# dropped (the precompile header model refuses them instead).
GENEX_TRUE: frozenset[str] = frozenset({'COMPILE_LANGUAGE:CXX', 'CONFIG:Release', 'PLATFORM_ID:Windows',
                                        'CXX_COMPILER_ID:Clang', 'C_COMPILER_ID:Clang', '1', 'WIN32'})


def loose_genex(value: str, language: str = 'CXX') -> str:
    """value with generator expressions evaluated loosely (see GENEX_TRUE)."""
    pattern: re.Pattern[str] = re.compile(r'\$<([^<>]*)>')
    rounds: int
    for rounds in range(20):
        found: re.Match[str] | None = pattern.search(value)
        if found is None:
            break
        body: str = found.group(1)
        replacement: str
        head, _, rest = body.partition(':')
        if head in ('BUILD_INTERFACE', 'LINK_ONLY', 'BUILD_LOCAL_INTERFACE'):
            replacement = rest
        elif head in ('INSTALL_INTERFACE', 'TARGET_PROPERTY', 'TARGET_FILE', 'TARGET_OBJECTS'):
            replacement = ''
        elif body.startswith('COMPILE_LANGUAGE:'):
            replacement = '1' if language in rest.split(',') else '0'
        elif body.startswith(('CONFIG:', 'PLATFORM_ID:', 'CXX_COMPILER_ID:', 'C_COMPILER_ID:')):
            replacement = '1' if body in GENEX_TRUE else '0'
        elif head in ('1', '0') and ':' in body:
            replacement = rest if head == '1' else ''
        elif head == 'NOT':
            replacement = '0' if rest == '1' else '1'
        elif head == 'BOOL':
            replacement = '1' if rest not in ('', '0', 'OFF', 'FALSE', 'NO') else '0'
        else:
            replacement = ''
        value = value[:found.start()] + replacement + value[found.end():]
    return value


def cmake_list(value: str) -> list[str]:
    return [item for item in value.split(';') if item]


def strip_cmake_comments(text: str) -> str:
    """CMake text without # and #[[ ]] comments (quoted strings kept)."""
    result: list[str] = []
    quoted: bool = False
    index: int = 0
    length: int = len(text)
    while index < length:
        character: str = text[index]
        if character == '\\' and index + 1 < length:
            result.append(text[index:index + 2])
            index += 2
            continue
        if character == '"':
            quoted = not quoted
        elif character == '#' and not quoted:
            bracket: re.Match[str] | None = re.match(r'#\[(=*)\[', text[index:])
            if bracket is not None:
                end: int = text.find(']' + bracket.group(1) + ']', index)
                index = length if end < 0 else end + len(bracket.group(1)) + 2
            else:
                end = text.find('\n', index)
                index = length if end < 0 else end
            continue
        result.append(character)
        index += 1
    return ''.join(result)


def cmake_escape(character: str) -> str:
    """What CMake's escape sequence \\<character> stands for."""
    if character in 'ntr':
        return {'n': '\n', 't': '\t', 'r': '\r'}[character]
    if character == ';':
        return '\\;'
    if character.isalnum():
        return '\\' + character
    return character


def cmake_commands(text: str) -> list[tuple[str, list[str]]]:
    """Each command of a CMake file in order: (lower-case name, arguments
    with quotes removed). Parentheses nest; quoted arguments may hold any."""
    commands: list[tuple[str, list[str]]] = []
    clean: str = strip_cmake_comments(text)
    found: re.Match[str]
    position: int = 0
    pattern: re.Pattern[str] = re.compile(r'\b([A-Za-z_][A-Za-z0-9_]*)\s*\(')
    while True:
        match: re.Match[str] | None = pattern.search(clean, position)
        if match is None:
            break
        found = match
        index: int = found.end()
        depth: int = 1
        quoted: bool = False
        current: list[str] = []
        arguments: list[str] = []
        present: bool = False
        inner: bool = False
        while index < len(clean) and depth > 0:
            character: str = clean[index]
            if character == '\\' and index + 1 < len(clean):
                # CMake's escape sequences, in quoted and unquoted arguments
                # alike: \" is a quote, \\ a backslash, \n \t \r controls;
                # \; stays (a list's literal semicolon).
                current.append(cmake_escape(clean[index + 1]))
                if quoted or inner:
                    present = True
                index += 2
                continue
            if character == '"' and not quoted and not inner and not current and not present:
                # A quoted argument: its quotes are not part of it.
                quoted = True
                present = True
            elif character == '"' and quoted:
                quoted = False
            elif quoted:
                current.append(character)
            elif character == '"':
                # A quote inside an unquoted argument stays (CMake's legacy
                # form, as in NAME="value"), and so does the text it quotes.
                inner = not inner
                current.append(character)
            elif inner:
                current.append(character)
            elif character == '(':
                depth += 1
                current.append(character)
            elif character == ')':
                depth -= 1
                if depth > 0:
                    current.append(character)
            elif character.isspace():
                if present or current:
                    arguments.append(''.join(current))
                current, present = [], False
            else:
                current.append(character)
            index += 1
        if present or current:
            arguments.append(''.join(current))
        commands.append((found.group(1).lower(), arguments))
        position = index
    return commands


TARGET_KEYWORDS: frozenset[str] = frozenset({'STATIC', 'SHARED', 'MODULE', 'OBJECT', 'INTERFACE', 'EXCLUDE_FROM_ALL',
                                             'WIN32', 'MACOSX_BUNDLE', 'IMPORTED', 'ALIAS', 'GLOBAL', 'PRIVATE',
                                             'PUBLIC'})


@dataclass
class PchCall:
    """One target_precompile_headers list: its items with variables expanded
    (or the error expanding them), the folder relative items start from."""
    target: str
    items: list[str]
    directory: Path
    error: str | None = None


class PchResolver:
    """Targets' precompile header lists, read from a source tree's CMake
    files (target_precompile_headers, REUSE_FROM) without configuring it.

    A call that names its target literally gives that target's list. A call
    whose target is a variable (a function that groups targets at configure
    time, like gui_forms_tests' cmake/TestPrecompiledHeader.cmake) gives the
    list of every target without a literal one, when all such calls agree.
    Variables are those set() earlier in the same file, plus the source
    folders; CMAKE_CURRENT_SOURCE_DIR is a CMakeLists.txt's folder, and the
    tree's root in an included .cmake file. Anything else is a PchError."""

    def __init__(self, root: Path, files: dict[str, str], known: dict[str, str] | None = None) -> None:
        self.root: Path = root
        self.known: dict[str, str] = dict(known or {})
        self.literal: dict[str, list[PchCall]] = {}
        self.reuse: dict[str, str] = {}
        self.dynamic: list[PchCall] = []
        self.sources: dict[str, list[str]] = {}
        # The flag model of literal targets and sources, for files compiled
        # on a neighbour's line: link libraries, include folders (folder,
        # system), definitions, options; a source's own options/definitions.
        self.links: dict[str, list[str]] = {}
        self.include_directories: dict[str, list[tuple[str, bool]]] = {}
        self.definitions: dict[str, list[str]] = {}
        self.options: dict[str, list[str]] = {}
        self.source_options: dict[str, list[str]] = {}
        self.source_definitions: dict[str, list[str]] = {}
        # What reaches a target's consumers (PUBLIC, INTERFACE), and aliases.
        self.public_links: dict[str, list[str]] = {}
        self.public_include_directories: dict[str, list[tuple[str, bool]]] = {}
        self.public_definitions: dict[str, list[str]] = {}
        self.aliases: dict[str, str] = {}
        relative: str
        text: str
        for relative, text in sorted(files.items()):
            self.read(relative, text)

    def read(self, relative: str, text: str) -> None:
        path: Path = self.root / relative
        directory: Path = path.parent if path.name == 'CMakeLists.txt' else self.root
        variables: dict[str, str] = dict(self.known)
        variables.update({'CMAKE_CURRENT_SOURCE_DIR': directory.as_posix(),
                          'CMAKE_CURRENT_LIST_DIR': path.parent.as_posix(),
                          'CMAKE_SOURCE_DIR': self.root.as_posix(),
                          'PROJECT_SOURCE_DIR': self.root.as_posix()})
        name: str
        arguments: list[str]
        for name, arguments in cmake_commands(text):
            if name == 'set' and len(arguments) >= 2 and '${' not in arguments[0]:
                try:
                    variables[arguments[0]] = self.expand(arguments[1], variables)
                except PchError:
                    variables.pop(arguments[0], None)
            elif name in ('add_executable', 'add_library') and len(arguments) >= 3 and arguments[1] == 'ALIAS':
                self.aliases[arguments[0]] = arguments[2]
            elif name in ('add_executable', 'add_library', 'target_sources') and arguments and '${' not in arguments[0]:
                source: str
                for source in arguments[1:]:
                    if source in TARGET_KEYWORDS or '$' in source:
                        continue
                    try:
                        local: Path = Path(source) if Path(source).is_absolute() else directory / source
                        key: str = local.resolve().relative_to(self.root.resolve()).as_posix()
                    except ValueError:
                        continue
                    self.sources.setdefault(key, []).append(arguments[0])
            elif name == 'target_precompile_headers' and len(arguments) >= 2:
                self.record(arguments, variables, directory)
            elif name in ('target_link_libraries', 'target_include_directories', 'target_compile_definitions',
                          'target_compile_options') and arguments and '${' not in arguments[0]:
                self.record_flags(name, arguments, variables, directory)
            elif name == 'set_source_files_properties' and 'PROPERTIES' in arguments:
                self.record_source_properties(arguments, variables, directory)

    def loose(self, value: str, variables: dict[str, str]) -> str | None:
        """value with variables expanded, or None when one is unknown."""
        try:
            return self.expand(value, variables)
        except PchError:
            return None

    def record_flags(self, name: str, arguments: list[str], variables: dict[str, str], directory: Path) -> None:
        target: str = arguments[0]
        system: bool = 'SYSTEM' in arguments[1:3]
        # Usage requirements: items after PUBLIC or INTERFACE (and a plain
        # target_link_libraries) reach the target's consumers.
        public: bool = name == 'target_link_libraries'
        item: str
        for item in arguments[1:]:
            if item in ('PUBLIC', 'INTERFACE', 'LINK_PUBLIC', 'LINK_INTERFACE_LIBRARIES'):
                public = True
                continue
            if item in ('PRIVATE', 'LINK_PRIVATE'):
                public = False
                continue
            if item in ('SYSTEM', 'BEFORE', 'AFTER'):
                continue
            expanded: str | None = self.loose(item, variables)
            if expanded is None:
                continue
            value: str
            for value in cmake_list(loose_genex(expanded)):
                if name == 'target_link_libraries':
                    self.links.setdefault(target, []).append(value)
                    if public:
                        self.public_links.setdefault(target, []).append(value)
                elif name == 'target_include_directories':
                    folder: Path = Path(value) if Path(value).is_absolute() else directory / value
                    self.include_directories.setdefault(target, []).append((folder.as_posix(), system))
                    if public:
                        self.public_include_directories.setdefault(target, []).append((folder.as_posix(), system))
                elif name == 'target_compile_definitions':
                    self.definitions.setdefault(target, []).append(value.removeprefix('-D'))
                    if public:
                        self.public_definitions.setdefault(target, []).append(value.removeprefix('-D'))
                else:
                    self.options.setdefault(target, []).append(value.removeprefix('SHELL:'))

    def record_source_properties(self, arguments: list[str], variables: dict[str, str], directory: Path) -> None:
        split: int = arguments.index('PROPERTIES')
        files: list[str] = []
        source: str
        for source in arguments[:split]:
            if source in ('DIRECTORY', 'TARGET_DIRECTORY'):
                break
            local: Path = Path(source) if Path(source).is_absolute() else directory / source
            try:
                files.append(local.resolve().relative_to(self.root.resolve()).as_posix())
            except ValueError:
                continue
        pairs: list[str] = arguments[split + 1:]
        index: int
        for index in range(0, len(pairs) - 1, 2):
            expanded: str | None = self.loose(pairs[index + 1], variables)
            if expanded is None:
                continue
            values: list[str] = cmake_list(loose_genex(expanded))
            store: dict[str, list[str]] | None = {'COMPILE_OPTIONS': self.source_options,
                                                  'COMPILE_FLAGS': self.source_options,
                                                  'COMPILE_DEFINITIONS': self.source_definitions}.get(pairs[index])
            if store is None:
                continue
            if pairs[index] == 'COMPILE_FLAGS':
                values = [flag for value in values for flag in value.split()]
            relative: str
            for relative in files:
                store.setdefault(relative, []).extend(values)

    def record(self, arguments: list[str], variables: dict[str, str], directory: Path) -> None:
        target: str = arguments[0]
        dynamic: bool = '${' in target
        if arguments[1] == 'REUSE_FROM':
            if not dynamic and len(arguments) > 2 and '${' not in arguments[2]:
                self.reuse[target] = arguments[2]
            return
        items: list[str] = []
        error: str | None = None
        item: str
        for item in arguments[1:]:
            if item in ('PRIVATE', 'PUBLIC', 'INTERFACE'):
                continue
            try:
                items.append(self.expand(item, variables))
            except PchError as failure:
                error = str(failure)
        call: PchCall = PchCall(target, items, directory, error)
        if dynamic:
            self.dynamic.append(call)
        else:
            self.literal.setdefault(target, []).append(call)

    @staticmethod
    def expand(value: str, variables: dict[str, str]) -> str:
        """value with ${NAME} replaced (nested, ten rounds at most)."""
        reference: re.Pattern[str] = re.compile(r'\$\{([A-Za-z0-9_]+)\}')
        rounds: int
        for rounds in range(10):
            found: re.Match[str] | None = reference.search(value)
            if found is None:
                return value
            if found.group(1) not in variables:
                raise PchError(f'${{{found.group(1)}}} is not set where the list is')
            value = value[:found.start()] + variables[found.group(1)] + value[found.end():]
        raise PchError(f'variables nest too deep in {value}')

    def evaluate(self, call: PchCall, language: str) -> list[str]:
        """The call's include lines' operands for language (C or CXX)."""
        if call.error is not None:
            raise PchError(call.error)
        result: list[str] = []
        item: str
        for item in call.items:
            value: str = item
            while True:
                language_expression: re.Match[str] | None = re.search(
                    r'\$<\$<COMPILE_LANGUAGE:([A-Za-z,]+)>:([^<>]*)>', value)
                if language_expression is not None:
                    keep: str = language_expression.group(2) if language in language_expression.group(1).split(',') else ''
                    value = value[:language_expression.start()] + keep + value[language_expression.end():]
                    continue
                build: re.Match[str] | None = re.search(r'\$<BUILD_INTERFACE:([^<>]*)>', value)
                if build is not None:
                    value = value[:build.start()] + build.group(1) + value[build.end():]
                    continue
                install: re.Match[str] | None = re.search(r'\$<INSTALL_INTERFACE:[^<>]*>', value)
                if install is not None:
                    value = value[:install.start()] + value[install.end():]
                    continue
                break
            if '$<' in value:
                raise PchError(f'a generator expression this check does not evaluate: {item}')
            if not value:
                continue
            if value[0] in '<"':
                result.append(value)
                continue
            header: Path = Path(value) if Path(value).is_absolute() else call.directory / value
            if not header.is_file():
                raise PchError(f'its header {header} is not here')
            result.append(header.as_posix())
        return result

    def headers(self, target: str, language: str) -> list[str]:
        """target's precompile header list for language, or PchError."""
        seen: set[str] = set()
        while target in self.reuse and target not in seen:
            seen.add(target)
            target = self.reuse[target]
        if target in self.literal:
            listed: list[str] = []
            call: PchCall
            for call in self.literal[target]:
                listed += self.evaluate(call, language)
            if not listed:
                raise PchError(f'target {target}: its precompile header list is empty for {language}')
            return listed
        if not self.dynamic:
            raise PchError(f'target {target}: no precompile header list for it in the CMake sources')
        lists: list[list[str]] = [self.evaluate(call, language) for call in self.dynamic]
        distinct: list[list[str]] = [items for index, items in enumerate(lists) if items not in lists[:index]]
        if len(distinct) == 1 and not distinct[0]:
            raise PchError(f'target {target}: the precompile header list set through variables is empty for {language}')
        if len(distinct) != 1:
            raise PchError(f'target {target}: {len(distinct)} different precompile header lists are set '
                           f'through variables, and none names it')
        return distinct[0]

    def usage(self, libraries: list[str]) -> tuple[list[tuple[str, bool]], list[str], list[str]]:
        """(include folders, definitions, unknown libraries) that the
        libraries this tree defines give a consumer, through their PUBLIC and
        INTERFACE links; libraries it does not define are returned apart."""
        folders: list[tuple[str, bool]] = []
        definitions: list[str] = []
        unknown: list[str] = []
        seen: set[str] = set()
        pending: list[str] = list(libraries)
        while pending:
            library: str = pending.pop(0)
            library = self.aliases.get(library, library)
            if library in seen:
                continue
            seen.add(library)
            if library not in self.public_links and library not in self.public_include_directories \
                    and library not in self.public_definitions and library not in self.links:
                unknown.append(library)
                continue
            folders += self.public_include_directories.get(library, [])
            definitions += self.public_definitions.get(library, [])
            pending += self.public_links.get(library, [])
        return folders, definitions, unknown

    def targets_of(self, relative: str) -> list[str]:
        return list(self.sources.get(relative, []))


class TestCacheModel:
    """The usage requirements of GUI.Forms' targets as a test cache's
    GUIFormsTestCache.cmake records them raw (gui_forms tools/test_cache.py):
    INTERFACE_INCLUDE_DIRECTORIES, INTERFACE_SYSTEM_INCLUDE_DIRECTORIES,
    INTERFACE_COMPILE_DEFINITIONS, INTERFACE_COMPILE_OPTIONS and
    INTERFACE_LINK_LIBRARIES (followed), with the cache's placeholders
    replaced by the local source and build folders."""
    PROPERTY: re.Pattern[str] = re.compile(r'_gf_tc_property\((\S+) (\w+) \[==\[(.*?)\]==\]\)', re.DOTALL)
    ALIAS: re.Pattern[str] = re.compile(r'add_(?:library|executable)\(\s*(\S+)\s+ALIAS\s+(\S+)\s*\)')

    def __init__(self, text: str, source: str, binary: str) -> None:
        self.properties: dict[tuple[str, str], str] = {}
        self.aliases: dict[str, str] = {}
        found: re.Match[str]
        for found in self.PROPERTY.finditer(text):
            value: str = found.group(3).replace('@GF_TC_SOURCE@', source).replace('@GF_TC_BINARY@', binary)
            self.properties[(found.group(1), found.group(2))] = value
        for found in self.ALIAS.finditer(text):
            self.aliases[found.group(1)] = found.group(2)

    def known(self, target: str) -> bool:
        target = self.aliases.get(target, target)
        return any(key[0] == target for key in self.properties)

    def usage(self, libraries: list[str]) -> tuple[list[tuple[str, bool]], list[str], list[str]]:
        """(include folders with their system flag, definitions, options)
        of libraries and everything they link."""
        folders: list[tuple[str, bool]] = []
        definitions: list[str] = []
        options: list[str] = []
        seen: set[str] = set()
        pending: list[str] = list(libraries)
        while pending:
            library: str = self.aliases.get(pending[0], pending[0])
            pending.pop(0)
            if library in seen:
                continue
            seen.add(library)
            system: set[str] = set(cmake_list(loose_genex(self.properties.get((library, 'INTERFACE_SYSTEM_INCLUDE_DIRECTORIES'), ''))))
            folder: str
            for folder in cmake_list(loose_genex(self.properties.get((library, 'INTERFACE_INCLUDE_DIRECTORIES'), ''))):
                folders.append((folder, folder in system))
            for folder in sorted(system):
                folders.append((folder, True))
            definitions += cmake_list(loose_genex(self.properties.get((library, 'INTERFACE_COMPILE_DEFINITIONS'), '')))
            options += cmake_list(loose_genex(self.properties.get((library, 'INTERFACE_COMPILE_OPTIONS'), '')))
            pending += cmake_list(loose_genex(self.properties.get((library, 'INTERFACE_LINK_LIBRARIES'), '')))
        return folders, definitions, options


def borrowed_flags(relative: str, target: str | None, resolver: PchResolver,
                   cache: TestCacheModel | None,
                   replace: Callable[[str], list[str]] = lambda folder: [folder],
                   libraries_model: PchResolver | None = None) -> list[str]:
    """The flags a file's own target adds to a neighbour's line: its literal
    include folders, definitions and options, those of the libraries it links
    (from the test cache, when given), and the source's own properties. The
    CI's progress line names a shared runner's object library
    (<program>_objects); the program's CMake properties stand for it."""
    names: list[str] = []
    if target:
        names += [target, target.removesuffix('_objects')]
    names += resolver.targets_of(relative)
    folders: list[tuple[str, bool]] = []
    definitions: list[str] = []
    options: list[str] = []
    libraries: list[str] = []
    name: str
    for name in dict.fromkeys(names):
        folders += resolver.include_directories.get(name, [])
        definitions += resolver.definitions.get(name, [])
        options += resolver.options.get(name, [])
        libraries += resolver.links.get(name, [])
    if libraries_model is not None:
        # GUI.Forms' own CMake: gui_forms_lab's lab/include, the text
        # engine's shaping folder, the demo's lab_controls/include.
        from_source: tuple[list[tuple[str, bool]], list[str], list[str]] = libraries_model.usage(libraries)
        folders += from_source[0]
        definitions += from_source[1]
    if cache is not None:
        used: tuple[list[tuple[str, bool]], list[str], list[str]] = cache.usage(libraries)
        folders += used[0]
        definitions += used[1]
        options += used[2]
    definitions += resolver.source_definitions.get(relative, [])
    options += resolver.source_options.get(relative, [])
    flags: list[str] = []
    folder: str
    system: bool
    for folder, system in folders:
        local: str
        for local in replace(folder):
            flags += ['-isystem', local] if system else [f'-I{local}']
    flags += [f'-D{definition}' for definition in definitions]
    flags += options
    return flags


def folder_replacer(stxlib: Path | None, gui_forms: Path | None,
                    stx_include: list[str]) -> Callable[[str], list[str]]:
    """Include folders from a cache or package that hold another copy of
    STXlib's or GUI.Forms' public headers give way to the checkouts: a folder
    with a stxlib/ directory outside --stxlib becomes the stx include list
    (which starts with <stxlib>/include), and one with a gui_forms/ directory
    outside --gui-forms becomes <gui_forms>/include."""
    def under(folder: Path, root: Path | None) -> bool:
        return root is not None and (folder == root or root in folder.parents)

    def replace(folder: str) -> list[str]:
        path: Path = Path(folder)
        if stxlib is not None and (path / 'stxlib').is_dir() and not under(path, stxlib):
            return list(stx_include) or [(stxlib / 'include').as_posix()]
        if gui_forms is not None and (path / 'gui_forms').is_dir() and not under(path, gui_forms):
            return [(gui_forms / 'include').as_posix()]
        return [folder]
    return replace


def pch_text(headers: list[str], language: str) -> str:
    """What CMake writes into cmake_pch.hxx (cmake_pch.h for C)."""
    lines: list[str] = ['/* generated by CMake */', '', PCH_PROLOGUE]
    if language == 'CXX':
        lines.append('#ifdef __cplusplus')
    header: str
    for header in headers:
        lines.append(f'#include {header}' if header[0] in '<"' else f'#include "{header}"')
    if language == 'CXX':
        lines.append('#endif // __cplusplus')
    return '\n'.join(lines) + '\n'


class PchWriter:
    """Writes each target's cmake_pch.hxx under <work>/pch/<target>/, the
    stand-in for the CI build tree's; never a precompiled binary."""

    def __init__(self, resolver: PchResolver, folder: Path) -> None:
        self.resolver: PchResolver = resolver
        self.folder: Path = folder

    def header(self, ci_path: str, own_target: str | None, unknown: bool) -> str:
        found: re.Match[str] | None = PCH_HEADER.search(ci_path.replace('\\', '/'))
        assert found is not None
        if unknown:
            raise PchError(f'the borrowed line force-includes {found.group("target")}\'s precompile header, '
                           'and no CMake target lists this file, so its own is unknown')
        target: str = own_target or found.group('target')
        name: str = found.group('name')
        language: str = 'C' if name.lower().endswith('.h') else 'CXX'
        text: str = pch_text(self.resolver.headers(target, language), language)
        path: Path = self.folder / target / name
        if not path.is_file() or read_text(path) != text:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8')
        return path.as_posix()


def select_jobs(entries: list[dict[str, object]], windows: bool, paths: PathMap, clang: str, clangxx: str,
                source: Path, changed: set[str], included: set[str], every: bool,
                read: Callable[[Path], str], missing: list[str],
                pch: PchWriter | None = None) -> tuple[list[Job], int]:
    """The jobs to run (one per file, the first entry's flags) and how many
    entries were considered; files with no local copy go to missing. A file
    whose precompile header cannot be resolved becomes a job with an error."""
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
        raw: list[str] = entry_arguments(entry, windows)
        if rewrite_arguments(raw, clang, clangxx, PathMap(paths.rules, paths.locations)) is None:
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
        own: object = entry.get('target')
        unknown: bool = bool(entry.get('target_unknown'))
        writer: Callable[[str], str] | None = None
        if pch is not None:
            writer = lambda ci_path, own=own, unknown=unknown: pch.header(ci_path, str(own) if own else None, unknown)
        try:
            arguments: list[str] | None = rewrite_arguments(raw, clang, clangxx, paths, writer)
        except PchError as failure:
            jobs.append(Job(local, [], reason, str(templated) if templated else None, f'setup error: {failure}'))
            continue
        assert arguments is not None
        extra: object = entry.get('extra_arguments')
        if isinstance(extra, list) and extra:
            present: set[str] = set(arguments)
            added: list[str] = []
            index: int = 0
            while index < len(extra):
                flag: str = str(extra[index])
                if flag == '-isystem' and index + 1 < len(extra):
                    if str(extra[index + 1]) not in present:
                        added += [flag, str(extra[index + 1])]
                    index += 2
                    continue
                if flag not in present:
                    added.append(flag)
                index += 1
            arguments = arguments[:-len(ADDED)] + added + ADDED
        jobs.append(Job(local, arguments, reason, str(templated) if templated else None,
                        missing_directories=absent_include_directories(arguments)))
    return jobs, considered


def absent_include_directories(arguments: list[str]) -> list[str]:
    """The include folders an argument list names that do not exist here."""
    folders: list[str] = []
    index: int
    for index, argument in enumerate(arguments):
        folder: str | None = None
        if argument in INCLUDE_DIRECTORY_FLAGS and index + 1 < len(arguments):
            folder = arguments[index + 1]
        elif argument.startswith('-I') and len(argument) > 2:
            folder = argument[2:]
        if folder is not None and not Path(folder).is_dir():
            folders.append(folder)
    return folders


# The missing header in clang's "file not found" error.
MISSING_HEADER: re.Pattern[str] = re.compile(r"'([^']+)' file not found")


def environment_gap(outcome_output: str, job: Job, tracked: set[str]) -> str | None:
    """The header a failure is missing when it is generated or fetched, not
    the code's fault: clang cannot find it, no checkout tracks a file of that
    name, and the line names an include folder that is not here. None
    otherwise (a real finding)."""
    found: re.Match[str] | None = MISSING_HEADER.search(first_error(outcome_output))
    if found is None or not job.missing_directories:
        return None
    if Path(found.group(1)).name in tracked:
        return None
    return found.group(1)


def tracked_names(repositories: list[Path]) -> set[str]:
    """The file names every checkout tracks."""
    names: set[str] = set()
    repository: Path
    for repository in repositories:
        try:
            names |= {Path(path).name for path in git(repository, 'ls-files').splitlines()}
        except SetupError:
            continue
    return names


def miniaudio_pin(gui_forms: Path) -> str | None:
    """The SHA-256 of miniaudio.h (LF line ends) that GUI.Forms' cmake/Audio.cmake pins."""
    found: re.Match[str] | None = re.search(r'_gui_audio_hash STREQUAL "([0-9a-f]{64})"',
                                            read_text(gui_forms / 'cmake/Audio.cmake'))
    return found.group(1) if found else None


def local_miniaudio(gui_forms: Path, build_root: Path | None) -> Path | None:
    """A miniaudio tree here at GUI.Forms' pin, never downloaded: the
    checkout's third_party/miniaudio (as a source SDK and CI hold it), else the
    Mac build's FetchContent copy. Checked against the pinned header digest."""
    pin: str | None = miniaudio_pin(gui_forms)
    candidates: list[Path] = [gui_forms / 'third_party/miniaudio']
    if build_root is not None:
        candidates.append(build_root / '_deps/gui_forms_miniaudio-src')
    candidate: Path
    for candidate in candidates:
        header: Path = candidate / 'miniaudio.h'
        if not header.is_file():
            continue
        digest: str = hashlib.sha256(read_text(header).replace('\r\n', '\n').encode('utf-8')).hexdigest()
        if pin is None or digest == pin:
            return candidate
    return None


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


def find_lld_link(llvm: Path, lld: Path | None) -> Path | None:
    """lld-link in the order GUI.Forms' cmake/llvm22-windows-msvc.cmake and
    tools/own_runtime.py search: --lld (a prefix with bin/lld-link, or the
    program); GUI_FORMS_LLD_LINK; beside clang (<llvm>/bin); Homebrew's lld@22
    keg beside llvm@22 (<prefix>/opt/llvm@22 -> <prefix>/opt/lld@22, also
    from <prefix>/Cellar/llvm@22/<version>); then PATH. None when absent."""
    if lld is not None:
        return lld if lld.is_file() else lld / 'bin/lld-link'
    given: str = os.environ.get('GUI_FORMS_LLD_LINK', '')
    if given:
        return Path(given)
    real: Path = llvm.resolve()
    candidates: list[Path] = [llvm / 'bin/lld-link', real / 'bin/lld-link', llvm.parent / 'lld@22/bin/lld-link']
    if len(real.parents) >= 3:
        candidates.append(real.parents[2] / 'opt/lld@22/bin/lld-link')
    candidate: Path
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    on_path: str | None = shutil.which('lld-link')
    return Path(on_path) if on_path else None


def cross_wrapper(path: Path, toolchain: Path, llvm: Path, lld_link: Path, arch: str = 'x64') -> Path:
    """A toolchain file naming the Windows system and this host's llvm@22 and
    lld-link, then reading GUI.Forms' toolchain. The tools are cache entries
    set here, as tools/own_runtime.py's cross wrappers set them, not on the
    command line: every try_compile project rereads this file with a fresh
    cache, and a -D still wins (no FORCE)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('# Written by template_harness harness/win_syntax_check.py.\n'
                    'set(CMAKE_SYSTEM_NAME Windows)\n'
                    f'set(CMAKE_SYSTEM_PROCESSOR {ARCHES[arch][1]})\n'
                    f'set(GUI_FORMS_WINDOWS_ARCH {arch} CACHE STRING "Windows target architecture")\n'
                    f'set(_gf_clang "{(llvm / "bin/clang").as_posix()}" CACHE FILEPATH "LLVM C driver")\n'
                    f'set(_gf_clangxx "{(llvm / "bin/clang++").as_posix()}" CACHE FILEPATH "LLVM C++ driver")\n'
                    f'set(_gf_lld_link "{lld_link.as_posix()}" CACHE FILEPATH "LLVM COFF linker")\n'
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


def configure_stxlib(stxlib: Path, gui_forms: Path, work: Path, overlay: Path, llvm: Path, lld_link: Path,
                     definitions: list[str], arch: str = 'x64') -> Path:
    toolchain: Path = gui_forms / GUI_FORMS_TOOLCHAIN
    if not toolchain.is_file():
        raise SetupError(f'no {GUI_FORMS_TOOLCHAIN} in {gui_forms} (--gui-forms)')
    wrapper: Path = cross_wrapper(work / 'windows-cross.cmake', toolchain, llvm, lld_link, arch)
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


# STXlib sources its Windows target never compiles: the C reference models
# the conformance tests compare against (POSIX threads; GenMC inputs).
STXLIB_EXCLUDED: re.Pattern[str] = re.compile(r'^tests/reference/')


def stxlib_excluded(stxlib: Path, file: str) -> bool:
    try:
        relative: str = Path(file).resolve().relative_to(stxlib.resolve()).as_posix()
    except ValueError:
        return False
    return STXLIB_EXCLUDED.match(relative) is not None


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


def resource_include(clang: Path, target: str = TARGET) -> str:
    completed: subprocess.CompletedProcess[str] = subprocess.run([str(clang), f'--target={target}', '-print-resource-dir'],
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
    parser.add_argument('--arch', choices=sorted(ARCHES), default='x64',
                        help='the Windows target: x64 (x86_64-pc-windows-msvc) or arm64 (aarch64-pc-windows-msvc)')
    parser.add_argument('--lld', type=Path, help='lld-link, or a prefix with bin/lld-link (default: beside clang, '
                        'GUI_FORMS_LLD_LINK, Homebrew\'s lld@22 beside --llvm, then PATH)')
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
    parser.add_argument('--test-cache', type=Path,
                        help='ci-commands: an unpacked GUI.Forms test cache whose GUIFormsTestCache.cmake gives the '
                             'linked libraries\' usage requirements to files on borrowed lines')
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
    logged_targets: dict[str, str] = {}
    locations: dict[str, list[str]] = {'stxlib': [stxlib.as_posix()], 'libcxx': [overlay.as_posix()],
                                       'repo:stxlib': [stxlib.as_posix()]}
    rules: list[Rule] = []
    if arguments.mode == 'stxlib':
        if gui_forms is None:
            raise SetupError('stxlib mode reads GUI.Forms\' toolchain: pass --gui-forms')
        lld_link: Path | None = find_lld_link(arguments.llvm, arguments.lld)
        if lld_link is None or not lld_link.is_file():
            looked: str = str(lld_link) if lld_link else "beside clang, in lld@22 beside --llvm and on PATH"
            raise SetupError(f'no lld-link ({looked}): install Homebrew\'s lld@22, or pass --lld or set '
                             'GUI_FORMS_LLD_LINK')
        # GUI.Forms' Windows build compiles STXlib as stx's subproject, its
        # tests off; STXLIB_TESTS=ON (with -D) adds them, the C reference
        # models under tests/reference/ excluded (they call pthreads).
        definitions: list[str] = list(arguments.definitions)
        if not any(definition.startswith('STXLIB_TESTS=') for definition in definitions):
            definitions.append('STXLIB_TESTS=OFF')
        commands: Path = configure_stxlib(stxlib, gui_forms, work, overlay, arguments.llvm, lld_link,
                                          definitions, arguments.arch)
        entries = [entry for entry in json.loads(commands.read_text(encoding='utf-8'))
                   if not stxlib_excluded(stxlib, str(entry.get('file', '')))]
        windows = False
    else:
        if gui_forms is not None:
            locations['repo:gui_forms'] = [gui_forms.as_posix()]
            warn_gui_forms_pin(source, gui_forms)
        try:
            locations['repo:' + github_repository(source).split('/')[1]] = [source.as_posix()]
        except SetupError:
            locations['repo:' + source.name] = [source.as_posix()]
        locations['resource'] = [resource_include(clang, ARCHES[arguments.arch][0])]
        if arguments.generated is not None:
            generated: Path = arguments.generated.resolve()
            locations['generated'] = [generated.as_posix()]
            locations['build-root'] = [generated.parent.as_posix()]
            if not arguments.stx_include and (generated.parent / 'stx-package/stx/include').is_dir():
                arguments.stx_include = [generated.parent / 'stx-package/stx/include']
        # The checkout's STXlib headers come before any packaged copy (a
        # cached stx package holds the STXlib the CI's pin took, older than
        # the batch's).
        locations['stx-include'] = [(stxlib / 'include').as_posix()] + [
            path.resolve().as_posix() for path in arguments.stx_include]
        index: int
        rule_text: str
        for index, rule_text in enumerate(arguments.map):
            pattern, _, local = rule_text.partition('=')
            locations[f'user:{index}'] = [Path(local).resolve().as_posix()]
            rules.append(Rule(pattern, f'user:{index}'))
        # miniaudio is fetched, not tracked: a local copy at the pin, after --map.
        if gui_forms is not None:
            build_root: Path | None = arguments.generated.resolve().parent if arguments.generated else None
            miniaudio: Path | None = local_miniaudio(gui_forms, build_root)
            if miniaudio is not None and miniaudio != gui_forms / 'third_party/miniaudio':
                locations['miniaudio'] = [miniaudio.as_posix()]
                rules.append(Rule(r'.*/third_party/miniaudio', 'miniaudio'))
        windows = True
        if arguments.log is not None:
            log_text: str = read_text(arguments.log)
            entries = log_entries(log_text)
            logged_targets = log_targets(log_text)
        elif arguments.compile_commands is not None:
            entries = json.loads(arguments.compile_commands.read_text(encoding='utf-8'))
        elif arguments.fetch:
            slug: str = github_repository(source)
            artifact: str | None = artifact_name(slug.split('/')[1], arguments.arch)
            if artifact is None:
                raise SetupError(f'no compile_commands artifact is known for {slug}')
            entries = json.loads(fetch_compile_commands(slug, artifact, arguments.branch, work / 'artifact')
                                 .read_text(encoding='utf-8'))
        else:
            raise SetupError('ci-commands needs --compile-commands, --fetch or --log')
    paths: PathMap = PathMap(rules + DEFAULT_RULES, locations)
    if windows and not has_compile_lines(entries):
        repository: str = source.name
        try:
            repository = github_repository(source)
        except SetupError:
            pass
        raise SetupError(f'no compile commands for {repository}: the input holds no C or C++ compile line '
                         '(a log whose build failed no compile prints none). Land the compile_commands export '
                         '(gui_forms/gui_forms_tests claude/win-syntax) and use --fetch, or use stxlib mode; '
                         '0 files is not a clean result')
    writer: PchWriter | None = None
    resolver: PchResolver | None = None
    cache: TestCacheModel | None = None
    if windows:
        known: dict[str, str] = {}
        if gui_forms is not None:
            known['GUI_FORMS_SOURCE_DIR'] = gui_forms.as_posix()
        if 'generated' in locations:
            known['GUI_FORMS_BINARY_DIR'] = Path(locations['generated'][0]).parent.as_posix()
        resolver = PchResolver(source, cmake_files(source), known)
        writer = PchWriter(resolver, work / 'pch')
        if arguments.test_cache is not None:
            loader: Path = arguments.test_cache.resolve() / 'GUIFormsTestCache.cmake'
            if not loader.is_file():
                raise SetupError(f'no GUIFormsTestCache.cmake in {arguments.test_cache} (--test-cache)')
            cache = TestCacheModel(read_text(loader),
                                   known.get('GUI_FORMS_SOURCE_DIR', (loader.parent / 'source').as_posix()),
                                   known.get('GUI_FORMS_BINARY_DIR', (loader.parent / 'build').as_posix()))

    changed: set[str] = set()
    included: set[str] = set()
    if not arguments.all:
        changed = changed_files(source, arguments.base)
        included = include_closure(changed, repository_includes(source))
    skipped: list[str] = []
    replace: Callable[[str], list[str]] = folder_replacer(stxlib, gui_forms, locations.get('stx-include', []))
    libraries: PchResolver | None = None
    if windows and gui_forms is not None and gui_forms != source:
        libraries = PchResolver(gui_forms, cmake_files(gui_forms),
                                {'GUI_FORMS_SOURCE_DIR': gui_forms.as_posix()})
    if windows and resolver is not None:
        model: PchResolver = resolver
        entries = entries + missing_entries(
            entries, paths, source, changed | included, target_finder(resolver, logged_targets),
            set(logged_targets) if arguments.log is not None else None,
            lambda relative, target: borrowed_flags(relative, target, model, cache, replace, libraries), skipped)
    if skipped:
        print(f'win_syntax_check: {len(skipped)} changed or Windows sources skipped:')
        note: str
        for note in skipped:
            print(f'  {note}')
    jobs: list[Job]
    considered: int
    missing: list[str] = []
    jobs, considered = select_jobs(entries, windows, paths, clang.as_posix(), clangxx.as_posix(), source, changed,
                                   included, arguments.all, read_text, missing, writer)
    if missing:
        print(f'win_syntax_check: {len(missing)} entries name files not here (skipped), e.g. {missing[0]}')
    if paths.unmapped:
        print('win_syntax_check: CI paths with no local folder (pass --generated, --stx-include or --map):')
        prefix: str
        for prefix in sorted(paths.unmapped)[:12]:
            print(f'  {prefix}')
    print(f'win_syntax_check: {len(jobs)} of {considered} files for {ARCHES[arguments.arch][0]} '
          f'({arguments.mode}, {"all" if arguments.all else "changed since " + arguments.base + " or Windows"}), '
          f'{arguments.jobs} jobs')
    tracked: set[str] = tracked_names([path for path in (source, gui_forms, stxlib) if path is not None])
    return run_jobs(jobs, work, arguments.jobs, arguments.timeout, tracked)


def cmake_files(repository: Path) -> dict[str, str]:
    """Every tracked CMakeLists.txt and .cmake file's text."""
    return {path: read_text(repository / path) for path in git(repository, 'ls-files').splitlines()
            if Path(path).name == 'CMakeLists.txt' or path.endswith('.cmake')}


def target_finder(resolver: PchResolver, logged: dict[str, str]) -> Callable[[str], str | None]:
    """A source's own target: the log's progress line, else the one CMake
    target that lists it (None when none or several do)."""
    def find(relative: str) -> str | None:
        if relative in logged:
            return logged[relative]
        targets: list[str] = resolver.targets_of(relative)
        return targets[0] if len(set(targets)) == 1 else None
    return find


def compiler_driver(entry: dict[str, object]) -> str:
    """The driver of an entry's line, after any launcher and its settings."""
    arguments: list[str] = entry_arguments(entry, windows=True)
    argument: str
    for argument in arguments:
        if driver_name(argument) not in LAUNCHERS and not LAUNCHER_SETTING.match(argument):
            return driver_name(argument)
    return ''


def has_compile_lines(entries: list[dict[str, object]]) -> bool:
    """Whether any entry is a C or C++ compile line."""
    driver: str
    for driver in map(compiler_driver, entries):
        if driver in C_DRIVERS or driver in CXX_DRIVERS or driver.endswith(('clang', 'clang++')):
            return True
    return False


def is_c_line(entry: dict[str, object]) -> bool:
    driver: str = compiler_driver(entry)
    return driver in C_DRIVERS or (driver.endswith('clang') and not driver.endswith('clang++'))


def missing_entries(entries: list[dict[str, object]], paths: PathMap, source: Path, wanted: set[str],
                    target_of: Callable[[str], str | None] = lambda relative: None,
                    compiled: set[str] | None = None,
                    flags_of: Callable[[str, str | None], list[str]] | None = None,
                    skipped: list[str] | None = None) -> list[dict[str, object]]:
    """Entries for the wanted sources the CI's commands do not name (a log
    names only what it printed; an export predates files added since), each
    on the flags of the named file nearest it in the tree (a C file only on a
    C line), its own target (target_of) for the precompile header, and the
    flags its target adds (flags_of). A file the Windows build does not
    compile is skipped with a note: with a log, one without a progress line
    (compiled); otherwise one no CMake target lists."""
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
    notes: list[str] = skipped if skipped is not None else []
    relative_path: str
    for relative_path in sorted(wanted - named):
        if Path(relative_path).suffix.lower() not in SOURCE_SUFFIXES or not (source / relative_path).is_file():
            continue
        target: str | None = target_of(relative_path)
        if compiled is not None and relative_path not in compiled:
            notes.append(f'{relative_path}: not compiled by the Windows build (no progress line in the log)')
            continue
        if compiled is None and target is None:
            notes.append(f'{relative_path}: no CMake target lists it (a fixture or an example input?)')
            continue
        is_c: bool = Path(relative_path).suffix.lower() == '.c'
        candidates: list[tuple[str, dict[str, object]]] = [
            candidate for candidate in recorded if is_c_line(candidate[1]) == is_c]
        nearest: tuple[str, dict[str, object]] | None = nearest_entry(candidates, relative_path)
        if nearest is None:
            notes.append(f'{relative_path}: no {"C" if is_c else "C++"} line to borrow flags from')
            continue
        made: dict[str, object] = template_entry(nearest[1], nearest[0], (source / relative_path).as_posix(), target)
        if flags_of is not None:
            made['extra_arguments'] = flags_of(relative_path, target)
        extra.append(made)
    return extra


def run_jobs(jobs: list[Job], work: Path, parallel: int, timeout: int, tracked: set[str] | None = None) -> int:
    logs: Path = work / 'logs'
    shutil.rmtree(logs, ignore_errors=True)
    logs.mkdir(parents=True)
    directory: Path = work / 'cwd'
    directory.mkdir(exist_ok=True)
    outcomes: list[Outcome]
    broken: list[Job] = [job for job in jobs if job.error is not None]
    runnable: list[Job] = [job for job in jobs if job.error is None]
    with ThreadPoolExecutor(max_workers=max(1, parallel)) as pool:
        outcomes = list(pool.map(lambda job: run_job(job, directory, timeout), runnable))
    failed: list[Outcome] = [outcome for outcome in outcomes if outcome.status != 0]
    outcome: Outcome
    for outcome in outcomes:
        (logs / log_name(outcome.job.file)).write_text(
            f'# {outcome.job.reason}' + (f'; flags of {outcome.job.templated}' if outcome.job.templated else '')
            + f'\n# {shlex.join(outcome.job.arguments)}\n# rc={outcome.status}\n{outcome.output}', encoding='utf-8')
    gaps: dict[str, int] = {}
    findings: list[Outcome] = []
    for outcome in failed:
        if outcome.job.advisory:
            continue
        gap: str | None = environment_gap(outcome.output, outcome.job, tracked) if tracked is not None else None
        if gap is None:
            findings.append(outcome)
        else:
            gaps[gap] = gaps.get(gap, 0) + 1
    setup: list[Job] = [job for job in broken if not job.advisory]
    advisory_failed: list[Outcome] = [outcome for outcome in failed if outcome.job.advisory]
    advisory_broken: list[Job] = [job for job in broken if job.advisory]
    job: Job
    if findings or setup:
        print('Findings (each file on its own CI compile line):')
    for outcome in findings:
        print(f'  {outcome.job.file}: {first_error(outcome.output)}')
    for job in setup:
        print(f'  {job.file}: {job.error}')
    if advisory_failed or advisory_broken:
        print('Advisory, not counted (files the CI\'s lines do not name, compiled on a neighbour\'s line '
              'with their own target\'s flags added; a failure here may be the flags, not the code):')
    for outcome in advisory_failed:
        print(f'  {outcome.job.file} [flags of {outcome.job.templated}]: {first_error(outcome.output)}')
    for job in advisory_broken:
        print(f'  {job.file} [flags of {job.templated}]: {job.error}')
    if gaps:
        print('Setup notes (not findings; these files were not checked):')
        header: str
        count: int
        for header, count in sorted(gaps.items()):
            print(f'  generated or fetched header missing: {header} ({count} files); '
                  'build gui_forms on the Mac first (its build tree is --generated\'s parent) or pass --map')
    own: int = sum(1 for outcome in outcomes if not outcome.job.advisory)
    borrowed: int = len(outcomes) - own
    print(f'win_syntax_check: {len(findings)} of {own} files on their own lines failed'
          + (f', {len(setup)} setup errors' if setup else '')
          + (f', {sum(gaps.values())} not checked (missing generated or fetched headers)' if gaps else '')
          + (f'; advisory: {len(advisory_failed)} of {borrowed} failed' if borrowed or advisory_broken else '')
          + (f', {len(advisory_broken)} not run' if advisory_broken else '') + f'; logs in {logs}')
    if setup:
        return 2
    if findings:
        return 1
    # Files a missing generated or fetched header left unchecked: not clean.
    return 2 if gaps else 0


if __name__ == '__main__':
    sys.exit(main())
