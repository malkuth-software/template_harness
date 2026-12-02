"""The lld rules of llvm22.cmake and llvm22-check-linker.cmake
(harness/cmake/llvm22-lld-name.cmake), run end to end under cmake -P for each
host and target shape with stand-in programs: macOS ld64.lld, Linux ld.lld,
MSYS2 CLANG64 (*-windows-gnu) ld.lld(.exe) with Windows paths, and
*-windows-msvc lld-link(.exe). No compiler runs: the stand-in clang prints a
recorded -### plan (the MSYS2 header is the one template_harness#30's
windows-2022 job printed) and the stand-in lld its --version."""
from __future__ import annotations
from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import unittest

import harness_testing

HARNESS: Path = harness_testing.HARNESS
RULES: Path = HARNESS / 'cmake' / 'llvm22-lld-name.cmake'
CMAKE: str | None = shutil.which('cmake')
# Stand-ins are POSIX shell scripts, which execute_process cannot start on a
# native Windows host; the rules they exercise take the host as an argument.
RUNNABLE: bool = CMAKE is not None and os.name != 'nt'

MSYS2: str = ('D:\\a\\template_harness\\template_harness\\ws\\.toolchain\\'
              'a6c66b1008e8b16787e6cf803fb554b0eeffa1d965dceebc47594fab60597aa0\\msys64\\clang64\\bin')
MSYS2_CMAKE: str = MSYS2.replace('\\', '/')
MSYS2_HEADER: str = ('clang version 22.1.8 (https://github.com/msys2/MINGW-packages '
                     'd34feaaa1d0aff624c870910b6f2589aa40d20de)\r\nTarget: x86_64-w64-windows-gnu\r\n'
                     f'Thread model: posix\r\nInstalledDir: {MSYS2_CMAKE}\r\n')


def escaped(path: str) -> str:
    """A path as clang -### prints it: each backslash doubled."""
    return path.replace('\\', '\\\\')


def plan(header: str, compiler: str, linker: str, newline: str = '\n', extra: str = '') -> str:
    return (f'{header} "{compiler}" "-cc1" "-emit-obj" "-o" "probe.o" "-x" "c++" "harness_linker_probe.cpp"{newline}'
            f' "{linker}" "-o" "harness_linker_probe" "probe.o"{newline}{extra}')


