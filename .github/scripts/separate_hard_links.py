#!/usr/bin/env python3
"""Make every hard-linked program in an older harness's Windows toolchain a file of its own.

A product's harness.lock may pin a harness older than 78172a2, whose
restore extracted the published CLANG64 tree with its hard links kept:
clang.exe and clang++.exe one file, and Windows then runs clang.exe under
clang++'s name once clang++ has run, compiling C as C++ (template_harness#31).
The bootstrap proof runs this over the workspace before such a product's
build. A harness at or after 78172a2 extracts separate files, and the
current harness restores the official LLVM archive, which has no links, so
this finds nothing there. Drop it when every product's harness.lock has
reached the current harness.

    python3 separate_hard_links.py WORKSPACE
"""
from __future__ import annotations
import os
from pathlib import Path
import shutil
import sys


def separate(directory: Path) -> list[str]:
    """Replace each file in directory with more than one link by a copy of itself; return their names."""
    separated: list[str] = []
    path: Path
    for path in sorted(directory.iterdir()):
        if path.is_symlink() or not path.is_file() or path.stat().st_nlink < 2:
            continue
        copy: Path = path.with_name(path.name + '.separate')
        shutil.copyfile(path, copy)
        shutil.copystat(path, copy)
        os.replace(copy, path)
        separated.append(path.name)
    return separated


def main() -> None:
    toolchains: Path = Path(sys.argv[1]) / '.toolchain'
    directory: Path
    for directory in sorted(toolchains.glob('*/msys64/clang64/bin')):
        names: list[str] = separate(directory)
        if names:
            print('Separated ' + str(len(names)) + ' hard-linked programs of ' + str(directory) + ': ' + ' '.join(names),
                  flush=True)


if __name__ == '__main__':
    main()
