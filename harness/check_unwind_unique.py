#!/usr/bin/env python3
"""Fail when a linked Mach-O binary's __unwind_info lists one function offset twice.

libunwind finds a function's compact unwind entry with "offset[e] <= pc <
offset[e+1]", so of two second-level entries at one offset it always takes
the last. ld64.lld 23.1.7 writes such pairs (a "no unwind info" entry,
encoding 0, for a label in an empty __text, at the next function's address;
LLVM issues #216154 and #224949), and when the empty one sorts last a C++
exception thrown through that function terminates the program. The harness
links with an ld64.lld patched against it (docs/patched-linker.md); this
gate proves each link has no such pair, whatever linker made it.

It runs `llvm-objdump --unwind-info` on each Mach-O executable, dylib and
bundle given (a directory is searched; object files, archives and other
files are skipped) and collects the function offsets of the second-level
entries ("Second level indices"; the top-level index and the LSDA
descriptors repeat offsets by design and are not read). A second entry at
an offset already seen in that binary is a finding.

Usage:
  python3 harness/check_unwind_unique.py [--objdump PROGRAM] PATH...
Output: `DUPLICATE <binary>: offset 0x... (encodings ..., ...)` per finding,
then `SUMMARY <n> binaries, <m> duplicate offsets`.
Exit status: 0 none, 1 a duplicate, 2 a usage error or llvm-objdump failing.
Standard library only.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

# 64-bit Mach-O, either byte order; fat (universal) files, either byte order.
THIN_MAGICS: tuple[bytes, ...] = (b'\xcf\xfa\xed\xfe', b'\xfe\xed\xfa\xcf')
FAT_MAGICS: tuple[bytes, ...] = (b'\xca\xfe\xba\xbe', b'\xbe\xba\xfe\xca')
# MH_EXECUTE, MH_DYLIB, MH_BUNDLE: what a link writes (MH_OBJECT is not linked).
LINKED_FILE_TYPES: frozenset[int] = frozenset({0x2, 0x6, 0x8})
SKIPPED_DIRECTORIES: frozenset[str] = frozenset({'.git', '.ccache', 'CMakeFiles', '__pycache__'})
ENTRY: re.Pattern[str] = re.compile(
    r'^\s*\[\d+\]: function offset=(0x[0-9a-fA-F]+), encoding(?:\[\d+\])?=(0x[0-9a-fA-F]+)')
SECTION_START: re.Pattern[str] = re.compile(r'^\s*Second level indices:')


def linked_macho(path: Path) -> bool:
    """A 64-bit Mach-O executable, dylib or bundle, or a fat file (llvm-objdump reads its slices)."""
    try:
        with path.open('rb') as stream:
            header: bytes = stream.read(16)
    except OSError:
        return False
    if header[:4] in FAT_MAGICS:
        # Java class files share 0xcafebabe; a fat Mach-O's slice count is small.
        return len(header) >= 8 and 0 < int.from_bytes(header[4:8], 'big') < 20
    if header[:4] not in THIN_MAGICS or len(header) < 16:
        return False
    order: str = 'little' if header[:4] == THIN_MAGICS[0] else 'big'
    return int.from_bytes(header[12:16], order) in LINKED_FILE_TYPES


def binaries(paths: list[Path]) -> list[Path]:
    found: list[Path] = []
    path: Path
    for path in paths:
        if path.is_dir():
            directory: str
            names: list[str]
            files: list[str]
            for directory, names, files in os.walk(path):
                names[:] = sorted(name for name in names if name not in SKIPPED_DIRECTORIES)
                name: str
                for name in sorted(files):
                    candidate: Path = Path(directory) / name
                    if not candidate.is_symlink() and candidate.is_file() and linked_macho(candidate):
                        found.append(candidate)
        elif path.is_file() and linked_macho(path):
            found.append(path)
    return found


def duplicates(text: str) -> list[tuple[str, list[str]]]:
    """(offset, encodings) for each second-level function offset listed more than once in one __unwind_info
    section, in first-seen order. Each "Contents of" line starts a section (a fat file prints one per
    architecture), and only the lines after "Second level indices:" are read."""
    result: list[tuple[str, list[str]]] = []
    seen: dict[str, list[str]] = {}
    inside: bool = False

    def flush() -> None:
        result.extend((offset, encodings) for offset, encodings in seen.items() if len(encodings) > 1)
        seen.clear()

    line: str
    for line in text.splitlines():
        if line.lstrip().startswith('Contents of'):
            flush()
            inside = False
        elif SECTION_START.match(line):
            inside = True
        elif inside:
            matched: re.Match[str] | None = ENTRY.match(line)
            if matched is not None:
                offset: str = format(int(matched.group(1), 16), '#010x')
                seen.setdefault(offset, []).append(matched.group(2).lower())
    flush()
    return result


def find_objdump(given: str | None) -> str | None:
    if given:
        return given
    clang: str | None = shutil.which('clang')
    if clang is not None:
        beside: Path = Path(clang).resolve().parent / 'llvm-objdump'
        if beside.is_file():
            return str(beside)
    return shutil.which('llvm-objdump')


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description='Fail on a Mach-O __unwind_info function offset listed twice.')
    parser.add_argument('--objdump', default=None, help='llvm-objdump (default: beside clang, else on PATH)')
    parser.add_argument('paths', nargs='+', type=Path)
    arguments = parser.parse_args(argv)
    objdump: str | None = find_objdump(arguments.objdump)
    if objdump is None:
        print('check_unwind_unique: no llvm-objdump beside clang or on PATH', file=sys.stderr)
        return 2
    found: list[Path] = binaries(arguments.paths)
    findings: int = 0
    binary: Path
    for binary in found:
        try:
            completed = subprocess.run([objdump, '--unwind-info', str(binary)], capture_output=True, text=True,
                                       check=False, timeout=600)
        except (OSError, subprocess.TimeoutExpired) as error:
            print(f'check_unwind_unique: {objdump} failed on {binary}: {error}', file=sys.stderr)
            return 2
        if completed.returncode != 0:
            print(f'check_unwind_unique: {objdump} --unwind-info {binary} failed: {completed.stderr.strip()}',
                  file=sys.stderr)
            return 2
        offset: str
        encodings: list[str]
        for offset, encodings in duplicates(completed.stdout):
            print(f'DUPLICATE {binary}: offset {offset} (encodings {", ".join(encodings)})')
            findings += 1
    print(f'SUMMARY {len(found)} binaries, {findings} duplicate offsets')
    return 1 if findings else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