class Sandbox:
    """A scratch tree with stand-in programs and a cmake -P runner."""

    def __init__(self, root: Path) -> None:
        self.root: Path = root

    def program(self, relative: str, version: str = '', triple: str = '', jobs: str = '', fail: str = '') -> Path:
        """A stand-in: --version prints version, -print-target-triple prints
        triple, and -### records its arguments and prints jobs to standard
        error (or fail, exiting 1)."""
        path: Path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        data: Path = self.root / 'data' / relative
        data.mkdir(parents=True, exist_ok=True)
        (data / 'version').write_text(version, encoding='utf-8')
        (data / 'triple').write_text(triple, encoding='utf-8')
        (data / 'jobs').write_text(jobs, encoding='utf-8', newline='')
        (data / 'fail').write_text(fail, encoding='utf-8', newline='')
        path.write_text(
            '#!/bin/sh\n'
            f'data="{data}"\n'
            'for argument in "$@"; do\n'
            '  case "$argument" in\n'
            '    --version) cat "$data/version"; exit 0 ;;\n'
            '    -print-target-triple) cat "$data/triple"; exit 0 ;;\n'
            '  esac\n'
            'done\n'
            'printf "%s\\n" "$@" > "$data/arguments"\n'
            'if [ -s "$data/fail" ]; then cat "$data/fail" >&2; exit 1; fi\n'
            'cat "$data/jobs" >&2\n', encoding='utf-8')
        path.chmod(0o755)
        return path

    def arguments(self, relative: str) -> list[str]:
        return (self.root / 'data' / relative / 'arguments').read_text(encoding='utf-8').splitlines()

    def run(self, body: str) -> subprocess.CompletedProcess[str]:
        script: Path = self.root / 'case.cmake'
        script.write_text(f'include("{RULES.as_posix()}")\n{body}\n', encoding='utf-8')
        return subprocess.run([CMAKE or 'cmake', '-P', str(script)], capture_output=True, text=True, timeout=60,
                              check=False, cwd=self.root)

    def result(self, body: str) -> str:
        completed: subprocess.CompletedProcess[str] = self.run(body)
        if completed.returncode != 0:
            raise AssertionError(completed.stderr)
        return (completed.stdout + completed.stderr).strip()

    def refusal(self, body: str) -> str:
        completed: subprocess.CompletedProcess[str] = self.run(body)
        if completed.returncode == 0:
            raise AssertionError(f'accepted: {completed.stdout}{completed.stderr}')
        return ' '.join(completed.stderr.split())

    def find_lld(self, clang: Path | str, host: str, triple: str = '', preset: str = '', release: bool = True) -> str:
        return self.result(f'harness_find_lld(lld "{Path(clang).as_posix()}" "{host}" "{triple}" '
                           f'"{escaped(preset)}" {"TRUE" if release else "FALSE"})\nmessage("${{lld}}")')

    def find_lld_refusal(self, clang: Path | str, host: str, triple: str = '', preset: str = '') -> str:
        return self.refusal(f'harness_find_lld(lld "{Path(clang).as_posix()}" "{host}" "{triple}" '
                            f'"{escaped(preset)}" TRUE)')

    def check_body(self, driver: Path, lld: str, host: str, flags: str = '') -> str:
        scratch: Path = self.root / 'build' / 'CMakeFiles'
        scratch.mkdir(parents=True, exist_ok=True)
        return (f'separate_arguments(flags UNIX_COMMAND "{flags}")\n'
                f'harness_check_planned_linker("{driver.as_posix()}" "${{flags}}" "{lld}" "{host}" '
                f'"{scratch.as_posix()}")\nmessage("checked")')


def sandbox_test(method):
    def run(self: unittest.TestCase) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            method(self, Sandbox(Path(scratch).resolve()))
    run.__name__ = method.__name__
    run.__doc__ = method.__doc__
    return run


def cmake_result(body: str) -> str:
    with tempfile.TemporaryDirectory() as scratch:
        return Sandbox(Path(scratch)).result(body)


def name_for(host: str, triple: str) -> str:
    return cmake_result(f'harness_lld_name(name "{host}" "{triple}")\nmessage("${{name}}")')


def matches(path: str, name: str, host: str) -> str:
    return cmake_result(f'harness_lld_name_matches(ok "{escaped(path)}" "{name}" "{host}")\nmessage("${{ok}}")')


def same(first: str, second: str, host: str) -> str:
    return cmake_result(f'harness_lld_same_program(ok "{escaped(first)}" "{escaped(second)}" "{host}")\n'
                        'message("${ok}")')


