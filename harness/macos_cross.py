#!/usr/bin/env python3
"""A product's macOS build on the Linux build host, and its run on a Mac.

Owner ruling, 2026-12-23 (option 1): in CI the NUC builds every macOS target and GitHub's hosted
Macs only run what it built. harness-native.yml's macos-arm64 build runs on the Linux build host,
against STXlib's generated macOS declarations (STXlib cmake/macos-from-linux.cmake, the Go method:
no Apple header, stub, module data or library is read there), with the declaration-built runtime
(build_declared_macos_runtimes.py) and the gf1 ld64.lld for linux-x64; its macos-run job then runs,
on a Mac, the steps the product's build command recorded, and compiles nothing.

  macos_cross.py stxlib --into DIR
      STXlib at toolchain.lock's [macos_declarations] commit, checked out at DIR (kept while it is
      that commit); prints DIR.
  macos_cross.py prepare --runtime DIR [--github-env]
      on the build host: STXlib (as stxlib, in <workspace>/.ci/macos-cross/stxlib), the toolchain's
      directory of programs (the pinned clang's and the gf1 ld64.lld; pinned_lld.py fails while the
      linker is unpublished, and nothing links with a stock ld64.lld), the fixed root (link), and an
      empty job record. DIR must be a declaration-built runtime of the same STXlib commit.
      --github-env writes, for the job's later steps:
        GUI_FORMS_MACOS_TARGET  arm64: GUI.Forms' tools/build_sdk.py and a product's build read it
        STXLIB_SOURCE           the STXlib checkout, whose cmake/macos-from-linux.cmake is the toolchain
        STXMAC_RUNTIMES_PREFIX  DIR
        STXMAC_LLVM_BIN         the directory of programs
        GUI_FORMS_LLVM_RUNTIME  DIR (the runtime the SDK carries)
        GUI_FORMS_HOST_LLVM_RUNTIME  the build host's own pinned Linux runtime (pinned_runtime.py install),
                                with which GUI.Forms' tools/build_sdk.py builds the build-time tools natively
        HARNESS_MACOS_ROOT      the fixed root, through which every tree is configured
        HARNESS_MAC_JOB         the job record's directory (job.json, pack.txt)
  macos_cross.py tsan --runtime DIR [--github-env] [--jobs N]
      on the build host, after prepare: the ThreadSanitizer variant of the declaration-built runtime
      DIR (build_declared_macos_runtimes.py --sanitizer thread) at
      <workspace>/.build/sanitizer-runtimes/<DIR's name>-tsan, kept while its stamp names the
      variant's recipe digest and DIR's STXlib commit, and added to the job's pack.txt, so a Mac's
      TSan runs link what the build host built. --github-env writes GUI_FORMS_TSAN_LLVM_RUNTIME.
  macos_cross.py job [--ctest TREE]... [--pack PATH]...
      records, in HARNESS_MAC_JOB, a CTest run of each TREE (a build tree, relative to the
      workspace) and the paths the Mac needs (each TREE, and each --pack path). A product's build
      command calls it, or record_ctest(), in place of running its tests.
  macos_cross.py link
      the fixed root, on both machines: /tmp/macos-nuc/src is a link to the workspace and
      /tmp/macos-nuc/python3 one to this Python, so the paths CMake and CTest recorded on the build
      host hold on the Mac, whose workspace has the same checkouts at the same commits.
  macos_cross.py pack --out FILE [--list FILE] [PATH...]
      the paths (relative to the workspace; --list reads them from pack.txt) as one tar, without
      objects, static archives or Ninja's logs.
  macos_cross.py run --job FILE
      on the Mac: link, then each recorded step in order; the first failure stops the run. A step
      whose program is a compiler or a build is refused: the Mac runs what the build host built.

The job record is the one GUI.Forms' tools/ci_build.py --testhost-job writes: {"steps": [{"name",
"argv", "cwd", "env"}]}. Standard library only; Python 3.11 or later.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tarfile

HERE: Path = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import build_declared_macos_runtimes  # noqa: E402
import macos_runtime_manifest  # noqa: E402
import runtime_recipe  # noqa: E402

FIXED: Path = Path('/tmp/macos-nuc')
ROOT_LINK: Path = FIXED / 'src'
PYTHON_LINK: Path = FIXED / 'python3'
ARCH: str = 'arm64'
JOB_NAME: str = 'job.json'
PACK_NAME: str = 'pack.txt'
# Objects and archives stay on the build host: the Mac runs programs, scripts and CTest.
PACK_EXCLUDED_SUFFIXES: tuple[str, ...] = ('.o', '.a', '.obj', '.ninja_log', '.ninja_deps')
# Programs a Mac step may not run: it would compile or build, which only the build host does.
BUILDING_PROGRAMS: frozenset[str] = frozenset(('cc', 'c++', 'clang', 'clang++', 'gcc', 'g++', 'ld', 'ld64.lld',
                                               'ninja', 'make', 'xcodebuild', 'swiftc', 'xcrun'))


class CrossError(RuntimeError):
    """A step that cannot go on; the message says why."""


def say(text: str) -> None:
    print('macos_cross: ' + text, flush=True)


def workspace() -> Path:
    """The folder holding the product's and the harness's checkouts (HARNESS_WORKSPACE, else here)."""
    result: Path = Path(os.environ.get('HARNESS_WORKSPACE') or os.getcwd()).resolve()
    return result


def job_directory() -> Path:
    value: str = os.environ.get('HARNESS_MAC_JOB', '')
    if not value:
        raise CrossError('HARNESS_MAC_JOB is unset: macos_cross.py prepare sets it for a macOS cross build')
    return Path(value)


def fixed_path(path: str | Path) -> str:
    """path (relative to the workspace, or under it) as the fixed root names it."""
    given: Path = Path(path)
    if given.is_absolute():
        resolved: Path = given.resolve()
        if resolved.is_relative_to(workspace()):
            given = resolved.relative_to(workspace())
        elif given.is_relative_to(ROOT_LINK):
            return given.as_posix()
        else:
            raise CrossError(f'{path} is outside the workspace {workspace()}: the Mac has no such path')
    result: str = (ROOT_LINK / given).as_posix()
    return result


def relative_path(path: str | Path) -> str:
    """path as the pack names it, relative to the workspace."""
    given: Path = Path(path)
    if given.is_absolute():
        if given.is_relative_to(ROOT_LINK):
            given = given.relative_to(ROOT_LINK)
        else:
            given = given.resolve().relative_to(workspace())
    result: str = PurePosixPath(given.as_posix()).as_posix()
    if result.startswith('..'):
        raise CrossError(f'{path} is outside the workspace')
    return result


def fetch_stxlib(into: Path) -> Path:
    repository, commit = runtime_recipe.macos_declarations()
    head: subprocess.CompletedProcess[str] = subprocess.run(['git', '-C', str(into), 'rev-parse', 'HEAD'],
                                                            capture_output=True, text=True, check=False)
    if head.returncode == 0 and head.stdout.strip() == commit:
        return into
    into.mkdir(parents=True, exist_ok=True)
    url: str = 'https://github.com/' + repository + '.git'
    for command in (['git', 'init', '-q', str(into)],
                    ['git', '-C', str(into), 'fetch', '-q', '--depth', '1', url, commit],
                    ['git', '-C', str(into), 'checkout', '-q', '--force', 'FETCH_HEAD']):
        subprocess.run(command, check=True)
    return into


def link() -> None:
    FIXED.mkdir(parents=True, exist_ok=True)
    path: Path
    target: Path
    for path, target in ((ROOT_LINK, workspace()), (PYTHON_LINK, Path(sys.executable))):
        if path.is_symlink() or path.exists():
            path.unlink()
        path.symlink_to(target)
    say(f'{ROOT_LINK} -> {workspace()}, {PYTHON_LINK} -> {sys.executable}')


def check_runtime(runtime: Path) -> None:
    """runtime is a declaration-built runtime of toolchain.lock's STXlib commit."""
    if not macos_runtime_manifest.declared(runtime):
        raise CrossError(f'{runtime} is not a declaration-built macOS runtime ({macos_runtime_manifest.DECLARED_STAMP})')
    wanted: str = macos_runtime_manifest.DECLARED_SDK_PREFIX + runtime_recipe.macos_declarations()[1]
    built: str = macos_runtime_manifest.declared_sdk(runtime)
    if built != wanted:
        raise CrossError(f'{runtime} was built from {built}, not toolchain.lock\'s {wanted}')


