#!/usr/bin/env python3
"""Restore the pinned Windows build tools: LLVM's, CMake's, Ninja's and ccache's own releases.

windows_toolchain.json pins, for each Windows host architecture (x64, arm64),
one official release archive of each tool by size and sha256 (owner,
2026-12-06: no MSYS2). Every tool is a native program of the host: the arm64
host runs nothing under x64 emulation. The runner's own Git Bash and Python
run the steps around them.

restore extracts the kept members of each archive under the workspace, at
.toolchain/windows-<arch>-<digest>/<tool>/ (host_destination), downloading
only what is not there already, and puts each tool's program directory on
PATH (GITHUB_PATH in CI; restore_local.py records the same directories for a
local workspace). Inside the workspace on purpose: clang's resource headers
enter preprocessed output, and CCACHE_BASEDIR covers only the workspace, so
the compiler cache hits wherever the workspace is. The digest names the
host's pins and LAYOUT, so a pin change makes a new directory.

key prints the Actions cache key and the directory of this host's
extraction, so that CI keeps the extraction in an Actions cache rather than
downloading about 900 MB per cold job; restore checks a cached extraction
(its stamp and clang's digest) before it uses it.

Of LLVM's archive only bin/ (the drivers, lld, the LLVM tools and their DLLs,
libclang.dll among them) and lib/clang/ (clang's resource headers) are kept:
its static libraries, LLVM's headers and share/ are left out (the hosted
arm64 runner has a 14 GB disk). Of CMake's, bin/ and share/; of Ninja's and
ccache's, the program.
"""
from __future__ import annotations
import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import tarfile
from typing import Any, BinaryIO, Iterator, TextIO
import urllib.request
import zipfile

import ci_reuse
import project
import windows_target

SPEC_PATH: Path = Path(__file__).resolve().parent / 'windows_toolchain.json'
# Under the workspace root (restore_local.py's TOOLCHAIN_DIRECTORY too).
TOOLCHAIN_DIRECTORY: str = '.toolchain'
LOCAL_MANIFEST: Path = ci_reuse.STATE / 'windows-toolchain.json'
STAMP: str = 'windows-tools.json'
# What the kept members of the archives are and where they go; a change makes a new extraction.
LAYOUT: int = 1
COMPILER: str = 'llvm/bin/clang.exe'
TOOL_NAMES: tuple[str, ...] = ('llvm', 'cmake', 'ninja', 'ccache')
ENTRY_FIELDS: frozenset[str] = frozenset({'name', 'url', 'sha256', 'bytes'})
DOWNLOAD_CHUNK: int = 1024 * 1024
# The programs the toolchain files name; a release that ships one only under another name gets a
# copy of that file under this one. A copy, never a link: Windows keeps one image section per file
# and reports the name a file was first loaded under, so clang.exe started from the file clang++.exe
# ran from believes it is clang++ and compiles C as C++ (stx#16, template_harness#31).
LLVM_PROGRAMS: dict[str, tuple[str, ...]] = {
    'clang.exe': (), 'clang++.exe': ('clang.exe',), 'clang-cl.exe': ('clang.exe',),
    'lld-link.exe': ('lld.exe',), 'ld.lld.exe': ('lld.exe', 'lld-link.exe'),
    'llvm-ar.exe': (), 'llvm-ranlib.exe': ('llvm-ar.exe',), 'llvm-lib.exe': ('llvm-ar.exe',),
    'llvm-dlltool.exe': ('llvm-ar.exe',), 'llvm-rc.exe': ()}


@dataclass(frozen=True)
class Tool:
    """How one tool's archive is laid out: whether its members sit below one top directory, which of
    the paths below it are kept, and the directory of its programs (PATH)."""
    top_directory: bool
    kept_directories: tuple[str, ...]
    kept_programs: tuple[str, ...]
    program_directory: str


TOOLS: dict[str, Tool] = {
    # bin/*.exe and bin/*.dll are kept by suffix (kept_member), not listed.
    'llvm': Tool(True, ('lib/clang/',), (), 'bin'),
    'cmake': Tool(True, ('bin/', 'share/'), (), 'bin'),
    'ninja': Tool(False, (), ('ninja.exe',), ''),
    'ccache': Tool(True, (), ('ccache.exe',), '')}


