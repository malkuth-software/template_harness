"""win_syntax_check maps the Windows CI's paths to local checkouts, rewrites its
compile lines to -fsyntax-only and selects the files to run.

testdata/win_syntax_compile_commands.json: its first entry is the compile line
gui_forms' Windows CI printed for windows_direct_manipulation.cpp
(template_harness claude/plugins/sushici/tests/logs/gh_windows_compile_error.log,
line 1805) in CMake's compile_commands form, without the ccache launcher as
CMake writes it; the second is the same target's line for a portable source
with the generated include folder added; the third a resource compiler line;
the fourth gui_forms_tests' Windows line for test_watchdog_tests.cpp, which
reuses gui_forms_png_color_tests_objects' precompile header (job
141726195201, launcher removed as CMake's export writes it).
testdata/win_syntax_pch.log: that job's log lines around the two failed
edges (test_watchdog_tests.cpp with the precompile header, fail_fast_tests.cpp
without), Ninja's progress lines included.
"""
from __future__ import annotations
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import unittest.mock

import win_syntax_check as check

SAMPLE: Path = Path(__file__).resolve().parent / 'testdata/win_syntax_compile_commands.json'
PCH_LOG: Path = Path(__file__).resolve().parent / 'testdata/win_syntax_pch.log'
TESTS: str = 'D:/a/gui_forms_tests/gui_forms_tests/gui_forms_tests'
WORKSPACE: str = 'D:/a/gui_forms/gui_forms'
CLANG: str = '/opt/homebrew/opt/llvm@22/bin/clang'
CLANGXX: str = '/opt/homebrew/opt/llvm@22/bin/clang++'


def sample() -> list[dict[str, object]]:
    return json.loads(SAMPLE.read_text(encoding='utf-8'))


def locations(root: str = '/m4') -> dict[str, list[str]]:
    return {'stxlib': [f'{root}/stxlib'], 'libcxx': [f'{root}/work/libcxx-overlay'],
            'resource': ['/opt/homebrew/Cellar/llvm@22/22.1.8/lib/clang/22/include'],
            'stx-include': [f'{root}/build/stx-package/stx/include'], 'generated': [f'{root}/build/generated'],
            'repo:gui_forms': [f'{root}/gui_forms'], 'repo:gui_forms_tests': [f'{root}/gui_forms_tests']}


def path_map(**overrides: list[str]) -> check.PathMap:
    places: dict[str, list[str]] = locations()
    places.update(overrides)
    return check.PathMap(list(check.DEFAULT_RULES), places)


class SplitTests(unittest.TestCase):
    def test_backslashes_are_literal_outside_quotes(self) -> None:
        self.assertEqual(check.split_windows_command(r'D:\a\clang++.exe -MF CMakeFiles\x.d'),
                         [r'D:\a\clang++.exe', '-MF', r'CMakeFiles\x.d'])

    def test_quotes_group_and_vanish(self) -> None:
        self.assertEqual(check.split_windows_command('-isystem "D:/a b/v1" "-Wno-error=#warnings"'),
                         ['-isystem', 'D:/a b/v1', '-Wno-error=#warnings'])

    def test_escaped_quote(self) -> None:
        self.assertEqual(check.split_windows_command(r'-DX=\"y\" a\\"b c"'), ['-DX="y"', r'a\b c'])

    def test_recorded_line_splits_into_its_flags(self) -> None:
        arguments: list[str] = check.entry_arguments(sample()[0], windows=True)
        self.assertEqual(arguments[0], r'D:\a\_temp\msys64\clang64\bin\clang++.exe')
        self.assertIn('D:/a/gui_forms/gui_forms/.ci/own-runtime/libcxx/include/c++/v1', arguments)
        self.assertIn('-Wno-error=#warnings', arguments)


class PathMapTests(unittest.TestCase):
    def test_each_ci_prefix_maps_to_its_local_folder(self) -> None:
        paths: check.PathMap = path_map()
        cases: dict[str, str] = {
            f'{WORKSPACE}/.ci/own-runtime/stxlib/src/hosted/windows/crt/include': '/m4/stxlib/src/hosted/windows/crt/include',
            f'{WORKSPACE}/.ci/own-runtime/libcxx/include/c++/v1': '/m4/work/libcxx-overlay/include/c++/v1',
            'D:/a/_temp/msys64/clang64/lib/clang/22/include': '/opt/homebrew/Cellar/llvm@22/22.1.8/lib/clang/22/include',
            f'{WORKSPACE}/.ci/stx-package/stx/include': '/m4/build/stx-package/stx/include',
            f'{WORKSPACE}/.build/native-windows-x64/gui-forms/generated': '/m4/build/generated',
            f'{WORKSPACE}/gui_forms/src/host/windows': '/m4/gui_forms/src/host/windows',
            'D:/a/gui_forms_tests/gui_forms_tests/gui_forms_tests/tests/fail_fast_tests.cpp':
                '/m4/gui_forms_tests/tests/fail_fast_tests.cpp',
            'D:/a/gui_forms_tests/gui_forms_tests/gui_forms_tests/.cache/test-cache/abc-windows-x64/source/include':
                '/m4/gui_forms/include',
            'D:/a/gui_forms_tests/gui_forms_tests/gui_forms_tests/.cache/test-cache/abc-windows-x64/build/generated/x.inc':
                '/m4/build/generated/x.inc',
            'D:/a/gui_forms_tests/gui_forms_tests/.ci/own-runtime/stxlib': '/m4/stxlib',
        }
        ci: str
        local: str
        for ci, local in cases.items():
            with self.subTest(ci=ci):
                self.assertEqual(paths.map(ci), [local])
        self.assertEqual(paths.unmapped, set())

    def test_backslashes_and_drive_case(self) -> None:
        self.assertEqual(path_map().map(r'd:\a\gui_forms\gui_forms\gui_forms\src\x.cpp'), ['/m4/gui_forms/src/x.cpp'])

    def test_posix_paths_are_not_mapped(self) -> None:
        self.assertIsNone(path_map().map('/m4/stxlib/src/x.cpp'))
        self.assertIsNone(path_map().map('-Wall'))

    def test_unknown_ci_path_is_kept_and_recorded(self) -> None:
        paths: check.PathMap = path_map()
        self.assertEqual(paths.map(f'{WORKSPACE}/.build/native-windows-x64/gui-forms/other/x.h'),
                         [f'{WORKSPACE}/.build/native-windows-x64/gui-forms/other/x.h'])
        self.assertEqual(paths.unmapped, {f'{WORKSPACE}/.build/native-windows-x64/gui-forms'})

    def test_missing_location_falls_through_to_unmapped(self) -> None:
        paths: check.PathMap = path_map(generated=[])
        paths.map(f'{WORKSPACE}/.build/native-windows-x64/gui-forms/generated')
        self.assertTrue(paths.unmapped)

    def test_user_rule_comes_first(self) -> None:
        places: dict[str, list[str]] = locations()
        places['user:0'] = ['/elsewhere']
        paths: check.PathMap = check.PathMap([check.Rule(r'.*/own-runtime/stxlib', 'user:0')] + check.DEFAULT_RULES, places)
        self.assertEqual(paths.map(f'{WORKSPACE}/.ci/own-runtime/stxlib/x'), ['/elsewhere/x'])


