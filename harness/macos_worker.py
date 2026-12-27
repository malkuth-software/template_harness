#!/usr/bin/env python3
"""The last step of a macOS release: Apple's tools sign and wrap an application that was built elsewhere.

    python3 macos_worker.py assemble --archive Example.macos-input.tar.gz --sha256 <digest> --output out

A Mac runs this file alone (.github/workflows/harness-macos-package.yml). The
archive holds an application complete but for its signature, a manifest of
every file in it, and the codesign, ditto and pkgbuild calls its packager made
(macos_package.py records them). The worker

- checks the archive's SHA-256, and the unpacked files against the manifest;
- repeats the codesign calls in their order, and verifies the signature;
- checks that nothing but signatures changed;
- repeats the ditto and pkgbuild calls on that one signed application;
- installs the package, compares what was installed, and starts the program;
- runs the packager's own checks on the installed application: a program of
  it, or a script the archive carries, with the input and output they name;
- writes the packages, their SHA-256 and a record of all this to --output.

It compiles nothing and changes nothing else: an application that needs a
change is built again. Installing needs a machine made for this one job, so
that part refuses to run outside GitHub Actions; --no-install leaves it out.
"""
from __future__ import annotations

import argparse
from collections.abc import Callable
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import plistlib
import shlex
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
from typing import Any

SCHEMA: int = 2
ARCHIVE_SUFFIX: str = '.macos-input.tar.gz'
RECORD_SUFFIX: str = '.macos.json'
DESCRIPTION: str = 'handover.json'
APPLICATIONS: str = 'app'
CHECKS: str = 'checks'
# In a check's arguments, the path of the application it runs on.
APP_MARK: str = '{app}'
SEAL: str = 'Contents/_CodeSignature'
SIGN_OPTIONS: frozenset[str] = frozenset({'--force', '--deep', '--verify', '--strict', '--sign', '-'})
OBSERVED_SECONDS: int = 5
Runner = Callable[[list[str]], str]


class WorkerError(RuntimeError):
    """The application or its archive is not what was handed over; the message says how."""


# --- the Mach-O file -----------------------------------------------------------------------

MACH_O_64: bytes = b'\xcf\xfa\xed\xfe'
MACH_O_OTHERS: tuple[bytes, ...] = (b'\xca\xfe\xba\xbe', b'\xca\xfe\xba\xbf', b'\xce\xfa\xed\xfe', b'\xfe\xed\xfa\xcf',
                                    b'\xfe\xed\xfa\xce')
HEADER_SIZE: int = 32
LC_SEGMENT_64: int = 0x19
LC_CODE_SIGNATURE: int = 0x1D
ARCHITECTURES: dict[int, str] = {0x0100000C: 'arm64', 0x01000007: 'x86_64'}


def is_mach_o(path: Path) -> bool:
    magic: bytes
    with path.open('rb') as stream:
        magic = stream.read(4)
    return magic == MACH_O_64 or magic in MACH_O_OTHERS


def read_code(path: Path) -> tuple[str, str]:
    """The architecture of a Mach-O file, and a digest of all in it that signing leaves alone.

    A signature is the file's last part. Beside it, signing writes its offset and size (LC_CODE_SIGNATURE) and
    the size of the segment that holds it (__LINKEDIT): those fields count as zero."""
    data: bytearray = bytearray(path.read_bytes())
    if data[:4] != MACH_O_64:
        raise WorkerError(f'{path} is not a 64-bit Mach-O file of one architecture')
    machine: int = struct.unpack_from('<I', data, 4)[0]
    count: int = struct.unpack_from('<I', data, 16)[0]
    offset: int = HEADER_SIZE
    end: int = 0
    index: int
    for index in range(count):
        command: int
        size: int
        command, size = struct.unpack_from('<II', data, offset)
        if size < 8 or offset + size > len(data):
            raise WorkerError(f'{path} has a load command that runs past its end')
        if command == LC_SEGMENT_64 and data[offset + 8:offset + 24].rstrip(b'\0') == b'__LINKEDIT':
            data[offset + 32:offset + 40] = bytes(8)
            data[offset + 48:offset + 56] = bytes(8)
        elif command == LC_CODE_SIGNATURE:
            start: int
            length: int
            start, length = struct.unpack_from('<II', data, offset + 8)
            if start + length != len(data):
                raise WorkerError(f'{path} has a signature that is not its last part')
            end = start
            data[offset + 8:offset + 16] = bytes(8)
        offset += size
    if not end:
        raise WorkerError(f"{path} has no signature: it must keep the linker's own")
    return ARCHITECTURES.get(machine, hex(machine)), hashlib.sha256(memoryview(data)[:end]).hexdigest()


# --- the manifest ----------------------------------------------------------------------------

