"""The Windows target is named, never read from an emulated Python's platform.machine()."""
from __future__ import annotations
import unittest
from unittest.mock import patch

import harness_testing  # noqa: F401  (puts the harness and its project file in place)
import windows_target


class TargetTableTests(unittest.TestCase):
    def test_each_target_names_its_triple_processor_and_machines(self) -> None:
        self.assertEqual(windows_target.by_arch('x64').triple, 'x86_64-pc-windows-msvc')
        self.assertEqual(windows_target.by_arch('arm64').triple, 'aarch64-pc-windows-msvc')
        self.assertEqual(windows_target.by_arch('AMD64').processor, 'AMD64')
        self.assertEqual(windows_target.by_arch('aarch64').processor, 'ARM64')
        self.assertEqual(windows_target.ARM64.machine, 'arm64')
        self.assertEqual(windows_target.ARM64.dlltool_machine, 'arm64')
        self.assertEqual(windows_target.X64.dlltool_machine, 'i386:x86-64')
        self.assertEqual(windows_target.PLATFORMS, ('windows-x64', 'windows-arm64'))
        self.assertEqual(windows_target.by_platform('windows-arm64'), windows_target.ARM64)

    def test_an_unknown_architecture_is_refused(self) -> None:
        with self.assertRaises(windows_target.TargetError):
            windows_target.by_arch('arm64ec')
        with self.assertRaises(windows_target.TargetError):
            windows_target.by_platform('windows-x86')


class CurrentTargetTests(unittest.TestCase):
    def test_a_named_target_wins_over_the_host(self) -> None:
        with patch.object(windows_target, 'native_arch', return_value='x64'):
            self.assertEqual(windows_target.current({'HARNESS_WINDOWS_ARCH': 'arm64'}), windows_target.ARM64)
            prefixed: str = windows_target.arch_variables()[-1]
            self.assertTrue(prefixed.endswith('_WINDOWS_ARCH'))
            self.assertEqual(windows_target.current({prefixed: 'arm64'}), windows_target.ARM64)

    def test_without_a_name_the_native_machine_is_the_target(self) -> None:
        with patch.object(windows_target, 'native_arch', return_value='arm64'), \
             patch.object(windows_target, 'windows_host_arch', return_value='arm64'):
            self.assertEqual(windows_target.current({}), windows_target.ARM64)
            self.assertFalse(windows_target.is_cross(windows_target.ARM64))
            self.assertTrue(windows_target.is_cross(windows_target.X64))

    def test_another_host_builds_x64_unless_told(self) -> None:
        with patch.object(windows_target, 'windows_host_arch', return_value=None):
            self.assertEqual(windows_target.current({}), windows_target.X64)
            self.assertEqual(windows_target.current({'HARNESS_WINDOWS_ARCH': 'arm64'}), windows_target.ARM64)

    def test_an_emulated_python_on_an_arm64_host_is_not_x64(self) -> None:
        # platform.machine() says AMD64 inside an x64 process on arm64 Windows; IsWow64Process2 does not.
        with patch.object(windows_target.sys, 'platform', 'win32'), \
             patch.object(windows_target.host_platform, 'machine', return_value='AMD64'), \
             patch.object(windows_target, 'windows_native_machine', return_value='arm64'):
            self.assertEqual(windows_target.native_arch(), 'arm64')
            self.assertEqual(windows_target.windows_host_arch(), 'arm64')
        with patch.object(windows_target.sys, 'platform', 'darwin'):
            self.assertIsNone(windows_target.windows_host_arch())


if __name__ == '__main__':
    unittest.main()
