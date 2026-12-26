"""An application's in-house build over a tapeout (tapeout.py): link GUI.Forms as it was built and kept, compile the
application's own sources, package with the application's own packager.

An application keeps a short script that describes itself and calls main():

    import tapeout_app
    APP = tapeout_app.App(name='example', root=ROOT, targets=('example',), options=configure_options,
                          package=package_commands)
    raise SystemExit(tapeout_app.main(APP))

With no --target the build runs for each of the application's platforms in
turn, each with every processor; a target that fails is named, the others go
on, and the command fails at the end naming them. Each first ensures the
tapeout for the application's GUI.Forms pin (tapeout.py ensure): the cache's,
or one built in its kept folder, which compiles only what changed since its
last build. The application's own build fails when Ninja's log shows that a
source of GUI.Forms, stx or STXlib was compiled in it, whatever a cache made
of it. What an
installed SDK gives a program to compile as its own (share/GUIForms: the
program's allocator and its link page) is the program's.

A macOS application is built like any other, on the host that builds them all: the entry holds
STXlib's generated declarations of Apple's libraries, the files that link by
name, and the toolchain file, so no Apple SDK is read, on a Mac either. The
build refuses to go on unless the compiler, the C++ runtime, the declarations
and the deployment target are the entry's. Its packages are left to Apple's
tools: the packager's codesign, ditto and pkgbuild calls are written down
(macos_package.py), and the output is one archive for the worker that makes
them (macos_worker.py, macos_release.py).
"""
from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
from typing import Any

import macos_package
from macos_worker import MACH_O_64
import tapeout
from tapeout import TapeoutError
from tapeout_store import StoreError, held, read_record

# In the build directory: the entry it was last built over, and the mark that this tool made the folder.
MARKER_NAME: str = 'tapeout-entry.txt'
# Beside the build directory: the entry's SDK and this host's tools, at paths that stay when the entry changes.
FIXED_SUFFIX: str = '.tapeout'
TOOLCHAIN_FILE: str = 'tapeout-toolchain.cmake'
RECEIPT_NAME: str = 'tapeout.json'
# In the build directory: what the SDK is, without the host that built it, for a packager that ships a record of it.
SDK_RECORD_NAME: str = 'tapeout-sdk.json'
BINARY_TOOLS: str = 'binary-tools'
# What a toolkit checkout has at its root, and an installed SDK does not.
TOOLKIT_ROOTS: tuple[tuple[str, ...], ...] = (('CMakeLists.txt', 'include/gui_forms'), ('CMakeLists.txt', 'include/stxlib'),
                                              ('stxlib.lock', 'stx_zlib'))
FETCHED_TOOLKIT: tuple[str, ...] = ('gui_forms', 'stx')
# Names this folder to the applications' scripts: their in-house build finds this module through it, and their
# macOS packagers the audit beside it.
FOLDER_VARIABLE: str = 'HARNESS_TAPEOUT_TOOLS'
# A Mach-O file's type (bytes 12 to 15): a program.
MH_EXECUTE: bytes = b'\x02\x00\x00\x00'
# An ELF file's machine (e_machine, bytes 18 and 19), its library folder and its Debian architecture.
ELF_MACHINES: dict[str, int] = {'linux-x64': 0x3E, 'linux-arm64': 0xB7}
LIBRARY_FOLDERS: dict[str, tuple[str, ...]] = {
    'linux-x64': ('usr/lib/x86_64-linux-gnu', 'usr/lib64'), 'linux-arm64': ('usr/lib/aarch64-linux-gnu', 'usr/lib')}
# The C library's shared objects, all in libc6, and the package of every other library GUI.Forms' Linux host links.
C_LIBRARY: re.Pattern[str] = re.compile(r'lib(?:c|m|dl|pthread|rt|resolv|util)\.so\.\d+|ld-linux[\w.-]*\.so\.\d+')
DEBIAN_PACKAGES: dict[str, str] = {
    'libX11.so.6': 'libx11-6', 'libXcursor.so.1': 'libxcursor1', 'libXext.so.6': 'libxext6',
    'libXfixes.so.3': 'libxfixes3', 'libXi.so.6': 'libxi6', 'libXrandr.so.2': 'libxrandr2',
    'libXrender.so.1': 'libxrender1', 'libatk-1.0.so.0': 'libatk1.0-0t64',
    'libatk-bridge-2.0.so.0': 'libatk-bridge2.0-0t64', 'libgio-2.0.so.0': 'libglib2.0-0t64',
    'libglib-2.0.so.0': 'libglib2.0-0t64', 'libgobject-2.0.so.0': 'libglib2.0-0t64', 'libgcc_s.so.1': 'libgcc-s1'}