def file_sha256(path: Path) -> str:
    digest: Any = hashlib.sha256()
    chunk: bytes
    with path.open('rb') as stream:
        while chunk := stream.read(1 << 20):
            digest.update(chunk)
    result: str = digest.hexdigest()
    return result


def handed_mode(path: Path) -> int:
    """The mode a file is handed over with: 0755 for a folder and for what is executable, 0644 for the rest."""
    mode: int = path.lstat().st_mode
    if not stat.S_ISDIR(mode) and not stat.S_ISREG(mode):
        raise WorkerError(f'{path} is neither a file, a folder nor a symbolic link')
    return 0o755 if stat.S_ISDIR(mode) or mode & 0o111 else 0o644


def manifest_of(app: Path, mode_of: Callable[[Path], int] = handed_mode) -> dict[str, dict[str, Any]]:
    """Every folder, file and link below an application: its mode, link target, SHA-256 and, for code, what
    read_code gives."""
    result: dict[str, dict[str, Any]] = {}
    path: Path
    for path in sorted(app.rglob('*')):
        name: str = path.relative_to(app).as_posix()
        if path.is_symlink():
            result[name] = {'link': os.readlink(path)}
            continue
        entry: dict[str, Any] = {'mode': oct(mode_of(path))}
        if path.is_file():
            entry['sha256'] = file_sha256(path)
            if is_mach_o(path):
                entry['code'] = read_code(path)[1]
        result[name] = entry
    return result


def present_mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def differences(expected: dict[str, dict[str, Any]], found: dict[str, dict[str, Any]]) -> list[str]:
    result: list[str] = [f'{name} is missing' for name in sorted(expected.keys() - found.keys())]
    result += [f'{name} was added' for name in sorted(found.keys() - expected.keys())]
    result += [f'{name} differs' for name in sorted(expected.keys() & found.keys()) if expected[name] != found[name]]
    return result


