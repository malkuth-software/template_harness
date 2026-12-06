#!/usr/bin/env python3
"""The Windows target architecture: one place that names it, apart from the host's.

GUI.Forms builds two Windows targets on STXlib's own runtime (owner,
2026-12-05, windows-arm64 study D2): x86_64-pc-windows-msvc (windows-x64)
and aarch64-pc-windows-msvc (windows-arm64). The target is not the host:

- an x64 host cross-compiles windows-arm64 with the x64 CLANG64 toolchain
  (stage (a) of the study; any LLVM 22 clang emits every target);
- on an arm64 host the MSYS2 tools (bash, cmake, ninja, python, ccache) are
  x64 programs running under Windows' x64 emulation, and an emulated
  process's platform.machine() reports AMD64.

So a label is never taken from platform.machine() on Windows. The target is
HARNESS_WINDOWS_ARCH or <env_prefix>_WINDOWS_ARCH (x64 or arm64) when set,
which CI sets for every Windows job, else the host's native machine as Windows itself reports it
(IsWow64Process2's native machine, which emulation does not hide), else (not a Windows host) x64.

The instruction set is the one our other arm64 targets build (owner,
2026-12-05, D3): no -march, so clang's armv8-a.
"""
from __future__ import annotations
import argparse
from dataclasses import dataclass
import os
import platform as host_platform
import sys

import project


@dataclass(frozen=True)
class Target:
    """One Windows target: its architecture name, CI platform label, triple and the names tools use."""
    arch: str
    platform: str
    triple: str
    # CMAKE_SYSTEM_PROCESSOR as CMake spells it on that Windows (AMD64, ARM64).
    processor: str
    # llvm-lib /machine: and the Visual C++ and SDK library directories (x64, arm64).
    machine: str
    # llvm-dlltool -m.
    dlltool_machine: str
    # The PE header's machine (IMAGE_FILE_MACHINE_*).
    image_machine: int


X64: Target = Target('x64', 'windows-x64', 'x86_64-pc-windows-msvc', 'AMD64', 'x64', 'i386:x86-64', 0x8664)
ARM64: Target = Target('arm64', 'windows-arm64', 'aarch64-pc-windows-msvc', 'ARM64', 'arm64', 'arm64', 0xAA64)
TARGETS: dict[str, Target] = {X64.arch: X64, ARM64.arch: ARM64}
PLATFORMS: tuple[str, ...] = tuple(target.platform for target in TARGETS.values())
# IsWow64Process2's machine values for the hosts Windows runs on.
IMAGE_FILE_MACHINE_UNKNOWN: int = 0
NATIVE_MACHINES: dict[int, str] = {X64.image_machine: X64.arch, ARM64.image_machine: ARM64.arch}
GENERIC_VARIABLE: str = 'HARNESS_WINDOWS_ARCH'


class TargetError(ValueError):
    """A Windows architecture that is neither x64 nor arm64."""


def arch_variables() -> list[str]:
    """The environment variables that name the target, first first: HARNESS_WINDOWS_ARCH, which tools
    that run without a project file read too (lockstep.py, fetch_sdk.py), then the project's
    <env_prefix>_WINDOWS_ARCH when a project file is found."""
    names: list[str] = [GENERIC_VARIABLE]
    try:
        names.append(project.current().variable('WINDOWS_ARCH'))
    except RuntimeError:
        pass
    return names


def by_arch(arch: str) -> Target:
    name: str = arch.strip().lower()
    if name in ('amd64', 'x86_64'):
        name = 'x64'
    if name == 'aarch64':
        name = 'arm64'
    if name not in TARGETS:
        raise TargetError('A Windows target is x64 or arm64, not ' + repr(arch))
    return TARGETS[name]


def by_platform(platform: str) -> Target:
    target: Target
    for target in TARGETS.values():
        if target.platform == platform:
            return target
    raise TargetError('No Windows target is named ' + repr(platform))


def is_windows_platform(platform: str) -> bool:
    return platform in PLATFORMS


def windows_native_machine() -> str | None:
    """The machine Windows runs on, through IsWow64Process2 (Windows 10 1511 and later), or None
    where the call is missing. Unlike PROCESSOR_ARCHITECTURE and platform.machine(), its native
    machine is the hardware's even inside an emulated x64 process."""
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    function = getattr(kernel32, 'IsWow64Process2', None)
    if function is None:
        return None
    function.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.USHORT), ctypes.POINTER(wintypes.USHORT)]
    function.restype = wintypes.BOOL
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    process_machine: wintypes.USHORT = wintypes.USHORT(IMAGE_FILE_MACHINE_UNKNOWN)
    native_machine: wintypes.USHORT = wintypes.USHORT(IMAGE_FILE_MACHINE_UNKNOWN)
    if not function(kernel32.GetCurrentProcess(), ctypes.byref(process_machine), ctypes.byref(native_machine)):
        return None
    result: str | None = NATIVE_MACHINES.get(int(native_machine.value))
    return result


def native_arch() -> str:
    """The host's own architecture (x64 or arm64), never the emulated one on Windows."""
    if sys.platform == 'win32':
        reported: str | None = windows_native_machine()
        if reported is not None:
            return reported
    machine: str = host_platform.machine().lower()
    result: str = 'arm64' if machine in ('arm64', 'aarch64') else 'x64'
    return result


def current(environ: dict[str, str] | None = None) -> Target:
    """The Windows target of this build: a named one (arch_variables), else a Windows host's native
    machine, else x64."""
    values: dict[str, str] = dict(os.environ) if environ is None else environ
    name: str
    for name in arch_variables():
        named: str = values.get(name, '').strip()
        if named:
            return by_arch(named)
    host: str | None = windows_host_arch()
    # Another host builds Windows only as a cross build, x64 unless a target is named (as before arm64).
    target: Target = by_arch(host if host is not None else X64.arch)
    return target


def windows_host_arch() -> str | None:
    """The native architecture of a Windows host, or None on any other host (whose Windows builds are
    cross builds and never use a Windows compiler)."""
    if sys.platform != 'win32':
        return None
    result: str = native_arch()
    return result


def is_cross(target: Target) -> bool:
    """Whether building target on this host is a cross build (it cannot run what it builds)."""
    result: bool = target.arch != native_arch()
    return result


def host_platform_name() -> str:
    """This host as a CI platform name (windows-x64, windows-arm64, linux-x64, linux-arm64, macos-arm64).
    On Windows: the build's target when one is named, else the native machine."""
    if sys.platform == 'win32':
        return current().platform
    machine: str = host_platform.machine().lower()
    arm: bool = machine in ('arm64', 'aarch64')
    if sys.platform == 'darwin':
        return 'macos-arm64'
    result: str = 'linux-arm64' if arm else 'linux-x64'
    return result


def main() -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('field', choices=('platform', 'arch', 'triple', 'processor', 'machine', 'native'),
                        help='What to print for the current Windows target (native: the host\'s own architecture)')
    args: argparse.Namespace = parser.parse_args()
    if args.field == 'native':
        print(native_arch())
        return
    print(getattr(current(), args.field))


if __name__ == '__main__':
    main()