def prepare(runtime: Path, github_env: bool) -> dict[str, str]:
    work: Path = workspace() / '.ci' / 'macos-cross'
    runtime = runtime.resolve()
    check_runtime(runtime)
    stxlib: Path = fetch_stxlib(work / 'stxlib')
    # The build host's own runtime, for the native build-time tools (GUI.Forms cmake/HostTools.cmake).
    host_directory: str = runtime_recipe.host_directory()
    host_runtime: Path = workspace() / '.build' / 'toolchain' / host_directory
    if not (host_runtime / 'runtime-manifest.json').is_file():
        subprocess.run([sys.executable, '-B', str(HERE / 'pinned_runtime.py'), 'install', '--directory', host_directory,
                        '--prefix', str(host_runtime)], check=True)
    programs: Path = build_declared_macos_runtimes.program_directory(work / 'bin')
    link()
    job: Path = workspace() / '.ci' / 'mac-job'
    job.mkdir(parents=True, exist_ok=True)
    (job / JOB_NAME).write_text(json.dumps({'steps': []}, indent=1) + '\n', encoding='utf-8')
    (job / PACK_NAME).write_text('', encoding='utf-8')
    settings: dict[str, str] = {'GUI_FORMS_MACOS_TARGET': ARCH, 'STXLIB_SOURCE': str(stxlib),
                                'STXMAC_RUNTIMES_PREFIX': str(runtime), 'STXMAC_LLVM_BIN': str(programs),
                                'GUI_FORMS_LLVM_RUNTIME': str(runtime), 'GUI_FORMS_HOST_LLVM_RUNTIME': str(host_runtime),
                                'HARNESS_MACOS_ROOT': str(ROOT_LINK),
                                'HARNESS_MAC_JOB': str(job)}
    name: str
    for name, value in settings.items():
        say(f'{name}={value}')
    environment_file: str = os.environ.get('GITHUB_ENV', '')
    if github_env and environment_file:
        with open(environment_file, 'a', encoding='utf-8') as stream:
            for name, value in settings.items():
                stream.write(f'{name}={value}\n')
    return settings


