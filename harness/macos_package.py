#!/usr/bin/env python3
"""The part of packaging a macOS application that a host without Apple's tools does.

Everything Apple's checks look at on a user's Mac is made by Apple's tools: a
GitHub worker signs the application with codesign and wraps it with ditto and
pkgbuild (macos_worker.py). It is built, complete but for that, on the
building host. An application's packager stays the one description of its
packages. It calls the same tools there as on a Mac, by name, and the
commands of this file answer:

- codesign, ditto and pkgbuild write down what the packager asks for and keep
  the application as it is at that moment. hand_over() then writes, for each
  application, one archive holding it, a manifest of its files and those calls;
- handover-check, which is not Apple's, writes down a check the worker runs
  on the installed application: a program of it, or a script carried in the
  archive, with its arguments, input and the output it must show;
- lipo -archs reads a file;
- otool, install_name_tool and strip are LLVM's.

command_folder() makes a folder holding them all for the front of PATH
(tapeout_app.py). Each takes the arguments the packagers use, and refuses any
other. A program keeps the ad hoc signature its linker gave it. The same
inputs give the same archive: one fixed time, a fixed order, and the modes
0755 for what is executable and 0644 for the rest.
"""
from __future__ import annotations

import argparse
from collections.abc import Callable
import gzip
import io
import json
import os
from pathlib import Path
import plistlib
import shlex
import shutil
import sys
import tarfile
from typing import Any

import macos_worker

STATE_FILE: str = 'calls.json'
STATE_FOLDER: str = 'handover'


class PackageError(RuntimeError):
    """An input this module cannot package; the message says why."""


# --- what a packager asked for --------------------------------------------------------------------------

class Calls:
    """The calls of one packaging run, kept in a folder between the commands: per application the codesign, ditto and
    pkgbuild calls, and the application itself once it is wrapped."""

    def __init__(self, folder: Path) -> None:
        self.folder: Path = folder
        self.path: Path = folder / STATE_FILE
        self.apps: dict[str, dict[str, Any]] = {}
        if self.path.is_file():
            self.apps = json.loads(self.path.read_text(encoding='utf-8'))

    def app(self, name: str) -> dict[str, Any]:
        return self.apps.setdefault(name, {'sign': [], 'zip': None, 'package': None, 'files': None, 'checks': []})

    def save(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.apps, indent=2, sort_keys=True), encoding='utf-8')

    def kept(self, name: str) -> Path:
        return self.folder / macos_worker.APPLICATIONS / name

    def add_signature(self, path: Path, options: list[str]) -> None:
        parts: tuple[str, ...] = path.absolute().parts
        places: list[int] = [index for index, part in enumerate(parts) if part.endswith('.app')]
        if not places or not path.exists():
            raise PackageError(f'{path} is in no application bundle')
        app: dict[str, Any] = self.app(parts[places[-1]])
        if app['files'] is not None:
            raise PackageError(f'{path} is signed after its application was wrapped')
        app['sign'].append({'path': '/'.join(parts[places[-1] + 1:]) or '.', 'options': options})

    def add_check(self, bundle: Path, script: Path | None, check: dict[str, Any]) -> None:
        """A check for the worker to run on the installed application, carrying its script."""
        if bundle.suffix != '.app' or not bundle.is_dir():
            raise PackageError(f'{bundle} is no application bundle')
        if script is not None:
            carried: Path = self.folder / macos_worker.CHECKS / script.name
            if carried.exists() and carried.read_bytes() != script.read_bytes():
                raise PackageError(f'two check scripts are named {script.name}')
            carried.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(script, carried)
        self.app(bundle.name)['checks'].append(check)

    def add_output(self, bundle: Path, kind: str, call: dict[str, Any]) -> None:
        """Keep the application for the worker, or prove that a second package holds the same one."""
        app: dict[str, Any] = self.app(bundle.name)
        if not app['sign']:
            raise PackageError(f'{bundle} is wrapped before the packager signs it')
        if app[kind] is not None:
            raise PackageError(f'{bundle.name} has two {kind} calls: {app[kind]["name"]} and {call["name"]}')
        files: dict[str, dict[str, Any]] = macos_worker.manifest_of(bundle)
        if app['files'] is None:
            shutil.copytree(bundle, self.kept(bundle.name), symlinks=True)
            app['files'] = files
        else:
            macos_worker.require_same(f'{call["name"]} would hold another {bundle.name}', app['files'], files)
        app[kind] = call