@unittest.skipUnless(CMAKE is not None, 'needs cmake (cmake -P runs no compiler)')
class NameTests(unittest.TestCase):
    def test_names_follow_the_target(self) -> None:
        self.assertEqual(name_for('Darwin', ''), 'ld64.lld')
        self.assertEqual(name_for('Darwin', 'arm64-apple-darwin25.6.0'), 'ld64.lld')
        self.assertEqual(name_for('Linux', 'x86_64-unknown-linux-gnu'), 'ld.lld')
        self.assertEqual(name_for('Windows', 'x86_64-w64-windows-gnu'), 'ld.lld')
        self.assertEqual(name_for('Windows', 'x86_64-w64-mingw32'), 'ld.lld')
        self.assertEqual(name_for('Windows', 'x86_64-pc-windows-msvc'), 'lld-link')
        self.assertEqual(name_for('Darwin', 'x86_64-pc-windows-msvc'), 'lld-link')

    def test_a_windows_program_name_ignores_exe_and_case(self) -> None:
        self.assertEqual(matches(f'{MSYS2}\\ld.lld.exe', 'ld.lld', 'Windows'), 'TRUE')
        self.assertEqual(matches(f'{MSYS2_CMAKE}/LD.LLD.EXE', 'ld.lld', 'Windows'), 'TRUE')
        self.assertEqual(matches('C:/llvm/bin/lld-link.exe', 'lld-link', 'Windows'), 'TRUE')
        self.assertEqual(matches('/usr/lib/llvm-22/bin/ld.lld', 'ld.lld', 'Linux'), 'TRUE')
        self.assertEqual(matches('/usr/lib/llvm-22/bin/LD.LLD', 'ld.lld', 'Linux'), 'FALSE')
        self.assertEqual(matches(f'{MSYS2}\\ld.lld.exe', 'lld-link', 'Windows'), 'FALSE')
        self.assertEqual(matches('/usr/bin/lld', 'ld.lld', 'Linux'), 'FALSE')

    def test_one_program_in_every_spelling(self) -> None:
        lld: str = f'{MSYS2_CMAKE}/ld.lld.exe'
        self.assertEqual(same(f'{MSYS2_CMAKE}/ld.lld', lld, 'Windows'), 'TRUE')
        self.assertEqual(same(f'{MSYS2}\\ld.lld', lld, 'Windows'), 'TRUE')
        self.assertEqual(same(f'{MSYS2}\\ld.lld.exe'.replace('D:', 'd:'), lld, 'Windows'), 'TRUE')
        self.assertEqual(same(f'{MSYS2_CMAKE}/ld.exe', lld, 'Windows'), 'FALSE')
        self.assertEqual(same('/usr/lib/llvm-22/bin/ld.lld', '/usr/lib/llvm-22/bin/ld.lld', 'Linux'), 'TRUE')
        self.assertEqual(same('/usr/bin/ld.lld', '/usr/lib/llvm-22/bin/ld.lld', 'Linux'), 'FALSE')


