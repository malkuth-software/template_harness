"""The tools products run or import keep their names and shapes.

docs/contract.md lists the contract. A failure here means a change renamed
or reshaped one of them: restore it, or record the change under "Breaking
changes" in CHANGELOG.md and update the page and this test together.
"""
from __future__ import annotations
import dataclasses
import inspect
from pathlib import Path
import subprocess
import sys
import unittest

import harness_testing
import ci_build_steps
import macos_runtime_manifest
import project

HARNESS: Path = harness_testing.HARNESS
REPOSITORY: Path = harness_testing.REPOSITORY
CONTRACT_FILES: tuple[str, ...] = (
    'harness/project.py',
    'harness/ci_build_steps.py',
    'harness/windows_toolchain.py',
    'harness/windows_target.py',
    'harness/windows_toolchain.json',
    'harness/compiler_identity.py',
    'harness/install_linux_ci_packages.sh',
    'harness/macos_runtime_manifest.py',
    'harness/build_macos_runtimes.py',
    'harness/audit_macos_minimum.py',
    'harness/ci_cache.py',
    'harness/check_house_style.py',
    'harness/check_lifetime_rules.py',
    'harness/cmake/llvm22.cmake',
    'harness/cmake/llvm22-check-linker.cmake',
    'harness/cmake/llvm22-lld-name.cmake',
    'harness/cmake/llvm22-windows-target.cmake',
    'harness/cmake/llvm22-windows-arm64.cmake',
    'checkpoint/checkpoint.py',
    'bootstrap.sh',
    'bootstrap.ps1',
    'harness/bootstrap.py',
    'harness/restore_local.py',
    'CHANGELOG.md',
    'harness/lock.py',
    'harness/ic_declarations.py',
    'docs/ic_declarations.md',
    '.github/actions/harness-checkout/action.yml',
    '.github/actions/harness-checkout/read_lock.sh',
    '.github/actions/windows-tools/action.yml',
    'new_app.sh',
    'new_app.ps1',
    'harness/new_app.py',
    'templates/app/harness.lock',
    'templates/app/.claude/settings.json',
    'claude/.claude-plugin/marketplace.json',
    'claude/README.md',
    'claude/rules/house.json',
)
CHANGE_RULE: str = ('products use this (docs/contract.md); a change needs a Breaking changes '
                    'entry in CHANGELOG.md')


def parameter_names(function: object) -> list[str]:
    names: list[str] = list(inspect.signature(function).parameters)  # type: ignore[arg-type]
    return names


def command_output(script: str, *arguments: str) -> str:
    """A tool's standard output for arguments; the environment carries harness_testing's project."""
    completed: subprocess.CompletedProcess[str] = subprocess.run(
        [sys.executable, '-B', str(HARNESS / script), *arguments],
        capture_output=True, text=True, timeout=60, check=False)
    if completed.returncode != 0:
        raise AssertionError(script + ' ' + ' '.join(arguments) + ' failed: ' + completed.stderr)
    return completed.stdout