class ToolchainError(RuntimeError):
    """A pinned tool cannot be restored as pinned."""


def file_digest(path: Path) -> str:
    return ci_reuse.file_digest(path)


def load_spec(path: Path = SPEC_PATH) -> dict[str, Any]:
    """The specification, checked: schema 2, and for every host every tool with exactly ENTRY_FIELDS."""
    spec: dict[str, Any] = json.loads(path.read_text(encoding='utf-8'))
    if spec.get('schema') != 2 or not isinstance(spec.get('hosts'), dict) or not isinstance(spec.get('llvm'), str):
        raise ValueError('Unsupported Windows toolchain specification ' + str(path))
    arch: str
    tools: Any
    for arch, tools in spec['hosts'].items():
        if not isinstance(tools, dict) or set(tools) != set(TOOL_NAMES):
            raise ValueError('The Windows toolchain specification for ' + arch + ' needs exactly ' + ', '.join(TOOL_NAMES))
        name: str
        for name in TOOL_NAMES:
            entry: Any = tools[name]
            if not isinstance(entry, dict) or set(entry) != ENTRY_FIELDS:
                raise ValueError('The ' + name + ' archive for ' + arch + ' needs name, url, sha256 and bytes')
    return spec


def host_tools(spec: dict[str, Any], arch: str) -> dict[str, dict[str, Any]]:
    tools: Any = spec['hosts'].get(arch)
    if tools is None:
        raise ToolchainError('windows_toolchain.json pins no tools for a ' + arch + ' Windows host')
    return tools