@unittest.skipUnless(RUNNABLE, 'needs cmake and a POSIX shell for the stand-in programs')
class FindLldTests(unittest.TestCase):
    """llvm22.cmake's linker section: lookup, preset, name and release."""

    @sandbox_test
    def test_macos_finds_ld64_lld_beside_clang_and_in_the_keg(self, box: Sandbox) -> None:
        clang: Path = box.program('beside/bin/clang', version='Homebrew clang version 22.1.8\n')
        lld: Path = box.program('beside/bin/ld64.lld', version='Homebrew LLD 22.1.8\n')
        self.assertEqual(box.find_lld(clang, 'Darwin'), lld.as_posix())
        clang = box.program('opt/llvm@22/bin/clang', version='Homebrew clang version 22.1.8\n')
        lld = box.program('opt/lld@22/bin/ld64.lld', version='Homebrew LLD 22.1.8\n')
        self.assertEqual(box.find_lld(clang, 'Darwin'), lld.as_posix())

    @sandbox_test
    def test_macos_takes_the_pinned_gf1_build_with_its_vendor_prefix(self, box: Sandbox) -> None:
        # The pinned, patched ld64.lld (toolchain.lock, lld-22.1.8-gf1) prints "gf1 LLD 22.1.8".
        clang: Path = box.program('opt/llvm@22/bin/clang', version='Homebrew clang version 22.1.8\n')
        lld: Path = box.program('.toolchain/lld/4929db7d/ld64.lld', version='gf1 LLD 22.1.8\n')
        self.assertEqual(box.find_lld(clang, 'Darwin', '', lld.as_posix()), lld.as_posix())

    @sandbox_test
    def test_linux_finds_ld_lld(self, box: Sandbox) -> None:
        clang: Path = box.program('usr/lib/llvm-22/bin/clang', version='Ubuntu clang version 22.1.8\n')
        lld: Path = box.program('usr/lib/llvm-22/bin/ld.lld', version='Ubuntu LLD 22.1.8 (compatible with GNU linkers)\n')
        self.assertEqual(box.find_lld(clang, 'Linux', 'x86_64-unknown-linux-gnu'), lld.as_posix())

    @sandbox_test
    def test_msys2_finds_ld_lld_exe_and_takes_a_backslash_preset(self, box: Sandbox) -> None:
        clang: Path = box.program('msys64/clang64/bin/clang.exe', version=MSYS2_HEADER)
        lld: Path = box.program('msys64/clang64/bin/ld.lld.exe', version='LLD 22.1.8 (compatible with GNU linkers)\n')
        self.assertEqual(box.find_lld(clang, 'Windows', 'x86_64-w64-windows-gnu'), lld.as_posix())
        preset: str = lld.as_posix().replace('/', '\\')
        self.assertEqual(box.find_lld(clang, 'Windows', 'x86_64-w64-windows-gnu', preset), lld.as_posix())

    @sandbox_test
    def test_msvc_finds_lld_link_exe(self, box: Sandbox) -> None:
        clang: Path = box.program('LLVM/bin/clang.exe', version='clang version 22.1.8\nTarget: x86_64-pc-windows-msvc\n')
        lld: Path = box.program('LLVM/bin/lld-link.exe', version='LLD 22.1.8\n')
        self.assertEqual(box.find_lld(clang, 'Windows', 'x86_64-pc-windows-msvc'), lld.as_posix())

    @sandbox_test
    def test_wrong_or_missing_linkers_are_refused(self, box: Sandbox) -> None:
        clang: Path = box.program('msys64/clang64/bin/clang.exe', version=MSYS2_HEADER)
        link: Path = box.program('msys64/clang64/bin/lld-link.exe', version='LLD 22.1.8\n')
        self.assertIn('No ld.lld beside', box.find_lld_refusal(clang, 'Windows', 'x86_64-w64-windows-gnu'))
        self.assertIn("the linker is lld's ld.lld",
                      box.find_lld_refusal(clang, 'Windows', 'x86_64-w64-windows-gnu', link.as_posix()))
        clang = box.program('old/bin/clang', version='clang version 22.1.8\n')
        box.program('old/bin/ld.lld', version='LLD 21.1.0\n')
        self.assertIn("is LLD '21.1.0', not the compiler's release '22.1.8'", box.find_lld_refusal(clang, 'Linux'))


