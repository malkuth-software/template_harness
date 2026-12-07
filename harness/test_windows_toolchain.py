"""The Windows tools are the pinned official archives, checked, and only their kept members."""
from __future__ import annotations
import copy
import hashlib
import io
import os
from pathlib import Path
import tarfile
import tempfile
from typing import Any
import unittest
from unittest.mock import patch
import zipfile

import harness_testing  # noqa: F401  (the harness directory on sys.path)
import windows_toolchain

# Each tool's official release repository: a pin may come only from there.
RELEASE_URLS: dict[str, str] = {
    'llvm': 'https://github.com/llvm/llvm-project/releases/download/',
    'cmake': 'https://github.com/Kitware/CMake/releases/download/',
    'ninja': 'https://github.com/ninja-build/ninja/releases/download/',
    'ccache': 'https://github.com/ccache/ccache/releases/download/'}
# How each host's archives name their architecture.
ARCH_WORDS: dict[str, tuple[str, ...]] = {'x64': ('x86_64', 'win.zip'), 'arm64': ('aarch64', 'arm64')}

LLVM_MEMBERS: dict[str, bytes] = {
    'bin/clang.exe': b'clang 22.1.8', 'bin/lld.exe': b'lld', 'bin/llvm-ar.exe': b'ar',
    'bin/llvm-rc.exe': b'rc', 'bin/LTO.dll': b'lto', 'bin/libclang.dll': b'libclang',
    'lib/clang/22/include/stddef.h': b'/* stddef */', 'lib/LLVMSupport.lib': b'static library',
    'include/llvm/Config/llvm-config.h': b'/* config */', 'share/doc/README': b'docs'}
CMAKE_MEMBERS: dict[str, bytes] = {
    'bin/cmake.exe': b'cmake', 'bin/ctest.exe': b'ctest', 'share/cmake-4.4/Modules/X.cmake': b'# module',
    'doc/cmake-4.4/README': b'docs', 'man/man1/cmake.1': b'manual'}


def write_tar_xz(archive: Path, top: str, members: dict[str, bytes]) -> None:
    with tarfile.open(archive, 'w:xz') as output:
        name: str
        data: bytes
        for name, data in members.items():
            info: tarfile.TarInfo = tarfile.TarInfo(top + '/' + name)
            info.size = len(data)
            output.addfile(info, io.BytesIO(data))


def write_zip(archive: Path, top: str, members: dict[str, bytes]) -> None:
    with zipfile.ZipFile(archive, 'w') as output:
        name: str
        data: bytes
        for name, data in members.items():
            output.writestr((top + '/' if top else '') + name, data)


def entry_for(archive: Path, name: str) -> dict[str, Any]:
    return {'name': name, 'url': archive.as_uri(), 'sha256': hashlib.sha256(archive.read_bytes()).hexdigest(),
            'bytes': archive.stat().st_size}


def kept_files(directory: Path) -> list[str]:
    return sorted(path.relative_to(directory).as_posix() for path in directory.rglob('*') if path.is_file())


class CheckedInSpecificationTests(unittest.TestCase):
    def test_every_host_pins_every_tool_from_its_own_release(self) -> None:
        spec: dict[str, Any] = windows_toolchain.load_spec()
        self.assertEqual(sorted(spec['hosts']), ['arm64', 'x64'])
        arch: str
        for arch in spec['hosts']:
            tools: dict[str, dict[str, Any]] = windows_toolchain.host_tools(spec, arch)
            name: str
            for name in windows_toolchain.TOOL_NAMES:
                entry: dict[str, Any] = tools[name]
                self.assertTrue(entry['url'].startswith(RELEASE_URLS[name]), entry['url'])
                self.assertTrue(entry['url'].endswith('/' + entry['name'].replace('+', '%2B')), entry['url'])
                self.assertRegex(entry['sha256'], '^[0-9a-f]{64}$')
                self.assertGreater(entry['bytes'], 0)
                self.assertTrue(any(word in entry['name'] for word in ARCH_WORDS[arch]),
                                arch + ' pins ' + entry['name'])
            self.assertEqual(tools['llvm']['name'],
                             'clang+llvm-' + spec['llvm'] + '-' + ARCH_WORDS[arch][0]
                             + '-pc-windows-msvc.tar.xz')

    def test_a_malformed_entry_is_refused(self) -> None:
        spec: dict[str, Any] = copy.deepcopy(windows_toolchain.load_spec())
        del spec['hosts']['x64']['ninja']['sha256']
        with tempfile.TemporaryDirectory() as directory:
            path: Path = Path(directory) / 'spec.json'
            path.write_text(windows_toolchain.json.dumps(spec), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'ninja archive for x64'):
                windows_toolchain.load_spec(path)

    def test_any_pin_change_names_a_new_extraction(self) -> None:
        spec: dict[str, Any] = windows_toolchain.load_spec()
        changed: dict[str, Any] = copy.deepcopy(spec)
        changed['hosts']['x64']['ccache']['sha256'] = '0' * 64
        self.assertNotEqual(windows_toolchain.host_digest(spec, 'x64'), windows_toolchain.host_digest(changed, 'x64'))
        self.assertEqual(windows_toolchain.host_digest(spec, 'arm64'),
                         windows_toolchain.host_digest(changed, 'arm64'))
        self.assertNotEqual(windows_toolchain.host_destination(Path('/w'), spec, 'x64'),
                            windows_toolchain.host_destination(Path('/w'), spec, 'arm64'))


class ExtractionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.root: Path = Path(self.directory.name)

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_each_tool_keeps_only_its_programs_and_data(self) -> None:
        llvm: Path = self.root / 'llvm.tar.xz'
        write_tar_xz(llvm, 'clang+llvm-22.1.8-x86_64-pc-windows-msvc', LLVM_MEMBERS)
        windows_toolchain.extract(llvm, windows_toolchain.TOOLS['llvm'], self.root / 'llvm')
        self.assertEqual(kept_files(self.root / 'llvm'),
                         ['bin/LTO.dll', 'bin/clang.exe', 'bin/libclang.dll', 'bin/lld.exe', 'bin/llvm-ar.exe',
                          'bin/llvm-rc.exe', 'lib/clang/22/include/stddef.h'])
        cmake: Path = self.root / 'cmake.zip'
        write_zip(cmake, 'cmake-4.4.4-windows-x86_64', CMAKE_MEMBERS)
        windows_toolchain.extract(cmake, windows_toolchain.TOOLS['cmake'], self.root / 'cmake')
        self.assertEqual(kept_files(self.root / 'cmake'),
                         ['bin/cmake.exe', 'bin/ctest.exe', 'share/cmake-4.4/Modules/X.cmake'])
        ninja: Path = self.root / 'ninja.zip'
        write_zip(ninja, '', {'ninja.exe': b'ninja'})
        windows_toolchain.extract(ninja, windows_toolchain.TOOLS['ninja'], self.root / 'ninja')
        self.assertEqual(kept_files(self.root / 'ninja'), ['ninja.exe'])
        ccache: Path = self.root / 'ccache.zip'
        write_zip(ccache, 'ccache-4.14.1-windows-x86_64', {'ccache.exe': b'ccache', 'README.html': b'docs',
                                                           'doc/MANUAL.html': b'manual'})
        windows_toolchain.extract(ccache, windows_toolchain.TOOLS['ccache'], self.root / 'ccache')
        self.assertEqual(kept_files(self.root / 'ccache'), ['ccache.exe'])

    def test_members_that_would_leave_the_extraction_are_refused(self) -> None:
        tool: windows_toolchain.Tool = windows_toolchain.TOOLS['ccache']
        name: str
        for name in ('../ccache.exe', '/ccache.exe', 'top/../../ccache.exe', 'C:/ccache.exe', 'top\\..\\..\\x'):
            with self.assertRaises(ValueError, msg=name):
                windows_toolchain.kept_member(tool, name)
        self.assertIsNone(windows_toolchain.kept_member(windows_toolchain.TOOLS['llvm'], 'top/bin/sub/clang.exe'))
        self.assertEqual(windows_toolchain.kept_member(windows_toolchain.TOOLS['llvm'], 'top/bin/clang.exe'),
                         'bin/clang.exe')

    def test_every_named_program_is_a_file_of_its_own(self) -> None:
        bin_directory: Path = self.root / 'bin'
        bin_directory.mkdir()
        name: str
        for name in ('clang.exe', 'lld.exe', 'llvm-ar.exe', 'llvm-rc.exe'):
            (bin_directory / name).write_bytes(name.encode('utf-8'))
        copied: list[str] = windows_toolchain.complete_llvm_programs(bin_directory)
        self.assertEqual(sorted(copied), ['clang++.exe', 'clang-cl.exe', 'ld.lld.exe', 'lld-link.exe',
                                          'llvm-dlltool.exe', 'llvm-lib.exe', 'llvm-ranlib.exe'])
        for name in windows_toolchain.LLVM_PROGRAMS:
            self.assertEqual((bin_directory / name).stat().st_nlink, 1, name)
        self.assertFalse(os.path.samefile(bin_directory / 'clang.exe', bin_directory / 'clang++.exe'))
        (bin_directory / 'llvm-rc.exe').unlink()
        with self.assertRaisesRegex(windows_toolchain.ToolchainError, 'no llvm-rc.exe'):
            windows_toolchain.complete_llvm_programs(bin_directory)


class RestoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.root: Path = Path(self.directory.name)
        archives: Path = self.root / 'archives'
        archives.mkdir()
        write_tar_xz(archives / 'llvm.tar.xz', 'clang+llvm', LLVM_MEMBERS)
        write_zip(archives / 'cmake.zip', 'cmake', CMAKE_MEMBERS)
        write_zip(archives / 'ninja.zip', '', {'ninja.exe': b'ninja'})
        write_zip(archives / 'ccache.zip', 'ccache', {'ccache.exe': b'ccache'})
        tools: dict[str, dict[str, Any]] = {
            name: entry_for(archives / (name + ('.tar.xz' if name == 'llvm' else '.zip')),
                            name + ('.tar.xz' if name == 'llvm' else '.zip'))
            for name in windows_toolchain.TOOL_NAMES}
        self.spec: dict[str, Any] = {'schema': 2, 'llvm': '22.1.8', 'hosts': {'x64': tools}}
        self.workspace: Path = self.root / 'workspace'

    def tearDown(self) -> None:
        self.directory.cleanup()

    def restore(self) -> dict[str, Any]:
        with patch.object(windows_toolchain, 'load_spec', return_value=self.spec):
            return windows_toolchain.restore_tools(self.workspace, 'x64', self.root / 'download')

    def test_restore_extracts_once_then_reuses_and_puts_llvm_first(self) -> None:
        with patch.object(windows_toolchain, 'download', wraps=windows_toolchain.download) as fetched:
            first: dict[str, Any] = self.restore()
            second: dict[str, Any] = self.restore()
        self.assertEqual(fetched.call_count, len(windows_toolchain.TOOL_NAMES))
        self.assertEqual(first, second)
        destination: Path = windows_toolchain.host_destination(self.workspace, self.spec, 'x64')
        self.assertEqual(first['path'], [str(destination / 'llvm/bin'), str(destination / 'cmake/bin'),
                                         str(destination / 'ninja'), str(destination / 'ccache')])
        self.assertEqual(first['compiler_sha256'], hashlib.sha256(b'clang 22.1.8').hexdigest())
        self.assertEqual(list((self.root / 'download').iterdir()), [])
        record: dict[str, Any] = windows_toolchain.cache_record(first)
        self.assertEqual(record['compiler_sha256'], first['compiler_sha256'])
        self.assertEqual(sorted(record['tools']), sorted(windows_toolchain.TOOL_NAMES))

    def test_a_changed_compiler_is_restored_again(self) -> None:
        first: dict[str, Any] = self.restore()
        (Path(first['root']) / windows_toolchain.COMPILER).write_bytes(b'something else')
        with patch.object(windows_toolchain, 'download', wraps=windows_toolchain.download) as fetched:
            again: dict[str, Any] = self.restore()
        self.assertEqual(fetched.call_count, len(windows_toolchain.TOOL_NAMES))
        self.assertEqual((Path(again['root']) / windows_toolchain.COMPILER).read_bytes(), b'clang 22.1.8')

    def test_an_archive_that_is_not_the_pinned_one_is_refused(self) -> None:
        self.spec['hosts']['x64']['ninja']['sha256'] = '0' * 64
        with self.assertRaisesRegex(windows_toolchain.ToolchainError, 'not the pinned'):
            self.restore()
        self.assertFalse((self.root / 'download' / 'ninja.zip').exists())

    def test_a_cached_extraction_moved_to_another_workspace_is_located_there(self) -> None:
        record: dict[str, Any] = self.restore()
        moved: dict[str, Any] = windows_toolchain.located(record, Path('/elsewhere/.toolchain/x'))
        self.assertEqual(moved['root'], str(Path('/elsewhere/.toolchain/x')))
        self.assertEqual(moved['path'][0], str(Path('/elsewhere/.toolchain/x/llvm/bin')))


if __name__ == '__main__':
    unittest.main()