@dataclass(frozen=True)
class Built:
    """What an application's own functions are given: the paths and settings of this build."""
    arguments: argparse.Namespace
    root: Path
    target: str
    build: Path
    output: Path
    version: str
    sdk: Path
    runtime: Path
    tools: Path
    llvm_bin: Path
    sysroot: Path | None
    commits: dict[str, str]
    revision: str
    sources: dict[str, Path]

    @property
    def system(self) -> str:
        return tapeout.system_of(self.target)

    @property
    def arch(self) -> str:
        return self.target.partition('-')[2]


def nothing(built: Built) -> list[Any]:
    """The default of App's functions: an application that adds nothing there."""
    return []


@dataclass(frozen=True)
class App:
    """An application: its checkout, the CMake targets it ships, and its own configure options, package commands
    and arguments. `platforms` are the targets it is released for, and `products` the folder of the build directory
    its packagers write to."""
    name: str
    root: Path
    targets: tuple[str, ...]
    options: Callable[[Built], list[str]] = nothing
    package: Callable[[Built], list[list[str]]] = nothing
    arguments: Callable[[argparse.ArgumentParser], None] | None = None
    version: Callable[[], str] | None = None
    platforms: tuple[str, ...] = ('linux-x64', 'linux-arm64', 'macos-arm64', 'windows-x64')
    products: str = 'packages'
    environment: Callable[[Built], dict[str, str]] = field(default=lambda built: {})


# --- the toolchain ------------------------------------------------------------------------

def cmake_set(name: str, value: str) -> str:
    return f'set({name} [==[{value}]==])'


def toolchain_text(target: str, content: Path, llvm_bin: Path, sysroot: Path | None) -> str:
    """The toolchain file of an application's build: the entry's own files with the settings they read.

    It is read again by every try_compile, so the settings are in the file and not on the command line."""
    system: str = tapeout.system_of(target)
    arch: str = target.partition('-')[2]
    runtime: Path = content / tapeout.RUNTIME_NAME
    files: Path = content / tapeout.TOOLCHAIN_NAME / 'gui_forms/cmake'
    lines: list[str] = ['# Written by tapeout_app.py; the entry it names is in ' + MARKER_NAME + '.']
    route: Path
    if system == 'windows':
        route = files / 'llvm-windows-msvc.cmake'
        lines += ['set(CMAKE_SYSTEM_NAME Windows)',
                  'set(CMAKE_SYSTEM_PROCESSOR ' + ('ARM64' if arch == 'arm64' else 'AMD64') + ')',
                  cmake_set('GUI_FORMS_WINDOWS_ARCH', arch), cmake_set('GUI_FORMS_MSVC_RUNTIME', 'OWN'),
                  cmake_set('GUI_FORMS_OWN_RUNTIME_SOURCE', (runtime / 'stxlib').as_posix()),
                  cmake_set('GUI_FORMS_OWN_RUNTIME_PREFIX', (runtime / 'own-runtime').as_posix()),
                  cmake_set('GUI_FORMS_LIBCXX_PREFIX', (runtime / 'libcxx').as_posix())]
        variable: str
        program: str
        for variable, program in (('_gf_clang', 'clang'), ('_gf_clangxx', 'clang++'), ('_gf_lld_link', 'lld-link')):
            lines.append(f'set({variable} [==[{(llvm_bin / program).as_posix()}]==] CACHE FILEPATH "LLVM {program}")')
    elif system == 'linux':
        route = files / 'llvm-linux.cmake'
        lines += [f'set(ENV{{GUI_FORMS_LLVM_RUNTIME}} [==[{runtime.as_posix()}]==])',
                  f'set(ENV{{HARNESS_LLVM_RUNTIME}} [==[{runtime.as_posix()}]==])',
                  cmake_set('GUI_FORMS_LINUX_TARGET', arch), cmake_set('GUI_FORMS_LINUX_SYSROOT', str(sysroot))]
    else:
        route = content / tapeout.TOOLCHAIN_NAME / tapeout.ROUTES['macos']
        lines += [cmake_set('STXMAC_ARCH', arch), cmake_set('STXMAC_RUNTIMES_PREFIX', runtime.as_posix()),
                  cmake_set('STXMAC_LLVM_BIN', llvm_bin.as_posix()),
                  cmake_set('STXMAC_FIND_ROOTS', (content / tapeout.SDK_NAME).as_posix())]
    lines += [f'include([==[{route.as_posix()}]==])',
              '# The harness toolchain file\'s name for the same fact, which applications and their packagers read.',
              'if(GUI_FORMS_STATIC_CXX_RUNTIME)',
              '    set(HARNESS_STATIC_CXX_RUNTIME ON CACHE BOOL "The C++ runtime is linked statically" FORCE)',
              'endif()']
    return '\n'.join(lines) + '\n'