SANITIZER_RUNTIMES: str = '.build/sanitizer-runtimes'


def tsan(runtime: Path, github_env: bool, jobs: int) -> Path:
    """The ThreadSanitizer variant of runtime, built beside it on the build host (the module's note)."""
    runtime = runtime.resolve()
    check_runtime(runtime)
    directory: str = runtime_recipe.sanitized_directory(runtime.name, 'thread')
    variant: Path = workspace() / SANITIZER_RUNTIMES / directory
    key: str = runtime_recipe.digest(directory)
    stamp: Path = variant / macos_runtime_manifest.DECLARED_STAMP
    current: bool = (stamp.is_file() and json.loads(stamp.read_text(encoding='utf-8')).get('key') == key
                     and macos_runtime_manifest.declared_sdk(variant) == macos_runtime_manifest.declared_sdk(runtime)
                     and (variant / 'runtime-manifest.json').is_file())
    if current:
        say(f'{variant} is current ({key})')
    else:
        work: Path = workspace() / '.ci' / 'macos-cross'
        stxlib: Path = fetch_stxlib(work / 'stxlib')
        programs: Path = Path(os.environ.get('STXMAC_LLVM_BIN') or build_declared_macos_runtimes.program_directory(
            work / 'bin'))
        subprocess.run([sys.executable, '-B', str(HERE / 'build_declared_macos_runtimes.py'), '--stxlib', str(stxlib),
                        '--prefix', str(variant), '--work', str(work / 'runtimes-work'), '--llvm-bin', str(programs),
                        '--key', key, '--jobs', str(jobs), '--sanitizer', 'thread', '--runtimes', str(runtime)],
                       check=True)
    add_steps([], [str(variant)])
    say(f'GUI_FORMS_TSAN_LLVM_RUNTIME={variant}')
    environment_file: str = os.environ.get('GITHUB_ENV', '')
    if github_env and environment_file:
        with open(environment_file, 'a', encoding='utf-8') as stream:
            stream.write(f'GUI_FORMS_TSAN_LLVM_RUNTIME={variant}\n')
    return variant


