#!/usr/bin/env python3
"""Build and test {{title}} against the pinned GUI.Forms source SDK.

    python3 {{app}}/ci_build.py [--configure-only] [--jobs N] [--target T]
        [--cache DIR] [--allow-network-inputs] [--gui-forms-prefix DIR]

Run from the workspace root (the directory that holds {{app}}/ and template_harness/),
with LLVM 23.1.7, CMake and Ninja on PATH: the harness's native workflow
provides them (the tools harness/windows_toolchain.json pins on Windows, Homebrew's
llvm@23 and the pinned, patched ld64.lld with the harness-built macOS runtimes, the pinned LLVM release
archive (harness/linux_llvm.py) with the harness-built Linux runtimes, named by <HARNESS_ENV_PREFIX>_LLVM_RUNTIME).

1. fetch_sdk.py fetches the source SDK pinned in gui_forms.lock and builds
   and installs GUI.Forms from it for the target (default: this host) in the
   cache (--cache, else HARNESS_CACHE, else RUNNER_TEMP/harness-cache in CI,
   else the user cache), or reuses an install built from the same archive
   with the same toolchain. --allow-network-inputs lets that build download
   what the SDK manifest says it still downloads.
2. CMake configures {{app}}/ with the installed prefix into
   .build/native-<target>/{{build_name}}/. On macOS and Linux the toolchain
   file is the harness's harness/cmake/llvm.cmake, which needs the LLVM
   runtime prefix (in <HARNESS_ENV_PREFIX>_LLVM_RUNTIME, else
   HARNESS_LLVM_RUNTIME): the environment's, else on macOS the one the SDK
   carries (llvm-runtime/). On Windows a program links the SDK only when it
   is built as the SDK was, for x86_64-pc-windows-msvc on STXlib's own
   runtime: the toolchain file is the SDK's llvm-windows-msvc.cmake (fetch
   prints it as windows_toolchain) with GUI_FORMS_MSVC_RUNTIME=OWN and the
   three own runtime settings fetch printed (else the environment's).
3. The tree is built, and ctest runs its tests (the form's test, and the
   start test when the SDK has a native host; on Linux it needs DISPLAY).
   With the native host comes {{app}}_application_identity, which checks
   the app's identity where the build put it: on Windows the executable's
   icon group 1, VERSIONINFO and manifest (llvm-readobj --coff-resources),
   on macOS the bundle's Info.plist and the .icns it names, on Linux the
   .desktop file and icon sizes the install takes.

--gui-forms-prefix DIR replaces step 1: the build uses the GUI.Forms
installed at DIR, such as the local lockstep build's
(`harness/lockstep.py prefix`), and fetches and builds nothing; the prefix
is described as fetch describes its own installs.

macOS on the Linux build host (GUI_FORMS_MACOS_TARGET set, as
template_harness harness/macos_cross.py prepare sets it in harness-native's
macos-arm64 build; owner ruling, 2026-12-23: the build host builds every macOS
target and a Mac only runs what it built): the target is macos-arm64, the SDK
is built the same way (GUI.Forms' tools/build_sdk.py reads the same
settings), the toolchain file is STXlib's cmake/macos-from-linux.cmake
(macos_cross.toolchain_options), the source and the tree are configured
through the fixed root (HARNESS_MACOS_ROOT), and step 3 records the CTest run
for the Mac (macos_cross.record_ctest) instead of running it.

--configure-only stops after step 2, for the state-machine checker, which
reads the tree's compile commands.
"""
from __future__ import annotations
import argparse
import os
from pathlib import Path
import subprocess
import sys
from typing import Any
import urllib.error

HERE: Path = Path(__file__).resolve().parent
# The harness beside the product (<workspace>/template_harness, at the harness.lock commit);
# CI's harness-native workflow sets HARNESS_ROOT to the same place.
HARNESS_ROOT: Path = Path(os.environ.get('HARNESS_ROOT', '') or HERE.parent / 'template_harness')
sys.path.insert(0, str(HERE))
import fetch_sdk  # noqa: E402


def runtime_variable() -> str:
    """The variable harness/cmake/llvm.cmake reads the macOS runtime prefix from."""
    prefix: str = os.environ.get('HARNESS_ENV_PREFIX', '')
    result: str = prefix + '_LLVM_RUNTIME' if prefix else 'HARNESS_LLVM_RUNTIME'
    return result


def macos_cross() -> Any:
    """template_harness harness/macos_cross.py, when this is a macOS build on the Linux build host, else None."""
    if not os.environ.get('GUI_FORMS_MACOS_TARGET', ''):
        return None
    sys.path.insert(0, str(HARNESS_ROOT / 'harness'))
    import macos_cross as module  # noqa: E402  (the harness beside the product)
    return module


def run(command: list[str]) -> None:
    print('+ ' + ' '.join(command), flush=True)
    subprocess.run(command, check=True)


def value_of(lines: list[str], key: str) -> str:
    """The value of a `key=value` line fetch_sdk printed, or '' when it printed none."""
    line: str
    for line in lines:
        if line.startswith(key + '='):
            result: str = line[len(key) + 1:]
            return result
    return ''