@unittest.skipUnless(RUNNABLE, 'needs cmake and a POSIX shell for the stand-in programs')
class PlannedLinkerTests(unittest.TestCase):
    """llvm22-check-linker.cmake's probe: the link clang -### plans."""

    @sandbox_test
    def test_macos_plan_runs_ld64_lld(self, box: Sandbox) -> None:
        lld: str = '/opt/homebrew/opt/lld@22/bin/ld64.lld'
        driver: Path = box.program('clang++', jobs=plan('Homebrew clang version 22.1.8\n',
                                                         '/opt/homebrew/opt/llvm@22/bin/clang-22', lld,
                                                         extra=' "/usr/bin/dsymutil" "-o" "probe.dSYM"\n'))
        self.assertEqual(box.result(box.check_body(driver, lld, 'Darwin', f'-fuse-ld=lld --ld-path={lld}')), 'checked')
        arguments: list[str] = box.arguments('clang++')
        self.assertIn(f'--ld-path={lld}', arguments)
        self.assertNotIn('/dev/null', arguments)
        self.assertTrue(arguments[arguments.index('-###') + 1].endswith('harness_linker_probe.cpp'))

    @sandbox_test
    def test_linux_plan_runs_ld_lld(self, box: Sandbox) -> None:
        lld: str = '/usr/lib/llvm-22/bin/ld.lld'
        driver: Path = box.program('clang++', jobs=plan('Ubuntu clang version 22.1.8\n', '/usr/lib/llvm-22/bin/clang', lld))
        self.assertEqual(box.result(box.check_body(driver, lld, 'Linux')), 'checked')

    @sandbox_test
    def test_msys2_plan_runs_ld_lld_without_exe(self, box: Sandbox) -> None:
        lld: str = f'{MSYS2_CMAKE}/ld.lld.exe'
        for compiler, linker in ((escaped(f'{MSYS2}\\clang++.exe'), f'{MSYS2_CMAKE}/ld.lld'),
                                 (escaped(f'{MSYS2}\\clang++.exe'), escaped(f'{MSYS2}\\ld.lld')),
                                 (f'{MSYS2_CMAKE}/clang++.exe', escaped(f'{MSYS2}\\ld.lld.exe').replace('D:', 'd:'))):
            with self.subTest(linker=linker):
                driver: Path = box.program('clang++.exe', jobs=plan(MSYS2_HEADER, compiler, linker, newline='\r\n'))
                self.assertEqual(box.result(box.check_body(driver, lld, 'Windows', f'-fuse-ld=lld --ld-path={lld}')),
                                 'checked')

    @sandbox_test
    def test_msvc_plan_runs_lld_link_exe(self, box: Sandbox) -> None:
        lld: str = 'C:/Program Files/LLVM/bin/lld-link.exe'
        driver: Path = box.program('clang++.exe', jobs=plan(
            'clang version 22.1.8\r\nTarget: x86_64-pc-windows-msvc\r\n',
            escaped('C:\\Program Files\\LLVM\\bin\\clang++.exe'), escaped('C:\\Program Files\\LLVM\\bin\\lld-link.exe'),
            newline='\r\n'))
        self.assertEqual(box.result(box.check_body(driver, lld, 'Windows')), 'checked')

    @sandbox_test
    def test_another_linker_is_refused(self, box: Sandbox) -> None:
        lld: str = f'{MSYS2_CMAKE}/ld.lld.exe'
        driver: Path = box.program('clang++.exe', jobs=plan(MSYS2_HEADER, f'{MSYS2_CMAKE}/clang++.exe',
                                                             escaped(f'{MSYS2}\\ld.exe'), newline='\r\n'))
        self.assertIn("this configure's links run", box.refusal(box.check_body(driver, lld, 'Windows')))
        driver = box.program('clang++', jobs=plan('clang version 22.1.8\n', '/usr/bin/clang', '/usr/bin/ld'))
        self.assertIn("this configure's links run /usr/bin/ld.",
                      box.refusal(box.check_body(driver, '/usr/lib/llvm-22/bin/ld.lld', 'Linux')))

    @sandbox_test
    def test_a_failed_plan_is_reported_with_its_output(self, box: Sandbox) -> None:
        driver: Path = box.program('clang++.exe', fail=MSYS2_HEADER + "clang++: error: no such file or directory\r\n")
        refusal: str = box.refusal(box.check_body(driver, f'{MSYS2_CMAKE}/ld.lld.exe', 'Windows'))
        self.assertIn('could not ask', refusal)
        self.assertIn('Target: x86_64-w64-windows-gnu', refusal)


