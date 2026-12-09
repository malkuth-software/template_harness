"""compiler_identity finds lld of the compiler's release where the toolchain file looks, and reads its version."""
from __future__ import annotations
import os
from pathlib import Path
import tempfile
import unittest

import compiler_identity


def executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'#!/bin/sh\n')
    path.chmod(0o755)
    return path


class LinkerLookupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.root: Path = Path(self.directory.name).resolve()

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_linux_finds_ld_lld_beside_clang(self) -> None:
        clang: Path = executable(self.root / 'usr/lib/llvm-23/bin/clang')
        linker: Path = executable(self.root / 'usr/lib/llvm-23/bin/ld.lld')
        executable(self.root / 'usr/lib/llvm-23/bin/ld64.lld')
        self.assertEqual(compiler_identity.find_linker(clang, 'Linux'), linker)

    @unittest.skipIf(os.name == 'nt', 'symbolic links need a privilege on Windows')
    def test_linux_follows_the_compiler_link(self) -> None:
        # Alpine: /usr/bin/clang links to /usr/lib/llvm23/bin/clang, and lld23 sits beside the target.
        target: Path = executable(self.root / 'usr/lib/llvm23/bin/clang')
        linker: Path = executable(self.root / 'usr/lib/llvm23/bin/ld.lld')
        (self.root / 'usr/bin').mkdir(parents=True)
        link: Path = self.root / 'usr/bin/clang'
        link.symlink_to(target)
        self.assertEqual(compiler_identity.find_linker(link, 'Linux'), linker)

    def test_macos_finds_the_homebrew_lld_keg(self) -> None:
        clang: Path = executable(self.root / 'opt/homebrew/opt/llvm@23/bin/clang')
        linker: Path = executable(self.root / 'opt/homebrew/opt/lld@23/bin/ld64.lld')
        executable(self.root / 'opt/homebrew/opt/lld@23/bin/ld.lld')
        self.assertEqual(compiler_identity.find_linker(clang, 'Darwin'), linker)

    @unittest.skipIf(os.name == 'nt', 'symbolic links need a privilege on Windows')
    def test_macos_finds_the_keg_from_the_cellar(self) -> None:
        target: Path = executable(self.root / 'opt/homebrew/Cellar/llvm@23/23.1.7/bin/clang')
        linker: Path = executable(self.root / 'opt/homebrew/opt/lld@23/bin/ld64.lld')
        (self.root / 'bin').mkdir()
        link: Path = self.root / 'bin/clang'
        link.symlink_to(target)
        self.assertEqual(compiler_identity.find_linker(link, 'Darwin'), linker)

    def test_macos_prefers_lld_beside_clang(self) -> None:
        clang: Path = executable(self.root / 'llvm/bin/clang')
        linker: Path = executable(self.root / 'llvm/bin/ld64.lld')
        self.assertEqual(compiler_identity.find_linker(clang, 'Darwin'), linker)

    def test_no_linker_is_none(self) -> None:
        clang: Path = executable(self.root / 'usr/lib/llvm-23/bin/clang')
        self.assertIsNone(compiler_identity.find_linker(clang, 'Linux'))
        self.assertIsNone(compiler_identity.find_linker(clang, 'Darwin'))

    def test_windows_carries_no_linker(self) -> None:
        clang: Path = executable(self.root / '.toolchain/windows-x64/llvm/bin/clang')
        executable(self.root / '.toolchain/windows-x64/llvm/bin/ld.lld')
        self.assertIsNone(compiler_identity.find_linker(clang, 'Windows'))


class LinkerVersionTests(unittest.TestCase):
    def test_versions(self) -> None:
        self.assertEqual(compiler_identity.linker_version('LLD 23.1.7 (compatible with GNU linkers)\n'), '23.1.7')
        self.assertEqual(compiler_identity.linker_version('Homebrew LLD 23.1.7\n'), '23.1.7')
        # The pinned, patched ld64.lld (toolchain.lock, lld-23.1.7-gf1) carries the vendor "gf1".
        self.assertEqual(compiler_identity.linker_version('gf1 LLD 23.1.7\n'), '23.1.7')
        self.assertEqual(compiler_identity.linker_version('Ubuntu LLD 23.1.7 (compatible with GNU linkers)'), '23.1.7')
        self.assertIsNone(compiler_identity.linker_version('GNU ld (GNU Binutils) 2.42\n'))
        self.assertIsNone(compiler_identity.linker_version('@(#)PROGRAM:ld PROJECT:ld-1167.5\n'))

    def test_the_pin_is_the_compiler_release(self) -> None:
        self.assertEqual(compiler_identity.VERSION, '23.1.7')
        self.assertEqual(compiler_identity.HOMEBREW_LLD_KEG, 'lld@23')


if __name__ == '__main__':
    unittest.main()
