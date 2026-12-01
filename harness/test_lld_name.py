"""The lld program llvm22.cmake requires, by host and target triple
(harness/cmake/llvm22-lld-name.cmake): ld64.lld on macOS, ld.lld on Linux and
for *-windows-gnu (MSYS2 CLANG64), lld-link for *-windows-msvc, a Windows
program's .exe aside. Runs the CMake functions with cmake -P (no compiler)."""
from __future__ import annotations
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import harness_testing

HARNESS: Path = harness_testing.HARNESS
NAME_SCRIPT: Path = HARNESS / 'cmake' / 'llvm22-lld-name.cmake'
CMAKE: str | None = shutil.which('cmake')


def cmake_result(body: str) -> str:
    """What a cmake -P script that includes the name functions and runs body prints."""
    with tempfile.TemporaryDirectory() as scratch:
        script: Path = Path(scratch) / 'case.cmake'
        script.write_text(f'include("{NAME_SCRIPT.as_posix()}")\n{body}\n', encoding='utf-8')
        completed: subprocess.CompletedProcess[str] = subprocess.run(
            [CMAKE or 'cmake', '-P', str(script)], capture_output=True, text=True, timeout=60, check=False)
    if completed.returncode != 0:
        raise AssertionError(completed.stderr)
    return (completed.stdout + completed.stderr).strip()


def name_for(host: str, triple: str) -> str:
    return cmake_result(f'harness_lld_name(name "{host}" "{triple}")\nmessage("${{name}}")')


def matches(path: str, name: str) -> str:
    return cmake_result(f'harness_lld_name_matches(ok "{path}" "{name}")\nmessage("${{ok}}")')


@unittest.skipUnless(CMAKE is not None, 'needs cmake (cmake -P runs no compiler)')
class LldNameTests(unittest.TestCase):
    def test_macos_links_with_ld64_lld(self) -> None:
        self.assertEqual(name_for('Darwin', ''), 'ld64.lld')
        self.assertEqual(name_for('Darwin', 'arm64-apple-darwin25.6.0'), 'ld64.lld')
        self.assertEqual(matches('/opt/homebrew/opt/lld@22/bin/ld64.lld', 'ld64.lld'), 'TRUE')

    def test_linux_links_with_ld_lld(self) -> None:
        self.assertEqual(name_for('Linux', ''), 'ld.lld')
        self.assertEqual(name_for('Linux', 'x86_64-unknown-linux-gnu'), 'ld.lld')
        self.assertEqual(matches('/usr/lib/llvm-22/bin/ld.lld', 'ld.lld'), 'TRUE')

    def test_msys2_clang64_links_with_ld_lld_exe(self) -> None:
        self.assertEqual(name_for('Windows', 'x86_64-w64-windows-gnu'), 'ld.lld')
        self.assertEqual(name_for('Windows', 'x86_64-w64-mingw32'), 'ld.lld')
        self.assertEqual(matches('D:/a/x/msys64/clang64/bin/ld.lld.exe', 'ld.lld'), 'TRUE')
        self.assertEqual(matches('D:/a/x/msys64/clang64/bin/ld.lld.EXE', 'ld.lld'), 'TRUE')

    def test_the_msvc_triple_links_with_lld_link(self) -> None:
        self.assertEqual(name_for('Windows', 'x86_64-pc-windows-msvc'), 'lld-link')
        self.assertEqual(name_for('Darwin', 'x86_64-pc-windows-msvc'), 'lld-link')
        self.assertEqual(matches('C:/llvm/bin/lld-link.exe', 'lld-link'), 'TRUE')
        self.assertEqual(matches('/opt/homebrew/opt/lld@22/bin/lld-link', 'lld-link'), 'TRUE')

    def test_another_flavour_is_refused(self) -> None:
        self.assertEqual(matches('D:/a/x/msys64/clang64/bin/ld.lld.exe', 'lld-link'), 'FALSE')
        self.assertEqual(matches('/usr/bin/ld.lld', 'ld64.lld'), 'FALSE')
        self.assertEqual(matches('/usr/bin/lld', 'ld.lld'), 'FALSE')


class ToolchainUsesTheRuleTests(unittest.TestCase):
    def test_llvm22_cmake_names_lld_by_the_target(self) -> None:
        toolchain: str = (HARNESS / 'cmake' / 'llvm22.cmake').read_text(encoding='utf-8')
        self.assertIn('include("${CMAKE_CURRENT_LIST_DIR}/llvm22-lld-name.cmake")', toolchain)
        self.assertIn('harness_lld_name(_harness_lld_name "${CMAKE_HOST_SYSTEM_NAME}" "${_harness_target_triple}")',
                      toolchain)
        self.assertIn('harness_lld_name_matches(_harness_lld_name_ok "${HARNESS_LLD}" "${_harness_lld_name}")',
                      toolchain)
        self.assertNotIn('NOT _harness_lld_given_name STREQUAL _harness_lld_name', toolchain)


class PortableProbeTests(unittest.TestCase):
    """The configure-time probes run on native Windows hosts too, where
    /dev/null does not exist (template_harness#30: clang++ -### refused it)."""

    def test_no_harness_cmake_file_reads_dev_null(self) -> None:
        for path in sorted((HARNESS / 'cmake').glob('*.cmake')):
            with self.subTest(path=path.name):
                self.assertNotIn('/dev/null', path.read_text(encoding='utf-8'))

    def test_the_linker_probe_plans_a_real_source(self) -> None:
        probe: str = (HARNESS / 'cmake' / 'llvm22-check-linker.cmake').read_text(encoding='utf-8')
        self.assertIn('set(_harness_check_source "${CMAKE_BINARY_DIR}/CMakeFiles/harness_linker_probe.cpp")', probe)
        self.assertIn('file(WRITE "${_harness_check_source}"', probe)
        self.assertIn('"-###" "${_harness_check_source}"', probe)

    def test_the_linker_probe_compares_windows_paths(self) -> None:
        probe: str = (HARNESS / 'cmake' / 'llvm22-check-linker.cmake').read_text(encoding='utf-8')
        self.assertIn('file(TO_CMAKE_PATH "${_harness_check_linker_path}" _harness_check_linker_path)', probe)
        self.assertIn('if(NOT _harness_check_linker_path STREQUAL _harness_check_lld_path)', probe)


if __name__ == '__main__':
    unittest.main()