@unittest.skipUnless(RUNNABLE, 'needs cmake and a POSIX shell for the stand-in programs')
class PinnedLldTests(unittest.TestCase):
    """llvm22.cmake's macOS linker: harness_pinned_lld runs pinned_lld.py and stops on its failure."""

    @staticmethod
    def stand_in(box: Sandbox, output: str, error: str = '', status: int = 0) -> Path:
        """A stand-in python: records its arguments, prints output and error, exits status."""
        script: Path = box.root / 'python3'
        script.write_text('#!/bin/sh\n'
                          f'printf "%s\\n" "$@" > "{box.root}/python-arguments"\n'
                          f'printf "%s" "{output}"\n'
                          f'printf "%s" "{error}" >&2\n'
                          f'exit {status}\n', encoding='utf-8')
        script.chmod(0o755)
        return script

    @sandbox_test
    def test_the_pinned_path_is_used(self, box: Sandbox) -> None:
        python: Path = self.stand_in(box, '/cache/lld/abc/ld64.lld')
        self.assertEqual(box.result(f'harness_pinned_lld(lld "{python}" "/h/pinned_lld.py" "")\nmessage("${{lld}}")'),
                         '/cache/lld/abc/ld64.lld')
        self.assertEqual((box.root / 'python-arguments').read_text(encoding='utf-8').split(),
                         ['/h/pinned_lld.py', 'path'])

    @sandbox_test
    def test_an_override_is_passed_and_an_unpinned_warning_shown(self, box: Sandbox) -> None:
        python: Path = self.stand_in(box, '/build/ld64.lld', 'pinned_lld: WARNING: UNPINNED LINKER /build/ld64.lld')
        result: str = box.result(f'harness_pinned_lld(lld "{python}" "/h/pinned_lld.py" "/build/ld64.lld")\n'
                                 'message("${lld}")')
        self.assertIn('UNPINNED LINKER', result)
        self.assertTrue(result.endswith('/build/ld64.lld'))
        self.assertEqual((box.root / 'python-arguments').read_text(encoding='utf-8').split(),
                         ['/h/pinned_lld.py', 'path', '--override', '/build/ld64.lld'])

    @sandbox_test
    def test_a_failure_stops_the_configure(self, box: Sandbox) -> None:
        python: Path = self.stand_in(box, '', 'pinned_lld: gh release download failed: HTTP 404', status=1)
        refusal: str = box.refusal(f'harness_pinned_lld(lld "{python}" "/h/pinned_lld.py" "")')
        self.assertIn('could not provide it', refusal)
        self.assertIn('HTTP 404', refusal)


class ToolchainUsesTheRulesTests(unittest.TestCase):
    def test_llvm22_cmake_pins_the_macos_linker(self) -> None:
        toolchain: str = (HARNESS / 'cmake' / 'llvm22.cmake').read_text(encoding='utf-8')
        self.assertIn('harness_pinned_lld(_harness_lld_preset "${_harness_python}"', toolchain)
        self.assertIn('"${CMAKE_CURRENT_LIST_DIR}/../pinned_lld.py"', toolchain)
        self.assertIn('if(_harness_lld_name STREQUAL "ld64.lld" AND NOT _harness_in_try_compile)', toolchain)

    def test_llvm22_cmake_finds_lld_by_the_rules(self) -> None:
        toolchain: str = (HARNESS / 'cmake' / 'llvm22.cmake').read_text(encoding='utf-8')
        self.assertIn('include("${CMAKE_CURRENT_LIST_DIR}/llvm22-lld-name.cmake")', toolchain)
        self.assertIn('harness_find_lld(HARNESS_LLD "${_harness_clang}" "${CMAKE_HOST_SYSTEM_NAME}" '
                      '"${_harness_target_triple}"', toolchain)
        self.assertNotIn('find_program(_harness_lld_found', toolchain)

    def test_the_check_runs_the_planned_linker_rule(self) -> None:
        check: str = (HARNESS / 'cmake' / 'llvm22-check-linker.cmake').read_text(encoding='utf-8')
        self.assertIn('include("${CMAKE_CURRENT_LIST_DIR}/llvm22-lld-name.cmake")', check)
        self.assertIn('harness_check_planned_linker("${_harness_check_driver}" "${_harness_check_flags}" '
                      '"${HARNESS_LLD}"', check)
        self.assertNotIn('STREQUAL HARNESS_LLD', check)

    def test_no_harness_cmake_file_reads_dev_null(self) -> None:
        for path in sorted((HARNESS / 'cmake').glob('*.cmake')):
            with self.subTest(path=path.name):
                self.assertNotIn('/dev/null', path.read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
