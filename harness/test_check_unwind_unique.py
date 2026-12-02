"""Unit tests for check_unwind_unique.py, the gate against duplicate __unwind_info entries.

Properties:
  U1  the second-level entries' function offsets are read from llvm-objdump --unwind-info
      (regular and compressed pages); an offset listed twice in one section is a finding,
      with both encodings; the top-level index and the LSDA descriptors are not read;
  U2  each "Contents of" starts a section, so a fat file's architectures do not collide;
  U3  only linked Mach-O files (executable, dylib, bundle, or fat) are checked: object
      files and other files are skipped, also inside a directory;
  U4  the tool exits 1 on a duplicate, 0 without, 2 when llvm-objdump fails or is missing,
      and prints a DUPLICATE line per finding and a SUMMARY.
The fixtures (testdata/unwind_info_*.txt) are excerpts of the real dump of the plan-paint link
in the desk report (llvm-objdump 22.1.8 --unwind-info of paint-icon-palette-tests, compressed
pages, three of its six pairs), plus one regular page in llvm-objdump's format (MachODump.cpp).
The parser finds exactly the six pairs in the whole 2.5 MB dump (checked 2026-12-02).
"""
from __future__ import annotations

import contextlib
import io
from pathlib import Path
import struct
import sys
import tempfile
import textwrap
import unittest

import check_unwind_unique as gate

DATA: Path = Path(__file__).resolve().parent / 'testdata'
DUPLICATE: str = (DATA / 'unwind_info_duplicate.txt').read_text(encoding='utf-8')
UNIQUE: str = (DATA / 'unwind_info_unique.txt').read_text(encoding='utf-8')


def macho(path: Path, file_type: int) -> Path:
    """A 64-bit little-endian Mach-O header of that file type (enough for the magic check)."""
    path.write_bytes(struct.pack('<IiiI', 0xfeedfacf, 0x0100000c, 0, file_type) + b'\0' * 16)
    return path


class ParseTests(unittest.TestCase):
    def test_u1_second_level_duplicates(self) -> None:
        self.assertEqual(gate.duplicates(DUPLICATE),
                         [('0x00181cc8', ['0x04000001', '0x00000000']), ('0x00fb79d0', ['0x5400001f', '0x00000000']),
                          ('0x00fb8c68', ['0x0400001f', '0x00000000']), ('0x00fd0040', ['0x00000000', '0x5400001f'])])
        self.assertEqual(gate.duplicates(UNIQUE), [], 'the LSDA descriptors list 0x00fb79d0 too and are not read')

    def test_u2_sections_are_separate(self) -> None:
        fat: str = UNIQUE.replace('paint-icon-palette-tests:', 'slice one:') + '\n' + UNIQUE
        self.assertEqual(gate.duplicates(fat), [])
        self.assertEqual(len(gate.duplicates(UNIQUE + '\n' + DUPLICATE)), 4)


class FileTests(unittest.TestCase):
    def test_u3_only_linked_machos(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            root: Path = Path(scratch)
            (root / 'bin').mkdir()
            (root / 'obj').mkdir()
            program: Path = macho(root / 'bin' / 'program', 0x2)
            library: Path = macho(root / 'bin' / 'libthing.dylib', 0x6)
            macho(root / 'obj' / 'thing.o', 0x1)
            (root / 'bin' / 'notes.txt').write_text('not a binary', encoding='utf-8')
            (root / '.git').mkdir()
            macho(root / '.git' / 'program', 0x2)
            self.assertEqual(gate.binaries([root]), [library, program])
            self.assertTrue(gate.linked_macho(program))
            self.assertFalse(gate.linked_macho(root / 'obj' / 'thing.o'))


class MainTests(unittest.TestCase):
    def run_gate(self, root: Path, listing: str, status: int = 0) -> tuple[int, str, str]:
        (root / 'listing.txt').write_text(listing, encoding='utf-8')
        objdump: Path = root / 'llvm-objdump'
        objdump.write_text(textwrap.dedent(f'''\
            #!{sys.executable}
            import sys
            sys.stdout.write(open({str(root / 'listing.txt')!r}).read())
            sys.exit({status})
            '''), encoding='utf-8')
        objdump.chmod(0o755)
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            result: int = gate.main(['--objdump', str(objdump), str(root / 'build')])
        return result, out.getvalue(), err.getvalue()

    def test_u4_exit_status_and_output(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            root: Path = Path(scratch)
            (root / 'build').mkdir()
            macho(root / 'build' / 'program', 0x2)
            status, output, _ = self.run_gate(root, DUPLICATE)
            self.assertEqual(status, 1)
            self.assertIn('DUPLICATE ' + str(root / 'build' / 'program') + ': offset 0x00181cc8 '
                          '(encodings 0x04000001, 0x00000000)', output)
            self.assertIn('SUMMARY 1 binaries, 4 duplicate offsets', output)
            status, output, _ = self.run_gate(root, UNIQUE)
            self.assertEqual(status, 0)
            self.assertIn('SUMMARY 1 binaries, 0 duplicate offsets', output)
            status, _, error = self.run_gate(root, '', status=1)
            self.assertEqual(status, 2)
            self.assertIn('failed', error)


if __name__ == '__main__':
    unittest.main()