# --- what the build compiled ------------------------------------------------------------------

def toolkit_root(source: Path) -> Path | None:
    """The toolkit checkout a source file lies in, or None: one of TOOLKIT_ROOTS, or a FetchContent copy."""
    folder: Path
    for folder in source.parents:
        if folder.parent.name == '_deps' and folder.name.startswith(FETCHED_TOOLKIT):
            return folder
        names: tuple[str, ...]
        for names in TOOLKIT_ROOTS:
            if all((folder / name).exists() for name in names):
                return folder
    return None


def logged_outputs(log: Path) -> set[str]:
    """The outputs of a .ninja_log: tab-separated start, end, mtime, output, command hash."""
    result: set[str] = set()
    line: str
    for line in log.read_text(encoding='utf-8', errors='replace').splitlines():
        parts: list[str] = line.split('\t')
        if len(parts) >= 5:
            result.add(parts[3])
    return result


def compile_commands(tree: Path) -> list[dict[str, str]]:
    listing: str = subprocess.run(['ninja', '-C', str(tree), '-t', 'compdb'], check=True, capture_output=True,
                                  text=True).stdout
    result: list[dict[str, str]] = json.loads(listing)
    return result


def compiled_sources(entries: list[dict[str, str]], outputs: set[str]) -> list[Path]:
    """The sources a tree compiled: a compile command whose output is in Ninja's log."""
    result: set[Path] = set()
    entry: dict[str, str]
    for entry in entries:
        if entry.get('output') not in outputs or not entry['output'].endswith(('.o', '.obj', '.pch', '.gch')):
            continue
        result.add(Path(os.path.normpath(Path(entry['directory']) / entry['file'])))
    return sorted(result)


def check_compiled(build: Path, commands: Callable[[Path], list[dict[str, str]]] = compile_commands) -> int:
    """How many sources the build compiled; TapeoutError when one of them is the toolkit's.

    Every Ninja log below the build is read, so a nested build is not missed."""
    logs: list[Path] = sorted(build.rglob('.ninja_log'))
    if not logs:
        raise TapeoutError(f'{build} has no .ninja_log, so what it compiled is unknown')
    count: int = 0
    found: list[str] = []
    log: Path
    for log in logs:
        source: Path
        for source in compiled_sources(commands(log.parent), logged_outputs(log)):
            count += 1
            if toolkit_root(source) is not None:
                found.append(str(source))
    if found:
        raise TapeoutError(f'the build compiled {len(found)} toolkit sources, which the tapeout already holds: '
                           + ', '.join(found[:5]))
    return count