def write_archive(app: Path, description: dict[str, Any], scripts: Path, output: Path) -> None:
    """The hand-over of one application: its description, its checks' scripts, then the application."""
    raw: Any
    with output.open('wb') as raw, gzip.GzipFile('', 'wb', 9, raw, 0) as packed, tarfile.open(
            fileobj=packed, mode='w', format=tarfile.PAX_FORMAT) as archive:
        text: bytes = (json.dumps(description, indent=2, sort_keys=True) + '\n').encode('utf-8')
        entry: tarfile.TarInfo = tarfile.TarInfo(macos_worker.DESCRIPTION)
        entry.mode, entry.size = 0o644, len(text)
        archive.addfile(entry, io.BytesIO(text))
        script: str
        for script in sorted({check['script'] for check in description['checks'] if check['script'] is not None}):
            entry = tarfile.TarInfo(f'{macos_worker.CHECKS}/{script}')
            body: bytes = (scripts / script).read_bytes()
            entry.mode, entry.size = 0o644, len(body)
            archive.addfile(entry, io.BytesIO(body))
        path: Path
        for path in [app, *sorted(app.rglob('*'), key=lambda path: path.relative_to(app).parts)]:
            entry = tarfile.TarInfo(f'{macos_worker.APPLICATIONS}/{path.relative_to(app.parent).as_posix()}')
            entry.mode = 0o755
            if path.is_symlink():
                entry.type, entry.linkname = tarfile.SYMTYPE, os.readlink(path)
                archive.addfile(entry)
            elif path.is_dir():
                entry.type = tarfile.DIRTYPE
                archive.addfile(entry)
            else:
                entry.mode, entry.size = macos_worker.handed_mode(path), path.stat().st_size
                stream: Any
                with path.open('rb') as stream:
                    archive.addfile(entry, stream)


def hand_over(folder: Path, output: Path) -> list[Path]:
    """Write the archive of every application the packagers wrapped, named after its packages."""
    calls: Calls = Calls(folder)
    result: list[Path] = []
    name: str
    app: dict[str, Any]
    for name, app in sorted(calls.apps.items()):
        if app['files'] is None:
            raise PackageError(f'{name} was signed and never wrapped')
        description: dict[str, Any] = {'schema': macos_worker.SCHEMA, 'app': name, **app}
        macos_worker.check_description(description)
        package: str = macos_worker.output_names(description)[-1]
        archive: Path = output / (package.rpartition('.')[0] + macos_worker.ARCHIVE_SUFFIX)
        if archive.exists():
            raise PackageError(f'two applications would be handed over as {archive.name}')
        write_archive(calls.kept(name), description, calls.folder / macos_worker.CHECKS, archive)
        result.append(archive)
    if not result:
        raise PackageError('the packagers wrapped no application')
    return result


# --- the commands ---------------------------------------------------------------------------------------------

def codesign(arguments: list[str], folder: Path) -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(prog='codesign', allow_abbrev=False)
    parser.add_argument('--sign')
    parser.add_argument('--force', action='store_true')
    parser.add_argument('--deep', action='store_true')
    parser.add_argument('--verify', action='store_true')
    parser.add_argument('--strict', action='store_true')
    parser.add_argument('path', type=Path)
    options: argparse.Namespace = parser.parse_args(arguments)
    if options.verify == (options.sign is not None):
        parser.error('give --verify, or --sign - for an ad hoc signature')
    if not options.verify and options.sign != '-':
        parser.error('only an ad hoc signature is asked of the worker: --sign -')
    calls: Calls = Calls(folder)
    calls.add_signature(options.path, arguments[:-1])
    calls.save()


def ditto(arguments: list[str], folder: Path) -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(prog='ditto', allow_abbrev=False)
    parser.add_argument('-c', action='store_true', required=True, dest='create')
    parser.add_argument('-k', action='store_true', required=True, dest='zip')
    parser.add_argument('--keepParent', action='store_true', required=True)
    parser.add_argument('--sequesterRsrc', action='store_true')
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    options: argparse.Namespace = parser.parse_args(arguments)
    calls: Calls = Calls(folder)
    calls.add_output(options.source, 'zip', {'name': options.output.name, 'options': arguments[:-2]})
    calls.save()


def bundles_in(root: Path) -> list[Path]:
    others: list[str] = [path.name for path in root.iterdir() if path.suffix != '.app']
    if others:
        raise PackageError(f'{root} holds something that is no application: ' + ', '.join(sorted(others)))
    return sorted(root.iterdir())


