"""The macOS SDK pin of llvm22.cmake (harness/cmake/llvm22-macos-sdk.cmake),
run under cmake -P over made-up SDK folders, and its Python twin
(harness/macos_sdk.py) over the same folders: the newest MacOSX15.x.sdk is
taken, a versioned folder before MacOSX15.sdk, the 26 SDKs never; none
stops with a message naming the folders; HARNESS_MACOS_SDK overrides it.
harness_macos_sdk_pin, over a configure of a project of no language, drops
the cached paths of another SDK from a build tree and keeps the rest."""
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


def configure_pin(build: Path, new: Path, seeds: dict[str, str]) -> dict[str, str]:
    """Configures a project of no language in `build` (kept between calls, as a
    build tree is) that pins `new` with harness_macos_sdk_pin, the cache seeded
    with `seeds` (NAME:TYPE to value); returns the cache as NAME to value."""
    source: Path = build.parent / 'source'
    source.mkdir(parents=True, exist_ok=True)
    (source / 'CMakeLists.txt').write_text(
        'cmake_minimum_required(VERSION 3.25)\n'
        f'include("{RULES.as_posix()}")\n'
        f'harness_macos_sdk_pin("{new.as_posix()}" "probe")\n'
        'project(probe NONE)\n', encoding='utf-8')
    command: list[str] = [CMAKE, '-S', str(source), '-B', str(build)]
    command += [f'-D{name}={value}' for name, value in seeds.items()]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise AssertionError(result.stdout + result.stderr)
    cache: dict[str, str] = {}
    for line in (build / 'CMakeCache.txt').read_text(encoding='utf-8').splitlines():
        if not line or line.startswith(('#', '//')) or '=' not in line:
            continue
        key, value = line.split('=', 1)
        cache[key.split(':', 1)[0]] = value
    return cache


@unittest.skipIf(CMAKE is None, 'cmake is not installed')
class SdkPinTests(unittest.TestCase):
    """A build tree configured against another SDK drops that SDK's cached
    library and framework paths, so find_library looks them up again."""

    def test_a_changed_sdk_drops_the_old_sdks_paths(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            old: Path = sdk(Path(scratch) / 'sdks', 'MacOSX26.5.sdk')
            new: Path = sdk(Path(scratch) / 'sdks', 'MacOSX15.4.sdk')
            build: Path = Path(scratch) / 'build'
            cache = configure_pin(build, new, {
                'HARNESS_MACOS_SDK_RESOLVED:INTERNAL': old.as_posix(),
                'CMAKE_OSX_SYSROOT:PATH': old.as_posix(),
                'APPKIT_FRAMEWORK:FILEPATH': f'{old.as_posix()}/System/Library/Frameworks/AppKit.framework',
                'LZMA_LIBRARY:FILEPATH': f'{old.as_posix()}/usr/lib/liblzma.tbd',
                'GL_INCLUDE_DIR:PATH': f'{old.as_posix()}/System/Library/Frameworks/OpenGL.framework/Headers',
                'OWN_LIBRARY:FILEPATH': '/opt/own/lib/libown.a',
                'NOTE:STRING': f'{old.as_posix()}/usr/lib',
            })
            self.assertEqual(cache['CMAKE_OSX_SYSROOT'], new.as_posix())
            self.assertEqual(cache['HARNESS_MACOS_SDK_RESOLVED'], new.as_posix())
            for dropped in ('APPKIT_FRAMEWORK', 'LZMA_LIBRARY', 'GL_INCLUDE_DIR'):
                self.assertNotIn(dropped, cache)
            self.assertEqual(cache['OWN_LIBRARY'], '/opt/own/lib/libown.a')
            self.assertEqual(cache['NOTE'], f'{old.as_posix()}/usr/lib')

    def test_the_same_sdk_keeps_its_paths(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            new: Path = sdk(Path(scratch) / 'sdks', 'MacOSX15.4.sdk')
            build: Path = Path(scratch) / 'build'
            appkit: str = f'{new.as_posix()}/System/Library/Frameworks/AppKit.framework'
            cache = configure_pin(build, new, {
                'HARNESS_MACOS_SDK_RESOLVED:INTERNAL': new.as_posix(),
                'APPKIT_FRAMEWORK:FILEPATH': appkit,
            })
            self.assertEqual(cache['APPKIT_FRAMEWORK'], appkit)
            # A second configure of the same tree keeps it too.
            cache = configure_pin(build, new, {})
            self.assertEqual(cache['APPKIT_FRAMEWORK'], appkit)

    def test_a_tree_with_no_record_drops_other_sdks_paths(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            old: Path = sdk(Path(scratch) / 'clt', 'MacOSX.sdk')
            new: Path = sdk(Path(scratch) / 'sdks', 'MacOSX15.4.sdk')
            build: Path = Path(scratch) / 'build'
            kept: str = f'{new.as_posix()}/usr/lib/libz.tbd'
            cache = configure_pin(build, new, {
                'CORETEXT_FRAMEWORK:FILEPATH': f'{old.as_posix()}/System/Library/Frameworks/CoreText.framework',
                'Z_LIBRARY:FILEPATH': kept,
            })
            self.assertNotIn('CORETEXT_FRAMEWORK', cache)
            self.assertEqual(cache['Z_LIBRARY'], kept)
            self.assertEqual(cache['HARNESS_MACOS_SDK_RESOLVED'], new.as_posix())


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