def host_digest(spec: dict[str, Any], arch: str) -> str:
    """The digest of one host's pins and LAYOUT: it names the extraction and the Actions cache."""
    identity: dict[str, Any] = {'llvm': spec['llvm'], 'arch': arch, 'tools': host_tools(spec, arch), 'layout': LAYOUT}
    text: str = json.dumps(identity, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def host_destination(workspace: Path, spec: dict[str, Any], arch: str) -> Path:
    destination: Path = workspace / TOOLCHAIN_DIRECTORY / ('windows-' + arch + '-' + host_digest(spec, arch)[:16])
    return destination


def cache_key(spec: dict[str, Any], arch: str) -> str:
    return 'harness-windows-tools-' + arch + '-' + host_digest(spec, arch)


def kept_member(tool: Tool, name: str) -> str | None:
    """The kept path of an archive member (below its one top directory for such a tool), or None for
    one not kept. Raises ValueError for a member that would leave the extraction."""
    path: PurePosixPath = PurePosixPath(name.replace('\\', '/'))
    if path.is_absolute() or '..' in path.parts or not path.parts or ':' in path.parts[0]:
        raise ValueError('Unexpected archive member: ' + name)
    parts: tuple[str, ...] = path.parts[1:] if tool.top_directory else path.parts
    if not parts:
        return None
    relative: str = PurePosixPath(*parts).as_posix()
    if tool is TOOLS['llvm'] and len(parts) == 2 and parts[0] == 'bin' and relative.lower().endswith(('.exe', '.dll')):
        return relative
    if any(relative.startswith(directory) for directory in tool.kept_directories):
        return relative
    if relative in tool.kept_programs:
        return relative
    return None


def download(entry: dict[str, Any], directory: Path) -> Path:
    """Fetch a pinned archive into directory and check its size and digest; raises on a mismatch."""
    directory.mkdir(parents=True, exist_ok=True)
    archive: Path = directory / entry['name']
    digest: Any = hashlib.sha256()
    size: int = 0
    with urllib.request.urlopen(entry['url']) as response, archive.open('wb') as output:
        while True:
            chunk: bytes = response.read(DOWNLOAD_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
            output.write(chunk)
    if size != entry['bytes'] or digest.hexdigest() != entry['sha256']:
        archive.unlink()
        raise ToolchainError(entry['name'] + ' is ' + str(size) + ' bytes with sha256 ' + digest.hexdigest()
                             + ', not the pinned ' + str(entry['bytes']) + ' bytes, ' + entry['sha256'])
    return archive


def members(archive: Path) -> Iterator[tuple[str, bool, BinaryIO | None]]:
    """(name, is a directory, stream of a file's bytes) for each member of a .zip or .tar.xz archive;
    links and other special members are skipped."""
    if archive.name.endswith('.zip'):
        with zipfile.ZipFile(archive) as payload:
            info: zipfile.ZipInfo
            for info in payload.infolist():
                if info.is_dir():
                    yield info.filename, True, None
                    continue
                with payload.open(info) as stream:
                    yield info.filename, False, stream
        return
    with tarfile.open(archive, 'r:xz') as tar:
        member: tarfile.TarInfo
        for member in tar:
            if member.isdir():
                yield member.name, True, None
            elif member.isfile():
                extracted: BinaryIO | None = tar.extractfile(member)
                if extracted is None:
                    raise ValueError('Unreadable archive member: ' + member.name)
                with extracted:
                    yield member.name, False, extracted


def extract(archive: Path, tool: Tool, destination: Path) -> int:
    """Extract the kept members of archive into destination (made afresh); return the files written."""
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True)
    written: int = 0
    name: str
    is_directory: bool
    stream: BinaryIO | None
    for name, is_directory, stream in members(archive):
        kept: str | None = kept_member(tool, name)
        if kept is None:
            continue
        target: Path = destination / kept
        if is_directory:
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        assert stream is not None
        with target.open('wb') as output:
            shutil.copyfileobj(stream, output, DOWNLOAD_CHUNK)
        written += 1
    return written


def complete_llvm_programs(directory: Path) -> list[str]:
    """Give every LLVM_PROGRAMS name a file of its own (a copy of the first alternative present);
    return the names copied. Raises ToolchainError when a program and all its alternatives are missing."""
    copied: list[str] = []
    name: str
    alternatives: tuple[str, ...]
    for name, alternatives in LLVM_PROGRAMS.items():
        if (directory / name).is_file():
            continue
        found: Path | None = next((directory / other for other in alternatives if (directory / other).is_file()), None)
        if found is None:
            raise ToolchainError('The LLVM release has no ' + name + ' in ' + str(directory))
        shutil.copyfile(found, directory / name)
        copied.append(name)
    return copied


def program_directories(destination: Path) -> list[Path]:
    """Each tool's program directory, LLVM's first: PATH's order."""
    directories: list[Path] = []
    name: str
    for name in TOOL_NAMES:
        program: str = TOOLS[name].program_directory
        directories.append(destination / name / program if program else destination / name)
    return directories


def stamped_record(destination: Path, spec: dict[str, Any], arch: str) -> dict[str, Any] | None:
    """The record of a complete extraction of this host's pins under destination (an earlier restore,
    or the Actions cache's copy of one), or None: a missing stamp, other pins, or a clang whose bytes
    differ from the stamp's."""
    try:
        record: Any = json.loads((destination / STAMP).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict) or record.get('spec_sha256') != host_digest(spec, arch):
        return None
    compiler: Path = destination / COMPILER
    if not compiler.is_file() or file_digest(compiler) != record.get('compiler_sha256'):
        return None
    if not all(directory.is_dir() for directory in program_directories(destination)):
        return None
    return record


def restore_tools(workspace: Path, arch: str, download_directory: Path) -> dict[str, Any]:
    """This host's tools under the workspace (host_destination), downloaded and extracted when not
    there already; returns the stamp's record, with the program directories in its path list."""
    spec: dict[str, Any] = load_spec()
    destination: Path = host_destination(workspace, spec, arch)
    record: dict[str, Any] | None = stamped_record(destination, spec, arch)
    if record is not None:
        print('The Windows tools ' + destination.name + ' are in place', flush=True)
        return record
    if destination.exists():
        shutil.rmtree(destination)
    tools: dict[str, dict[str, Any]] = host_tools(spec, arch)
    recorded: dict[str, Any] = {}
    name: str
    for name in TOOL_NAMES:
        entry: dict[str, Any] = tools[name]
        print('Downloading ' + entry['name'] + ' (' + str(entry['bytes']) + ' bytes)', flush=True)
        archive: Path = download(entry, download_directory)
        try:
            files: int = extract(archive, TOOLS[name], destination / name)
        finally:
            archive.unlink(missing_ok=True)
        recorded[name] = {'archive': entry['name'], 'sha256': entry['sha256'], 'files': files}
    copied: list[str] = complete_llvm_programs(destination / 'llvm' / 'bin')
    record = {
        'schema': 2, 'llvm': spec['llvm'], 'arch': arch, 'spec_sha256': host_digest(spec, arch),
        'root': str(destination), 'compiler': COMPILER, 'compiler_sha256': file_digest(destination / COMPILER),
        'copied_programs': copied, 'tools': recorded,
        'path': [str(directory) for directory in program_directories(destination)]}
    (destination / STAMP).write_text(json.dumps(record, indent=2) + '\n', encoding='utf-8')
    print('Restored the Windows tools for ' + arch + ' to ' + str(destination), flush=True)
    return record


def located(record: dict[str, Any], destination: Path) -> dict[str, Any]:
    """record with root and path at destination: a cached extraction restored into another workspace
    keeps the stamp written where it was made."""
    moved: dict[str, Any] = dict(record)
    moved['root'] = str(destination)
    moved['path'] = [str(directory) for directory in program_directories(destination)]
    return moved


def cache_record(record: dict[str, Any]) -> dict[str, Any]:
    """The toolchain fields a compiler-cache manifest carries (cache_manifest.py)."""
    result: dict[str, Any] = {
        'spec_sha256': record['spec_sha256'], 'arch': record['arch'], 'llvm': record['llvm'],
        'compiler_sha256': record['compiler_sha256'], 'root': record['root'],
        'tools': {name: record['tools'][name]['archive'] for name in sorted(record['tools'])}}
    return result


def compiler_sha256(record: dict[str, Any]) -> str:
    return str(record['compiler_sha256'])


def append_line(variable: str, line: str) -> None:
    stream: TextIO
    with Path(os.environ[variable]).open('a', encoding='utf-8') as stream:
        stream.write(line + '\n')


def host_arch() -> str:
    """The Windows host's own architecture; restore runs only on a Windows host."""
    arch: str | None = windows_target.windows_host_arch()
    if arch is None:
        raise ToolchainError('windows_toolchain.py restores Windows programs and runs only on a Windows host')
    return arch


def key_command() -> None:
    arch: str = host_arch()
    spec: dict[str, Any] = load_spec()
    workspace: Path = project.current().workspace_root()
    destination: Path = host_destination(workspace, spec, arch)
    ci_reuse.output('key', cache_key(spec, arch))
    ci_reuse.output('path', destination.relative_to(workspace).as_posix())
    print('Windows tools for ' + arch + ': ' + cache_key(spec, arch), flush=True)


def restore_command() -> None:
    arch: str = host_arch()
    workspace: Path = project.current().workspace_root()
    record: dict[str, Any] = located(restore_tools(workspace, arch, ci_reuse.STATE / 'downloads'),
                                     host_destination(workspace, load_spec(), arch))
    # GITHUB_PATH prepends each line, so the last written comes first: LLVM's goes last.
    directory: str
    for directory in reversed(record['path']):
        append_line('GITHUB_PATH', directory)
    # The host's own machine for the toolchain files (cmake/llvm22-windows-target.cmake).
    append_line('GITHUB_ENV', 'HARNESS_WINDOWS_NATIVE_ARCH=' + windows_target.native_arch())
    append_line('GITHUB_ENV', project.current().variable('WINDOWS_LLVM_BIN') + '=' + record['path'][0])
    ci_reuse.write_json(LOCAL_MANIFEST, record)
    ci_reuse.output('compiler-sha256', record['compiler_sha256'])
    print('PATH gains ' + ', '.join(record['path']), flush=True)


def main() -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('restore', 'key'),
                        help='restore: the pinned tools onto PATH; key: the Actions cache key and directory')
    args: argparse.Namespace = parser.parse_args()
    if args.command == 'restore':
        restore_command()
    else:
        key_command()


if __name__ == '__main__':
    main()