def toolchain_options() -> list[str]:
    """The configure options of a product tree built for macOS on the build host (prepare's settings)."""
    unset: list[str] = [name for name in ('STXLIB_SOURCE', 'STXMAC_RUNTIMES_PREFIX', 'STXMAC_LLVM_BIN')
                        if not os.environ.get(name)]
    if unset:
        raise CrossError('the macOS cross build needs ' + ', '.join(unset) + ': run harness/macos_cross.py prepare')
    stxlib: Path = Path(os.environ['STXLIB_SOURCE'])
    result: list[str] = ['-DCMAKE_TOOLCHAIN_FILE=' + (stxlib / 'cmake/macos-from-linux.cmake').as_posix(),
                         '-DSTXMAC_ARCH=' + ARCH,
                         '-DSTXMAC_RUNTIMES_PREFIX=' + os.environ['STXMAC_RUNTIMES_PREFIX'],
                         '-DSTXMAC_LLVM_BIN=' + os.environ['STXMAC_LLVM_BIN']]
    return result


def checked_step(step: dict[str, object]) -> list[str]:
    """A recorded step's argv; CrossError when its program would compile or build on the Mac."""
    argv: object = step.get('argv')
    if not isinstance(argv, list) or not argv or not all(isinstance(part, str) for part in argv):
        raise CrossError(f'step {step.get("name", "")!r} has no argv')
    program: str = PurePosixPath(argv[0]).name
    building: bool = program in BUILDING_PROGRAMS or (program == 'cmake' and '--build' in argv)
    if building:
        raise CrossError(f'step {step.get("name", "")!r} runs {program}: the Mac runs what the build host built')
    return [str(part) for part in argv]


def add_steps(steps: list[dict[str, object]], packed: list[str]) -> None:
    """Append steps and packed paths to the job record prepare started."""
    directory: Path = job_directory()
    record: dict[str, object] = json.loads((directory / JOB_NAME).read_text(encoding='utf-8'))
    recorded: list[dict[str, object]] = list(record.get('steps', []))  # type: ignore[arg-type]
    step: dict[str, object]
    for step in steps:
        checked_step(step)
        recorded.append(step)
    record['steps'] = recorded
    (directory / JOB_NAME).write_text(json.dumps(record, indent=1) + '\n', encoding='utf-8')
    lines: list[str] = [line for line in (directory / PACK_NAME).read_text(encoding='utf-8').splitlines() if line]
    path: str
    for path in packed:
        name: str = relative_path(path)
        if name not in lines:
            lines.append(name)
    (directory / PACK_NAME).write_text(''.join(line + '\n' for line in lines), encoding='utf-8')


def record_ctest(tree: str | Path, name: str = '') -> None:
    """Record a CTest run of the build tree (configured through the fixed root) and pack the tree."""
    fixed: str = fixed_path(tree)
    add_steps([{'name': name or 'ctest ' + relative_path(tree),
                'argv': ['ctest', '--test-dir', fixed, '--output-on-failure'], 'cwd': ROOT_LINK.as_posix(),
                'env': {}}], [tree])


