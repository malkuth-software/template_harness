"""Unit tests for runtime_recipe.py and pinned_runtime.py: the runtimes are named by what goes into them, and
taken from a checksum-pinned release, or built and said so.

Properties (a runtime prefix of stand-in files; the release is a directory the HTTPS path reads as file: URLs):
  R1  the recipe digest moves with the options, the LLVM source, the target and the revision, and with nothing
      else (the build scripts' text is not in it);
  R2  the build scripts configure with exactly the recipe's options;
  R3  the lock without a [runtime."<dir>"] pins nothing: status exits 3 and ci names the recipe key;
  R4  a pin with a placeholder, a malformed checksum or another recipe is refused, naming what to do;
  R5  pack writes a reproducible asset and SHA256SUMS and the lock table; install fetches it once, checks
      both checksums and the payload, writes runtime-release.json, and the manifest check accepts it;
  R6  a wrong asset, a SHA256SUMS that disagrees, a payload unlike its manifest, an entry outside the
      directory and a C library older than the pin's each exit 1 and install nothing;
  R7  ci names the asset's sha256 when pinned, else the recipe (and the C library version on Linux);
      bootstrap.yml's runtime_key.sh uses it for a harness that has it, and the old key for one that does not.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import lzma
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tarfile
import tempfile
import textwrap
import unittest
from unittest import mock

import linux_runtime_manifest
import pinned_runtime
import runtime_recipe

LINUX: str = 'llvm-23.1.7-linux-x86_64-glibc'


def make_runtime(root: Path, directory: str = LINUX) -> Path:
    """A Linux runtime prefix of stand-in files with its manifest's payload hashes."""
    prefix: Path = root / directory
    (prefix / 'lib').mkdir(parents=True)
    name: str
    for name in linux_runtime_manifest.STATIC_ARCHIVES:
        (prefix / 'lib' / name).write_bytes(name.encode('utf-8') * 7)
    headers: Path = prefix / 'include/c++/v1'
    headers.mkdir(parents=True)
    (headers / '__config_site').write_text('#define _LIBCPP_ABI_VERSION 1\n', encoding='utf-8')
    (headers / 'vector').write_text('// vector\n', encoding='utf-8')
    manifest: dict[str, object] = {'llvm_version': '23.1.7', 'source_sha256': runtime_recipe.SOURCE_SHA256,
                                   'architecture': 'x86_64', 'c_library': 'glibc', 'position_independent': True,
                                   'hermetic': True, 'payload_sha256': linux_runtime_manifest.payload_hashes(prefix),
                                   'compiler': 'clang version 23.1.7 (the publisher\'s)'}
    (prefix / 'runtime-manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    return prefix


class Release:
    """A scratch tree: a release directory, a lock, a cache, a workspace."""

    def __init__(self, root: Path) -> None:
        self.root: Path = root
        self.assets: Path = root / 'release'
        self.cache: Path = root / 'cache'
        self.lock: Path = root / 'toolchain.lock'
        self.lock.write_text('schema = 1\n', encoding='utf-8')
        self.prefix: Path = root / 'workspace' / '.build' / 'toolchain' / LINUX

    def run(self, *arguments: str) -> tuple[int, str, str]:
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status: int = pinned_runtime.main([*arguments, '--lock', str(self.lock), '--cache', str(self.cache),
                                               '--gh', str(self.root / 'no-gh'),
                                               '--url', self.assets.as_uri() + '/{name}'])
        return status, out.getvalue().strip(), ' '.join(err.getvalue().split())

    def publish(self) -> str:
        """Packs a stand-in runtime into the release and pins it; returns the lock table."""
        built: Path = make_runtime(self.root / 'built')
        table: str = pinned_runtime.pack(built, self.assets, 'malkuth-software/toolchain-cache', 'llvm-runtimes-t1')
        self.lock.write_text('schema = 1\n\n' + table, encoding='utf-8')
        return table


def with_release(method):
    def run(self: unittest.TestCase) -> None:
        with tempfile.TemporaryDirectory() as scratch, \
                mock.patch.object(runtime_recipe, 'c_library_version', return_value='2.39'), \
                mock.patch.object(linux_runtime_manifest, 'c_library', return_value='glibc'):
            method(self, Release(Path(scratch).resolve()))
    run.__name__ = method.__name__
    return run


class RecipeTests(unittest.TestCase):
    def test_r1_the_digest_moves_only_with_what_goes_in(self) -> None:
        base: str = runtime_recipe.digest(LINUX)
        self.assertRegex(base, r'^[0-9a-f]{16}$')
        self.assertEqual(base, runtime_recipe.digest(LINUX), 'stable')
        self.assertNotEqual(base, runtime_recipe.digest('llvm-23.1.7-linux-aarch64-glibc'))
        self.assertNotEqual(base, runtime_recipe.digest('llvm-23.1.7-linux-x86_64-musl'))
        self.assertNotEqual(runtime_recipe.digest(runtime_recipe.MACOS_DIRECTORY), base)
        with mock.patch.object(runtime_recipe, 'RECIPE_REVISION', runtime_recipe.RECIPE_REVISION + 1):
            self.assertNotEqual(base, runtime_recipe.digest(LINUX))
        with mock.patch.object(runtime_recipe, 'SOURCE_SHA256', '0' * 64):
            self.assertNotEqual(base, runtime_recipe.digest(LINUX))
        with mock.patch.object(runtime_recipe, 'COMMON_OPTIONS', runtime_recipe.COMMON_OPTIONS + ('-DX=ON',)):
            self.assertNotEqual(base, runtime_recipe.digest(LINUX))
        macos: str = runtime_recipe.digest(runtime_recipe.MACOS_DIRECTORY)
        with mock.patch.object(runtime_recipe, 'MACOS_DEPLOYMENT_TARGET', '15.0'):
            self.assertNotEqual(macos, runtime_recipe.digest(runtime_recipe.MACOS_DIRECTORY))
        with self.assertRaises(ValueError):
            runtime_recipe.recipe('llvm-21.0.0-linux-x86_64-glibc')

    def test_r1_a_sanitized_variant_is_its_own_recipe(self) -> None:
        # Every plain runtime keeps the recipe (and digest) it had before variants, and every variant
        # differs from its plain runtime only by the sanitizer and its options.
        plain: str
        for plain in (LINUX, 'llvm-23.1.7-linux-aarch64-musl', runtime_recipe.MACOS_DIRECTORY):
            plain_recipe: dict[str, object] = runtime_recipe.recipe(plain)
            self.assertNotIn('sanitizer', plain_recipe)
            self.assertEqual(runtime_recipe.split_sanitizer(plain), (plain, None))
            sanitizer: str
            for sanitizer in runtime_recipe.SANITIZERS:
                variant: str = runtime_recipe.sanitized_directory(plain, sanitizer)
                self.assertEqual(runtime_recipe.split_sanitizer(variant), (plain, sanitizer))
                self.assertEqual(runtime_recipe.is_macos_directory(variant),
                                 plain == runtime_recipe.MACOS_DIRECTORY)
                variant_recipe: dict[str, object] = runtime_recipe.recipe(variant)
                self.assertEqual(variant_recipe['sanitizer'], sanitizer)
                # The macOS variant is declaration-built like its plain runtime (which names no
                # options: STXlib's script holds them) and adds the harness's own libc++ build.
                if plain == runtime_recipe.MACOS_DIRECTORY:
                    self.assertEqual(variant_recipe['builder'], plain_recipe['builder'])
                    self.assertEqual(variant_recipe['stxlib'], plain_recipe['stxlib'])
                    self.assertNotIn('options', plain_recipe)
                    base_options: list[str] = list(runtime_recipe.DECLARED_VARIANT_OPTIONS)
                else:
                    base_options = list(plain_recipe['options'])  # type: ignore[arg-type]
                self.assertEqual(variant_recipe['options'], base_options + runtime_recipe.sanitizer_options(sanitizer))
                self.assertNotEqual(runtime_recipe.digest(variant), runtime_recipe.digest(plain))
        self.assertIn('-DLLVM_USE_SANITIZER=Thread', runtime_recipe.sanitizer_options('thread'))
        with self.assertRaises(ValueError):
            runtime_recipe.sanitizer_options('memory')

    def test_r1_the_compiler_release_is_read_from_any_vendor(self) -> None:
        self.assertEqual(runtime_recipe.compiler_release('Homebrew clang version 23.1.7\nTarget: arm64'), '23.1.7')
        self.assertEqual(runtime_recipe.compiler_release('Ubuntu clang version 23.1.7 (++20261201)'), '23.1.7')
        self.assertIsNone(runtime_recipe.compiler_release('gcc (GCC) 14.2.0'))
        self.assertLess(runtime_recipe.version_tuple('2.35'), runtime_recipe.version_tuple('2.39'))
        self.assertLess(runtime_recipe.version_tuple('2.9'), runtime_recipe.version_tuple('2.39'))

    def test_r2_the_build_scripts_configure_with_the_recipe(self) -> None:
        import build_linux_runtimes
        arguments: list[str] = build_linux_runtimes.configure_arguments(Path('/s'), Path('/b'), Path('/p'), 'musl')
        self.assertEqual(arguments[6:], runtime_recipe.linux_options('musl'))
        self.assertEqual(arguments[:6], ['cmake', '-S', '/s/runtimes', '-B', '/b', '-DCMAKE_INSTALL_PREFIX=/p'])
        sanitized: list[str] = build_linux_runtimes.configure_arguments(Path('/s'), Path('/b'), Path('/p'), 'glibc',
                                                                        'thread')
        self.assertEqual(sanitized[6:], runtime_recipe.linux_options('glibc', 'thread'))
        text: str = (Path(runtime_recipe.__file__).parent / 'build_macos_runtimes.py').read_text(encoding='utf-8')
        self.assertIn('runtime_recipe.macos_options()', text)
        self.assertNotIn("add_argument('--sanitizer'", text, 'the macOS sanitized variant is declaration-built')
        self.assertNotIn("'-DLIBCXX", text, 'the macOS options live in runtime_recipe.py only')


class LockTests(unittest.TestCase):
    @with_release
    def test_r3_an_unpinned_runtime(self, release: Release) -> None:
        status, _, error = release.run('status', '--directory', LINUX)
        self.assertEqual(status, pinned_runtime.UNPINNED)
        self.assertIn('pins no runtime', error)
        status, output, _ = release.run('ci', '--directory', LINUX, '--workspace-prefix', 'ws')
        self.assertEqual(status, 0)
        recipe: str = runtime_recipe.digest(LINUX)
        self.assertEqual(output.splitlines(), ['pinned=false', 'directory=' + LINUX, 'recipe=' + recipe,
                                               f'key=llvm-runtime-{LINUX}-r{recipe}-glibc2.39',
                                               'path=ws/.build/toolchain/' + LINUX])

    @with_release
    def test_r4_malformed_and_stale_pins(self, release: Release) -> None:
        recipe: str = runtime_recipe.digest(LINUX)

        def pin(sha256: str, recipe_value: str, tag: str = 't1') -> str:
            return textwrap.dedent(f'''\
                [runtime."{LINUX}"]
                repository = "malkuth-software/toolchain-cache"
                tag = "{tag}"
                asset = "{LINUX}.tar.xz"
                sha256 = "{sha256}"
                recipe = "{recipe_value}"
                c_library_version = "2.39"
                ''')
        release.lock.write_text(pin('PLACEHOLDER', recipe), encoding='utf-8')
        self.assertIn('placeholder', release.run('status', '--directory', LINUX)[2])
        release.lock.write_text(pin('abc', recipe), encoding='utf-8')
        self.assertIn('sha256 must be 64', release.run('status', '--directory', LINUX)[2])
        release.lock.write_text(pin('0' * 64, '0123456789abcdef'), encoding='utf-8')
        status, _, error = release.run('status', '--directory', LINUX)
        self.assertEqual(status, 1)
        self.assertIn('build and publish the runtime again', error)
        release.lock.write_text(pin('0' * 64, recipe).replace('c_library_version = "2.39"\n', ''), encoding='utf-8')
        self.assertIn('needs c_library_version', release.run('status', '--directory', LINUX)[2])

    def test_r4_the_shipped_lock_pins_every_runtime_ci_uses(self) -> None:
        # llvm-runtimes-23.1.7-rt1 holds both glibc runtimes (Ubuntu 24.04). Its macOS 14 runtime was built
        # on a Mac, under the Mac-host recipe, and is no longer pinned (coordinator ruling, 2026-12-23):
        # the declaration-built one is pinned once runtime-release.yml publishes it (load_pin refuses a
        # pin of another recipe).
        macos: pinned_runtime.RuntimePin | None = pinned_runtime.load_pin(pinned_runtime.LOCK,
                                                                          runtime_recipe.MACOS_DIRECTORY)
        if macos is not None:
            self.assertEqual(macos.recipe, runtime_recipe.digest(runtime_recipe.MACOS_DIRECTORY))
        directory: str
        for directory in (LINUX, 'llvm-23.1.7-linux-aarch64-glibc'):
            pin: pinned_runtime.RuntimePin | None = pinned_runtime.load_pin(pinned_runtime.LOCK, directory)
            self.assertIsNotNone(pin, directory)
            assert pin is not None
            self.assertEqual((pin.repository, pin.tag), ('malkuth-software/toolchain-cache',
                                                         'llvm-runtimes-23.1.7-rt1'), directory)
            self.assertEqual(pin.recipe, runtime_recipe.digest(directory), directory)
            self.assertEqual(pin.c_library_version, '' if directory == runtime_recipe.MACOS_DIRECTORY else '2.39')


class InstallTests(unittest.TestCase):
    @with_release
    def test_r5_pack_then_install(self, release: Release) -> None:
        table: str = release.publish()
        asset: Path = release.assets / (LINUX + '.tar.xz')
        sha256: str = hashlib.sha256(asset.read_bytes()).hexdigest()
        self.assertIn(f'sha256 = "{sha256}"', table)
        self.assertIn(f'recipe = "{runtime_recipe.digest(LINUX)}"', table)
        self.assertIn('c_library_version = "2.39"', table)
        self.assertEqual((release.assets / 'SHA256SUMS').read_text(encoding='utf-8'), f'{sha256}  {LINUX}.tar.xz\n')
        again: Path = release.root / 'again'
        pinned_runtime.pack(release.root / 'built' / LINUX, again, 'malkuth-software/toolchain-cache', 't1')
        self.assertEqual((again / asset.name).read_bytes(), asset.read_bytes(), 'reproducible')
        status, output, error = release.run('install', '--directory', LINUX, '--prefix', str(release.prefix))
        self.assertEqual(status, 0, error)
        self.assertEqual(Path(output), release.prefix)
        record: dict[str, str] = json.loads((release.prefix / 'runtime-release.json').read_text(encoding='utf-8'))
        self.assertEqual(record['sha256'], sha256)
        self.assertTrue((release.cache / 'runtime' / sha256 / asset.name).is_file())
        with mock.patch.object(linux_runtime_manifest, 'clang_release', return_value='23.1.7'), \
                mock.patch.object(linux_runtime_manifest.platform, 'machine', return_value='x86_64'):
            linux_runtime_manifest.verify(release.prefix)
        with mock.patch.object(linux_runtime_manifest, 'clang_release', return_value='22.1.9'), \
                mock.patch.object(linux_runtime_manifest.platform, 'machine', return_value='x86_64'), \
                self.assertRaises(RuntimeError):
            linux_runtime_manifest.verify(release.prefix)
        asset.unlink()
        status, _, error = release.run('install', '--directory', LINUX, '--prefix', str(release.prefix))
        self.assertEqual(status, 0, 'the cached asset is used: ' + error)
        status, output, _ = release.run('ci', '--directory', LINUX)
        self.assertIn(f'key=llvm-runtime-{LINUX}-{sha256[:16]}', output.splitlines())
        self.assertIn('pinned=true', output.splitlines())

    @with_release
    def test_r6_refusals_install_nothing(self, release: Release) -> None:
        release.publish()
        asset: Path = release.assets / (LINUX + '.tar.xz')
        good: bytes = asset.read_bytes()
        asset.write_bytes(good + b'\0')
        status, _, error = release.run('install', '--directory', LINUX, '--prefix', str(release.prefix))
        self.assertEqual(status, 1)
        self.assertIn('not the pinned', error)
        asset.write_bytes(good)
        sums: Path = release.assets / 'SHA256SUMS'
        sums.write_text('0' * 64 + '  ' + asset.name + '\n', encoding='utf-8')
        self.assertIn('disagree', release.run('install', '--directory', LINUX, '--prefix', str(release.prefix))[2])
        self.assertFalse(release.prefix.exists())
        with mock.patch.object(runtime_recipe, 'c_library_version', return_value='2.35'):
            status, _, error = release.run('install', '--directory', LINUX, '--prefix', str(release.prefix))
        self.assertEqual(status, 1)
        self.assertIn('was built on glibc 2.39', error)

    @with_release
    def test_r6_a_payload_unlike_its_manifest_or_outside_its_directory(self, release: Release) -> None:
        built: Path = make_runtime(release.root / 'built')
        (built / 'lib' / 'libc++.a').write_bytes(b'changed after the manifest')
        with self.assertRaises(pinned_runtime.PinError):
            pinned_runtime.pack(built, release.assets, 'r', 't')
        for name, data in (('elsewhere/x', b'x'), (LINUX + '/runtime-manifest.json', b'{}')):
            buffer = io.BytesIO()
            with tarfile.open(fileobj=buffer, mode='w') as archive:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
            release.assets.mkdir(exist_ok=True)
            payload: bytes = lzma.compress(buffer.getvalue())
            (release.assets / (LINUX + '.tar.xz')).write_bytes(payload)
            sha256: str = hashlib.sha256(payload).hexdigest()
            (release.assets / 'SHA256SUMS').write_text(f'{sha256}  {LINUX}.tar.xz\n', encoding='utf-8')
            release.lock.write_text(textwrap.dedent(f'''\
                [runtime."{LINUX}"]
                repository = "r"
                tag = "t{len(name)}"
                asset = "{LINUX}.tar.xz"
                sha256 = "{sha256}"
                recipe = "{runtime_recipe.digest(LINUX)}"
                c_library_version = "2.39"
                '''), encoding='utf-8')
            status, _, error = release.run('install', '--directory', LINUX, '--prefix', str(release.prefix))
            self.assertEqual(status, 1)
            self.assertIn('outside' if name.startswith('elsewhere') else 'Static LLVM runtime archive is missing',
                          error)
            self.assertFalse(release.prefix.exists())



@unittest.skipUnless((Path(__file__).resolve().parents[1] / '.github' / 'scripts' / 'runtime_key.sh').is_file(),
                     'template_harness\'s CI script (a copy of the harness, such as the devkit\'s, has none)')
class RuntimeKeyScriptTests(unittest.TestCase):
    SCRIPT: Path = Path(__file__).resolve().parents[1] / '.github' / 'scripts' / 'runtime_key.sh'

    def run_script(self, scripts: Path) -> dict[str, str]:
        completed = subprocess.run(['sh', str(self.SCRIPT), str(scripts), 'ws'], capture_output=True, text=True,
                                   check=True, env={**os.environ, 'RUNNER_ARCH': 'X64', 'ImageOS': 'ubuntu24',
                                                    'ImageVersion': '1', 'GITHUB_RUN_ID': '7'})
        result: dict[str, str] = dict(line.split('=', 1) for line in completed.stdout.splitlines())
        return result

    def test_r7_a_harness_with_pinned_runtime_names_the_recipe(self) -> None:
        values: dict[str, str] = self.run_script(Path(__file__).resolve().parent)
        directory: str = runtime_recipe.host_directory()
        self.assertEqual(values['path'], 'ws/.build/toolchain/' + directory)
        pin: pinned_runtime.RuntimePin | None = pinned_runtime.load_pin(pinned_runtime.LOCK, directory)
        if pin is not None:
            # A pinned runtime (macOS since rt1) is keyed by its release asset.
            self.assertEqual(values['pinned'], 'true')
            self.assertEqual(values['key'], 'llvm-runtime-' + directory + '-' + pin.sha256[:16])
        elif directory == runtime_recipe.MACOS_DIRECTORY:
            # An unpinned macOS runtime on a Mac is the Mac-host proofs', under its own recipe digest.
            self.assertEqual(values['pinned'], 'false')
            self.assertTrue(values['key'].startswith('llvm-runtime-' + directory + '-mac-host-r'
                                                     + runtime_recipe.digest(runtime_recipe.MAC_HOST_RECIPE)))
        else:
            self.assertEqual(values['pinned'], 'false')
            self.assertTrue(values['key'].startswith('llvm-runtime-' + directory + '-r'
                                                     + runtime_recipe.digest(directory)))

    @unittest.skipUnless(platform.system() == 'Darwin', 'the old macOS key')
    def test_r7_an_older_pinned_harness_keeps_its_key(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            old: Path = Path(scratch)
            name: str
            for name in ('build_macos_runtimes.py', 'macos_runtime_manifest.py'):
                shutil.copyfile(Path(__file__).resolve().parent / name, old / name)
            values: dict[str, str] = self.run_script(old)
            digest: str = hashlib.sha256((old / 'build_macos_runtimes.py').read_bytes()
                                         + (old / 'macos_runtime_manifest.py').read_bytes()).hexdigest()[:16]
        self.assertEqual(values['key'], 'bootstrap-macos-runtime-v2-' + digest)
        self.assertEqual(values['path'], 'ws/.build/toolchain/llvm-23.1.7-macos14')


if __name__ == '__main__':
    unittest.main()