class RewriteTests(unittest.TestCase):
    def rewritten(self, index: int = 0, **overrides: list[str]) -> list[str]:
        result: list[str] | None = check.rewrite_arguments(check.entry_arguments(sample()[index], windows=True),
                                                           CLANG, CLANGXX, path_map(**overrides))
        assert result is not None
        return result

    def test_compiler_swapped_and_outputs_dropped(self) -> None:
        arguments: list[str] = self.rewritten()
        self.assertEqual(arguments[0], CLANGXX)
        flag: str
        for flag in ('-o', '-c', '-MD', '-MT', '-MF'):
            self.assertNotIn(flag, arguments)
        self.assertFalse(any(argument.endswith('.obj') or argument.endswith('.obj.d') for argument in arguments))
        self.assertEqual(arguments[-2:], ['-fsyntax-only', '-Wno-unused-command-line-argument'])

    def test_ci_warning_flags_kept(self) -> None:
        arguments: list[str] = self.rewritten()
        flag: str
        for flag in ('-Wall', '-Wextra', '-Werror', '-Wno-error=#warnings', '-Werror=dangling-gsl',
                     '--target=x86_64-pc-windows-msvc', '-std=c++20', '-D_LIBCPP_NO_AUTO_LINK'):
            self.assertIn(flag, arguments)

    def test_include_order_maps_to_overlay_resource_crt_api(self) -> None:
        arguments: list[str] = self.rewritten()
        order: list[int] = [arguments.index(value) for value in (
            '/m4/build/stx-package/stx/include', '/m4/work/libcxx-overlay/include/c++/v1', '-nostdinc',
            '/opt/homebrew/Cellar/llvm@22/22.1.8/lib/clang/22/include', '/m4/stxlib/src/hosted/windows/crt/include',
            '/m4/stxlib/src/hosted/windows/api/include')]
        self.assertEqual(order, sorted(order))
        self.assertIn('-I/m4/gui_forms/src/host/windows', arguments)
        self.assertEqual(arguments[-3], '/m4/gui_forms/src/surface/windows/input/windows_direct_manipulation.cpp')
        self.assertFalse(any(argument.startswith('D:') or '-ID:' in argument for argument in arguments))

    def test_generated_folder_maps(self) -> None:
        self.assertIn('-I/m4/build/generated', self.rewritten(1))

    def test_several_stx_include_folders_repeat_the_flag(self) -> None:
        arguments: list[str] = self.rewritten(**{'stx-include': ['/s/a/include', '/s/b/include']})
        start: int = arguments.index('/s/a/include')
        self.assertEqual(arguments[start - 1:start + 3], ['-isystem', '/s/a/include', '-isystem', '/s/b/include'])

    def test_launcher_dropped_and_c_driver_kept_as_c(self) -> None:
        result: list[str] | None = check.rewrite_arguments(
            ['ccache', r'D:\x\clang.exe', '-c', f'{WORKSPACE}/gui_forms/src/a.c', '-o', 'a.obj'], CLANG, CLANGXX, path_map())
        self.assertEqual(result, [CLANG, '/m4/gui_forms/src/a.c', *check.ADDED])

    def test_resource_compiler_is_skipped(self) -> None:
        self.assertIsNone(check.rewrite_arguments(check.entry_arguments(sample()[2], windows=True), CLANG, CLANGXX,
                                                  path_map()))

    def test_precompiled_header_and_module_map_dropped(self) -> None:
        result: list[str] | None = check.rewrite_arguments(
            [CLANGXX, '-Xclang', '-include-pch', '-Xclang', '/b/cmake_pch.hxx.pch', '-Xclang', '-include', '-Xclang',
             '/b/cmake_pch.hxx', '@CMakeFiles/t.dir/a.cpp.obj.modmap', '-MMD', '-MFdeps.d', '-c', '/s/a.cpp'],
            CLANG, CLANGXX, path_map())
        self.assertEqual(result, [CLANGXX, '-Xclang', '-include', '-Xclang', '/b/cmake_pch.hxx', '/s/a.cpp', *check.ADDED])