def pack(out: Path, list_file: Path | None, trees: list[str]) -> None:
    out = out.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)

    def keep(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
        if info.isfile() and info.name.endswith(PACK_EXCLUDED_SUFFIXES):
            return None
        return info

    names: list[str] = list(trees)
    if list_file is not None:
        names.extend(line for line in list_file.read_text(encoding='utf-8').splitlines() if line)
    if not names:
        raise CrossError('nothing to pack')
    with tarfile.open(out, 'w') as archive:
        tree: str
        for tree in names:
            path: Path = workspace() / relative_path(tree)
            if not path.exists():
                raise CrossError(f'no {path}')
            archive.add(path, arcname=relative_path(tree), filter=keep)
    say(f'{out}: {out.stat().st_size >> 20} MB')


def run(job: Path) -> None:
    link()
    record: dict[str, object] = json.loads(job.read_text(encoding='utf-8'))
    steps: list[dict[str, object]] = list(record.get('steps', []))  # type: ignore[arg-type]
    say(f'{len(steps)} steps from {job}')
    index: int
    step: dict[str, object]
    for step in steps:
        checked_step(step)
    for index, step in enumerate(steps, 1):
        argv: list[str] = checked_step(step)
        environment: dict[str, str] = dict(os.environ)
        environment.update({str(name): str(value) for name, value in dict(step.get('env') or {}).items()})
        print(f'== {index}/{len(steps)} {step.get("name", "")}: ' + ' '.join(argv), flush=True)
        completed: subprocess.CompletedProcess[bytes] = subprocess.run(argv, cwd=str(step.get('cwd') or ROOT_LINK),
                                                                       env=environment, check=False)
        if completed.returncode != 0:
            raise CrossError(f'step {index} ({step.get("name", "")}) exited {completed.returncode}')
    say('every step passed')


def main(argv: list[str]) -> int:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(description=(__doc__ or '').split('\n')[0])
    commands = parser.add_subparsers(dest='command', required=True)
    stxlib = commands.add_parser('stxlib')
    stxlib.add_argument('--into', type=Path, required=True)
    prepare_parser = commands.add_parser('prepare')
    prepare_parser.add_argument('--runtime', type=Path, required=True)
    prepare_parser.add_argument('--github-env', action='store_true')
    tsan_parser = commands.add_parser('tsan')
    tsan_parser.add_argument('--runtime', type=Path, required=True)
    tsan_parser.add_argument('--github-env', action='store_true')
    tsan_parser.add_argument('--jobs', type=int, default=4)
    job = commands.add_parser('job')
    job.add_argument('--ctest', action='append', default=[])
    job.add_argument('--pack', action='append', default=[])
    commands.add_parser('link')
    pack_parser = commands.add_parser('pack')
    pack_parser.add_argument('--out', type=Path, required=True)
    pack_parser.add_argument('--list', type=Path, default=None)
    pack_parser.add_argument('trees', nargs='*')
    run_parser = commands.add_parser('run')
    run_parser.add_argument('--job', type=Path, required=True)
    arguments: argparse.Namespace = parser.parse_args(argv)
    try:
        if arguments.command == 'stxlib':
            print(fetch_stxlib(arguments.into.resolve()))
        elif arguments.command == 'prepare':
            prepare(arguments.runtime, arguments.github_env)
        elif arguments.command == 'tsan':
            tsan(arguments.runtime, arguments.github_env, arguments.jobs)
        elif arguments.command == 'job':
            tree: str
            for tree in arguments.ctest:
                record_ctest(tree)
            add_steps([], arguments.pack)
        elif arguments.command == 'link':
            link()
        elif arguments.command == 'pack':
            pack(arguments.out, arguments.list, arguments.trees)
        else:
            run(arguments.job)
    except (CrossError, ValueError, subprocess.CalledProcessError) as error:
        print('macos_cross: ' + str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
