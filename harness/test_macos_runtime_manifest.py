"""The runtime cache must reject drift or corruption before reuse."""
from __future__ import annotations
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import macos_runtime_manifest as manifest


def symbolic_links_available() -> bool:
    """Whether this process may create a symbolic link: Windows without Developer Mode
    or the privilege refuses (WinError 1314); macOS and Linux allow it."""
    with tempfile.TemporaryDirectory() as directory:
        link: Path = Path(directory) / 'link'
        try:
            link.symlink_to('target')
        except OSError:
            return False
    return True


SYMBOLIC_LINKS: bool = symbolic_links_available()


class RuntimeManifestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.root: Path = Path(self.directory.name)
        self.headers: Path = self.root / 'include/c++/v1'
        self.headers.mkdir(parents=True)
        (self.headers / '__config_site').write_text('configured headers\n', encoding='utf-8')
        (self.root / 'lib').mkdir()
        name: str
        for name in ('libc++', 'libc++abi', 'libunwind'):
            (self.root / 'lib' / (name + '.1.0.dylib')).write_bytes(name.encode('ascii'))
            (self.root / 'lib' / (name + '.a')).write_bytes(b'!<arch>\n' + name.encode('ascii'))
        self.sdk: str = "15.5"
        self.compiler: Path = self.root / 'clang++'
        self.compiler.write_bytes(b'compiler binary')
        pinned = mock.patch('macos_runtime_manifest.macos_sdk.pinned_sdk_version', side_effect=lambda: self.sdk)
        pinned.start()
        self.addCleanup(pinned.stop)

    def tearDown(self) -> None:
        self.directory.cleanup()

    def output(self, command: list[str], text: bool) -> str:
        self.assertTrue(text)
        if command[0] == 'xcrun':
            return self.sdk + '\n'
        return 'clang version 23.1.7\n'

    def record(self) -> None:
        value: dict[str, object] = manifest.description(self.root)
        (self.root / 'runtime-manifest.json').write_text(json.dumps(value), encoding='utf-8')

    def test_payload_and_compiler_drift(self) -> None:
        with mock.patch('macos_runtime_manifest.subprocess.check_output', side_effect=self.output):
            with mock.patch('macos_runtime_manifest.shutil.which', return_value=str(self.compiler)):
                self.record()
                manifest.verify(self.root)
                (self.headers / '__config_site').write_text('changed headers\n', encoding='utf-8')
                with self.assertRaises(RuntimeError):
                    manifest.verify(self.root)
                self.record()
                library: Path = self.root / 'lib/libc++.1.0.dylib'
                library.write_bytes(b'changed library')
                with self.assertRaises(RuntimeError):
                    manifest.verify(self.root)
                self.record()
                archive: Path = self.root / 'lib/libc++abi.a'
                archive.write_bytes(b'!<arch>\nchanged archive')
                with self.assertRaises(RuntimeError):
                    manifest.verify(self.root)
                self.record()
                self.compiler.write_bytes(b'different compiler with same version')
                with self.assertRaises(RuntimeError):
                    manifest.verify(self.root)

    @unittest.skipUnless(SYMBOLIC_LINKS, 'this account may not create symbolic links; the macOS runtime has them')
    def test_sdk_and_symlink_drift(self) -> None:
        alias: Path = self.root / 'lib/libc++.1.dylib'
        alias.symlink_to('libc++.1.0.dylib')
        with mock.patch('macos_runtime_manifest.subprocess.check_output', side_effect=self.output):
            with mock.patch('macos_runtime_manifest.shutil.which', return_value=str(self.compiler)):
                self.record()
                self.sdk = '26.0'
                with self.assertRaises(RuntimeError):
                    manifest.verify(self.root)
                self.sdk = '15.5'
                alias.unlink()
                alias.symlink_to('missing-library.dylib')
                with self.assertRaises(RuntimeError):
                    manifest.verify(self.root)

    def test_missing_configured_headers(self) -> None:
        (self.headers / '__config_site').unlink()
        with self.assertRaises(RuntimeError):
            manifest.payload_hashes(self.root)

    def test_static_archives_are_recorded(self) -> None:
        hashes: dict[str, str] = manifest.payload_hashes(self.root)
        name: str
        for name in manifest.STATIC_ARCHIVES:
            self.assertIn('lib/' + name, hashes)

    def test_missing_static_archive(self) -> None:
        name: str
        for name in manifest.STATIC_ARCHIVES:
            archive: Path = self.root / 'lib' / name
            content: bytes = archive.read_bytes()
            archive.unlink()
            with self.assertRaises(RuntimeError):
                manifest.payload_hashes(self.root)
            archive.write_bytes(content)

    def test_missing_library(self) -> None:
        (self.root / 'lib/libc++.1.0.dylib').unlink()
        with self.assertRaises(RuntimeError):
            manifest.payload_hashes(self.root)