class LogTests(unittest.TestCase):
    def test_compile_lines_found_in_a_ci_log(self) -> None:
        text: str = ('2026-11-24T17:25:35.1888204Z FAILED: [code=1] x.obj \n'
                     '2026-11-24T17:25:35.1917574Z ccache D:\\a\\_temp\\msys64\\clang64\\bin\\clang++.exe '
                     '--target=x86_64-pc-windows-msvc -Wall -o x.obj -c D:/a/gui_forms_tests/gui_forms_tests/'
                     'gui_forms_tests/tests/test_watchdog_tests.cpp\n'
                     'tests (windows-x64)\tBuild\t2026-11-24T17:25:36Z [2/9] Building CXX object x.obj\n')
        entries: list[dict[str, object]] = check.log_entries(text)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]['file'], 'D:/a/gui_forms_tests/gui_forms_tests/gui_forms_tests/tests/test_watchdog_tests.cpp')
        self.assertEqual(entries[0]['arguments'][0], r'D:\a\_temp\msys64\clang64\bin\clang++.exe')  # type: ignore[index]

    def test_missing_sources_take_the_nearest_flags(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source: Path = Path(directory).resolve() / 'gui_forms_tests'
            (source / 'tests/support').mkdir(parents=True)
            (source / 'tests/fail_fast_tests.cpp').write_text('int a;\n')
            (source / 'tests/support/c_stream_lock.hpp').write_text('\n')
            (source / 'tools').mkdir()
            (source / 'tools/other.cpp').write_text('int b;\n')
            logged: dict[str, object] = {'directory': '', 'file': 'D:/a/gui_forms_tests/gui_forms_tests/gui_forms_tests/tests/x.cpp',
                                         'arguments': ['clang++.exe', '-DT', '-c', 'D:/a/gui_forms_tests/gui_forms_tests/gui_forms_tests/tests/x.cpp']}
            paths: check.PathMap = path_map(**{'repo:gui_forms_tests': [source.as_posix()]})
            extra: list[dict[str, object]] = check.missing_entries(
                [logged], paths, source, {'tests/fail_fast_tests.cpp', 'tests/support/c_stream_lock.hpp', 'tools/other.cpp'},
                lambda relative: 'gui_forms_fail_fast_tests')
            # tools/ shares no folder with a logged file: it takes the first
            # line (as fuzz/property_range_fuzz.cpp does), still advisory.
            self.assertEqual([entry['file'] for entry in extra], [(source / 'tests/fail_fast_tests.cpp').as_posix(),
                                                                   (source / 'tools/other.cpp').as_posix()])
            self.assertEqual(extra[1]['templated'], 'tests/x.cpp')
            self.assertEqual(extra[0]['arguments'], ['clang++.exe', '-DT', '-c', (source / 'tests/fail_fast_tests.cpp').as_posix()])
            self.assertEqual(extra[0]['templated'], 'tests/x.cpp')

    def test_an_export_entry_templates_from_its_command(self) -> None:
        recorded: dict[str, object] = sample()[0]
        templated: dict[str, object] = check.template_entry(recorded, 'src/x.cpp', '/m4/gui_forms/src/surface/windows/new.cpp', None)
        arguments: list[str] = templated['arguments']  # type: ignore[assignment]
        self.assertEqual(arguments[arguments.index('-c') + 1], '/m4/gui_forms/src/surface/windows/new.cpp')
        self.assertIn('-Werror', arguments)


class SelectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.root: Path = Path(self.directory.name).resolve()
        self.source: Path = self.root / 'gui_forms'
        files: dict[str, str] = {
            'src/controls/button.cpp': '#include "gui_forms/controls/button.hpp"\nint x;\n',
            'src/surface/windows/input/windows_direct_manipulation.cpp': 'int y;\n',
            'src/a.cpp': '#if defined(_WIN32)\n#endif\n',
            'src/b.cpp': '#include "middle.hpp"\n',
            'src/middle.hpp': '#include "gui_forms/leaf.hpp"\n',
            'include/gui_forms/leaf.hpp': '\n',
            'src/c.cpp': 'int z;\n',
        }
        relative: str
        text: str
        for relative, text in files.items():
            (self.source / relative).parent.mkdir(parents=True, exist_ok=True)
            (self.source / relative).write_text(text)
        self.paths: check.PathMap = path_map(**{'repo:gui_forms': [self.source.as_posix()]})

    def tearDown(self) -> None:
        self.directory.cleanup()

    def entry(self, relative: str) -> dict[str, object]:
        return {'directory': '', 'file': f'{WORKSPACE}/gui_forms/{relative}',
                'arguments': ['clang++.exe', '-c', f'{WORKSPACE}/gui_forms/{relative}']}

    def select(self, changed: set[str], every: bool = False) -> tuple[dict[str, str], list[str]]:
        includes: dict[str, list[str]] = {
            'src/b.cpp': ['middle.hpp'], 'src/middle.hpp': ['gui_forms/leaf.hpp'],
            'src/controls/button.cpp': ['gui_forms/controls/button.hpp']}
        entries: list[dict[str, object]] = [self.entry(name) for name in (
            'src/controls/button.cpp', 'src/surface/windows/input/windows_direct_manipulation.cpp', 'src/a.cpp',
            'src/b.cpp', 'src/c.cpp', 'src/gone.cpp')]
        entries.append(sample()[2])
        missing: list[str] = []
        jobs: list[check.Job]
        jobs, _ = check.select_jobs(entries, True, self.paths, CLANG, CLANGXX, self.source, changed,
                                    check.include_closure(changed, includes), every, check.read_text, missing)
        return {Path(job.file).relative_to(self.source).as_posix(): job.reason for job in jobs}, missing

    def test_default_selection(self) -> None:
        selected: dict[str, str]
        missing: list[str]
        selected, missing = self.select({'src/controls/button.cpp', 'include/gui_forms/leaf.hpp'})
        self.assertEqual(selected, {'src/controls/button.cpp': 'changed',
                                    'src/surface/windows/input/windows_direct_manipulation.cpp': 'Windows path',
                                    'src/a.cpp': '_WIN32', 'src/b.cpp': 'includes a changed header'})
        self.assertEqual(missing, [f'{self.source.as_posix()}/src/gone.cpp'])

    def test_all_runs_every_present_source(self) -> None:
        selected: dict[str, str] = self.select(set(), every=True)[0]
        self.assertEqual(set(selected), {'src/controls/button.cpp', 'src/surface/windows/input/windows_direct_manipulation.cpp',
                                         'src/a.cpp', 'src/b.cpp', 'src/c.cpp'})
        self.assertEqual(set(selected.values()), {'all'})

    def test_include_closure_is_transitive(self) -> None:
        self.assertEqual(check.include_closure({'include/gui_forms/leaf.hpp'},
                                               {'src/b.cpp': ['middle.hpp'], 'src/middle.hpp': ['gui_forms/leaf.hpp'],
                                                'src/c.cpp': ['other/leaf.hpp']}),
                         {'src/middle.hpp', 'src/b.cpp'})

    def test_changed_files_from_git(self) -> None:
        repository: Path = self.root / 'repo'
        repository.mkdir()

        def run(*arguments: str) -> None:
            subprocess.run(['git', '-C', str(repository), *arguments], check=True, capture_output=True)
        run('init', '-q', '-b', 'main')
        run('config', 'user.email', 'test@example.invalid')
        run('config', 'user.name', 'test')
        (repository / 'kept.cpp').write_text('int a;\n')
        (repository / 'edited.cpp').write_text('int b;\n')
        run('add', '.')
        run('commit', '-q', '-m', 'base')
        run('branch', 'base')
        (repository / 'committed.cpp').write_text('int c;\n')
        run('add', 'committed.cpp')
        run('commit', '-q', '-m', 'change')
        (repository / 'edited.cpp').write_text('int b2;\n')
        (repository / 'untracked.hpp').write_text('\n')
        self.assertEqual(check.changed_files(repository, 'base'), {'committed.cpp', 'edited.cpp', 'untracked.hpp'})


class SetupTests(unittest.TestCase):
    def test_overlay_links_homebrew_and_copies_the_windows_config_site(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root: Path = Path(directory)
            v1: Path = root / 'brew/include/c++/v1'
            (v1 / '__algorithm').mkdir(parents=True)
            (v1 / '__config').write_text('#  define _LIBCPP_VERSION 220108\n')
            (v1 / '__config_site').write_text('#define _LIBCPP_PSTL_BACKEND_LIBDISPATCH\n')
            (v1 / 'vector').write_text('\n')
            site: Path = root / 'stxlib/tools/windows_libcxx/__config_site'
            site.parent.mkdir(parents=True)
            site.write_text('#define _LIBCPP_NO_VCRUNTIME\n')
            prefix: Path = check.make_overlay(v1, site, root / 'overlay')
            made: Path = prefix / 'include/c++/v1'
            self.assertTrue((made / 'vector').is_symlink())
            self.assertTrue((made / '__algorithm').is_symlink())
            self.assertFalse((made / '__config_site').is_symlink())
            self.assertEqual((made / '__config_site').read_text(), '#define _LIBCPP_NO_VCRUNTIME\n')
            (v1 / '__config').write_text('#  define _LIBCPP_VERSION 210108\n')
            with self.assertRaises(check.SetupError):
                check.make_overlay(v1, site, root / 'overlay')

    def test_cross_wrapper_names_windows_and_the_tools_before_the_toolchain(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path: Path = check.cross_wrapper(Path(directory) / 'w.cmake', Path('/g/cmake/llvm22-windows-msvc.cmake'),
                                             Path('/opt/homebrew/opt/llvm@22'), Path('/opt/homebrew/opt/lld@22/bin/lld-link'))
            lines: list[str] = path.read_text().splitlines()
            self.assertIn('set(CMAKE_SYSTEM_NAME Windows)', lines)
            self.assertIn('set(CMAKE_SYSTEM_PROCESSOR AMD64)', lines)
            self.assertIn('set(_gf_lld_link "/opt/homebrew/opt/lld@22/bin/lld-link" CACHE FILEPATH "LLVM COFF linker")', lines)
            self.assertEqual(lines[-1], 'include("/g/cmake/llvm22-windows-msvc.cmake")')

    def test_lld_link_lookup_follows_the_toolchain_order(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            prefix: Path = Path(directory).resolve()
            cellar: Path = prefix / 'Cellar/llvm@22/22.1.8'
            (cellar / 'bin').mkdir(parents=True)
            (prefix / 'opt').mkdir()
            (prefix / 'opt/llvm@22').symlink_to(cellar)
            lld: Path = prefix / 'Cellar/lld@22/22.1.8/bin/lld-link'
            lld.parent.mkdir(parents=True)
            lld.write_text('')
            (prefix / 'opt/lld@22').symlink_to(lld.parent.parent)
            with unittest.mock.patch.dict(os.environ, {'PATH': ''}):
                os.environ.pop('GUI_FORMS_LLD_LINK', None)
                self.assertEqual(check.find_lld_link(prefix / 'opt/llvm@22', None),
                                 prefix / 'opt/lld@22/bin/lld-link')
                self.assertEqual(check.find_lld_link(cellar, None), prefix / 'opt/lld@22/bin/lld-link')
                beside: Path = cellar / 'bin/lld-link'
                beside.write_text('')
                self.assertEqual(check.find_lld_link(prefix / 'opt/llvm@22', None),
                                 prefix / 'opt/llvm@22/bin/lld-link')
                self.assertEqual(check.find_lld_link(cellar, prefix / 'x'), prefix / 'x/bin/lld-link')
                self.assertEqual(check.find_lld_link(cellar, lld), lld)
                beside.unlink()
                os.environ['GUI_FORMS_LLD_LINK'] = '/given/lld-link'
                self.assertEqual(check.find_lld_link(cellar, None), Path('/given/lld-link'))

    def test_stxlib_configure_exports_commands_and_links_nothing(self) -> None:
        command: list[str] = check.stxlib_configure_command(Path('/s'), Path('/w/b'), Path('/w/x.cmake'), Path('/w/o'),
                                                            ['STXLIB_TESTS=OFF'])
        flag: str
        for flag in ('-DCMAKE_EXPORT_COMPILE_COMMANDS=ON', '-DCMAKE_TRY_COMPILE_TARGET_TYPE=STATIC_LIBRARY',
                     '-DFETCHCONTENT_FULLY_DISCONNECTED=ON', '-DGUI_FORMS_MSVC_RUNTIME=OWN',
                     '-DGUI_FORMS_LIBCXX_PREFIX=/w/o', '-DCMAKE_TOOLCHAIN_FILE=/w/x.cmake', '-DSTXLIB_TESTS=OFF'):
            self.assertIn(flag, command)

    def test_first_error(self) -> None:
        self.assertEqual(check.first_error("a.cpp:3:5: warning: x\na.cpp:9:1: error: use of undeclared identifier '_lock_file'\n"),
                         "a.cpp:9:1: error: use of undeclared identifier '_lock_file'")
        self.assertEqual(check.first_error(''), 'failed with no output')


# gui_forms_tests' layout: a function groups test programs at configure time
# and gives each group the shared header (cmake/TestPrecompiledHeader.cmake).
GROUPING_CMAKE: str = """# One shared precompiled header (owner, 2026-11-09). # not a call(
function(gui_forms_share_test_precompiled_header)
    set(header "${CMAKE_CURRENT_SOURCE_DIR}/tests/support/test_precompiled.hpp")
    foreach(target IN LISTS group)
        if(target STREQUAL compiling_target)
            target_precompile_headers(${target} PRIVATE "$<$<COMPILE_LANGUAGE:CXX>:${header}>")
        else()
            target_precompile_headers(${target} REUSE_FROM ${compiling_target})
        endif()
    endforeach()
endfunction()
"""
MAIN_CMAKE: str = """add_executable(gui_forms_png_color_tests tests/image/png_color_tests.cpp)
add_executable(gui_forms_fail_fast_tests tests/fail_fast_tests.cpp)
add_executable(gui_forms_test_watchdog_tests tests/test_watchdog_tests.cpp)
add_executable(gui_forms_theme_selector_tests tests/theme_language/theme_selector_tests.cpp)
add_library(own_pch_lib STATIC tests/own/own.cpp)
target_precompile_headers(own_pch_lib PRIVATE <vector> tests/own/own_pch.hpp)
add_executable(reuses_own tests/own/reuser.cpp)
target_precompile_headers(reuses_own REUSE_FROM own_pch_lib)
"""
SOURCES: list[str] = ['tests/support/test_precompiled.hpp', 'tests/image/png_color_tests.cpp', 'tests/fail_fast_tests.cpp',
                      'tests/test_watchdog_tests.cpp', 'tests/theme_language/theme_selector_tests.cpp',
                      'tests/grid_solver_tests.cpp', 'tests/own/own.cpp', 'tests/own/own_pch.hpp', 'tests/own/reuser.cpp', 'tests/unlisted_tests.cpp']


class PchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.root: Path = Path(self.directory.name).resolve()
        self.source: Path = self.root / 'gui_forms_tests'
        relative: str
        for relative in SOURCES:
            (self.source / relative).parent.mkdir(parents=True, exist_ok=True)
            (self.source / relative).write_text('#if defined(_WIN32)\n#endif\n')
        self.files: dict[str, str] = {'cmake/TestPrecompiledHeader.cmake': GROUPING_CMAKE,
                                      'cmake/sections/main.cmake': MAIN_CMAKE}
        self.resolver: check.PchResolver = check.PchResolver(self.source, self.files)
        self.writer: check.PchWriter = check.PchWriter(self.resolver, self.root / 'work/pch')
        self.paths: check.PathMap = path_map(**{'repo:gui_forms_tests': [self.source.as_posix()]})
        self.shared: str = (self.source / 'tests/support/test_precompiled.hpp').as_posix()

    def tearDown(self) -> None:
        self.directory.cleanup()

    def expected(self, headers: list[str]) -> str:
        return ('/* generated by CMake */\n\n#pragma clang system_header\n#ifdef __cplusplus\n'
                + ''.join(f'#include {h}\n' if h[0] in '<"' else f'#include "{h}"\n' for h in headers)
                + '#endif // __cplusplus\n')

    def jobs(self, entries: list[dict[str, object]], resolver: check.PchResolver | None = None) -> dict[str, check.Job]:
        writer: check.PchWriter = self.writer if resolver is None else check.PchWriter(resolver, self.root / 'work/pch')
        jobs: list[check.Job]
        jobs, _ = check.select_jobs(entries, True, self.paths, CLANG, CLANGXX, self.source, set(), set(), True,
                                    check.read_text, [], writer)
        return {Path(job.file).relative_to(self.source).as_posix(): job for job in jobs}

    def forced(self, job: check.Job) -> str:
        index: int = job.arguments.index('-include') + 1
        if job.arguments[index] == '-Xclang':
            index += 1
        return job.arguments[index]

    def test_grouped_targets_share_the_variable_list(self) -> None:
        self.assertEqual(self.resolver.headers('gui_forms_png_color_tests_objects', 'CXX'), [self.shared])
        with self.assertRaises(check.PchError):
            self.resolver.headers('gui_forms_png_color_tests_objects', 'C')

    def test_literal_list_and_reuse(self) -> None:
        own: list[str] = ['<vector>', (self.source / 'tests/own/own_pch.hpp').as_posix()]
        self.assertEqual(self.resolver.headers('own_pch_lib', 'CXX'), own)
        self.assertEqual(self.resolver.headers('reuses_own', 'CXX'), own)
        self.assertEqual(self.resolver.targets_of('tests/own/reuser.cpp'), ['reuses_own'])

    def test_compile_commands_mode_regenerates_the_header(self) -> None:
        job: check.Job = self.jobs([sample()[3]])['tests/test_watchdog_tests.cpp']
        self.assertIsNone(job.error)
        header: Path = self.root / 'work/pch/gui_forms_png_color_tests_objects/cmake_pch.hxx'
        self.assertEqual(self.forced(job), header.as_posix())
        self.assertEqual(job.arguments[job.arguments.index('-include') - 1], '-Xclang')
        self.assertEqual(header.read_text(), self.expected([self.shared]))
        self.assertFalse(any('.pch' in argument or 'include-pch' in argument for argument in job.arguments))
        self.assertFalse(any(argument.startswith('D:') for argument in job.arguments))

    def test_log_mode_uses_each_files_own_target(self) -> None:
        text: str = PCH_LOG.read_text()
        entries: list[dict[str, object]] = check.log_entries(text)
        targets: dict[str, str] = check.log_targets(text)
        self.assertEqual(targets['tests/grid_solver_tests.cpp'], 'gui_forms_grid_solver_tests_objects')
        wanted: set[str] = {'tests/grid_solver_tests.cpp', 'tests/own/reuser.cpp'}
        entries += check.missing_entries(entries, self.paths, self.source, wanted,
                                         check.target_finder(self.resolver, targets))
        jobs: dict[str, check.Job] = self.jobs(entries)
        watchdog: check.Job = jobs['tests/test_watchdog_tests.cpp']
        self.assertEqual(self.forced(watchdog), (self.root / 'work/pch/gui_forms_png_color_tests_objects/cmake_pch.hxx').as_posix())
        self.assertNotIn('-include', jobs['tests/fail_fast_tests.cpp'].arguments)
        solver: check.Job = jobs['tests/grid_solver_tests.cpp']
        self.assertEqual(solver.templated, 'tests/test_watchdog_tests.cpp')
        self.assertEqual(self.forced(solver),
                         (self.root / 'work/pch/gui_forms_grid_solver_tests_objects/cmake_pch.hxx').as_posix())
        self.assertEqual(Path(self.forced(solver)).read_text(), self.expected([self.shared]))
        # Its own target's list, not the borrowed one's.
        reuser: check.Job = jobs['tests/own/reuser.cpp']
        self.assertEqual(Path(self.forced(reuser)).read_text(),
                         self.expected(['<vector>', (self.source / 'tests/own/own_pch.hpp').as_posix()]))
        self.assertEqual(Path(self.forced(reuser)).parent.name, 'reuses_own')

    def test_files_the_windows_build_does_not_compile_are_skipped(self) -> None:
        # Not in the log's progress lines: a fixture no target lists, a
        # target the Windows cache lacks, a C file with no C line to borrow.
        text: str = PCH_LOG.read_text()
        entries: list[dict[str, object]] = check.log_entries(text)
        skipped: list[str] = []
        extra: list[dict[str, object]] = check.missing_entries(
            entries, self.paths, self.source, {'tests/unlisted_tests.cpp', 'tests/own/reuser.cpp'},
            check.target_finder(self.resolver, check.log_targets(text)), set(check.log_targets(text)), None, skipped)
        self.assertEqual(extra, [])
        self.assertEqual(skipped, ['tests/own/reuser.cpp: not compiled by the Windows build (no progress line in the log)',
                                   'tests/unlisted_tests.cpp: not compiled by the Windows build (no progress line in the log)'])
        (self.source / 'tests/support/test_launcher.c').write_text('int x;\n')
        check.missing_entries(entries, self.paths, self.source, {'tests/support/test_launcher.c'},
                              check.target_finder(self.resolver, check.log_targets(text)),
                              set(check.log_targets(text)), None, skipped)
        self.assertEqual(skipped[-1], 'tests/support/test_launcher.c: no C line to borrow flags from')

    def test_export_mode_skips_a_file_no_target_lists(self) -> None:
        skipped: list[str] = []
        extra: list[dict[str, object]] = check.missing_entries(
            [sample()[3]], self.paths, self.source, {'tests/unlisted_tests.cpp'},
            check.target_finder(self.resolver, {}), None, None, skipped)
        self.assertEqual(extra, [])
        self.assertIn('no CMake target lists it', skipped[0])

    def test_unresolved_target_fails_with_exit_2(self) -> None:
        bare: check.PchResolver = check.PchResolver(self.source, {'cmake/sections/main.cmake': 'add_executable(x a.cpp)\n'})
        job: check.Job = self.jobs([sample()[3]], bare)['tests/test_watchdog_tests.cpp']
        self.assertIn('target gui_forms_png_color_tests_objects', job.error or '')
        self.assertEqual(check.run_jobs([job], self.root / 'work', 1, 10), 2)

    def test_disagreeing_variable_lists_are_not_guessed(self) -> None:
        files: dict[str, str] = dict(self.files)
        files['cmake/Other.cmake'] = 'target_precompile_headers(${t} PRIVATE <map>)\n'
        with self.assertRaises(check.PchError) as raised:
            check.PchResolver(self.source, files).headers('gui_forms_png_color_tests_objects', 'CXX')
        self.assertIn('gui_forms_png_color_tests_objects', str(raised.exception))

    def test_missing_header_and_unknown_expression_are_errors(self) -> None:
        resolver: check.PchResolver = check.PchResolver(self.source, {
            'CMakeLists.txt': 'target_precompile_headers(a PRIVATE gone.hpp)\n'
                              'target_precompile_headers(b PRIVATE "$<$<CONFIG:Debug>:x.hpp>")\n'
                              'target_precompile_headers(c PRIVATE ${UNSET}/x.hpp)\n'})
        name: str
        for name in ('a', 'b', 'c'):
            with self.subTest(name=name), self.assertRaises(check.PchError):
                resolver.headers(name, 'CXX')

    def test_ccache_settings_are_dropped_with_the_launcher(self) -> None:
        result: list[str] | None = check.rewrite_arguments(
            ['ccache.EXE', 'sloppiness=pch_defines,time_macros', r'D:\x\clang++.exe', '-c', '/s/a.cpp'], CLANG, CLANGXX,
            path_map())
        self.assertEqual(result, [CLANGXX, '/s/a.cpp', *check.ADDED])

    def test_cmake_commands_parse_quotes_parentheses_and_comments(self) -> None:
        commands: list[tuple[str, list[str]]] = check.cmake_commands(
            'set(a "x y" b) # set(no)\nif((A AND B))\nmessage("(#)")\n')
        self.assertEqual(commands, [('set', ['a', 'x y', 'b']), ('if', ['(A', 'AND', 'B)']), ('message', ['(#)'])])


class AdvisoryAndFlagTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.root: Path = Path(self.directory.name).resolve()

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_borrowed_failures_are_advisory_and_do_not_count(self) -> None:
        own_pass: check.Job = check.Job('/s/a.cpp', ['true'], '_WIN32')
        borrowed_fail: check.Job = check.Job('/s/b.cpp', ['false'], '_WIN32', 'tests/a.cpp')
        borrowed_setup: check.Job = check.Job('/s/c.cpp', [], '_WIN32', 'tests/a.cpp', 'setup error: x')
        self.assertTrue(borrowed_fail.advisory)
        self.assertEqual(check.run_jobs([own_pass, borrowed_fail, borrowed_setup], self.root / 'w', 2, 10), 0)
        own_fail: check.Job = check.Job('/s/d.cpp', ['false'], '_WIN32')
        self.assertEqual(check.run_jobs([own_pass, own_fail, borrowed_fail], self.root / 'w', 2, 10), 1)
        own_setup: check.Job = check.Job('/s/e.cpp', [], '_WIN32', None, 'setup error: y')
        self.assertEqual(check.run_jobs([own_fail, own_setup], self.root / 'w', 2, 10), 2)

    def resolver(self, gui_forms: Path) -> check.PchResolver:
        main: str = """add_executable(gui_forms_bundled_font_set_tests tests/bundled_font_set_tests.cpp)
target_link_libraries(gui_forms_bundled_font_set_tests PRIVATE GUIForms::Core stxlib::boundary)
target_compile_definitions(gui_forms_bundled_font_set_tests PRIVATE
    GUI_FORMS_TEST_FONT_DIRECTORY="${GUI_FORMS_SOURCE_DIR}/assets/fonts")
target_include_directories(gui_forms_bundled_font_set_tests PRIVATE ${GUI_FORMS_SOURCE_DIR}/src/surface/windows)
add_executable(gui_forms_doc_examples_tests tests/doc_examples_tests.cpp)
set_source_files_properties(tests/doc_examples_tests.cpp PROPERTIES
    COMPILE_OPTIONS "-Wno-unused-variable;-Wno-missing-field-initializers")
"""
        return check.PchResolver(self.root / 'tests', {'cmake/sections/main.cmake': main},
                                 {'GUI_FORMS_SOURCE_DIR': gui_forms.as_posix()})

    def test_own_target_and_source_flags_from_cmake(self) -> None:
        gui_forms: Path = self.root / 'gui_forms'
        resolver: check.PchResolver = self.resolver(gui_forms)
        flags: list[str] = check.borrowed_flags('tests/bundled_font_set_tests.cpp', 'gui_forms_bundled_font_set_tests_objects',
                                                resolver, None)
        self.assertEqual(flags, [f'-I{gui_forms.as_posix()}/src/surface/windows',
                                 f'-DGUI_FORMS_TEST_FONT_DIRECTORY="{gui_forms.as_posix()}/assets/fonts"'])
        self.assertEqual(check.borrowed_flags('tests/doc_examples_tests.cpp', None, resolver, None),
                         ['-Wno-unused-variable', '-Wno-missing-field-initializers'])

    def test_test_cache_usage_requirements_follow_links_and_aliases(self) -> None:
        loader: str = """add_library(gui_forms_core STATIC IMPORTED GLOBAL)
_gf_tc_property(gui_forms_core INTERFACE_INCLUDE_DIRECTORIES [==[$<BUILD_INTERFACE:@GF_TC_SOURCE@/include>;$<INSTALL_INTERFACE:include>]==])
_gf_tc_property(gui_forms_core INTERFACE_LINK_LIBRARIES [==[gui_forms_lab;$<LINK_ONLY:stxlib::boundary>]==])
_gf_tc_property(gui_forms_lab INTERFACE_INCLUDE_DIRECTORIES [==[@GF_TC_SOURCE@/lab/include;@GF_TC_BINARY@/generated]==])
_gf_tc_property(gui_forms_lab INTERFACE_COMPILE_DEFINITIONS [==[GUI_FORMS_LAB=1;$<$<PLATFORM_ID:Linux>:X11_ONLY>]==])
add_library(GUIForms::Core ALIAS gui_forms_core)
"""
        cache: check.TestCacheModel = check.TestCacheModel(loader, '/m4/gui_forms', '/m4/build')
        folders, definitions, options = cache.usage(['GUIForms::Core'])
        self.assertEqual(folders, [('/m4/gui_forms/include', False), ('/m4/gui_forms/lab/include', False),
                                   ('/m4/build/generated', False)])
        self.assertEqual(definitions, ['GUI_FORMS_LAB=1'])
        self.assertEqual(options, [])

    def test_packaged_stxlib_and_gui_forms_headers_give_way_to_the_checkouts(self) -> None:
        stxlib: Path = self.root / 'stxlib'
        gui_forms: Path = self.root / 'gui_forms'
        package: Path = self.root / 'cache/build/stx-package/stx/include'
        prefix: Path = self.root / 'cache/prefix/include'
        folder: Path
        for folder in (stxlib / 'include/stxlib', gui_forms / 'include/gui_forms', package / 'stxlib', prefix / 'gui_forms'):
            folder.mkdir(parents=True)
        stx: list[str] = [(stxlib / 'include').as_posix(), package.as_posix()]
        replace = check.folder_replacer(stxlib, gui_forms, stx)
        self.assertEqual(replace(package.as_posix()), stx)
        self.assertEqual(replace(prefix.as_posix()), [(gui_forms / 'include').as_posix()])
        self.assertEqual(replace((stxlib / 'include').as_posix()), [(stxlib / 'include').as_posix()])
        self.assertEqual(replace('/elsewhere'), ['/elsewhere'])
        resolver: check.PchResolver = check.PchResolver(self.root / 'tests', {
            'CMakeLists.txt': f'add_executable(t a.cpp)\ntarget_include_directories(t PRIVATE {package.as_posix()})\n'})
        self.assertEqual(check.borrowed_flags('a.cpp', 't', resolver, None, replace),
                         [f'-I{stx[0]}', f'-I{stx[1]}'])

    def test_extra_flags_go_before_the_added_ones_without_repeats(self) -> None:
        source: Path = self.root / 'gui_forms'
        (source / 'src').mkdir(parents=True)
        (source / 'src/a.cpp').write_text('int a;\n')
        entry: dict[str, object] = {'directory': '', 'file': (source / 'src/a.cpp').as_posix(), 'templated': 'src/b.cpp',
                                    'arguments': ['clang++', '-Iinc', '-c', (source / 'src/a.cpp').as_posix()],
                                    'extra_arguments': ['-Iinc', '-Inew', '-isystem', '/s', '-DX=1']}
        jobs: list[check.Job]
        jobs, _ = check.select_jobs([entry], False, path_map(), CLANG, CLANGXX, source, set(), set(), True,
                                    check.read_text, [])
        self.assertEqual(jobs[0].arguments, [CLANGXX, '-Iinc', (source / 'src/a.cpp').as_posix(), '-Inew', '-isystem', '/s',
                                             '-DX=1', *check.ADDED])
        self.assertTrue(jobs[0].advisory)

    def test_gui_forms_cmake_gives_linked_libraries_public_folders(self) -> None:
        gui_forms: Path = self.root / 'gui_forms'
        library_cmake: str = """add_library(gui_forms_lab STATIC lab/src/review_card.cpp)
target_include_directories(gui_forms_lab PUBLIC
    $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/lab/include>
    $<INSTALL_INTERFACE:${CMAKE_INSTALL_INCLUDEDIR}>
)
target_include_directories(gui_forms_lab PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/src/controls)
target_link_libraries(gui_forms_lab PUBLIC gui_forms_text_engine PRIVATE gui_forms_secret)
add_library(gui_forms_text_engine STATIC src/render/text/shaping/text_shape_engine.cpp)
target_include_directories(gui_forms_text_engine
    PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/src/render/text/shaping
)
target_compile_definitions(gui_forms_text_engine INTERFACE GF_SHAPING=1 PRIVATE GF_INSIDE=1)
target_include_directories(gui_forms_secret PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/secret)
add_library(GUIForms::Lab ALIAS gui_forms_lab)
"""
        libraries: check.PchResolver = check.PchResolver(gui_forms, {'CMakeLists.txt': library_cmake})
        tests: check.PchResolver = check.PchResolver(self.root / 'tests', {
            'CMakeLists.txt': 'add_executable(gui_forms_anatomy_tests tests/anatomy_tests.cpp)\n'
                              'target_link_libraries(gui_forms_anatomy_tests PRIVATE GUIForms::Lab stxlib::boundary)\n'})
        self.assertEqual(check.borrowed_flags('tests/anatomy_tests.cpp', 'gui_forms_anatomy_tests_objects', tests, None,
                                              libraries_model=libraries),
                         [f'-I{gui_forms.as_posix()}/lab/include', f'-I{gui_forms.as_posix()}/src/render/text/shaping',
                          '-DGF_SHAPING=1'])
        self.assertEqual(libraries.usage(['stxlib::boundary'])[2], ['stxlib::boundary'])


    def test_no_compile_lines_is_not_a_clean_result(self) -> None:
        self.assertFalse(check.has_compile_lines([]))
        self.assertFalse(check.has_compile_lines([sample()[2]]))
        self.assertTrue(check.has_compile_lines([sample()[0]]))

    def test_stxlib_reference_models_are_excluded(self) -> None:
        stxlib: Path = self.root / 'stxlib'
        self.assertTrue(check.stxlib_excluded(stxlib, (stxlib / 'tests/reference/atomic_pool.c').as_posix()))
        self.assertFalse(check.stxlib_excluded(stxlib, (stxlib / 'tests/thread_pool_conformance.cpp').as_posix()))


class DefinitionTests(unittest.TestCase):
    """Definitions reach clang as argv entries exactly as CMake would pass
    them: no shell quoting is added or left behind."""

    def test_cmake_escapes_in_definitions(self) -> None:
        text: str = (
            'target_compile_definitions(t PRIVATE\n'
            '    "EMPTY=\\"$<TARGET_FILE:child>\\""\n'
            '    "SPACED=\\"a b\\""\n'
            '    "ESCAPED=\\"x\\\\\\"y\\""\n'
            '    "EQUALS=a=b"\n'
            '    LEGACY="v w"\n'
            '    BARE=\\"q\\")\n')
        resolver: check.PchResolver = check.PchResolver(Path('/r'), {'CMakeLists.txt': text})
        self.assertEqual(resolver.definitions['t'], ['EMPTY=""', 'SPACED="a b"', 'ESCAPED="x\\"y"', 'EQUALS=a=b',
                                                     'LEGACY="v w"', 'BARE="q"'])
        flags: list[str] = check.borrowed_flags('a.cpp', 't', resolver, None)
        self.assertEqual(flags, ['-DEMPTY=""', '-DSPACED="a b"', '-DESCAPED="x\\"y"', '-DEQUALS=a=b', '-DLEGACY="v w"',
                                 '-DBARE="q"'])

    def test_windows_compile_line_definitions(self) -> None:
        line: str = (r'clang++.exe -DGUI_FORMS_HOSTED_CHILD=\"\" "-DSPACED=\"a b\"" -DESCAPED=\"x\\\"y\" '
                     r'-DEQUALS=a=b -c D:/a/gui_forms_tests/gui_forms_tests/gui_forms_tests/tests/hosted_content_tests.cpp')
        arguments: list[str] = check.split_windows_command(line)
        self.assertEqual(arguments[1:5], ['-DGUI_FORMS_HOSTED_CHILD=""', '-DSPACED="a b"', '-DESCAPED="x\\"y"', '-DEQUALS=a=b'])
        rewritten: list[str] | None = check.rewrite_arguments(arguments, CLANG, CLANGXX, path_map())
        assert rewritten is not None
        self.assertEqual(rewritten[1:5], arguments[1:5])

    def test_posix_compile_line_definitions(self) -> None:
        # CMake's export on the Mac (stxlib mode) quotes for a POSIX shell.
        arguments: list[str] = check.entry_arguments(
            {'command': "clang++ '-DEMPTY=\"\"' '-DSPACED=\"a b\"' -DEQUALS=a=b -c /s/a.cpp"}, windows=False)
        self.assertEqual(arguments[1:4], ['-DEMPTY=""', '-DSPACED="a b"', '-DEQUALS=a=b'])

    def test_comment_after_an_escaped_quote(self) -> None:
        self.assertEqual(check.cmake_commands('set(a "x\\"#y") # gone\n'), [('set', ['a', 'x"#y'])])


class EnvironmentGapTests(unittest.TestCase):
    """Generated or fetched headers the Mac lacks: one setup note, not findings."""

    def setUp(self) -> None:
        self.directory: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.root: Path = Path(self.directory.name).resolve()

    def tearDown(self) -> None:
        self.directory.cleanup()

    def failing(self, header: str) -> list[str]:
        message: str = f"a.cpp:3:10: fatal error: '{header}' file not found"
        return ['sh', '-c', f'echo "{message}" >&2; exit 1']

    def test_absent_include_directories(self) -> None:
        present: Path = self.root / 'here'
        present.mkdir()
        arguments: list[str] = ['clang++', f'-I{present}', '-I/no/such/forms', '-isystem', '/no/such/deps', 'a.cpp']
        self.assertEqual(check.absent_include_directories(arguments), ['/no/such/forms', '/no/such/deps'])

    def test_missing_generated_headers_group_into_one_note(self) -> None:
        jobs: list[check.Job] = [
            check.Job(f'/s/{index}.cpp', self.failing('gallery_form_pages_form.hpp'), '_WIN32',
                      missing_directories=['/no/such/gui_forms_forms'])
            for index in range(3)]
        jobs.append(check.Job('/s/audio.cpp', self.failing('miniaudio.h'), '_WIN32',
                              missing_directories=['/no/such/third_party/miniaudio']))
        with unittest.mock.patch('sys.stdout', new_callable=io.StringIO) as printed:
            status: int = check.run_jobs(jobs, self.root / 'w', 2, 10, {'tracked.hpp'})
        self.assertEqual(status, 2)
        text: str = printed.getvalue()
        self.assertIn('generated or fetched header missing: gallery_form_pages_form.hpp (3 files)', text)
        self.assertIn('generated or fetched header missing: miniaudio.h (1 files)', text)
        self.assertNotIn('Findings', text)
        self.assertIn('0 of 4 files on their own lines failed', text)

    def test_tracked_or_mapped_headers_stay_findings(self) -> None:
        tracked: check.Job = check.Job('/s/a.cpp', self.failing('tracked.hpp'), '_WIN32',
                                       missing_directories=['/no/such'])
        mapped: check.Job = check.Job('/s/b.cpp', self.failing('generated.hpp'), '_WIN32')
        self.assertIsNone(check.environment_gap(check.run_job(tracked, self.root, 10).output, tracked, {'tracked.hpp'}))
        self.assertIsNone(check.environment_gap(check.run_job(mapped, self.root, 10).output, mapped, set()))
        self.assertEqual(check.run_jobs([tracked, mapped], self.root / 'w', 2, 10, {'tracked.hpp'}), 1)

    def test_real_findings_win_over_notes(self) -> None:
        gap: check.Job = check.Job('/s/a.cpp', self.failing('miniaudio.h'), '_WIN32', missing_directories=['/x'])
        real: check.Job = check.Job('/s/b.cpp', ['false'], '_WIN32')
        self.assertEqual(check.run_jobs([gap, real], self.root / 'w', 2, 10, set()), 1)

    def test_build_root_rule_maps_the_forms_folder(self) -> None:
        paths: check.PathMap = check.PathMap(list(check.DEFAULT_RULES),
                                             {'build-root': ['/mac/build'], 'generated': ['/mac/build/generated']})
        self.assertEqual(paths.map('D:/a/gui_forms/gui_forms/.build/native-windows-x64/gui-forms/gui_forms_forms'),
                         ['/mac/build/gui_forms_forms'])
        self.assertEqual(paths.map('D:/a/gui_forms/gui_forms/.build/native-windows-x64/gui-forms/generated/x'),
                         ['/mac/build/generated/x'])

    def test_local_miniaudio_needs_the_pinned_header(self) -> None:
        gui_forms: Path = self.root / 'gui_forms'
        build: Path = self.root / 'build'
        fetched: Path = build / '_deps/gui_forms_miniaudio-src'
        fetched.mkdir(parents=True)
        (gui_forms / 'cmake').mkdir(parents=True)
        header: str = '// miniaudio\r\nint x;\r\n'
        digest: str = hashlib.sha256(header.replace('\r\n', '\n').encode('utf-8')).hexdigest()
        (gui_forms / 'cmake/Audio.cmake').write_text(f'if(NOT _gui_audio_hash STREQUAL "{digest}")\n', encoding='utf-8')
        (fetched / 'miniaudio.h').write_bytes(header.encode('utf-8'))
        self.assertEqual(check.local_miniaudio(gui_forms, build), fetched)
        self.assertIsNone(check.local_miniaudio(gui_forms, None))
        (fetched / 'miniaudio.h').write_text('// another version\n', encoding='utf-8')
        self.assertIsNone(check.local_miniaudio(gui_forms, build))


if __name__ == '__main__':
    unittest.main()
