#!/usr/bin/env python3
"""Describe a successful cache producer; this is not a consumer test receipt."""
import json
import hashlib
import platform
import re
import shutil
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

import build_environment
import native_tests
import project
import windows_target
import windows_toolchain


def recorded_environment() -> dict[str, str | None]:
    """The ccache settings and locale of this build (None: unset), which a consumer's build must
    repeat for its keys to match (build_environment.py reads them back)."""
    recorded: dict[str, str | None] = {}
    name: str
    for name in build_environment.RECORDED_VARIABLES:
        recorded[name] = os.environ.get(name)
    return recorded


def compiler_location(compiler_path: str, workspace: Path) -> str:
    """Where the compiler was: relative to the workspace when inside it (then any workspace path
    hashes the same), else absolute (then a consumer needs that same path)."""
    resolved: Path = Path(compiler_path).resolve()
    if resolved.is_relative_to(workspace.resolve()):
        return resolved.relative_to(workspace.resolve()).as_posix()
    return resolved.as_posix()


def main() -> None:
    product: project.Project = project.current()
    source: Path = product.source_root()
    workspace: Path = product.workspace_root()
    build: str = product.build_tree(sys.argv[1])
    # A product at the workspace root (source_dir ".") is its own base directory.
    basedir: str = ('workspace root, the product checkout' if product.at_workspace_root()
                    else 'workspace root containing ' + product.source_dir + '/')
    revision_text: str = subprocess.check_output(
        ['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True)
    revision: str = revision_text.strip()
    compiler_path: str | None = shutil.which('clang')
    if compiler_path is None:
        raise RuntimeError('clang is missing')
    compiler_text: str = subprocess.check_output(['clang', '--version'], text=True)
    match: re.Match[str] | None = re.search(r'clang version (22\.1\.[0-9]+)', compiler_text)
    if match is None:
        raise RuntimeError('The cache requires LLVM 22.1.x')
    manifest: dict[str, object] = {
        'schema': 2, 'repository': product.repository,
        'revision': revision, 'platform': sys.argv[1], 'compiler': sys.argv[2],
        'compiler_version': match.group(1), 'compiler_version_text': compiler_text,
        'compiler_sha256': hashlib.sha256(Path(compiler_path).read_bytes()).hexdigest(),
        'compiler_launchers': {'CC': 'clang', 'CXX': 'clang++', 'OBJCXX': 'clang++', 'launcher': 'ccache'},
        'runner': os.environ.get(product.variable('RUNNER'), ''),
        'runner_image_version': os.environ.get('ImageVersion', ''),
        # The built target's processor on Windows (AMD64 or ARM64; an emulated Python reports AMD64).
        'architecture': (windows_target.current().processor if windows_target.is_windows_platform(sys.argv[1])
                         else platform.machine()),
        'layout': {'source': product.source_dir + '/', 'build': build + '/'},
        'ccache': {'basedir': basedir, 'compiler_check': 'content',
                   'version': subprocess.check_output(['ccache', '--version'], text=True)},
        'environment': recorded_environment(),
        'compiler_location': compiler_location(compiler_path, workspace),
        'minimum_platform': '14.0' if sys.argv[1] == 'macos-arm64' else
                            ('Windows 10 (0x0A00)' if windows_target.is_windows_platform(sys.argv[1])
                             else 'Ubuntu 24.04'),
        'run_id': os.environ.get('GITHUB_RUN_ID', ''),
        'profile': product.cache_profile,
        'native_options': product.native_options_for(sys.argv[1]),
        'validation': 'provider CTest passed; consumer compilation and tests remain required'}
    if sys.argv[1] == 'macos-arm64':
        manifest['sdk_version'] = subprocess.check_output(['xcrun', '--show-sdk-version'], text=True).strip()
        runtime: Path = Path(os.environ[product.variable('LLVM_RUNTIME')])
        manifest['runtime'] = json.loads((runtime / 'runtime-manifest.json').read_text(encoding='utf-8'))
        manifest['runtime_layout'] = '.build/toolchain/llvm-22.1.8-macos14'
    elif sys.argv[1].startswith('linux-') and product.variable('LLVM_RUNTIME') in os.environ:
        linux_runtime: Path = Path(os.environ[product.variable('LLVM_RUNTIME')])
        manifest['runtime'] = json.loads((linux_runtime / 'runtime-manifest.json').read_text(encoding='utf-8'))
        manifest['runtime_layout'] = '.build/toolchain/' + linux_runtime.name
    if windows_target.is_windows_platform(sys.argv[1]):
        # The packaged MSYS2 tree must contain the compiler that filled this cache, or, on an arm64
        # host, the pinned native LLVM restored beside it (windows_toolchain.restore_native).
        toolchain: dict[str, Any] = json.loads(
            (workspace / '.ci/windows-toolchain.json').read_text(encoding='utf-8'))
        native_path: Path = workspace / '.ci' / windows_toolchain.LOCAL_NATIVE_MANIFEST.name
        native: dict[str, Any] | None = (json.loads(native_path.read_text(encoding='utf-8'))
                                         if native_path.is_file() else None)
        if windows_toolchain.compiler_sha256(toolchain, native) != manifest['compiler_sha256']:
            raise RuntimeError('Cache compiler differs from the packaged Windows toolchain')
        manifest['toolchain'] = windows_toolchain.cache_record(toolchain, native)
    destination: Path = workspace / 'cache-manifest.json'
    reused: Path = workspace / '.ci/reused.json'
    inputs: Path = workspace / '.ci/inputs.json'
    if inputs.exists():
        manifest['validation_environment'] = json.loads(inputs.read_text(encoding='utf-8'))['environment']
    # The tests this job's ci_build.py run passed; a reused validation keeps
    # the producer's list from the manifest its archive restored here.
    junit: Path = workspace / build / native_tests.JUNIT_NAME
    if junit.is_file():
        manifest['validated_tests'] = native_tests.passed_tests(junit)
    elif reused.exists() and destination.is_file():
        producer: dict[str, object] = json.loads(destination.read_text(encoding='utf-8'))
        carried: list[str] | None = native_tests.validated_tests(producer)
        if carried is not None:
            manifest['validated_tests'] = carried
    if reused.exists():
        receipt: dict[str, object] = json.loads(reused.read_text(encoding='utf-8'))
        manifest['validation'] = 'reused successful provider validation for identical tracked tree and build environment'
        manifest['validation_provenance'] = {
            'tree': receipt['tree'], 'run_id': receipt['validation_run'],
            'revision': receipt['validation_revision'], 'receipt_run_id': receipt['run_id']}
    destination.write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
