"""The FreeBSD runtimes' recipe and configuration (build_freebsd_runtimes.py; no build is run).

The class: everything that names a FreeBSD runtime moves together. Its
directory, recipe digest, configure line and manifest name the target, the
static Linux recipe and the pinned sysroot, so a runtime built for one arch
or against another sysroot pin is never taken for another, and none links a
shared C++ runtime.
"""
from __future__ import annotations

import dataclasses
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import build_freebsd_runtimes
import freebsd_sysroot
import linux_runtime_manifest
import runtime_recipe

HERE = Path(__file__).resolve().parent


class FreeBSDRecipeTests(unittest.TestCase):
    def test_b1_each_target_names_its_own_runtime(self) -> None:
        directories = {arch: runtime_recipe.freebsd_directory(arch) for arch in runtime_recipe.FREEBSD_PROCESSORS}
        self.assertEqual(directories['arm64'], 'llvm-' + runtime_recipe.VERSION + '-freebsd-aarch64')
        self.assertEqual(directories['x64'], 'llvm-' + runtime_recipe.VERSION + '-freebsd-x86_64')
        digests = {runtime_recipe.digest(directory) for directory in directories.values()}
        digests.add(runtime_recipe.digest('llvm-' + runtime_recipe.VERSION + '-linux-aarch64-glibc'))
        digests.add(runtime_recipe.digest('llvm-' + runtime_recipe.VERSION + '-linux-x86_64-musl'))
        self.assertEqual(len(digests), 4)
        with self.assertRaises(ValueError):
            runtime_recipe.freebsd_directory('riscv64')

    def test_b2_the_digest_moves_with_the_sysroot_pin(self) -> None:
        directory = runtime_recipe.freebsd_directory('arm64')
        before = runtime_recipe.digest(directory)
        pin = freebsd_sysroot.load_pin(HERE / 'toolchain.lock', 'arm64')
        moved = dataclasses.replace(pin, sha256='0' * 64)
        with mock.patch.object(freebsd_sysroot, 'load_pin', return_value=moved):
            self.assertNotEqual(runtime_recipe.digest(directory), before)

    def test_b3_the_options_are_the_static_recipe_for_freebsd(self) -> None:
        arch: str
        for arch in runtime_recipe.FREEBSD_PROCESSORS:
            options = runtime_recipe.freebsd_options(arch)
            self.assertIn('-DCMAKE_SYSTEM_NAME=FreeBSD', options)
            self.assertIn('-DCMAKE_SYSTEM_PROCESSOR=' + runtime_recipe.FREEBSD_PROCESSORS[arch], options)
            for flag in ('-DLIBCXX_ENABLE_SHARED=OFF', '-DLIBCXXABI_ENABLE_SHARED=OFF',
                         '-DLIBUNWIND_ENABLE_SHARED=OFF', '-DLIBCXX_CXX_ABI=libcxxabi',
                         '-DCMAKE_POSITION_INDEPENDENT_CODE=ON', '-DLIBCXX_HERMETIC_STATIC_LIBRARY=ON'):
                self.assertIn(flag, options)
            self.assertFalse(any(option.endswith('_ENABLE_SHARED=ON') for option in options))

    def test_b4_the_configure_line_targets_the_sysroot_only(self) -> None:
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(build_freebsd_runtimes, 'tool_beside', side_effect=lambda _c, name: '/llvm/' + name):
            root = Path(folder)
            arguments = build_freebsd_runtimes.configure_arguments(
                root / 'src', root / 'build', root / 'prefix', 'arm64', 'aarch64-unknown-freebsd15.2', root / 'sysroot')
        for language in ('C', 'CXX', 'ASM'):
            self.assertIn(f'-DCMAKE_{language}_COMPILER_TARGET=aarch64-unknown-freebsd15.2', arguments)
        self.assertIn('-DCMAKE_SYSROOT=' + str(root / 'sysroot'), arguments)
        self.assertIn('-DCMAKE_FIND_ROOT_PATH_MODE_LIBRARY=ONLY', arguments)
        self.assertIn('-DCMAKE_FIND_ROOT_PATH_MODE_INCLUDE=ONLY', arguments)
        self.assertEqual(arguments[:3], ['cmake', '-S', str(root / 'src/runtimes')])

    def test_b5_a_payload_with_a_shared_library_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            prefix = Path(folder)
            (prefix / 'lib').mkdir()
            for name in linux_runtime_manifest.STATIC_ARCHIVES:
                (prefix / 'lib' / name).write_bytes(b'!<arch>\n')
            (prefix / 'include/c++/v1').mkdir(parents=True)
            (prefix / 'include/c++/v1/__config_site').write_text('#define _LIBCPP_ABI_VERSION 1\n')
            self.assertIn('lib/libc++.a', linux_runtime_manifest.payload_hashes(prefix))
            (prefix / 'lib/libc++.so.1').write_bytes(b'\x7fELF')
            with self.assertRaises(RuntimeError):
                linux_runtime_manifest.payload_hashes(prefix)


if __name__ == '__main__':
    unittest.main()