class DeclaredRuntimeTests(unittest.TestCase):
    """A declaration-built runtime (the Linux build host's): static archives, the sanitizer dylibs and
    the STXlib commit in place of an SDK; every part of its payload is recorded and checked."""

    def setUp(self) -> None:
        self.directory: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.root: Path = Path(self.directory.name)
        headers: Path = self.root / 'include/c++/v1'
        headers.mkdir(parents=True)
        (headers / '__config_site').write_text('configured headers\n', encoding='utf-8')
        (self.root / 'lib/darwin').mkdir(parents=True)
        name: str
        for name in manifest.DECLARED_ARCHIVES:
            (self.root / 'lib' / name).write_bytes(b'!<arch>\n' + name.encode('ascii'))
        for name in manifest.DECLARED_SANITIZERS:
            (self.root / 'lib/darwin' / name).write_bytes(name.encode('ascii'))
        (self.root / manifest.DECLARED_STAMP).write_text(json.dumps({'stxlib': 'abc123'}), encoding='utf-8')
        self.compiler: Path = self.root / 'clang++'
        self.compiler.write_bytes(b'compiler binary')

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_p11_declared_payload_parts(self) -> None:
        hashes: dict[str, str] = manifest.payload_hashes(self.root)
        expected: set[str] = {'lib/' + name for name in manifest.DECLARED_ARCHIVES}
        expected |= {'lib/darwin/' + name for name in manifest.DECLARED_SANITIZERS}
        expected.add('include/c++/v1')
        self.assertEqual(set(hashes), expected)

    def test_p11_every_declared_part_is_required(self) -> None:
        parts: list[Path] = [self.root / 'lib' / name for name in manifest.DECLARED_ARCHIVES]
        parts += [self.root / 'lib/darwin' / name for name in manifest.DECLARED_SANITIZERS]
        part: Path
        for part in parts:
            content: bytes = part.read_bytes()
            part.unlink()
            with self.subTest(part=part.name), self.assertRaises(RuntimeError):
                manifest.payload_hashes(self.root)
            part.write_bytes(content)

    def test_p11_declared_sdk_reads_no_apple_sdk(self) -> None:
        with mock.patch('macos_runtime_manifest.macos_sdk.pinned_sdk_version',
                        side_effect=AssertionError('an Apple SDK was read')), \
                mock.patch('macos_runtime_manifest.subprocess.check_output', return_value='clang version 23.1.7\n'), \
                mock.patch('macos_runtime_manifest.shutil.which', return_value=str(self.compiler)):
            value: dict[str, object] = manifest.description(self.root)
            self.assertEqual(value['sdk'], manifest.DECLARED_SDK_PREFIX + 'abc123')
            (self.root / 'runtime-manifest.json').write_text(json.dumps(value), encoding='utf-8')
            manifest.verify(self.root)
            (self.root / 'lib/darwin' / manifest.DECLARED_SANITIZERS[0]).write_bytes(b'changed')
            with self.assertRaises(RuntimeError):
                manifest.verify(self.root)


if __name__ == '__main__':
    unittest.main()
