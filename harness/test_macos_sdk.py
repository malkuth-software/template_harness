"""The macOS SDK pin of llvm22.cmake (harness/cmake/llvm22-macos-sdk.cmake),
run under cmake -P over made-up SDK folders, and its Python twin
(harness/macos_sdk.py) over the same folders: the newest MacOSX15.x.sdk is
taken, a versioned folder before MacOSX15.sdk, the 26 SDKs never; none
stops with a message naming the folders; HARNESS_MACOS_SDK overrides it."""
from __future__ import annotations
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import harness_testing
import macos_sdk

RULES: Path = harness_testing.HARNESS / 'cmake' / 'llvm22-macos-sdk.cmake'
CMAKE: str | None = shutil.which('cmake')


def run_rules(folders: list[Path], override: str = '') -> subprocess.CompletedProcess[str]:
    with tempfile.TemporaryDirectory() as scratch:
        script: Path = Path(scratch) / 'probe.cmake'
        listed: str = ' '.join(f'"{folder.as_posix()}"' for folder in folders)
        script.write_text(f'include("{RULES.as_posix()}")\n'
                          f'harness_macos_sdk(chosen "{override}" {listed})\n'
                          'message(STATUS "chosen=${chosen}")\n', encoding='utf-8')
        return subprocess.run([CMAKE, '-P', str(script)], capture_output=True, text=True, check=False)


def sdk(folder: Path, name: str) -> Path:
    path: Path = folder / name
    path.mkdir(parents=True, exist_ok=True)
    (path / 'SDKSettings.json').write_text('{}', encoding='utf-8')
    return path


def chosen(result: subprocess.CompletedProcess[str]) -> str:
    for line in (result.stdout + result.stderr).splitlines():
        if 'chosen=' in line:
            return line.split('chosen=', 1)[1].strip()
    return ''


@unittest.skipIf(CMAKE is None, 'cmake is not installed')
class MacOSSdkTests(unittest.TestCase):
    def test_newest_15_is_taken_and_26_never(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            tools: Path = Path(scratch) / 'CommandLineTools' / 'SDKs'
            xcode: Path = Path(scratch) / 'Xcode' / 'SDKs'
            for name in ('MacOSX.sdk', 'MacOSX15.sdk', 'MacOSX15.4.sdk', 'MacOSX26.sdk', 'MacOSX26.5.sdk'):
                sdk(tools, name)
            sdk(xcode, 'MacOSX26.5.sdk')
            result = run_rules([tools, xcode])
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(chosen(result), (tools / 'MacOSX15.4.sdk').as_posix())

    def test_versioned_15_beats_unversioned_and_other_folders_count(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            tools: Path = Path(scratch) / 'tools'
            xcode: Path = Path(scratch) / 'xcode'
            sdk(tools, 'MacOSX15.sdk')
            sdk(xcode, 'MacOSX15.2.sdk')
            result = run_rules([tools, xcode])
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(chosen(result), (xcode / 'MacOSX15.2.sdk').as_posix())

    def test_no_15_sdk_stops_and_names_the_folders(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            tools: Path = Path(scratch) / 'tools'
            sdk(tools, 'MacOSX26.5.sdk')
            sdk(tools, 'MacOSX150.sdk')
            result = run_rules([tools])
            self.assertNotEqual(result.returncode, 0)
            # CMake wraps a message's lines; read it as one line.
            message: str = ''.join(result.stderr.split())
            self.assertIn('foundnoMacOSX15*.sdk', message)
            self.assertIn(''.join(tools.as_posix().split()), message)
            self.assertIn('HARNESS_MACOS_SDK', message)

    def test_override_is_taken_as_it_is(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            tools: Path = Path(scratch) / 'tools'
            sdk(tools, 'MacOSX15.4.sdk')
            other: Path = sdk(Path(scratch) / 'elsewhere', 'MacOSX26.5.sdk')
            result = run_rules([tools], other.as_posix())
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(chosen(result), other.as_posix())

    def test_override_must_be_an_sdk(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            empty: Path = Path(scratch) / 'empty'
            empty.mkdir()
            result = run_rules([], empty.as_posix())
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('isnotamacOSSDKfolder', ''.join(result.stderr.split()))


class PythonTwinTests(unittest.TestCase):
    def test_same_choice_as_the_cmake_rule(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            tools: Path = Path(scratch) / 'tools'
            xcode: Path = Path(scratch) / 'xcode'
            for name in ('MacOSX.sdk', 'MacOSX15.sdk', 'MacOSX15.4.sdk', 'MacOSX26.5.sdk', 'MacOSX150.sdk'):
                sdk(tools, name)
            sdk(xcode, 'MacOSX15.2.sdk')
            self.assertEqual(macos_sdk.choose([tools, xcode], ''), tools / 'MacOSX15.4.sdk')

    def test_none_raises_and_override_wins(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            tools: Path = Path(scratch) / 'tools'
            sdk(tools, 'MacOSX26.5.sdk')
            with self.assertRaises(RuntimeError):
                macos_sdk.choose([tools], '')
            other: Path = sdk(Path(scratch) / 'elsewhere', 'MacOSX26.5.sdk')
            self.assertEqual(macos_sdk.choose([tools], str(other)), other)
            with self.assertRaises(RuntimeError):
                macos_sdk.choose([tools], str(tools))

    def test_version_is_read_from_the_settings(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            folder: Path = sdk(Path(scratch), 'MacOSX15.sdk')
            (folder / 'SDKSettings.json').write_text('{"Version": "15.4"}', encoding='utf-8')
            self.assertEqual(macos_sdk.sdk_version(folder), '15.4')


if __name__ == '__main__':
    unittest.main()