def cache_values(build: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    line: str
    for line in (build / 'CMakeCache.txt').read_text(encoding='utf-8', errors='replace').splitlines():
        name: str
        separator: str
        value: str
        name, separator, value = line.partition('=')
        if separator and not line.startswith(('#', '//')):
            result[name.partition(':')[0]] = value
    return result


def check_linked(build: Path, content: Path) -> None:
    """The configure found GUI.Forms in the entry and nowhere else."""
    found: str = cache_values(build).get('GUIForms_DIR', '')
    if not found or not Path(found).resolve().is_relative_to(content.resolve()):
        raise TapeoutError(f'the build took GUI.Forms from {found or "its own tree"}, not from the tapeout {content}')


def check_macos(build: Path, content: Path, record: dict[str, Any], compiler: dict[str, str],
                commands: Callable[[Path], list[dict[str, str]]] = compile_commands) -> None:
    """Hold a macOS application's configure to what the entry records and the harness pins."""
    made_of: dict[str, Any] = record['made_of']
    problems: list[str] = []
    if compiler != made_of['compiler']:
        problems.append(f'the compiler is {compiler}, the SDK was built with {made_of["compiler"]}')
    values: dict[str, str] = cache_values(build)
    minimum: str = values.get('CMAKE_OSX_DEPLOYMENT_TARGET', '')
    if minimum != made_of['minimum_system']:
        problems.append(f'the deployment target is {minimum or "not set"}, the SDK\'s is {made_of["minimum_system"]}')
    needed: tuple[tuple[str, Path], ...] = (
        ("the entry's libc++", content / tapeout.RUNTIME_NAME / 'include/c++/v1'),
        ("the entry's declarations", content / tapeout.TOOLCHAIN_NAME / 'stxlib' / tapeout.MACOS_FOLDERS[0]))
    entry: dict[str, str]
    for entry in commands(build):
        if not entry['file'].endswith(('.cpp', '.cc', '.cxx', '.mm')) or not entry['output'].endswith('.o'):
            continue
        missing: list[str] = [f'{name} ({folder})' for name, folder in needed if str(folder) not in entry['command']]
        if missing:
            problems.append(f'{entry["file"]} is not compiled with ' + ' and '.join(missing))
            break
    if problems:
        raise TapeoutError('this build does not match its SDK: ' + '; '.join(problems))


def macos_programs(build: Path) -> list[Path]:
    """Every 64-bit Mach-O program of a build, configure's own probes aside."""
    result: list[Path] = []
    path: Path
    for path in sorted(build.rglob('*')):
        if 'CMakeFiles' in path.parts or '_deps' in path.parts or path.is_symlink() or not path.is_file():
            continue
        with path.open('rb') as stream:
            head: bytes = stream.read(16)
        if head[:4] == MACH_O_64 and head[12:16] == MH_EXECUTE:
            result.append(path)
    return result


def macos_import_problems(listing: str, known: dict[str, str], newer: set[str]) -> list[str]:
    """What `llvm-nm -u -m` lists that a program may not import: a name STXlib's table of system symbols lacks, and
    one newer than the minimum system that is not weak, for want of which the program would not start there."""
    result: list[str] = []
    line: str
    for line in listing.splitlines():
        head: str
        mark: str
        rest: str
        head, mark, rest = line.partition(' external ')
        if not mark or '(undefined)' not in head:
            continue
        name: str = rest.split(' ')[0]
        if name not in known:
            result.append(f'{name} is not in the table')
        elif name in newer and ' weak' not in head:
            result.append(f'{name} is newer than the minimum system and not weak')
    return result


def check_macos_imports(build: Path, content: Path, arch: str, nm: Path) -> int:
    """Hold every finished program's imports to the entry's table; the number of programs read. It finds a wrong or
    too new name, not a known name bound by mistake: that one is a system function the minimum system has."""
    api: Path = content / tapeout.TOOLCHAIN_NAME / 'stxlib/src/hosted/macos/api'
    table: dict[str, str] = json.loads((api / 'install_names.json').read_text(encoding='utf-8'))['symbols'][arch]
    newer: set[str] = set(json.loads((api / 'facts.json').read_text(encoding='utf-8'))[arch]['weak'])
    programs: list[Path] = macos_programs(build)
    if not programs:
        raise TapeoutError(f'{build} holds no macOS program')
    problems: list[str] = []
    program: Path
    for program in programs:
        listing: str = subprocess.run([str(nm), '-u', '-m', str(program)], check=True, capture_output=True,
                                      text=True).stdout
        found: list[str] = macos_import_problems(listing, table, newer)
        if found:
            problems.append(f'{program.name}: ' + ', '.join(found[:20]))
    if problems:
        raise TapeoutError('system symbols a program may not import: ' + '; '.join(problems))
    return len(programs)


# --- what a Linux package needs ---------------------------------------------------------------

def linux_needs(program: Path, target: str, readelf: str = 'llvm-readelf') -> tuple[list[str], str]:
    """The libraries an ELF program for `target` names, and the newest glibc version it uses ('' for none).

    Read from the file alone, so any host answers for any architecture (ldd runs only its own programs)."""
    header: bytes
    with program.open('rb') as stream:
        header = stream.read(20)
    if header[:4] != b'\x7fELF' or int.from_bytes(header[18:20], 'little') != ELF_MACHINES[target]:
        raise TapeoutError(f'{program} is not a program for {target}')
    listing: str = subprocess.run([readelf, '--dynamic', '--version-info', str(program)], check=True,
                                  capture_output=True, text=True).stdout
    if re.search(r'\((?:RPATH|RUNPATH)\)', listing):
        raise TapeoutError(f'{program} has a run path into the build machine')
    versions: list[tuple[int, ...]] = [tuple(int(part) for part in found.split('.'))
                                       for found in re.findall(r'\bGLIBC_(\d+(?:\.\d+)+)', listing)]
    return (re.findall(r'\(NEEDED\)\s+Shared library: \[([^\]]+)\]', listing),
            '.'.join(str(part) for part in max(versions)) if versions else '')


def debian_depends(needs: list[tuple[list[str], str]], target: str, sysroot: Path) -> str:
    """The Depends line of a package whose programs have these needs, from the sysroot they were linked against.

    Every library must be in the sysroot, and its package in the sysroot's own list: a name neither knows is an
    error, not a guess. A package renamed for 64-bit time also accepts its earlier name, as Debian 12 has it."""
    record: dict[str, Any] = json.loads((sysroot / 'sysroot.json').read_text(encoding='utf-8'))
    installed: set[str] = {line.split()[0].partition(':')[0] for line in record['packages']}
    packages: set[str] = set()
    glibc: list[tuple[int, ...]] = []
    names: list[str]
    version: str
    for names, version in needs:
        if version:
            glibc.append(tuple(int(part) for part in version.split('.')))
        name: str
        for name in names:
            package: str | None = 'libc6' if C_LIBRARY.fullmatch(name) else DEBIAN_PACKAGES.get(name)
            if package is None:
                raise TapeoutError(f'{name} is not a library of the system a package may need')
            if package not in installed or not any(
                    (sysroot / folder / name).exists() for folder in LIBRARY_FOLDERS[target]):
                raise TapeoutError(f'the sysroot {sysroot} has no {name} of {package}')
            packages.add(package)
    result: list[str] = []
    for package in sorted(packages):
        if package == 'libc6' and glibc:
            result.append('libc6 (>= ' + '.'.join(str(part) for part in max(glibc)) + ')')
        elif package.endswith('t64'):
            result.append(f'{package} | {package[:-3]}')
        else:
            result.append(package)
    return ', '.join(result)


def package_depends(built: Built, programs: tuple[str, ...]) -> str:
    """The Depends line for these programs of the build directory; '' for a target other than Linux."""
    if built.system != 'linux':
        return ''
    if built.sysroot is None:
        raise TapeoutError(f'the configuration names no sysroot for {built.target}')
    readelf: str = str(built.llvm_bin / 'llvm-readelf')
    return debian_depends([linux_needs(built.build / name, built.target, readelf) for name in programs],
                          built.target, built.sysroot)


def place_checkout(built: Built, name: str, folder: Path) -> Path:
    """A checkout of a pinned source at the entry's commit, from this host's clone: an application's documentation
    pack reads one. Nothing in it is compiled."""
    if folder.exists():
        if tapeout.git(folder, 'rev-parse', 'HEAD') == built.commits[name]:
            return folder
        shutil.rmtree(folder)
    tapeout.git(built.sources[name], 'clone', '--quiet', '--shared', '--no-checkout', str(built.sources[name]),
                str(folder))
    tapeout.git(folder, 'checkout', '--quiet', '--detach', built.commits[name])
    return folder


# --- the build ------------------------------------------------------------------------------------

def binary_tools(built: Built) -> Path:
    """A folder naming the pinned LLVM's tools as packagers call them: they read and strip any target's programs,
    where a host's own binutils know only its architecture. For macOS it holds every Apple tool a packager calls."""
    folder: Path = built.build / BINARY_TOOLS
    if built.system == 'macos':
        return macos_package.command_folder(folder, built.llvm_bin)
    folder.mkdir(exist_ok=True)
    name: str
    for name in ('strip', 'objdump', 'readelf'):
        link: Path = folder / name
        link.unlink(missing_ok=True)
        link.symlink_to(built.llvm_bin / ('llvm-' + name))
    return folder


def run_logged(command: list[str], cwd: Path, environment: dict[str, str]) -> None:
    print('+ ' + shlex.join(command), flush=True)
    completed: subprocess.CompletedProcess[bytes] = subprocess.run(command, cwd=cwd, env=environment, check=False)
    if completed.returncode != 0:
        raise TapeoutError(f'{Path(command[0]).name} failed with exit status {completed.returncode}')


def app_environment(app: App, built: Built, content: Path) -> dict[str, str]:
    """The caller's environment less what would reach the compile, the pinned compiler first on PATH, and this
    machine's folders mapped out of __FILE__ and debug paths."""
    result: dict[str, str] = {name: value for name, value in os.environ.items()
                              if tapeout.BUILD_VARIABLES.fullmatch(name) is None or name in tapeout.KEPT_VARIABLES}
    result['PATH'] = str(built.llvm_bin) + os.pathsep + result.get('PATH', '')
    maps: str = ' '.join(f'-ffile-prefix-map={folder.as_posix()}={name}'
                         for folder, name in ((app.root, app.name), (built.build, 'build'), (content, 'tapeout')))
    name: str
    for name in ('CFLAGS', 'CXXFLAGS', 'OBJCFLAGS', 'OBJCXXFLAGS'):
        result[name] = maps
    if built.system != 'windows':
        result['GUI_FORMS_LLVM_RUNTIME'] = str(built.runtime)
    result[FOLDER_VARIABLE] = str(Path(__file__).resolve().parent)
    result.update(app.environment(built))
    return result


def own_folder(build: Path, name: str) -> None:
    """Keep a build directory this tool made, whichever entry it was built over, and refuse one it did not make.
    It is never emptied: Ninja rebuilds what a new commit or a new entry changed (fixed_tapeout)."""
    marker: Path = build / MARKER_NAME
    if build.exists() and any(build.iterdir()) and not marker.is_file():
        raise TapeoutError(f'{build} holds something this tool did not make; name another --build')
    build.mkdir(parents=True, exist_ok=True)
    marker.write_text(name + '\n', encoding='utf-8')


def fixed_tapeout(build: Path, content: Path, tools: Path) -> tuple[Path, Path]:
    """The entry's content and this host's tools, copied by content beside the build directory: (content, tools).

    The entry's own path names its key, so every compile command would change with it, and its files carry their
    build's times. Here the paths stay, a file that changed is written anew and one that did not keeps its time,
    so Ninja rebuilds exactly the application's files that read what changed."""
    fixed: Path = build.with_name(build.name + FIXED_SUFFIX)
    tapeout.sync_by_content(content, fixed / 'content')
    tapeout.sync_by_content(tools, fixed / 'tools')
    return fixed / 'content', fixed / 'tools'


def refuse_platform(app: App, target: str) -> None:
    if target not in app.platforms:
        raise TapeoutError(f'{app.name} is not released for {target}; its platforms are ' + ', '.join(app.platforms))


def parser_of(app: App) -> argparse.ArgumentParser:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        description=f'Build and package {app.name} over the GUI.Forms tapeout its pin names.')
    parser.add_argument('--target', choices=app.platforms,
                        help='one target (default: each of ' + ', '.join(app.platforms) + ', in turn)')
    parser.add_argument('--build', type=Path, help='the build directory (default .build/in-house/<target>); '
                                                   'with --target only')
    parser.add_argument('--output', type=Path, help='where the packages go (default dist/<target>); with --target only')
    parser.add_argument('--version', default='', help="the release version (default: the application's own)")
    parser.add_argument('--jobs', type=int, default=os.cpu_count() or 4)
    parser.add_argument('--no-package', action='store_true', help='stop after the build and its checks')
    if app.arguments is not None:
        app.arguments(parser)
    return parser


