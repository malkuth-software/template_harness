#!/usr/bin/env python3
"""The macOS SDK the harness builds against (owner ruling, 2026-12-04), as
harness/cmake/llvm22-macos-sdk.cmake chooses it for configures: HARNESS_MACOS_SDK when set, else the newest MacOSX15.x.sdk in the
Command Line Tools' or the selected Xcode's SDKs folder (a versioned folder
before the unversioned MacOSX15.sdk); never the newest SDK of another major
version, which xcrun --show-sdk-path gives. The runtime build, the cache
manifest, the compiler identity and the cache check read it here, so a cache
is keyed by the SDK the build used."""
from __future__ import annotations
from pathlib import Path
import json
import os
import re
import subprocess
import sys

SDK_NAME: re.Pattern[str] = re.compile(r'^MacOSX(15(?:\.[0-9]+)*)\.sdk$')
OVERRIDE: str = 'HARNESS_MACOS_SDK'


def name_version(text: str) -> tuple[int, ...]:
    """A folder name's version: MacOSX15.sdk counts as 15.0."""
    parts: list[int] = [int(part) for part in text.split('.')]
    if len(parts) == 1:
        parts.append(0)
    return tuple(parts)


def choose(folders: list[Path], override: str) -> Path:
    """The SDK folder: `override` when not empty (it must hold SDKSettings),
    else the newest MacOSX15.x.sdk in `folders`. Raises RuntimeError when
    there is none."""
    if override:
        chosen: Path = Path(override)
        if not (chosen / 'SDKSettings.json').exists() and not (chosen / 'SDKSettings.plist').exists():
            raise RuntimeError(OVERRIDE + '=' + override + ' is not a macOS SDK folder (no SDKSettings)')
        return chosen
    best: Path | None = None
    best_version: tuple[int, ...] = ()
    for folder in folders:
        if not folder.is_dir():
            continue
        for candidate in sorted(folder.iterdir()):
            match: re.Match[str] | None = SDK_NAME.match(candidate.name)
            if match is None:
                continue
            version: tuple[int, ...] = name_version(match.group(1))
            if best is None or version > best_version:
                best = candidate
                best_version = version
    if best is None:
        raise RuntimeError('the harness builds macOS against the macOS 15 SDK and found no MacOSX15*.sdk in '
                           + ', '.join(str(folder) for folder in folders)
                           + '; install the Command Line Tools for macOS 15, or set ' + OVERRIDE)
    return best


def sdk_folders() -> list[Path]:
    folders: list[Path] = [Path('/Library/Developer/CommandLineTools/SDKs')]
    selected: subprocess.CompletedProcess[str] = subprocess.run(['xcode-select', '-p'], capture_output=True,
                                                                text=True, check=False)
    if selected.returncode == 0 and selected.stdout.strip():
        folders.append(Path(selected.stdout.strip()) / 'Platforms/MacOSX.platform/Developer/SDKs')
    return folders


def pinned_sdk() -> Path:
    return choose(sdk_folders(), os.environ.get(OVERRIDE, ''))


def sdk_version(sdk: Path) -> str:
    """The SDK's own version (SDKSettings.json's Version, as xcrun
    --show-sdk-version prints it); xcrun --sdk cannot read the Command Line
    Tools' extra SDKs."""
    settings: Path = sdk / 'SDKSettings.json'
    if settings.exists():
        version: object = json.loads(settings.read_text(encoding='utf-8')).get('Version', '')
        if isinstance(version, str) and version:
            return version
    return subprocess.check_output(['xcrun', '--sdk', str(sdk), '--show-sdk-version'], text=True).strip()


def pinned_sdk_version() -> str:
    return sdk_version(pinned_sdk())


if __name__ == '__main__':
    # --version prints the pinned SDK's version (gui_forms tools/sdk_manifest.py), else its path.
    print(pinned_sdk_version() if '--version' in sys.argv[1:] else pinned_sdk())