class ContractTests(unittest.TestCase):
    def test_every_contract_file_exists(self) -> None:
        relative: str
        for relative in CONTRACT_FILES:
            self.assertTrue((REPOSITORY / relative).is_file(), relative + ': ' + CHANGE_RULE)

    def test_the_project_file_interface(self) -> None:
        self.assertEqual(project.SCHEMA, 1, CHANGE_RULE)
        self.assertEqual(project.PROJECT_VARIABLE, 'HARNESS_PROJECT', CHANGE_RULE)
        self.assertEqual(project.WORKSPACE_VARIABLE, 'HARNESS_WORKSPACE', CHANGE_RULE)
        self.assertEqual(project.DEFAULT_PROJECT_NAME, 'harness.toml', CHANGE_RULE)
        self.assertEqual(parameter_names(project.load), ['path'], CHANGE_RULE)
        self.assertEqual(parameter_names(project.current), [], CHANGE_RULE)
        self.assertIn('cmake', command_output('project.py', 'linux-packages', 'toolkit').split(), CHANGE_RULE)
        self.assertEqual(command_output('project.py', 'variable', 'LLVM_RUNTIME'), 'GUI_FORMS_LLVM_RUNTIME\n',
                         CHANGE_RULE)
        command_output('project.py', 'show')

    def test_build_step_functions_keep_their_parameters(self) -> None:
        self.assertEqual(parameter_names(ci_build_steps.configure_tree), ['toolkit', 'configure'], CHANGE_RULE)
        self.assertEqual(parameter_names(ci_build_steps.sanitizer_options)[:3],
                         ['host', 'lsan_suppressions', 'debug_info'], CHANGE_RULE)
        default: object = inspect.signature(ci_build_steps.sanitizer_options).parameters['debug_info'].default
        self.assertEqual(default, 'lines', CHANGE_RULE)
        self.assertIsInstance(ci_build_steps.SANITIZER_LINK_FLAGS, str, CHANGE_RULE)
        self.assertIn('-fsanitize=address', ci_build_steps.SANITIZER_LINK_FLAGS, CHANGE_RULE)

    def test_the_workspace_layout(self) -> None:
        product: project.Project = project.load(harness_testing.REFERENCE_PROJECT)
        self.assertEqual(product.build_tree('linux-x64'), '.build/native-linux-x64/gui-forms', CHANGE_RULE)
        self.assertEqual(product.build_tree('linux-x64', sanitize=True), '.build/native-linux-x64/gui-forms-sanitize',
                         CHANGE_RULE)
        self.assertEqual(product.source_root(), project.workspace_root() / product.source_dir, CHANGE_RULE)
        self.assertEqual(project.ROOT_SOURCE_DIR, '.', CHANGE_RULE)
        at_root: project.Project = dataclasses.replace(product, source_dir=project.ROOT_SOURCE_DIR)
        self.assertTrue(at_root.at_workspace_root(), CHANGE_RULE)
        self.assertEqual(at_root.source_root(), project.workspace_root(), CHANGE_RULE)

    def test_optional_fields_and_the_native_job_forms(self) -> None:
        self.assertTrue(issubclass(project.MissingField, ValueError), CHANGE_RULE)
        self.assertEqual(parameter_names(project.Project.native_job_matches), ['self', 'job_name', 'platform'],
                         CHANGE_RULE)
        self.assertEqual(project.PLATFORM_PLACEHOLDER, '{platform}', CHANGE_RULE)
        product: project.Project = project.load(harness_testing.REFERENCE_PROJECT)
        self.assertTrue(product.native_job_matches('native (ubuntu-24.04, linux-x64, bash) / build', 'linux-x64'),
                        CHANGE_RULE)
        templated: project.Project = dataclasses.replace(product, native_job='{platform}', cache_asset_prefix=None)
        self.assertTrue(templated.native_job_matches('linux-x64', 'linux-x64'), CHANGE_RULE)
        with self.assertRaises(project.MissingField, msg=CHANGE_RULE):
            templated.cache_asset('linux-x64')

    def test_macos_runtime_manifest_verify_takes_a_prefix(self) -> None:
        self.assertEqual(parameter_names(macos_runtime_manifest.verify), ['prefix'], CHANGE_RULE)

    def test_documented_commands_still_parse(self) -> None:
        self.assertIn('restore', command_output('windows_toolchain.py', '--help'), CHANGE_RULE)
        self.assertIn('key', command_output('windows_toolchain.py', '--help'), CHANGE_RULE)
        command_output('ci_cache.py', 'evict', '--help')
        command_output('ci_cache.py', 'prune', '--help')

    def test_the_linux_package_script_reads_the_project_profile(self) -> None:
        script: str = (HARNESS / 'install_linux_ci_packages.sh').read_text(encoding='utf-8')
        self.assertIn('project.py" linux-packages "$profile"', script, CHANGE_RULE)

    def test_the_toolchain_file_reads_the_prefixed_runtime_variable(self) -> None:
        toolchain: str = (HARNESS / 'cmake' / 'llvm22.cmake').read_text(encoding='utf-8')
        self.assertIn('"$ENV{HARNESS_ENV_PREFIX}_LLVM_RUNTIME"', toolchain, CHANGE_RULE)
        self.assertIn('HARNESS_LLVM_RUNTIME', toolchain, CHANGE_RULE)

    def test_the_toolchain_file_pins_lld_by_path(self) -> None:
        # lld of the compiler's release on macOS and Linux (owner, 2026-11-29),
        # named by path, overridable by HARNESS_LLD, checked after project().
        toolchain: str = (HARNESS / 'cmake' / 'llvm22.cmake').read_text(encoding='utf-8')
        self.assertIn('HARNESS_LLD', toolchain, CHANGE_RULE)
        self.assertIn('--ld-path=${HARNESS_LLD}', toolchain, CHANGE_RULE)
        self.assertIn('-fuse-ld=lld', toolchain, CHANGE_RULE)
        self.assertIn('llvm22-check-linker.cmake', toolchain, CHANGE_RULE)
        self.assertIn('harness_find_lld(HARNESS_LLD', toolchain, CHANGE_RULE)
        rules: str = (HARNESS / 'cmake' / 'llvm22-lld-name.cmake').read_text(encoding='utf-8')
        self.assertIn('NO_DEFAULT_PATH', rules, CHANGE_RULE)
        self.assertIn('-###', rules, CHANGE_RULE)
        check: str = (HARNESS / 'cmake' / 'llvm22-check-linker.cmake').read_text(encoding='utf-8')
        self.assertIn('CMAKE_${_harness_check_language}_COMPILER_LINKER_ID', check, CHANGE_RULE)
        self.assertIn('harness_check_planned_linker(', check, CHANGE_RULE)


if __name__ == '__main__':
    unittest.main()