def pkgbuild(arguments: list[str], folder: Path) -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(prog='pkgbuild', allow_abbrev=False)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--analyze', action='store_true')
    parser.add_argument('--component-plist', type=Path)
    parser.add_argument('--install-location')
    parser.add_argument('--identifier')
    parser.add_argument('--version')
    parser.add_argument('--compression', choices=('latest', 'legacy'))
    parser.add_argument('--min-os-version')
    parser.add_argument('output', type=Path)
    options: argparse.Namespace = parser.parse_args(arguments)
    bundles: list[Path] = bundles_in(options.root)
    if options.analyze:
        # The names alone: the worker takes the rest of the template from its own pkgbuild.
        options.output.write_bytes(plistlib.dumps([{'RootRelativeBundlePath': bundle.name} for bundle in bundles]))
        return
    if len(bundles) != 1 or not (options.component_plist and options.install_location and options.identifier
                                 and options.version):
        parser.error('a package holds one application and states its component list, install location, identifier and '
                     'version')
    kept: list[str] = []
    name: str
    for name in ('install_location', 'identifier', 'version', 'compression', 'min_os_version'):
        value: str | None = getattr(options, name)
        if value is not None:
            kept += ['--' + name.replace('_', '-'), value]
    calls: Calls = Calls(folder)
    calls.add_output(bundles[0], 'package', {'name': options.output.name, 'options': kept, 'components':
                                             plistlib.loads(options.component_plist.read_bytes())})
    calls.save()


def handover_check(arguments: list[str], folder: Path) -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        prog='handover-check', allow_abbrev=False,
        description=f'A check the worker runs on the installed application; {macos_worker.APP_MARK} in an argument is '
                    'its path. Without --script the first argument is a program of the application.')
    parser.add_argument('--app', type=Path, required=True)
    parser.add_argument('--script', type=Path, help='a Python script the archive carries, run with the arguments')
    parser.add_argument('--input', default='', help='the text given on standard input')
    parser.add_argument('--expect', action='append', default=[], help='text the output must hold (repeatable)')
    parser.add_argument('--seconds', type=int, required=True, help='the time limit of the check')
    parser.add_argument('arguments', nargs='+')
    options: argparse.Namespace = parser.parse_args(arguments)
    script: str | None = options.script.name if options.script is not None else None
    check: dict[str, Any] = {'script': script, 'arguments': options.arguments, 'input': options.input,
                             'expect': options.expect, 'seconds': options.seconds}
    if options.seconds < 1:
        parser.error('--seconds is a positive number of seconds')
    if script is None and not macos_worker.inside_app(options.arguments[0]):
        parser.error(f'without --script the first argument is a program of the application: {macos_worker.APP_MARK}/...')
    calls: Calls = Calls(folder)
    calls.add_check(options.app, options.script, check)
    calls.save()


def lipo(arguments: list[str], folder: Path) -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(prog='lipo', allow_abbrev=False)
    parser.add_argument('-archs', type=Path, required=True, dest='path')
    print(macos_worker.read_code(parser.parse_args(arguments).path)[0])


COMMANDS: dict[str, Callable[[list[str], Path], None]] = {
    'codesign': codesign, 'ditto': ditto, 'handover-check': handover_check, 'lipo': lipo, 'pkgbuild': pkgbuild}
# LLVM's programs that answer to an Apple tool's name.
LLVM_COMMANDS: dict[str, str] = {'otool': 'llvm-objdump', 'install_name_tool': 'llvm-objcopy', 'strip': 'llvm-strip'}


def command_folder(folder: Path, llvm_bin: Path) -> Path:
    """Fill a folder for the front of PATH with every command here, under the name a packager calls, and forget the
    calls of an earlier run."""
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    name: str
    program: str
    for name, program in LLVM_COMMANDS.items():
        if not (llvm_bin / program).is_file():
            raise PackageError(f'{llvm_bin} has no {program}')
        (folder / name).symlink_to(llvm_bin / program)
    for name in COMMANDS:
        script: Path = folder / name
        script.write_text('#!/bin/sh\nexec ' + shlex.join([sys.executable, '-B', str(Path(__file__).resolve()), name,
                                                           str(folder / STATE_FOLDER)]) + ' "$@"\n', encoding='utf-8')
        script.chmod(0o755)
    return folder


def main(arguments: list[str]) -> int:
    if len(arguments) < 2 or arguments[0] not in COMMANDS:
        print('macos_package: give one of ' + ', '.join(sorted(COMMANDS)) + ', the folder of the calls, and the '
              "tool's arguments", file=sys.stderr)
        return 2
    try:
        COMMANDS[arguments[0]](arguments[2:], Path(arguments[1]))
    except (PackageError, macos_worker.WorkerError, OSError) as error:
        print(f'{arguments[0]}: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
