"""harness/macos_cross.py, and the macOS build on the Linux build host (owner ruling, 2026-12-23).

Each test hunts a class: a Mac step that compiles or builds, a recorded path the Mac does not have,
objects or archives shipped to the Mac, a macOS runtime recipe that does not move with the STXlib
declarations it is built from, and a macOS build step that runs on a Mac.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import tarfile
import tempfile
import textwrap
import unittest
from unittest import mock

import macos_cross
import pinned_runtime
import runtime_recipe

HERE: Path = Path(__file__).resolve().parent
WORKFLOWS: Path = HERE.parent / '.github' / 'workflows'


def job_text(text: str, name: str) -> str:
    start: int = text.index('\n  ' + name + ':\n')
    following: re.Match[str] | None = re.compile(r'\n  [A-Za-z0-9_-]+:\n').search(text, start + 1)
    return text[start:following.start() if following else len(text)]


class Workspace:
    """A workspace with a started job record, as prepare leaves it."""

    def __init__(self, root: Path) -> None:
        self.root: Path = root
        self.job: Path = root / '.ci' / 'mac-job'
        self.job.mkdir(parents=True)
        (self.job / macos_cross.JOB_NAME).write_text('{"steps": []}\n', encoding='utf-8')
        (self.job / macos_cross.PACK_NAME).write_text('', encoding='utf-8')
        self.environment: dict[str, str] = {'HARNESS_WORKSPACE': str(root), 'HARNESS_MAC_JOB': str(self.job)}

    def steps(self) -> list[dict[str, object]]:
        record: dict[str, object] = json.loads((self.job / macos_cross.JOB_NAME).read_text(encoding='utf-8'))
        return list(record['steps'])  # type: ignore[arg-type]


class MacStepTests(unittest.TestCase):
    def test_m1_no_step_the_mac_runs_compiles_or_builds(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            workspace: Workspace = Workspace(Path(scratch).resolve())
            with mock.patch.dict(os.environ, workspace.environment):
                program: str
                for program in sorted(macos_cross.BUILDING_PROGRAMS):
                    for argv in ([program, '-c', 'x.cpp'], ['/usr/bin/' + program, 'x']):
                        with self.subTest(argv=argv), self.assertRaises(macos_cross.CrossError):
                            macos_cross.add_steps([{'name': 'n', 'argv': argv}], [])
                with self.assertRaises(macos_cross.CrossError):
                    macos_cross.add_steps([{'name': 'n', 'argv': ['cmake', '--build', 'tree']}], [])
                self.assertEqual(workspace.steps(), [], 'a refused step is not recorded')
                macos_cross.add_steps([{'name': 'n', 'argv': ['cmake', '-E', 'echo', 'x']}], [])
                self.assertEqual(len(workspace.steps()), 1, 'cmake -E builds nothing')
                # A record edited to compile is refused before any of its steps runs.
                bad: Path = workspace.job / 'bad.json'
                bad.write_text(json.dumps({'steps': [{'name': 'ok', 'argv': ['true']},
                                                     {'name': 'cc', 'argv': ['clang++', 'x.cpp']}]}), encoding='utf-8')
                with mock.patch.object(macos_cross, 'link'), mock.patch.object(macos_cross.subprocess, 'run') as ran:
                    with self.assertRaises(macos_cross.CrossError):
                        macos_cross.run(bad)
                    ran.assert_not_called()

    def test_m2_every_recorded_path_is_one_the_mac_has(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            workspace: Workspace = Workspace(Path(scratch).resolve())
            tree: Path = workspace.root / '.build' / 'native-macos-arm64' / 'app'
            tree.mkdir(parents=True)
            with mock.patch.dict(os.environ, workspace.environment):
                given: str | Path
                for given in (tree, '.build/native-macos-arm64/app', macos_cross.ROOT_LINK / '.build/native-macos-arm64/app'):
                    with self.subTest(given=str(given)):
                        self.assertEqual(macos_cross.fixed_path(given),
                                         (macos_cross.ROOT_LINK / '.build/native-macos-arm64/app').as_posix())
                        self.assertEqual(macos_cross.relative_path(given), '.build/native-macos-arm64/app')
                macos_cross.record_ctest(tree)
                step: dict[str, object] = workspace.steps()[0]
                self.assertEqual(step['cwd'], macos_cross.ROOT_LINK.as_posix())
                self.assertTrue(all(not part.startswith('/') or part.startswith(str(macos_cross.ROOT_LINK))
                                    for part in step['argv']))  # type: ignore[union-attr]
                self.assertEqual((workspace.job / macos_cross.PACK_NAME).read_text(encoding='utf-8'),
                                 '.build/native-macos-arm64/app\n')
                with self.assertRaises(macos_cross.CrossError):
                    macos_cross.fixed_path('/opt/elsewhere')

    def test_m3_the_pack_carries_no_objects_archives_or_logs(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            workspace: Workspace = Workspace(Path(scratch).resolve())
            tree: Path = workspace.root / 'tree'
            tree.mkdir()
            names: list[str] = ['app', 'CTestTestfile.cmake', 'x.o', 'libx.a', '.ninja_log', '.ninja_deps', 'x.obj']
            name: str
            for name in names:
                (tree / name).write_text(name, encoding='utf-8')
            with mock.patch.dict(os.environ, workspace.environment):
                macos_cross.pack(workspace.root / 'pack.tar', None, ['tree'])
            with tarfile.open(workspace.root / 'pack.tar') as archive:
                packed: set[str] = {Path(member).name for member in archive.getnames() if member != 'tree'}
            self.assertEqual(packed, {'app', 'CTestTestfile.cmake'})


class RecipeTests(unittest.TestCase):
    LOCK: str = textwrap.dedent('''\
        [macos_declarations]
        repository = "malkuth-software/stxlib"
        commit = "{commit}"
        ''')

    def test_m4_the_macos_recipe_moves_with_the_declarations_and_the_mac_host_recipe_is_its_own(self) -> None:
        shipped: str = runtime_recipe.digest(runtime_recipe.MACOS_DIRECTORY)
        mac_host: str = runtime_recipe.digest(runtime_recipe.MAC_HOST_RECIPE)
        self.assertNotEqual(shipped, mac_host)
        with tempfile.TemporaryDirectory() as scratch:
            lock: Path = Path(scratch) / 'toolchain.lock'
            lock.write_text(self.LOCK.format(commit='1' * 40), encoding='utf-8')
            original = runtime_recipe.macos_declarations
            with mock.patch.object(runtime_recipe, 'macos_declarations', lambda: original(lock)):
                moved: str = runtime_recipe.digest(runtime_recipe.MACOS_DIRECTORY)
                self.assertNotEqual(moved, shipped)
                self.assertEqual(runtime_recipe.digest(runtime_recipe.MAC_HOST_RECIPE), mac_host,
                                 'the Mac-host recipe reads no lock')
            lock.write_text(self.LOCK.format(commit='abc'), encoding='utf-8')
            with self.assertRaises(ValueError):
                runtime_recipe.macos_declarations(lock)

    def test_m6_every_macos_runtime_variant_is_declaration_built(self) -> None:
        # The class: a macOS runtime a Mac links that a Mac built. Every sanitized variant of the
        # macOS runtime is the declared recipe (it moves with the lock's STXlib commit), its builder
        # configures through STXlib's toolchain file, and the Mac-host builder offers no variant.
        import build_declared_macos_runtimes
        sanitizer: str
        for sanitizer in runtime_recipe.SANITIZERS:
            variant: str = runtime_recipe.sanitized_directory(runtime_recipe.MACOS_DIRECTORY, sanitizer)
            recipe: dict[str, object] = runtime_recipe.recipe(variant)
            self.assertEqual(recipe['builder'], runtime_recipe.DECLARED_BUILDER, variant)
            self.assertEqual(recipe['stxlib'], runtime_recipe.macos_declarations()[1], variant)
            arguments: list[str] = build_declared_macos_runtimes.variant_arguments(
                Path('/s'), Path('/b'), Path('/p'), Path('/x'), Path('/c'), sanitizer)
            self.assertIn('-DCMAKE_TOOLCHAIN_FILE=/x/cmake/macos-from-linux.cmake', arguments)
            self.assertEqual(arguments[7:-1], recipe['options'])
            self.assertIn(sanitizer, build_declared_macos_runtimes.SANITIZER_DYLIBS)
            shipped: str = runtime_recipe.digest(variant)
            with tempfile.TemporaryDirectory() as scratch:
                lock: Path = Path(scratch) / 'toolchain.lock'
                lock.write_text(self.LOCK.format(commit='1' * 40), encoding='utf-8')
                original = runtime_recipe.macos_declarations
                with mock.patch.object(runtime_recipe, 'macos_declarations', lambda: original(lock)):
                    self.assertNotEqual(runtime_recipe.digest(variant), shipped, variant)
        mac_host: str = (Path(macos_cross.__file__).parent / 'build_macos_runtimes.py').read_text(encoding='utf-8')
        self.assertNotIn("add_argument('--sanitizer'", mac_host, 'the Mac-host recipe builds no variant')
        with self.assertRaises(ValueError):
            runtime_recipe.recipe(runtime_recipe.sanitized_directory(runtime_recipe.MAC_HOST_RECIPE, 'thread'))

    def test_m4_only_a_declaration_built_runtime_of_the_lock_commit_is_packed(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            prefix: Path = Path(scratch) / runtime_recipe.MACOS_DIRECTORY
            prefix.mkdir()
            (prefix / 'runtime-manifest.json').write_text('{}', encoding='utf-8')
            with self.assertRaisesRegex(pinned_runtime.PinError, 'built on a Mac'):
                pinned_runtime.pack(prefix, Path(scratch) / 'out', 'r', 't')
            (prefix / 'macos-cross-stamp.json').write_text(json.dumps({'stxlib': '2' * 40}), encoding='utf-8')
            with self.assertRaisesRegex(pinned_runtime.PinError, 'macos_declarations'):
                pinned_runtime.pack(prefix, Path(scratch) / 'out', 'r', 't')
            with self.assertRaises(macos_cross.CrossError):
                macos_cross.check_runtime(prefix)


class WorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.native: str = (WORKFLOWS / 'harness-native.yml').read_text(encoding='utf-8')

    def test_m5_no_macos_build_step_runs_on_a_mac(self) -> None:
        # Owner ruling, 2026-12-23: the Linux build host builds every macOS target; a Mac only runs.
        name: str
        for name in ('runtime', 'build'):
            job: str = job_text(self.native, name)
            with self.subTest(job=name):
                for mac_only in ("runner.os == 'macOS'", 'xcrun', 'brew install', 'DEVELOPER_DIR',
                                 'build_macos_runtimes.py'):
                    self.assertNotIn(mac_only, job)
                self.assertIn("if: startsWith(inputs.platform, 'macos-') && runner.os != 'Linux'", job)
        run: str = job_text(self.native, 'macos-run')
        self.assertIn('runs-on: ${{ inputs.mac_runner }}', run)
        variable: str
        for variable in ('CC', 'CXX', 'OBJCXX'):
            self.assertIn(f'      {variable}: /usr/bin/false\n', run)
        self.assertNotIn('cmake --build', run)
        self.assertIn('macos_cross.py" run --job', run)

    def test_m5_every_caller_builds_macos_on_the_build_host(self) -> None:
        callers: list[Path] = [WORKFLOWS / 'example.yml', HERE.parent / 'templates/app/.github/workflows/ci.yml']
        caller: Path
        for caller in callers:
            text: str = caller.read_text(encoding='utf-8')
            with self.subTest(caller=caller.name):
                self.assertNotRegex(text, r'(?<!mac_)runner: macos-[0-9]+\n\s+platform: macos-arm64')
                job: str = job_text(text, 'native-macos-arm64')
                self.assertIn('vars.LINUX_X64_RUNNER', job)
                self.assertIn('      mac_runner: macos-15\n', job)


if __name__ == '__main__':
    unittest.main()