def toolchain_options(platform: str, lines: list[str]) -> list[str]:
    """The configure options that choose the toolchain: the SDK's Windows toolchain with its own runtime
    when fetch named one, else the harness's harness/cmake/llvm.cmake."""
    windows_toolchain: str = value_of(lines, 'windows_toolchain')
    if not platform.startswith('windows') or not windows_toolchain:
        harness_toolchain: Path = HARNESS_ROOT / 'harness' / 'cmake' / 'llvm.cmake'
        result: list[str] = ['-DCMAKE_TOOLCHAIN_FILE=' + harness_toolchain.as_posix()]
        return result
    options: list[str] = ['-DCMAKE_TOOLCHAIN_FILE=' + windows_toolchain, '-DGUI_FORMS_MSVC_RUNTIME=OWN']
    missing: list[str] = []
    name: str
    for name in fetch_sdk.OWN_RUNTIME_SETTINGS:
        value: str = value_of(lines, name) or os.environ.get(name, '')
        if not value:
            missing.append(name)
        options.append('-D' + name + '=' + Path(value).as_posix())
    if missing:
        raise fetch_sdk.FetchError('the Windows SDK at ' + value_of(lines, 'prefix') + ' links STXlib\'s own runtime, '
                                   'and neither it nor the environment names ' + ', '.join(missing))
    return options


def macos_cross() -> Any:
    """template_harness harness/macos_cross.py, when this is a macOS build on the Linux build host, else None."""
    if not os.environ.get('GUI_FORMS_MACOS_TARGET', ''):
        return None
    sys.path.insert(0, str(HARNESS_ROOT / 'harness'))
    import macos_cross as module  # noqa: E402  (the harness beside the product)
    return module


def run(command: list[str]) -> None:
    print('+ ' + ' '.join(command), flush=True)
    subprocess.run(command, check=True)


def value_of(lines: list[str], key: str) -> str:
    """The value of a `key=value` line fetch_sdk printed, or '' when it printed none."""
    line: str
    for line in lines:
        if line.startswith(key + '='):
            result: str = line[len(key) + 1:]
            return result
    return ''


def main() -> int:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(description=__doc__,
                                                              formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--configure-only', action='store_true')
    parser.add_argument('--jobs', type=int, default=4)
    parser.add_argument('--cache', type=Path)
    parser.add_argument('--target', choices=fetch_sdk.PLATFORMS, help='default: this host')
    parser.add_argument('--allow-network-inputs', action='store_true')
    parser.add_argument('--gui-forms-prefix', type=Path, default=None,
                        help='an installed GUI.Forms to build against instead of the pinned SDK')
    args: argparse.Namespace = parser.parse_args()
    cache: Path
    if args.cache is not None:
        cache = args.cache
    elif os.environ.get('HARNESS_CACHE', ''):
        cache = Path(os.environ['HARNESS_CACHE'])
    elif os.environ.get('RUNNER_TEMP', ''):
        cache = Path(os.environ['RUNNER_TEMP']) / 'harness-cache'
    else:
        cache = fetch_sdk.default_cache()
    platform: str
    lines: list[str] = []
    try:
        platform = args.target or fetch_sdk.running_platform()
        if args.gui_forms_prefix is not None:
            package: Path = args.gui_forms_prefix / 'lib' / 'cmake' / 'GUIForms' / 'GUIFormsConfig.cmake'
            if not package.is_file():
                raise fetch_sdk.FetchError('--gui-forms-prefix ' + args.gui_forms_prefix.as_posix()
                                           + ' has no lib/cmake/GUIForms/GUIFormsConfig.cmake')
            lines = fetch_sdk.describe(args.gui_forms_prefix.resolve())
        else:
            lock: fetch_sdk.Lock = fetch_sdk.read_lock(fetch_sdk.LOCK_PATH)
            lines = fetch_sdk.fetch_command(lock, platform, fetch_sdk.checked_cache(cache), args.jobs,
                                            args.allow_network_inputs)
        cross: Any = macos_cross()
        toolchain: list[str] = cross.toolchain_options() if cross is not None else toolchain_options(platform, lines)
    except (fetch_sdk.FetchError, RuntimeError) as error:
        print('ci_build: ' + str(error), file=sys.stderr)
        return 1
    except urllib.error.URLError as error:
        print('ci_build: fetching the SDK: ' + str(error), file=sys.stderr)
        return 1
    prefix: str = value_of(lines, 'prefix')
    bundled_runtime: str = value_of(lines, 'llvm_runtime')
    variable: str = runtime_variable()
    if platform.startswith('macos') and bundled_runtime and not os.environ.get(variable, ''):
        os.environ[variable] = bundled_runtime
    # A macOS cross build configures through the fixed root, so the tree's paths hold on the Mac.
    cross_module: Any = macos_cross()
    base: Path = Path(os.environ['HARNESS_MACOS_ROOT']) if cross_module is not None else Path.cwd()
    tree: Path = base / '.build' / ('native-' + platform) / '{{build_name}}'
    source: Path = Path(cross_module.fixed_path(HERE)) if cross_module is not None else HERE
    run(['cmake', '-S', source.as_posix(), '-B', tree.as_posix(), '-G', 'Ninja',
         '-DCMAKE_BUILD_TYPE=Release',
         '-DCMAKE_PREFIX_PATH=' + prefix,
         *toolchain,
         '-DCMAKE_NO_SYSTEM_FROM_IMPORTED=ON',
         '-DCMAKE_EXPORT_COMPILE_COMMANDS=ON'])
    if args.configure_only:
        return 0
    run(['cmake', '--build', tree.as_posix(), '--parallel', str(args.jobs)])
    if cross_module is not None:
        cross_module.record_ctest(tree)
        return 0
    run(['ctest', '--test-dir', tree.as_posix(), '--output-on-failure'])
    return 0


if __name__ == '__main__':
    sys.exit(main())