def deliver(products: Path, output: Path) -> list[Path]:
    """Copy the finished packages to `output`: the files the packagers left at the top of `products`, without the
    folders they staged and the installer scripts, which name this machine's paths."""
    output.mkdir(parents=True, exist_ok=True)
    result: list[Path] = [path for path in sorted(products.iterdir()) if path.is_file() and path.suffix != '.nsi']
    path: Path
    for path in result:
        shutil.copy2(path, output / path.name)
    return result


def sdk_record(built: Built, record: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {'target': built.target, 'tapeout': record['name'], 'tapeout_digest': record['digest'],
                              'sources': built.commits, 'compiler': record['made_of']['compiler']}
    return result


def write_receipt(app: App, built: Built, record: dict[str, Any], count: int, output: Path) -> None:
    """What the packages were made from. It names no host: it may be published beside them. The count is of the
    application's sources in the build, whichever build compiled them."""
    receipt: dict[str, Any] = {
        'application': app.name, 'revision': built.revision, 'version': built.version,
        **sdk_record(built, record), 'application_sources_compiled': count, 'toolkit_sources_compiled': 0}
    (output / RECEIPT_NAME).write_text(json.dumps(receipt, indent=2, sort_keys=True) + '\n', encoding='utf-8')


def build(app: App, arguments: argparse.Namespace, builder: tapeout.Builder = tapeout.build_entry) -> None:
    """Build and package one target, arguments.target, making its tapeout first with builder when it is missing. The
    build folder is held for the whole run, its fixed copy and packages with it, so two runs from one checkout follow
    each other."""
    refuse_platform(app, arguments.target)
    folder: Path = (arguments.build or app.root / '.build/in-house' / arguments.target).resolve()
    with held(folder.with_name(folder.name + '.lock'),
              lambda: print(f'{app.name}: another build in {folder} is running; waiting for it', flush=True)):
        build_held(app, arguments, builder, folder)


def build_held(app: App, arguments: argparse.Namespace, builder: tapeout.Builder, folder: Path) -> None:
    if not arguments.no_package:
        changes: str = tapeout.git(app.root, 'status', '--porcelain', '--untracked-files=no')
        if changes:
            raise TapeoutError(f'{app.root} has changes to tracked files; a package is made from a commit:\n{changes}')
    config: tapeout.Config = tapeout.load_config(tapeout.config_path())
    pins: tapeout.Pins = tapeout.pins_of(config, tapeout.app_pin(app.root))
    options: tapeout.Options = tapeout.Options(arguments.jobs)
    entry: Path = tapeout.ensure(config, tapeout.spec_of(config, 'sdk', arguments.target, pins), options, builder)
    host_tools: Path = tapeout.ensure(config, tapeout.spec_of(config, 'tools', tapeout.host_label(), pins), options,
                                      builder)
    record: dict[str, Any] = read_record(entry.parent)
    settings: tapeout.TargetConfig = config.targets.get(arguments.target, tapeout.TargetConfig(None, None))
    version: str = arguments.version or (app.version() if app.version is not None else '')
    own_folder(folder, record['name'])
    content: Path
    tools: Path
    content, tools = fixed_tapeout(folder, entry, host_tools)
    built: Built = Built(
        arguments, app.root, arguments.target, folder, folder / app.products, version, content / tapeout.SDK_NAME,
        content / tapeout.RUNTIME_NAME, tools, config.llvm / 'bin', settings.sysroot, dict(record['source']),
        tapeout.git(app.root, 'rev-parse', 'HEAD'), config.sources)
    toolchain: Path = built.build / TOOLCHAIN_FILE
    toolchain.write_text(toolchain_text(built.target, content, built.llvm_bin, built.sysroot), encoding='utf-8')
    (built.build / SDK_RECORD_NAME).write_text(json.dumps(sdk_record(built, record), indent=2, sort_keys=True) + '\n',
                                               encoding='utf-8')
    environment: dict[str, str] = app_environment(app, built, content)
    sdk: str = built.sdk.as_posix()
    # The kept build directory holds after its configure what a fresh one would (tapeout.forget_configuration).
    tapeout.forget_configuration(built.build)
    run_logged(['cmake', '-S', str(app.root), '-B', str(built.build), '-G', 'Ninja', '-DCMAKE_BUILD_TYPE=Release',
                '-DCMAKE_TOOLCHAIN_FILE=' + toolchain.as_posix(), '-DCMAKE_PREFIX_PATH=' + sdk,
                '-DGUIForms_DIR=' + sdk + '/lib/cmake/GUIForms', '-DGUI_FORMS_STX_PREFIX=' + sdk,
                '-DGUI_FORMS_HOST_TOOLS_DIR=' + ';'.join([tools.as_posix(), *host_tools_of(arguments)]),
                # A shipped Linux program carries no run path, and cross hosts have no tool to remove one.
                *(['-DCMAKE_SKIP_RPATH=ON'] if built.system == 'linux' else []),
                *app.options(built)], app.root, environment)
    tapeout.drop_dead_outputs(built.build)
    check_linked(built.build, content)
    if built.system == 'macos':
        check_macos(built.build, content, record, tapeout.compiler_identity(config.llvm))
    before: dict[str, str] = tapeout.ninja_outputs(built.build)
    run_logged(['cmake', '--build', str(built.build), '--parallel', str(arguments.jobs), '--target', *app.targets],
               app.root, environment)
    compiled: int = tapeout.compiled_since(before, tapeout.ninja_outputs(built.build))
    count: int = check_compiled(built.build)
    print(f'{app.name}: this build compiled {compiled} files; none of the {count} sources the build holds is of '
          'GUI.Forms, stx or STXlib', flush=True)
    if built.system == 'macos':
        read: int = check_macos_imports(built.build, content, built.arch, built.llvm_bin / 'llvm-nm')
        print(f'{app.name}: the system symbols of {read} programs are in the table and on the minimum system', flush=True)
    if arguments.no_package:
        return
    if built.output.exists():
        shutil.rmtree(built.output)
    built.output.mkdir()
    environment['PATH'] = str(binary_tools(built)) + os.pathsep + environment['PATH']
    command: list[str]
    for command in app.package(built):
        run_logged(command, app.root, environment)
    if built.system == 'macos':
        macos_package.hand_over(built.build / BINARY_TOOLS / macos_package.STATE_FOLDER, built.output)
    output: Path = (arguments.output or app.root / 'dist' / built.target).resolve()
    if not deliver(built.output, output):
        raise TapeoutError(f'the packagers left nothing in {built.output}')
    write_receipt(app, built, record, count, output)
    print(f'{app.name}: packages in {output}', flush=True)


def host_tools_of(arguments: argparse.Namespace) -> list[str]:
    """More folders of build-time tools, for an application that makes its own (its script sets `host_tools`)."""
    result: list[str] = [Path(folder).as_posix() for folder in getattr(arguments, 'host_tools', None) or []]
    return result


def targets_of(app: App, arguments: argparse.Namespace) -> tuple[str, ...]:
    """The targets a command builds: the one it names, else every platform of the application."""
    if arguments.target:
        return (arguments.target,)
    if arguments.build is not None or arguments.output is not None:
        raise TapeoutError('--build and --output name one target\'s folders: give --target with them')
    return app.platforms


def main_with(app: App, arguments: argparse.Namespace) -> int:
    """build() for each target the arguments name, one after another, with the errors printed: a target that fails is
    named and the others go on, and the status is 1 when any failed. For a script that makes its arguments itself, as
    one of two stages does."""
    failed: list[str] = []
    try:
        targets: tuple[str, ...] = targets_of(app, arguments)
    except TapeoutError as error:
        print(f'{app.name}: {error}', file=sys.stderr)
        return 1
    target: str
    for target in targets:
        one: argparse.Namespace = argparse.Namespace(**vars(arguments))
        one.target = target
        try:
            build(app, one)
        except (TapeoutError, StoreError, OSError, subprocess.CalledProcessError, RuntimeError) as error:
            print(f'{app.name} {target}: {error}', file=sys.stderr)
            failed.append(target)
    if failed and len(targets) > 1:
        print(f'{app.name}: not built for ' + ', '.join(failed) + '; the errors are above', file=sys.stderr)
    return 1 if failed else 0


def main(app: App, argv: list[str] | None = None) -> int:
    return main_with(app, parser_of(app).parse_args(argv))
