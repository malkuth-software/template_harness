"""Unit tests for linux_llvm.py: every Linux build compiles with the exact LLVM release archive the lock pins.

Properties (archives come from file:// addresses; nothing touches the network):
  L1  the shipped lock pins both Linux machines to LLVM's own 23.1.7 release assets, the same release
      macos_runtime_manifest.VERSION and compiler_identity.VERSION name;
  L2  a table that is missing, holds a placeholder, a malformed checksum or a url that does not end in
      its .tar.zst asset is refused, naming it;
  L3  a download whose size or digest differs from the pin is refused and leaves nothing behind;
  L4  a complete earlier unpacking (stamp of the same sha256 and recipe whose tree digest matches the
      tree, bin/clang present; as actions/cache restores it) is reused without a download; a stamp of
      another sha256 or recipe, or a tree changed in any kept file or link, is not;
  L5  install names the prefix /usr/lib/llvm-<major> and every program <program>-<major> in
      /usr/local/bin, so apt.llvm.org's paths and program names keep working;
  L6  no project file's [linux_packages.*] table names an LLVM package: a distribution's LLVM
      would come before or beside the pinned one;
  L7  every file the CMake packages export that was not kept becomes an empty, non-executable
      placeholder, and install links no placeholder;
  L8  every LLVM program the harness names (/usr/lib/llvm-23/bin/<program>, <program>-23) is
      among the programs kept, so trimming the archive removes nothing a build runs;
  L9  the bindings commit is 40 lower-case hexadecimal digits, and a malformed one is refused;
  L10 the cache key and the prefix name the machine, the archive's sha256 and the trim recipe, and
      cache-key prints them without fetching;
  L11 every workflow job of this checkout that installs the pinned LLVM (install_linux_ci_packages.sh
      or linux_llvm.py install) restores the linux-llvm cache before it and saves it after, so no job
      downloads on a hit.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import re
from pathlib import Path
import sys
import tempfile
import tomllib
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import compiler_identity  # noqa: E402
import linux_llvm  # noqa: E402
import macos_runtime_manifest  # noqa: E402

DIGEST: str = 'ab' * 32


def lock_text(arch: str = 'x64', **fields: object) -> str:
    values: dict[str, object] = {'release': '23.1.7', 'asset': 'LLVM-23.1.7-Linux-X64.tar.zst',
                                 'url': 'https://example.invalid/d/LLVM-23.1.7-Linux-X64.tar.zst',
                                 'sha256': DIGEST, 'bytes': 10}
    values.update(fields)
    lines: list[str] = ['schema = 1', '', '[linux_llvm."' + arch + '"]']
    name: str
    value: object
    for name, value in values.items():
        lines.append(name + ' = ' + (str(value) if isinstance(value, int) else '"' + str(value) + '"'))
    return '\n'.join(lines) + '\n'


class ShippedLockTests(unittest.TestCase):
    def test_l1_both_machines_are_pinned_to_the_release_assets(self) -> None:
        for arch, name in (('x64', 'X64'), ('arm64', 'ARM64')):
            pin: linux_llvm.Pin = linux_llvm.load_pin(linux_llvm.LOCK, arch)
            self.assertEqual(pin.release, macos_runtime_manifest.VERSION)
            self.assertEqual(pin.release, compiler_identity.VERSION)
            self.assertEqual(pin.asset, 'LLVM-' + pin.release + '-Linux-' + name + '.tar.zst')
            self.assertEqual(pin.url, 'https://github.com/llvm/llvm-project/releases/download/llvmorg-'
                             + pin.release + '/' + pin.asset)
            self.assertGreater(pin.bytes, 0)


class PinTests(unittest.TestCase):
    def refused(self, text: str, arch: str = 'x64') -> str:
        with tempfile.TemporaryDirectory() as directory:
            lock: Path = Path(directory) / 'toolchain.lock'
            lock.write_text(text, encoding='utf-8')
            with self.assertRaises(linux_llvm.PinError) as caught:
                linux_llvm.load_pin(lock, arch)
            return str(caught.exception)

    def test_l2_a_bad_table_is_refused_naming_it(self) -> None:
        self.assertIn('no [linux_llvm."arm64"]', self.refused(lock_text(), 'arm64'))
        self.assertIn('placeholder', self.refused(lock_text(sha256='PLACEHOLDER')))
        self.assertIn('64 lower-case', self.refused(lock_text(sha256='AB' * 32)))
        self.assertIn('bytes must be an integer', self.refused(lock_text(bytes='10')))
        self.assertIn('url must end', self.refused(lock_text(url='https://example.invalid/d/other.tar.zst')))
        self.assertIn('url must end', self.refused(lock_text(asset='a.tar.xz', url='https://example.invalid/a.tar.xz')))


class DownloadTests(unittest.TestCase):
    def test_l3_a_wrong_size_or_digest_is_refused_and_removed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root: Path = Path(directory)
            source: Path = root / 'LLVM-23.1.7-Linux-X64.tar.zst'
            source.write_bytes(b'0123456789')
            right: str = hashlib.sha256(b'0123456789').hexdigest()
            for size, digest in ((10, DIGEST), (11, right)):
                pin: linux_llvm.Pin = linux_llvm.Pin('x64', '23.1.7', source.name, source.as_uri(), digest, size)
                with self.assertRaises(linux_llvm.PinError):
                    linux_llvm.download(pin, root / 'download')
                self.assertFalse((root / 'download' / source.name).exists())
            pin = linux_llvm.Pin('x64', '23.1.7', source.name, source.as_uri(), right, 10)
            self.assertEqual(linux_llvm.download(pin, root / 'download').read_bytes(), b'0123456789')


class ReuseTests(unittest.TestCase):
    def test_l4_a_complete_unpacking_is_reused_and_another_is_not(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root: Path = Path(directory)
            pin: linux_llvm.Pin = linux_llvm.Pin('x64', '23.1.7', 'LLVM-23.1.7-Linux-X64.tar.zst',
                                                 (root / 'missing.tar.zst').as_uri(), DIGEST, 10)
            prefix: Path = linux_llvm.prefix_of(pin, root)
            (prefix / 'bin').mkdir(parents=True)
            (prefix / 'bin' / 'clang').write_text('compiler')
            (prefix / 'bin' / 'clang++').symlink_to('clang')
            (prefix / 'lib' / 'python3' / 'dist-packages' / 'clang').mkdir(parents=True)

            def stamp(**fields: object) -> None:
                record: dict[str, object] = {'sha256': DIGEST, 'recipe': linux_llvm.RECIPE,
                                             'tree': linux_llvm.tree_digest(prefix)}
                record.update(fields)
                (prefix / linux_llvm.STAMP).write_text(json.dumps(record), encoding='utf-8')
            stamp()
            self.assertEqual(linux_llvm.ensure(pin, root, None), prefix)
            (prefix / 'lib' / 'python3' / 'dist-packages' / 'clang' / 'cindex.py').write_text('bindings')
            self.assertEqual(linux_llvm.ensure(pin, root, None), prefix)
            for fields in ({'sha256': 'cd' * 32}, {'recipe': 'ef' * 32}):
                stamp(**fields)
                self.assertFalse(linux_llvm.stamped(prefix, pin))
            stamp()
            (prefix / 'bin' / 'clang').write_text('Compiler')
            self.assertFalse(linux_llvm.stamped(prefix, pin))
            stamp()
            (prefix / 'bin' / 'clang++').unlink()
            (prefix / 'bin' / 'clang++').symlink_to('clang-23')
            self.assertFalse(linux_llvm.stamped(prefix, pin))
            with self.assertRaises(linux_llvm.PinError):
                linux_llvm.ensure(pin, root, None)


class InstallTests(unittest.TestCase):
    def test_l5_the_series_paths_and_suffixed_programs_name_the_prefix(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            prefix: Path = Path(directory) / 'llvm'
            (prefix / 'bin').mkdir(parents=True)
            for name in ('clang', 'clang++', 'ld.lld'):
                (prefix / 'bin' / name).write_text('')
                (prefix / 'bin' / name).chmod(0o755)
            (prefix / 'bin' / 'notes.txt').write_text('')
            commands: list[list[str]] = linux_llvm.link_commands(prefix, '23.1.7')
            self.assertEqual(commands[0], ['ln', '-sfn', str(prefix), '/usr/lib/llvm-23'])
            links: set[str] = {command[-1] for command in commands[2:]}
            self.assertEqual(links, {'/usr/local/bin/clang-23', '/usr/local/bin/clang++-23', '/usr/local/bin/ld.lld-23'})
            self.assertIn(['ln', '-sfn', '/usr/lib/llvm-23/bin/clang++', '/usr/local/bin/clang++-23'], commands)
            self.assertNotIn(['ldconfig'], commands)

    def test_l5_shared_runtimes_reach_the_loader(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            prefix: Path = Path(directory) / 'llvm'
            (prefix / 'bin').mkdir(parents=True)
            runtime: Path = prefix / 'lib' / 'x86_64-unknown-linux-gnu'
            runtime.mkdir(parents=True)
            (runtime / 'libc++.so.1').write_text('')
            (prefix / 'lib' / 'aarch64-unknown-linux-gnu').mkdir()
            commands: list[list[str]] = linux_llvm.link_commands(prefix, '23.1.7')
            registration: list[str] = commands[-2]
            self.assertEqual(registration[-1], '/usr/lib/llvm-23/lib/x86_64-unknown-linux-gnu')
            self.assertIn('/etc/ld.so.conf.d/llvm-23.conf', registration[2])
            self.assertEqual(commands[-1], ['ldconfig'])


class PackageTableTests(unittest.TestCase):
    def test_l6_no_package_table_names_an_llvm_package(self) -> None:
        llvm: re.Pattern[str] = re.compile(r'^(clang|lld|llvm|libclang|libllvm|libc\+\+|libunwind|python3-clang)'
                                           r'[a-z+-]*-?[0-9]+(-dev)?$')
        root: Path = linux_llvm.HARNESS.parent
        files: list[Path] = sorted(root.glob('projects/*.toml')) + sorted(root.glob('**/harness.toml'))
        self.assertTrue(files)
        for path in files:
            text: str = path.read_text(encoding='utf-8')
            if '{{' in text:
                text = text.replace('{{', '').replace('}}', '')
            tables: object = tomllib.loads(text).get('linux_packages', {})
            for name, table in (tables.items() if isinstance(tables, dict) else ()):
                for package in table.get('packages', []):
                    self.assertIsNone(llvm.match(package), f'{path}: [linux_packages.{name}] names {package}')


class PlaceholderTests(unittest.TestCase):
    def test_l7_left_out_exports_become_inert_placeholders(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            prefix: Path = Path(directory) / 'llvm'
            (prefix / 'lib' / 'cmake' / 'llvm').mkdir(parents=True)
            (prefix / 'bin').mkdir()
            (prefix / 'bin' / 'clang').write_text('')
            (prefix / 'bin' / 'clang').chmod(0o755)
            (prefix / 'lib' / 'cmake' / 'llvm' / 'LLVMExports-release.cmake').write_text(
                'list(APPEND _cmake_import_check_files_for_clang "${_IMPORT_PREFIX}/bin/clang" )\n'
                'list(APPEND _cmake_import_check_files_for_mlir-opt "${_IMPORT_PREFIX}/bin/mlir-opt" )\n'
                'list(APPEND _cmake_import_check_files_for_MLIRIR "${_IMPORT_PREFIX}/lib/libMLIRIR.a" )\n',
                encoding='utf-8')
            self.assertEqual(linux_llvm.placeholders(prefix), ['bin/mlir-opt', 'lib/libMLIRIR.a'])
            self.assertEqual((prefix / 'bin' / 'mlir-opt').stat().st_size, 0)
            self.assertFalse((prefix / 'bin' / 'mlir-opt').stat().st_mode & 0o111)
            links: set[str] = {command[-1] for command in linux_llvm.link_commands(prefix, '23.1.7')[2:]}
            self.assertEqual(links, {'/usr/local/bin/clang-23'})


class ProgramTests(unittest.TestCase):
    def test_l8_every_named_program_is_kept(self) -> None:
        named: re.Pattern[str] = re.compile(r'llvm-23/bin/([\w.+-]+)|(?<![\w/.-])((?:clang|llvm|lld|ld|wasm)[\w.+]*'
                                            r'(?:-[a-z][\w.+]*)*)-23(?![\w.])')
        not_programs: set[str] = {'llvm', 'clang-tools', 'llvm-toolchain-noble', 'clang', 'lld'}
        root: Path = linux_llvm.HARNESS.parent
        files: list[Path] = [path for pattern in ('harness/*.py', 'harness/*.sh', 'harness/cmake/*.cmake',
                                                  '.github/workflows/*.yml', 'projects/*.toml')
                             for path in sorted(root.glob(pattern)) if not path.name.startswith('test_')]
        self.assertTrue(files)
        kept: set[str] = set(linux_llvm.PROGRAMS)
        for path in files:
            for match in named.finditer(path.read_text(encoding='utf-8')):
                program: str = match.group(1) or match.group(2)
                if program not in not_programs:
                    self.assertIn(program.rstrip('.'), kept, f'{path} runs {program}, which linux_llvm.py drops')


class BindingsTests(unittest.TestCase):
    def test_l9_the_bindings_commit_is_pinned_and_checked(self) -> None:
        commit: str = linux_llvm.load_bindings_commit(linux_llvm.LOCK)
        self.assertRegex(commit, '^[0-9a-f]{40}$')
        with tempfile.TemporaryDirectory() as directory:
            lock: Path = Path(directory) / 'toolchain.lock'
            lock.write_text('[linux_llvm.bindings]\ncommit = "6532c215"\n', encoding='utf-8')
            with self.assertRaises(linux_llvm.PinError):
                linux_llvm.load_bindings_commit(lock)


class CacheKeyTests(unittest.TestCase):
    def test_l10_the_key_and_prefix_name_machine_digest_and_recipe(self) -> None:
        pin: linux_llvm.Pin = linux_llvm.Pin('arm64', '23.1.7', 'LLVM-23.1.7-Linux-ARM64.tar.zst',
                                             'https://example.invalid/LLVM-23.1.7-Linux-ARM64.tar.zst', DIGEST, 10)
        suffix: str = DIGEST[:16] + '-' + linux_llvm.RECIPE[:12]
        self.assertEqual(linux_llvm.cache_key(pin), 'linux-llvm-v1-arm64-' + suffix)
        self.assertEqual(linux_llvm.prefix_of(pin, Path('/c')).name, 'llvm-23.1.7-linux-arm64-' + suffix)
        with tempfile.TemporaryDirectory() as directory:
            lock: Path = Path(directory) / 'toolchain.lock'
            lock.write_text(lock_text('arm64'), encoding='utf-8')
            output: io.StringIO = io.StringIO()
            with contextlib.redirect_stdout(output):
                status: int = linux_llvm.main(['cache-key', '--lock', str(lock), '--arch', 'arm64', '--cache', directory])
            self.assertEqual(status, 0)
            lines: list[str] = output.getvalue().splitlines()
            self.assertEqual(lines[0], 'key=linux-llvm-v1-arm64-' + suffix)
            self.assertEqual(lines[1], 'path=' + str(Path(directory).resolve() / ('llvm-23.1.7-linux-arm64-' + suffix)))
            self.assertEqual(sorted(path.name for path in Path(directory).iterdir()), ['toolchain.lock'])


class WorkflowCacheTests(unittest.TestCase):
    def test_l11_every_installing_job_restores_the_cache_first(self) -> None:
        root: Path = linux_llvm.HARNESS.parent
        # The harness's own workflows, or (a copy inside a product, as in the devkit) the product's.
        workflows: list[Path] = sorted((root / '.github' / 'workflows').glob('*.yml')) \
            or sorted((root.parent / '.github' / 'workflows').glob('*.yml'))
        if not workflows:
            self.skipTest('no workflows in this checkout')
        installs: re.Pattern[str] = re.compile(r'install_linux_ci_packages\.sh"? |linux_llvm\.py"? install')
        jobs: re.Pattern[str] = re.compile(r'^  [A-Za-z0-9_-]+:\n', re.MULTILINE)
        found: int = 0
        for path in workflows:
            text: str = path.read_text(encoding='utf-8')
            if '\njobs:\n' not in text:
                continue
            for job in jobs.split(text.split('\njobs:\n', 1)[1]):
                steps: list[str] = re.split(r'\n      - ', job)
                index: int
                step: str
                for index, step in enumerate(steps):
                    run: str = step.split('run:', 1)[1] if 'run:' in step else ''
                    if not installs.search(run):
                        continue
                    found += 1
                    first: str = step.strip().splitlines()[0]
                    self.assertTrue(any('actions/cache/restore' in earlier and re.search(r'id: linux-llvm\n', earlier)
                                        for earlier in steps[:index]),
                                    f'{path.name}: a job installs the pinned LLVM without restoring the linux-llvm '
                                    f'cache first: {first}')
                    self.assertTrue(any('actions/cache/save' in later and 'steps.linux-llvm-key.outputs.key' in later
                                        for later in steps[index + 1:]),
                                    f'{path.name}: a job installs the pinned LLVM without saving the linux-llvm '
                                    f'cache on a miss: {first}')
        self.assertGreater(found, 0)


if __name__ == '__main__':
    unittest.main()