def without_signatures(manifest: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """A manifest as it was before signing: no seal, and of code only what signing leaves alone."""
    return {name: {key: value for key, value in entry.items() if key != 'sha256' or 'code' not in entry}
            for name, entry in manifest.items() if name != SEAL and not name.startswith(SEAL + '/')}


def require_same(what: str, expected: dict[str, dict[str, Any]], found: dict[str, dict[str, Any]]) -> None:
    changes: list[str] = differences(expected, found)
    if changes:
        raise WorkerError(f'{what}: ' + '; '.join(changes[:20]))


# --- the hand-over -----------------------------------------------------------------------------

def plain_name(value: Any, suffix: str) -> str:
    """A file name of the description, refused when it is anything but one name."""
    if not isinstance(value, str) or PurePosixPath(value).name != value or not value.endswith(suffix):
        raise WorkerError(f'the description names {value!r}, which is no {suffix} file')
    return value


def check_description(description: dict[str, Any]) -> None:
    if description.get('schema') != SCHEMA:
        raise WorkerError(f'the description has schema {description.get("schema")}, and this worker reads {SCHEMA}')
    plain_name(description['app'], '.app')
    call: dict[str, Any]
    for call in description['sign']:
        path: PurePosixPath = PurePosixPath(call['path'])
        if path.is_absolute() or '..' in path.parts or not set(call['options']) <= SIGN_OPTIONS:
            raise WorkerError(f'the description has a codesign call this worker does not make: {call}')
    if description['zip'] is not None:
        plain_name(description['zip']['name'], '.zip')
    if description['package'] is not None:
        plain_name(description['package']['name'], '.pkg')
    check: dict[str, Any]
    for check in description['checks']:
        if check['script'] is not None:
            plain_name(check['script'], '.py')
        elif not check['arguments'] or not inside_app(check['arguments'][0]):
            raise WorkerError(f'the description has a check that starts no program of the application: {check}')
        if type(check['seconds']) is not int or check['seconds'] < 1:
            raise WorkerError(f'the description has a check without a time limit in whole seconds: {check}')


def inside_app(argument: str) -> bool:
    path: PurePosixPath = PurePosixPath(argument)
    return argument.startswith(APP_MARK + '/') and '..' not in path.parts


def read_description(archive: Path) -> dict[str, Any]:
    with tarfile.open(archive) as stream:
        member: Any = stream.extractfile(DESCRIPTION)
        result: dict[str, Any] = json.loads(member.read())
    check_description(result)
    return result


def output_names(description: dict[str, Any]) -> list[str]:
    """The packages the worker makes from a hand-over."""
    return [description[kind]['name'] for kind in ('zip', 'package') if description[kind] is not None]


def unpack(archive: Path, digest: str, work: Path) -> tuple[Path, dict[str, Any]]:
    """The application of a hand-over and its description, once the archive and every file proved to be those sent."""
    found: str = file_sha256(archive)
    if found != digest.lower():
        raise WorkerError(f'{archive.name} has the SHA-256 {found}, not {digest}')
    description: dict[str, Any] = read_description(archive)
    with tarfile.open(archive) as stream:
        stream.extractall(work, filter='data')
        # That filter leaves a folder's mode to the umask; the archive states it.
        member: tarfile.TarInfo
        for member in stream.getmembers():
            if member.isdir():
                (work / member.name).chmod(member.mode)
    app: Path = work / APPLICATIONS / description['app']
    require_same('the application is not the one handed over', description['files'], manifest_of(app, present_mode))
    return app, description


# --- Apple's tools -------------------------------------------------------------------------------

def run(command: list[str]) -> str:
    print('+ ' + ' '.join(command), flush=True)
    completed: subprocess.CompletedProcess[str] = subprocess.run(command, check=False, text=True,
                                                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    print(completed.stdout, end='', flush=True)
    if completed.returncode != 0:
        raise WorkerError(f'{command[0]} failed with exit status {completed.returncode}')
    return completed.stdout


def sign(app: Path, description: dict[str, Any], tool: Runner) -> dict[str, dict[str, Any]]:
    """Repeat the packager's codesign calls; the manifest of the signed application."""
    call: dict[str, Any]
    for call in description['sign']:
        tool(['codesign', *call['options'], str(app / call['path'])])
    tool(['codesign', '--verify', '--deep', '--strict', '--verbose=2', str(app)])
    signed: dict[str, dict[str, Any]] = manifest_of(app, present_mode)
    require_same('signing changed more than signatures', without_signatures(description['files']),
                 without_signatures(signed))
    return signed


def make_zip(app: Path, call: dict[str, Any], output: Path, work: Path, signed: dict[str, Any], tool: Runner) -> None:
    archive: Path = output / call['name']
    tool(['ditto', *call['options'], str(app), str(archive)])
    unpacked: Path = work / 'unzipped'
    tool(['ditto', '-x', '-k', str(archive), str(unpacked)])
    require_same(f'{archive.name} does not hold the signed application', signed,
                 manifest_of(unpacked / app.name, present_mode))


def make_package(app: Path, call: dict[str, Any], output: Path, work: Path, tool: Runner) -> Path:
    """The installer package, as the application's packager asks for it. What Apple's template of the component list
    says stays, but for the settings the packager made."""
    package: Path = output / call['name']
    components: Path = work / 'components.plist'
    tool(['pkgbuild', '--analyze', '--root', str(app.parent), str(components)])
    records: list[dict[str, Any]] = plistlib.loads(components.read_bytes())
    settings: dict[str, dict[str, Any]] = {entry['RootRelativeBundlePath']: entry for entry in call['components']}
    if {record['RootRelativeBundlePath'] for record in records} != settings.keys():
        raise WorkerError(f'pkgbuild finds other bundles than the packager named: {records}')
    record: dict[str, Any]
    for record in records:
        record.update(settings[record['RootRelativeBundlePath']])
    components.write_bytes(plistlib.dumps(records))
    tool(['pkgbuild', '--root', str(app.parent), '--component-plist', str(components), *call['options'], str(package)])
    return package


def option(options: list[str], name: str) -> str:
    return options[options.index(name) + 1]


def try_install(package: Path, app: Path, call: dict[str, Any], signed: dict[str, Any], tool: Runner) -> Path:
    """Install the package on this machine and compare the result; the installed application."""
    if os.environ.get('GITHUB_ACTIONS') != 'true':
        raise WorkerError('a package is installed only on a GitHub runner, which is discarded; give --no-install')
    installed: Path = Path(option(call['options'], '--install-location')) / app.name
    if installed.exists():
        raise WorkerError(f'{installed} is there already')
    tool(['sudo', 'installer', '-pkg', str(package), '-target', '/'])
    require_same(f'{installed} is not the signed application', signed, manifest_of(installed, present_mode))
    tool(['codesign', '--verify', '--deep', '--strict', str(installed)])
    return installed


def start_once(app: Path, tool: Runner) -> str:
    """Start an application and end it again; what was seen. Without a window session it is not started."""
    session: str = tool(['launchctl', 'managername']).strip()
    if session != 'Aqua':
        return f'not started: this session ({session}) shows no windows'
    values: dict[str, Any] = plistlib.loads((app / 'Contents/Info.plist').read_bytes())
    child: subprocess.Popen[bytes] = subprocess.Popen([str(app / 'Contents/MacOS' / values['CFBundleExecutable'])])
    try:
        status: int = child.wait(timeout=OBSERVED_SECONDS)
    except subprocess.TimeoutExpired:
        return f'started, and running after {OBSERVED_SECONDS} seconds'
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
    raise WorkerError(f'{app.name} ended with status {status} within {OBSERVED_SECONDS} seconds')


def check_name(check: dict[str, Any]) -> str:
    """A check as a person reads it in the record: its words as given, quoted only where a space or a quote would
    make them ambiguous (shlex.join would also quote {app})."""
    words: list[str] = ([check['script']] if check['script'] is not None else []) + check['arguments']
    return ' '.join(shlex.quote(word) if not word or any(letter.isspace() or letter in '\'"\\' for letter in word)
                    else word for word in words)


def run_checks(app: Path, work: Path, description: dict[str, Any]) -> list[str]:
    """Run the packager's checks on the application at `app`, in their order; what each showed. Each has the time
    limit its packager gave, so a program that hangs (a terminal waiting on input) fails the check."""
    result: list[str] = []
    check: dict[str, Any]
    for check in description['checks']:
        arguments: list[str] = [argument.replace(APP_MARK, str(app)) for argument in check['arguments']]
        if check['script'] is not None:
            arguments = [sys.executable, '-B', str(work / CHECKS / check['script']), *arguments]
        named: str = check_name(check)
        completed: subprocess.CompletedProcess[str]
        try:
            completed = subprocess.run(arguments, input=check['input'], cwd=work, check=False, text=True,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=check['seconds'])
        except subprocess.TimeoutExpired as error:
            raise WorkerError(f'the check {named} did not end within {check["seconds"]} seconds:\n'
                              + (error.output or '')) from error
        missing: list[str] = [text for text in check['expect'] if text not in completed.stdout]
        if completed.returncode != 0 or missing:
            raise WorkerError(f'the check {named} ended with status {completed.returncode}'
                              + (f' without {missing}' if missing else '') + ':\n' + completed.stdout)
        result.append(named + ': passed')
    return result


def gatekeeper(app: Path) -> str:
    """What Gatekeeper answers for the application. It refuses an ad hoc signature, so its answer decides nothing."""
    completed: subprocess.CompletedProcess[str] = subprocess.run(
        ['spctl', '--assess', '--type', 'execute', '--verbose=2', str(app)], check=False, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    return completed.stdout.strip().replace(str(app), app.name)


def assemble(archive: Path, digest: str, output: Path, work: Path, install: bool, tool: Runner = run) -> None:
    app: Path
    description: dict[str, Any]
    app, description = unpack(archive, digest, work)
    signed: dict[str, dict[str, Any]] = sign(app, description, tool)
    output.mkdir(parents=True, exist_ok=True)
    if description['zip'] is not None:
        make_zip(app, description['zip'], output, work, signed, tool)
    package: Path | None = None
    if description['package'] is not None:
        package = make_package(app, description['package'], output, work, tool)
    started: str = 'not asked for'
    checked: list[str] = [check_name(check) + ': not run, nothing was installed' for check in description['checks']]
    if install:
        placed: Path = app if package is None else try_install(package, app, description['package'], signed, tool)
        started = start_once(placed, tool)
        checked = run_checks(placed, work, description)
    names: list[str] = output_names(description)
    record: dict[str, Any] = {
        'schema': SCHEMA, 'made_from': {'archive': archive.name, 'sha256': digest.lower()},
        'packages': {name: file_sha256(output / name) for name in names},
        'code': {name: entry['sha256'] for name, entry in signed.items() if 'code' in entry},
        'installed': install and description['package'] is not None, 'start': started, 'checks': checked,
        'gatekeeper': gatekeeper(app) if tool is run else ''}
    name: str
    for name in names:
        (output / (name + '.sha256')).write_text(f'{record["packages"][name]}  {name}\n', encoding='utf-8')
    (output / (archive.name.removesuffix(ARCHIVE_SUFFIX) + RECORD_SUFFIX)).write_text(
        json.dumps(record, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    print(f'{app.name}: {started}')


def main(arguments: list[str]) -> int:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        description='Sign and wrap an application built elsewhere.')
    commands: Any = parser.add_subparsers(dest='command', required=True)
    command: argparse.ArgumentParser = commands.add_parser('assemble')
    command.add_argument('--archive', type=Path, required=True)
    command.add_argument('--sha256', required=True)
    command.add_argument('--output', type=Path, required=True)
    command.add_argument('--no-install', action='store_true', help='make the packages, and install and start nothing')
    options: argparse.Namespace = parser.parse_args(arguments)
    work: Path = options.output.resolve() / 'work'
    try:
        work.mkdir(parents=True)
        assemble(options.archive, options.sha256, options.output.resolve(), work, not options.no_install)
        shutil.rmtree(work)
    except (WorkerError, OSError, KeyError, tarfile.TarError, ValueError) as error:
        print(f'macos_worker: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
