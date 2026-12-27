#!/usr/bin/env python3
"""Copies a Linux system's headers and link libraries into a sysroot a cross build uses.

Run on the system to copy (a container of the CI image). It writes what
cmake/llvm-linux-target.cmake reads: usr/include, the architecture's
libraries (shared objects, archives, crt objects, linker scripts), gcc's crt
directory, the pkg-config files, and sysroot.json naming the packages the
files belong to. Compiler libraries (LLVM, sanitizers, GPU drivers) are left
out. The archive is reproducible: sorted names, no owners, no times.
"""
from __future__ import annotations
import argparse
import io
import json
import os
import platform
import subprocess
import tarfile
from pathlib import Path

LEFT_OUT: tuple[str, ...] = ('libLLVM', 'libclang', 'libgallium', 'libmlir', 'libMLIR', 'libpython', 'libicu', 'liblldb')
LIBRARY_DIRECTORIES_KEPT: tuple[str, ...] = ('pkgconfig', 'glib-2.0', 'dbus-1.0', 'graphene-1.0')


def members(architecture: str) -> list[Path]:
    """Every path of the sysroot, absolute on the system it is copied from."""
    libraries: Path = Path('/usr/lib') / (architecture + '-linux-gnu')
    found: list[Path] = [path for path in Path('/usr/include').rglob('*')
                         if 'c++' not in path.parts and not (path.is_symlink() and not path.exists())]
    for path in libraries.iterdir():
        if path.is_dir() and not path.is_symlink():
            if path.name in LIBRARY_DIRECTORIES_KEPT:
                found += path.rglob('*')
        elif path.name.startswith(LEFT_OUT):
            continue
        elif '.so' in path.name or path.suffix in ('.a', '.o'):
            found.append(path)
    found += (Path('/usr/lib/gcc') / (architecture + '-linux-gnu')).glob('*/crt*.o')
    found += (Path('/usr/lib/gcc') / (architecture + '-linux-gnu')).glob('*/libgcc*')
    found += Path('/usr/share/pkgconfig').glob('*.pc')
    found += Path('/usr/lib64').glob('ld-linux*')
    return sorted(set(path for path in found if path.is_symlink() or path.is_file()))


def main() -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path, help='the .tar.gz to write')
    args: argparse.Namespace = parser.parse_args()
    architecture: str = platform.machine()
    packages: str = subprocess.run(['dpkg-query', '-W', '-f', '${Package} ${Version}\n'], check=True,
                                   capture_output=True, text=True).stdout
    record: bytes = (json.dumps({'architecture': architecture, 'packages': sorted(packages.splitlines())},
                                indent=1) + '\n').encode()
    with tarfile.open(args.output, 'w:gz', compresslevel=6) as archive:
        entry: tarfile.TarInfo = tarfile.TarInfo('sysroot.json')
        entry.size = len(record)
        archive.addfile(entry, io.BytesIO(record))
        for name, target in (('lib', 'usr/lib'), ('lib64', 'usr/lib64')):
            entry = tarfile.TarInfo(name)
            entry.type, entry.linkname = tarfile.SYMTYPE, target
            archive.addfile(entry)
        for path in members(architecture):
            entry = archive.gettarinfo(str(path), arcname=str(path)[1:])
            entry.uid = entry.gid = entry.mtime = 0
            entry.uname = entry.gname = ''
            if entry.issym() and entry.linkname.startswith('/'):
                entry.linkname = os.path.relpath(entry.linkname, path.parent)
            if entry.isreg():
                with path.open('rb') as body:
                    archive.addfile(entry, body)
            else:
                archive.addfile(entry)


if __name__ == '__main__':
    main()
