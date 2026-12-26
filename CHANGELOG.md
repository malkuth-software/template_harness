# Changelog

The harness's release notes. `docs/contract.md` lists what products run or
import; a change to it is recorded under "Breaking changes", naming the old
and new form. Provisional rows there may change without an entry.

## Unreleased

### Breaking changes
- The macOS ThreadSanitizer runtime variant (`llvm-23.1.7-macos14-tsan`) is
  declaration-built on the Linux build host:
  `build_declared_macos_runtimes.py --sanitizer thread --runtimes DIR`, or
  `macos_cross.py tsan` (harness-native.yml input `macos_tsan_runtime`), so a
  Mac's TSan runs link bytes the build host made. Its recipe digest changes.
  Removed: `build_macos_runtimes.py --sanitizer`; the Mac-host recipe builds no
  variant.
- The macOS hand-over is schema 2: its description holds `checks`, which the
  packager writes with the new `handover-check` command and the worker runs
  on the installed application, carrying their scripts under `checks/`. A
  schema 1 worker refuses a schema 2 hand-over. Old form: schema 1, no checks.
  Removed: the `iconutil` stand-in and the harness's `.icns` writer, and
  `tapeout.py`'s `--trial`, `compare --compiler-cache` and the store's claims.
- One host builds every tapeout target and every application over them; its
  cache is the store. The tapeout configuration is schema 2, without
  `[store]`, `[targets.*] builder` and `[toolchain] native_runtime`; a
  schema 1 file is refused with what to remove. Removed: `tapeout.py publish`,
  `prune --store --keep`, the shared store over ssh and rsync
  (`tapeout_store.Store`, `split_location`), the `apple_sdk` field of an
  entry's record, the Mac's own tools part, and the Windows-host branches.
  Old form: each target named a builder, other hosts fetched entries from a
  store at `host:/path`, and a Mac kept its own tools.
- `tapeout.py prune [--keep N]` keeps the N newest entries of each part and
  target (default 3) and nothing else decides. Old form: the cache dropped
  its least recently used entries beyond `[cache] limit_gib`, which is gone.
- An application's in-house script (`tapeout_app.main`) with no `--target`
  builds every platform of the application in turn and fails at the end
  naming those that failed; `--build` and `--output` need `--target`. Each
  target ensures its tapeout first, building a missing one. Removed:
  `tapeout.Options.may_build`. Old form: `--target` defaulted to the host's
  platform and the build stopped when the tapeout was missing.
  `docs/tapeout-setup.md` sets up the build host.
- `tapeout.py key` is removed (it had no caller), and so are the
  `HARNESS_MACOS_SDK` pass-through into a tapeout's build and
  `tapeout_store.problems_of`: an entry's record is written from its files and
  the entry renamed into place whole, so a use reads the record and not every
  byte, and a directory without a whole record is removed and built again.
  Each configured clone keeps `refs/tapeout/<commit>` for every commit a build
  borrows, and `prune --apply` removes those no kept entry was built from;
  `--keep` is at least 1. Two runs of an application's build for one target
  from one checkout take turns at `<build folder>.lock`.
- `tapeout.py compare` is removed: with one host building every target it
  could only build an entry again where it was built. Two finished programs
  are still compared with GUI.Forms' `tools/compare_builds.py`.
- macos-arm64 is built on the Linux build host and run on a Mac (owner
  ruling, 2026-12-23). `harness-native.yml` refuses a Mac as `runner` for
  `macos-arm64`: pass the build host (`vars.LINUX_X64_RUNNER`, else
  `ubuntu-24.04`) and the Mac as the new `mac_runner` (default `macos-15`).
  The build command builds and records its tests for the Mac
  (`harness/macos_cross.py job --ctest TREE`, or `record_ctest`) instead of
  running them, and configures through `HARNESS_MACOS_ROOT`; the new
  `macos-run` job runs the record there. Old form: the whole build and its
  tests ran on `macos-15`. The macOS runtime's recipe digest is now the
  declaration-built runtime's (`toolchain.lock` `[macos_declarations]`), so
  `llvm-runtimes-23.1.7-rt1`'s macOS asset is no longer pinned; the Mac recipe
  keeps a digest of its own (`runtime_recipe.MAC_HOST_RECIPE`) for the
  Mac-host proofs. `runtime-release.yml` lost its `stxlib` input: the lock
  names the commit.
- Windows builds no longer use MSYS2 (owner, 2026-12-06).
  `harness/windows_toolchain.json` (schema 2) pins, for each Windows host
  architecture (`x64`, `arm64`), the official release archives of LLVM
  22.1.8 (`clang+llvm-22.1.8-<arch>-pc-windows-msvc.tar.xz`), CMake 4.4.4,
  Ninja 1.13.2 and ccache 4.14.1 by size and sha256, all native programs of
  the host. `windows_toolchain.py restore` extracts them under
  `<workspace>/.toolchain/windows-<arch>-<digest>/` and puts each tool on
  `PATH`; `windows_toolchain.py key` names the Actions cache of that
  extraction, and the new composite action `.github/actions/windows-tools`
  runs both. Old form: `restore` downloaded the CLANG64 tree GUI.Forms
  published (`gui-forms-toolchain-windows-x64.tar.zst`, named by
  `windows_toolchain_release.json`), wrote `msys2.cmd` and `MSYSTEM`, and on
  arm64 added `windows_llvm_native.json`'s LLVM. Removed: the `pack`,
  `fetch-recorded` and `ready` commands, `windows_toolchain_release.json`,
  `windows_llvm_native.json`, the `<env_prefix>_PACKAGE_WINDOWS_TOOLCHAIN`
  switch, and `publish_cache.py`'s toolchain upload beside a Windows cache.
  A cache manifest's `toolchain` record now holds `spec_sha256`, `arch`,
  `llvm`, `compiler_sha256`, `root` and the tool archive names.
- A Windows job runs its steps with `shell: bash` (the runner's Git Bash);
  `harness-native.yml`'s `shell` input is `bash` on every host, and the
  example's job is `native (windows-2022, windows-x64, bash)`. Old form:
  `'msys2 {0}'`.
- `project.py` drops `toolchain_repository` and `toolchain_asset_prefix`; a
  project file's `[toolchain]` table is ignored, and `projects/*.toml` no
  longer carry one.
- `compiler_identity.py` hashes `windows_toolchain.json` into the Windows
  `environment` output in place of `pacman -Q`, and
  `build_environment.py`'s shell script spells Windows `PATH` entries as Git
  Bash does itself (no `cygpath`).
- LLVM 23.1.7 replaces 22.1.8 (owner, 2026-12-06). The toolchain files lose
  their version: `harness/cmake/llvm22.cmake` is now `llvm.cmake`, and
  `llvm22-check-linker.cmake`, `llvm22-lld-name.cmake`,
  `llvm22-macos-sdk.cmake`, `llvm22-windows-arm64.cmake` and
  `llvm22-windows-target.cmake` are `llvm-check-linker.cmake`,
  `llvm-lld-name.cmake`, `llvm-macos-sdk.cmake`, `llvm-windows-arm64.cmake`
  and `llvm-windows-target.cmake`. `macos_runtime_manifest.VERSION` and the
  source checksum name 23.1.7, so the runtime recipe digest changes;
  `toolchain.lock` pins `llvm-runtimes-23.1.7-rt1` (macOS 14 and both glibc
  runtimes, glibc 2.39) and `lld-23.1.7-gf1` (five patches; 87e5d3898c2d is
  in 23.1.7; `--version` "gf1 LLD 23.1.7").
  `windows_toolchain.json` names LLVM's own 23.1.7 archives for both Windows
  hosts (digests and sizes from the GitHub release). Linux builds compile with LLVM's
  own release archive (`LLVM-23.1.7-Linux-X64.tar.zst`,
  `LLVM-23.1.7-Linux-ARM64.tar.zst`), sha256-pinned in `[linux_llvm.*]` of
  `toolchain.lock` and installed by the new `harness/linux_llvm.py`
  (coordinator ruling, 2026-12-06), since apt.llvm.org serves only branch
  snapshots: `install_linux_ci_packages.sh` no longer adds apt.llvm.org and
  ends by running `linux_llvm.py install`, which names the prefix
  `/usr/lib/llvm-23` and its programs `<program>-23`; the project files'
  package tables name no LLVM package, and the AST reader's bindings come
  from `linux_llvm.py bindings`. Each Linux job keeps the trimmed install
  (about 3 GB of the archive's 12) in actions/cache under
  `linux_llvm.py cache-key` (machine, archive sha256, trim recipe), restored
  before the install and saved after a miss outside pull requests; a restored
  tree is used only when its recorded tree digest checks, so a job downloads
  the 1.2 GB archive only on a miss. Every 22 path and Homebrew keg is 23
  (`llvm@23`, `lld@23`). `win_syntax_check.py` expects libc++ 230107.

### Changed
- `harness-state-machines.yml` tests the AST reader with
  `HARNESS_AST_READER=json` and no longer runs `linux_llvm.py bindings`
  (coordinator ruling, 2026-12-06: the pinned toolchain packages carry no
  libclang). The libclang backend and `bindings` remain for developer
  machines.
- macOS builds use the macOS 15 SDK, not the newest (owner ruling,
  2026-12-04; the 26 SDK gives apps the macOS 26 window design):
  `llvm22.cmake` takes the newest `MacOSX15.x.sdk` in the Command Line Tools'
  or the selected Xcode's SDKs folder (`llvm22-macos-sdk.cmake`) and stops
  when there is none, with no fallback; `HARNESS_MACOS_SDK` names another SDK
  folder. `build_macos_runtimes.py`, `cache_manifest.py`'s `sdk_version`,
  `compiler_identity.py` and `build_environment.py`'s cache check read the
  same SDK (`macos_sdk.py`) instead of `xcrun --show-sdk-version`, so a
  cache's SDK is the build's. The minimum OS stays 14.0. Tests:
  `harness/test_macos_sdk.py`. The macOS CI jobs (bootstrap, runtime-release,
  harness-native) set `DEVELOPER_DIR` to Xcode 16.4 (SDK 15.5) on the
  `macos-15` image, whose default Xcode may move to 26.

### Added
- `harness/tapeout.py`: GUI.Forms, stx and STXlib built once for a target,
  stored under a key that names what decides the bytes and never the host,
  and fetched by every other host (`key`, `ensure`, `publish`, `compare`,
  `status`, `prune`). `harness/tapeout_app.py` builds an application over the
  stored SDK and fails when a toolkit source was compiled. The local builds'
  path; CI is unchanged (`docs/adopting.md`, "One tapeout for every
  application"). A macOS application is compiled from the entry's own
  declarations on any building host, with no Apple SDK. Each part and target
  is built in one kept folder on its named builder, which git moves to a new
  commit and Ninja rebuilds incrementally; the C++ runtime of a macOS or
  Windows target is an entry of its own, and each entry records how many files
  its build compiled, from Ninja's logs. The store is a directory reached with
  ssh and rsync. An application's in-house build folder is kept too.
- `harness-macos-package.yml` and `harness/macos_worker.py`: Apple's tools
  sign and wrap a macOS application on a GitHub runner from a finished build.
  `harness/macos_package.py` writes what is handed over and
  `harness/macos_release.py` sends it through a draft release and collects
  the packages.
- The house rule `HS-function-object` (`claude/rules/house.json`, owner
  2026-12-13): in STXlib's public headers (`include/stxlib/*.hpp`), every
  free function of namespace `stxlib` and its nested namespaces other than
  `detail` is a function object, so STXlib's names win over std's when used
  unqualified. SushiStyle 0.2.0 reads a rule's new `paths` key, globs
  relative to the project root that limit which files the rule checks.
- `[bootstrap] smoke_if_supported`: arguments appended to the smoke command
  only when its script names them. GUI.Forms' project passes `--defer-gates`,
  so the bootstrap smoke build no longer runs GUI.Forms' source gates (CERT
  tidy, analyser, STXC passes), which `ci_build.py` runs on linux-x64 in any
  GitHub run and which outlasted the job's 50 minutes.
- `publish_cache.py --tag TAG [--inputs FILE] [--asset FILE ...]` (from the
  devkit) and the release tag rule (`release_tag`): a tag is `build-<sha>`,
  the tested source commit, or the project's declared named release,
  `ci.release_tag_prefix` followed by the full commit the build recorded as
  `revision` in `ci.release_tag_record` (the devkit: `gf-<GUI.Forms sha>`
  from `.ci/gui_forms-resolved.json`). Any other tag is refused, and the tag
  must still point at the tested source commit. The two `ci` fields go
  together and may be left out (only `build-<sha>` is then accepted).
- `harness/pinned_toolchain.py` and `[toolchain."<host>"]` tables in
  `toolchain.lock` for seven hosts (owner, 2026-12-06: CI imports built
  packages from the toolchain repository, 350 MB at most): our own
  `llvm-23.1.7-gf1-<host>.tar.zst` from malkuth-software/toolchain-cache,
  pinned by SHA-256, size and patch-set digest, with `published`, `path`,
  `install` and `cache-key`. `linux_llvm.py` uses the package for its host
  once its table is filled; LLVM's official archive is the fallback while
  the tables hold `PLACEHOLDER`. Tests: `test_pinned_toolchain.py`.
- macOS CI compiles with our published `llvm-23.1.7-gf1-macos-arm64` package
  (238 MB unpacked, `[toolchain."macos-arm64"]` filled): `harness-native.yml`,
  `bootstrap.yml` and `runtime-release.yml` key an actions/cache on its
  SHA-256 (`pinned_toolchain.py cache-key`), restore it, put
  `pinned_toolchain.py path`'s `bin` first on `PATH`, and save on a miss
  outside pull requests, instead of Homebrew's `llvm@23` and `lld@23`.
  `test_pinned_toolchain.py` T6 holds every installing job to that order.

- windows-arm64 (`aarch64-pc-windows-msvc`, owner 2026-12-05): the platform
  `windows-arm64` in every platform list (`bootstrap.py`, `project.py`'s
  `[bootstrap.<platform>]`, `restore_local.py`, `lockstep.py`,
  `bootstrap_proof.py`, `build_environment.py`, `fetch_sdk.py`).
  `windows_target.py` names the Windows target (triple, processor, machine
  names) from `HARNESS_WINDOWS_ARCH` or `<env_prefix>_WINDOWS_ARCH`, else a
  Windows host's native machine through `IsWow64Process2`, never an
  emulated Python's `platform.machine()` (which says `AMD64` on an arm64
  host); other hosts default to x64 as before. `windows_toolchain.py
  restore` on an arm64 host also restores the pinned native LLVM
  (`windows_llvm_native.json`: LLVM's official
  `clang+llvm-22.1.8-aarch64-pc-windows-msvc.tar.xz`, sha256 and size
  pinned; only `bin/` and `lib/clang/` kept), puts its `bin/` first in the
  msys2 login shell (`etc/profile.d/harness-native-llvm.sh`) and sets
  `<env_prefix>_WINDOWS_LLVM_BIN`; every restore sets
  `HARNESS_WINDOWS_NATIVE_ARCH`. The compiler cache is named by the target
  (`gui-forms-cache-windows-arm64.tar.gz`); the toolchain archive keeps
  `windows-x64`, the platform of its programs. `cmake/llvm22-windows-target.cmake`
  sets the triple and `CMAKE_SYSTEM_PROCESSOR`, and `CMAKE_SYSTEM_NAME` for
  every build but x64 on an x64 host (CMake keeps a toolchain's processor
  only with a system name; a native arm64 build sets `CMAKE_CROSSCOMPILING`
  FALSE); `cmake/llvm22-windows-arm64.cmake` is the
  toolchain file for the triple. `win_syntax_check.py --arch arm64`. Tests:
  `harness/test_windows_target.py`, `harness/test_windows_toolchain.py`
  (`NativeCompilerTests`).

### Fixed
- The LLVM runtimes' cache key names only what goes into a runtime
  (`runtime_recipe.py`: the LLVM source, the build options, the target, the
  compiler release, `RECIPE_REVISION`), through `pinned_runtime.py ci`, in
  `harness-native.yml`, `harness-state-machines.yml` and `bootstrap.yml`
  (`.github/scripts/runtime_key.sh`, which keeps the old key for an older
  pinned harness). The compiler identity, which gained the pinned ld64.lld,
  and the product's name had sent every macOS runtime to a cold rebuild,
  past the runtime job's 20 minutes. Tests: `harness/test_pinned_runtime.py`,
  `harness/test_ci_main_coverage.py`.
- `pinned_runtime.py` fetches, checks and installs the runtimes
  `toolchain.lock` pins as `[runtime."<directory>"]` (none yet), as
  `pinned_lld.py` does the linker; the runtime jobs and `restore_local.py
  runtime` take a pinned runtime instead of building it, and build one the
  lock does not pin with a "Runtime not pinned" warning. The
  `runtime-release` workflow builds and packs a release
  (docs/runtime-release.md). The manifest checks accept a published runtime
  by its payload, target and compiler release. Tests:
  `harness/test_pinned_runtime.py`, `harness/test_restore_local.py`.
- `windows_toolchain.py` extraction makes each hard link in the archive a
  file of its own (`separate_hard_links`). MSYS2's `clang.exe` and
  `clang++.exe` are hard links of one file; Windows names a process by the
  link that first loaded the file, so after `clang++` had run, `clang.exe`
  compiled C as C++ ("The CMAKE_C_COMPILER is set to a C++ compiler", stx#16
  stx_skia and the devkit's floor configure). Tests:
  `harness/test_windows_toolchain.py`.
- `projects/gui_forms.toml`: the toolkit profile installs
  `libclang-cpp22-dev`, whose `libclang-cpp.so` GUI.Forms' exception-graph
  extractor links (`/usr/bin/ld: cannot find -lclang-cpp` on Linux: apt.llvm.org's
  `libclang-22-dev` no longer brings it). Tests: `harness/test_project_names.py`.
- `llvm22.cmake` names the lld program by the target triple, not the host
  alone (`harness/cmake/llvm22-lld-name.cmake`): `ld64.lld` on macOS,
  `ld.lld` on Linux and for `*-windows-gnu` (MSYS2 CLANG64), `lld-link` for
  `*-windows-msvc`, and a Windows program's `.exe` no longer fails the
  check (template_harness#30: `…/clang64/bin/ld.lld.exe` was refused).
  The triple is `CMAKE_<LANG>_COMPILER_TARGET`, else clang's
  `-print-target-triple` when Windows is the host or target. Tests:
  `harness/test_lld_name.py`.
- `llvm22-check-linker.cmake` probes the link with a real source in the
  build tree instead of `/dev/null`, which native Windows lacks
  (template_harness#30: "no such file or directory: '/dev/null'"), and
  compares the linker path clang prints as a CMake path (backslashes
  unescaped, case ignored on Windows).
- The whole lld rule is in `llvm22-lld-name.cmake` as functions that take
  the host (`harness_find_lld`, `harness_check_planned_linker`), and every
  path comparison drops a Windows `.exe`: the MSYS2 driver plans
  `…/ld.lld` for `--ld-path=…/ld.lld.exe` (template_harness#30). A
  backslash `HARNESS_LLD` is accepted; the probe's flags split with the
  host's quoting. `harness/test_lld_name.py` runs both files' rules end to
  end under `cmake -P` with stand-in clang and lld for macOS, Linux,
  MSYS2 (Windows paths, CRLF) and MSVC, and refusals of each.

### Added
- `harness/check_unwind_unique.py`: fails on a linked Mach-O whose
  `__unwind_info` lists a function offset twice (`llvm-objdump
  --unwind-info`); `harness-native.yml` runs it after every macOS build
  over `macos_unwind_paths` (the product's checkout by default). Tests:
  `harness/test_check_unwind_unique.py` (fixtures in `harness/testdata/`),
  `harness/test_pinned_lld.py`, `test_lld_name.py` (PinnedLldTests).
- Recorded model-checker runs discharge IC obligations in every product, as
  in STXlib: `harness/ic_record_run.py` (ported from STXlib's
  `tools/ic_record_run.py`) runs a spec's checks and records each run's end
  (pass, fail, error) with the declaration's and sources' hashes; the
  project file's new `model_checks` key names the record, and
  `harness/ic_declarations.py` merges it as it merges deductions, only when
  every run ended as expected and the hashes are current (also without a
  `deductions` key). Source hashes now ignore CRLF line endings, as
  STXlib's do. `docs/ic_declarations.md` section 9. Tests:
  `harness/test_ic_record_run.py`.
- A push to main skips what the merged pull request's run already did on
  the same tree (owner, 2026-11-30: "it runs once on the actual merge and
  once on the pr. so it is actually excess work"). `harness/ci_main_coverage.py`
  (standalone; the same file is in stx and STXlib): `write` records a pull
  request or merge group run's tree; `lookup`, on a push to main only, takes
  it only from an older run of the same workflow in this repository whose
  whole run completed with success (never a cancelled, failed or unfinished
  run, a fork's, a push's, a schedule's or a dispatch's), whose named jobs
  succeeded, which checked out this tree and still holds the named
  artifacts. `example.yml` uses it: a covered push skips python-tests,
  house-style and state-machines. `harness-native.yml` gains two optional
  inputs, `hand_cache_to_main` (a passing pull request or merge group
  uploads its evicted compiler cache and keys as `harness-objects-<platform>`)
  and `main_cache_run` (a covered push saves that cache into main's scope
  under build's key instead of building, unless main's scope lacks the
  installs that run used); without them nothing changes.
- `harness/win_syntax_check.py`: compiles the Windows (`x86_64-pc-windows-msvc`,
  STXlib's own runtime) sources with Homebrew llvm@22's `clang++ -fsyntax-only`
  on a Mac, from flags CMake exports (`stxlib`: STXlib configured through
  GUI.Forms' toolchain; `ci-commands`: the Windows CI's `compile_commands.json`
  or a CI log, with the CI's paths mapped to local checkouts); changed and
  `_WIN32` files by default. Downloads nothing but the CI artifact, links
  nothing. A header that is generated or fetched and missing here is reported
  once as a setup note (exit 2), not as one finding per file. Page:
  `docs/windows-syntax-check.md`.
- A documentation site for adopting and using the harness, for Read the
  Docs: MkDocs (`mkdocs.yml`, the built-in `readthedocs` theme, `mkdocs==1.6.1`
  pinned in `docs/requirements.txt`) over plain Markdown in `docs/`, built
  by `.readthedocs.yaml`. Pages: getting started (`new_app` and the
  bootstrap), the harness (pin, toolchain, lld, caches, bootstrap proof),
  the CI templates and the CI budget, checkpoints and merging, one page per
  FranSushi plugin, troubleshooting, and a reference of every script's
  options; the existing guides join it unchanged in substance. The new
  `docs.yml` workflow runs `mkdocs build --strict`, only when `docs/`,
  `mkdocs.yml` or `.readthedocs.yaml` change.
- SushiCI (`claude/plugins/sushici`), a SushiBuild-style supervisor for
  GitHub CI (owner, 2026-11-30: "it can only be cheaper if it works like
  sushibuild"). The caller prepares a batch directory and starts the Haiku
  `sushi-ci` agent once with the Agent tool in the background (owner: in the
  foreground it "constantly wakes the integrator"); its one wake is the
  completion notification carrying the SUSHICI RESULT block. Every GitHub
  read goes through `sushici.py` (status, wait, triage, log), so the caller
  allows one rule, `Bash(python3 *sushici/scripts/sushici.py *)`; the
  plugin's hook denies the supervisor any direct gh, git or other command,
  cleanly, since a background run can answer no prompt. It sets per-job
  timeouts from recent job durations, checks job by job on intervals it
  picks, waits for every job of a failing head, classifies every failed job
  in one round, fixes stale generated files and cert-err33-c stderr prints
  (through SushiBuild's sushi-fixer), gates, commits, pushes, and returns one
  block that lists every failed job of an escalated head. SushiBuild's hook
  accepts a fixer lock held in a directory above the file, so the lock stays
  in the batch. Not enabled by `new_app`.
- lld of the pinned release on macOS and Linux (owner, 2026-11-29: lld on
  every platform). GUI.Forms' `[linux_packages.toolkit]` installs `lld-22`
  from the same apt.llvm.org repository as `clang-22`; `harness-native.yml`
  and `bootstrap.yml` install Homebrew's `lld@22` beside `llvm@22` (Homebrew
  split lld out of its llvm formulae; `lld@22` is built from the same
  22.1.8 source, SHA-256 `922f1817...`). `harness/compiler_identity.py`
  finds `ld.lld` (Linux) or `ld64.lld` (macOS) beside clang, through
  clang's symbolic link, or in the `lld@22` keg, requires LLD 22.1.8 there,
  adds it to the identity and writes `linker=22.1.8` (`linker=none` without
  one). With lld installed the identity changes, so caches keyed by it start
  over once.

### Breaking changes
- macOS links run the patched ld64.lld `harness/toolchain.lock` pins
  (LLVM 22.1.8 with llvm/llvm-project PR #225055, against duplicate
  `__unwind_info` entries that abort exceptions; `docs/patched-linker.md`),
  not Homebrew's `lld@22`. Old: `llvm22.cmake` found `ld64.lld` beside
  clang or in the `lld@22` keg, or took `HARNESS_LLD`. New: it runs
  `harness/pinned_lld.py`, which fetches the public release asset (through
  `gh`, else plain HTTPS), checks its SHA-256 and caches it under
  `<workspace>/.toolchain/lld/`; any failure stops the configure, with no
  fallback. `HARNESS_LLD` in the environment is refused on macOS;
  `HARNESS_LLD_OVERRIDE` names a local build (checksum-verified, or
  accepted with `HARNESS_LLD_UNPINNED=1` and labelled unpinned).
  `harness-native.yml` no longer installs `lld@22` and caches the linker by
  its SHA-256. `harness/toolchain.lock` pins the published `lld-22.1.8-gf1`
  (`lld-22.1.8-gf1-macos-arm64.tar.xz`, whose `ld64.lld --version` prints
  `gf1 LLD 22.1.8`; release checks accept the vendor prefix).
- `harness/cmake/llvm22.cmake` links with lld of clang's release on macOS
  and Linux (was: the system linker, Xcode's ld or /usr/bin/ld). It finds
  `ld64.lld` or `ld.lld` beside clang, through clang's symbolic link, or in
  Homebrew's `lld@22` keg, never on PATH (`HARNESS_LLD` names another),
  requires its release to equal clang's, passes
  `-fuse-ld=lld --ld-path=<lld>` on every link (and `-adhoc_codesign` on
  macOS), and sets `CMAKE_LINKER` and, on CMake 3.29+, `CMAKE_LINKER_TYPE`.
  The new `harness/cmake/llvm22-check-linker.cmake`, the toolchain's
  `CMAKE_PROJECT_INCLUDE`, stops a configure whose links would run another
  linker. A product installs lld beside clang: every project file's Linux
  package lists now carry `lld-22`; a workflow that installs the toolchain
  itself adds `lld@22` to its `brew install` and `lld-22` to its `apt-get
  install` (old form: `brew install ... llvm@22`; new: `brew install ...
  llvm@22 lld@22`).

### Fixed
- The bootstrap proof reads the pinned harness's current cache and macOS
  runtime lines ("Restored the cache of <tag> and its runtime into ...",
  "The macOS runtime comes with the cache, or ..."), which it had missed
  since the cache bootstrap, failing with "no cache outcome".
- `llvm22-check-linker.cmake` quotes `-###`; unquoted, CMake read `#` as a
  comment and clang refused the bare `-`.
- FranSushi plugin tests on Linux. sushirice's live watchdog tests found
  their fake compilers by the full path in `ps -o comm=`, which Linux gives
  as a 15-character basename, so `test_sigterm_to_wrapper_releases_paused_jobs`
  saw "nothing was paused" and the tests' "nothing left" checks passed
  without looking. They now confirm a basename match from
  `/proc/<pid>/cmdline`. sushiwrap's `anonymize` replaced the user name
  inside a host name that contains it (GitHub's runner on runnervm...),
  leaving `<user>vm...`; it now replaces the longer name first.

### Changed
- No CI job builds cold work inline that a cache job can bring (owner,
  2026-11-30: every job, cold ones included, under the 30-minute budget).
  `harness-native.yml` and `harness-state-machines.yml` gain a `runtime`
  job that builds the C++ runtime (macOS 14 or static Linux) only when its
  cache key has none and saves it, under the keys `build` used before; it
  computes the key, the path and the compiler identity once and passes
  them on, and `build` (or the gate) restores exactly that with
  `fail-on-cache-miss` and never builds the runtime. `bootstrap.yml` gains
  the same job, one per platform and harness whose runtime scripts a
  product's bootstrap runs (`bootstrap_proof.py` writes `runtimes` and
  `runtime_count`, and each matrix entry names its pinned
  `harness_repository` and `harness_commit`); the proof job restores the
  runtime under `bootstrap-macos-runtime-v2-<digest>` or
  `bootstrap-linux-runtime-v2-<arch>-<image>-<digest>` (the digest of the
  pinned harness's runtime scripts) and never builds it
  (`build_macos_runtime` rebuilds the macOS one in that job).
  The proof's warm compiler cache now follows the project file the
  bootstrap reads (the pinned harness's), and `projects/file_manager.toml`
  names `cache_asset_prefix = "file-manager-cache-"`: file_manager
  publishes its compiler cache from its own CI, and its proof restores it
  once its lock pins this change. A push to main that takes a pull
  request's build (`main_cache_run`) also takes that run's installs when
  main's scope lacks them: the pull request hands them on as
  `.ci/handed-installs.tar.gz` in `harness-objects-<platform>`, and
  `main-cache` saves them under build's installs key, so a lock bump builds
  cold once, not twice.
- No CI job's timeout is over 50 minutes (owner, 2026-11-30: "30 minutes is
  the budget. if it goes over 50 minutes this is a problem"). The example's
  and the app template's native jobs drop from 90 to 50 minutes and their
  state-machine gates from 90 to 40; the bootstrap proof drops from 150 to
  50. Recent runs fit: a cold native build (a new lock or compiler) took 17
  to 35 minutes, a bootstrap job at most 44. `docs/ci.md` lists what makes
  each job fit and how the bootstrap's cold dispatch options are handled;
  the new `harness/test_ci_budget.py` fails on any timeout over 50 in the
  workflows or the app template. A product made from the template keeps
  its own `ci.yml` until it takes the change.
- `bootstrap.yml`'s push to main (`bootstrap_proof.py --skip-passed`) now
  leaves a job out only for a receipt from a pull request or merge group run
  whose whole run completed with success (`ci_main_coverage.covering_receipt`);
  before, any trusted run whose job passed counted, a cancelled one included.
- GUI.Forms' Linux toolkit packages add clang-tidy-22, for the CERT
  clang-tidy gate GUI.Forms' `tools/ci_build.py` runs after the plain Linux
  x64 build (`tools/check_cert_tidy.py`, STXC A6 and A7).
- Linux links the harness's own C++ runtime, on every distribution.
  `harness/build_linux_runtimes.py` builds libc++, libc++abi and libunwind
  from the pinned LLVM 22.1.8 as position-independent, hermetic static
  archives for the host's C library (glibc or musl) and architecture, into
  `.build/toolchain/llvm-22.1.8-linux-<arch>-<libc>`. A shared library can
  therefore carry the runtime: a distribution's archives need not be
  position independent (Alpine's libc++abi.a is not). On Linux
  `harness/cmake/llvm22.cmake` now requires `<env_prefix>_LLVM_RUNTIME` and
  the archives, and refuses to configure without them; the distribution's
  packages are only the bootstrap compiler. `harness/linux_runtime_manifest.py`
  records and verifies the payload. `harness-native.yml` gains the
  `linux_runtimes` input (default on) and caches the runtime, keyed on both
  scripts and the compiler identity.
- macOS links its C++ runtime statically, as Linux and Windows do (one
  module per program, owner decision 2026-11-15).
  `harness/build_macos_runtimes.py` builds hermetic static archives of
  libc++, libc++abi and libunwind beside the dylibs. Hermetic means hidden
  visibility, so a shared library that links them exports none of their
  symbols. `harness/macos_runtime_manifest.py` requires and records the
  archives, so a cached runtime tree without them is rebuilt: the cache key
  hashes both scripts. When the archives are present, `harness/cmake/llvm22.cmake`
  links them with `-nostdlib++`, and a program then depends only on system
  libraries. `HARNESS_STATIC_CXX_RUNTIME` reports which runtime was linked.
  A tree with dylibs only still links them through the rpath.
- `claude/` is now where the FranSushi plugins are developed: each plugin
  keeps its tests in `claude/plugins/<name>/tests/`, and
  `harness/test_fransushi.py` runs them with the harness suite. The
  plugins came from `malkuth-software/fransushi` at b428c5e, deprecated as
  of 2026-11-12. `harness/sync_fransushi.py` and `claude/FRANSUSHI.lock`
  are removed (both were provisional); `claude/README.md` records the
  provenance.

### Added
- `[state_machines] expected_compile_failures` in the project file: `[glob,
  reason]` pairs naming translation units meant not to compile, such as
  GUI.Forms' `tests/effect_pass` refusal cases built with its effect-pass
  Clang plugin. Since a unit whose front end fails now fails
  `check_state_machines.py --gate`, those units failed it by design.
  A listed unit in scope runs even without a switch, is never cached, and
  is not analysed; its failure is counted. One that compiles is listed with
  its entry and fails `--gate`, so the list cannot go stale silently.
  `projects/gui_forms.toml` lists the 17 reject cases.
- `harness/ic_declarations.py`: a declaration's `represents` table (each
  state as a condition over the object's members, with `sources`, `build`,
  `assume`, `succeeds` and `untouching`), `identity.state` and
  `identity.tested`; an open obligation records `not_deduced` and
  `covered_by` (the engine blocks that drive it, or the identity's tests),
  and the gate counts them. Additive: schema 1 declarations without them
  read as before. Kept identical to STXlib's copy, whose
  `tools/ic_typestate.py` reads the tables.
- `harness/ic_declarations.py` (provisional): behavioural constraint
  declarations, the IC study's phase IC1. One TOML declaration per component,
  beside its header, states each call's clauses and refusals, the object's
  states and the calls each admits, threads and ownership; `generate` writes
  the header's `// ic:` contract lines, an entry-check header (one predicate
  per clause, which the code calls), a member-manifest column, fuzz block
  stubs and proof obligations; `check` fails on a stale output or an uncalled
  predicate (`docs/ic_declarations.md`). STXlib's allocator, containers and
  files are the first adopters.
- `harness/ic_declarations.py`, additive format of schema 1 (provisional,
  kept identical with STXlib's `tools/ic_declarations.py`): the project
  keys `engine` (the engine's C++ blocks, IC2), `gate`, `gate_run` and
  `deductions` (IC4); `[engine]` tables in a declaration and `engine` on a
  call; a call's `refusal_order` (which refusal wins when several apply);
  obligations as lemmas (`given`, `shows`, `sources`) or structural
  (`untouched`, `paths`, `metadata`), invariants kept by every step
  (`from`, `covers`), and `missing`. A declaration without
  them generates what it did before (`docs/ic_declarations.md` sections 3,
  7 and 8).
- `new_app.sh`/`new_app.ps1` and `harness/new_app.py`: one command to a
  harnessed GUI.Forms app (`docs/new_app.md`). It validates the name and
  derives the names (`docs/adopting.md` §2, checked against every project
  file), commits `projects/<app>.toml` and its names test to this
  repository's `main`, creates the private app repository from
  `templates/app/` pinned to that commit, adds the notes branch and the
  projects repository's tracks, desk and seats, bootstraps the workspace
  (`--in-house`) and runs a first verify (`claude plugin validate`, the
  house checkers). Each step is idempotent and `--dry-run` prints every
  step, repository and path. Remote operations go through `--remote-base`
  (default `https://github.com/malkuth-software`; `file://` bare
  repositories in `harness/test_new_app.py`), and `--create-repo` creates
  the app repository with `gh`.
- `templates/app/`: the example app parameterised (`{{app}}`, `{{App}}`,
  `{{namespace}}`, `{{title}}`, the prefixes), with the PolyForm
  Noncommercial license, `.gitignore`, `CLAUDE.md`, `AGENTS.md`, project
  agents (`<app>-coder`, `-integrator`, `-tedium`), `.claude/settings.json`
  declaring the `fransushi` marketplace at the pin with every plugin but
  sushidelivery enabled, `.sushi/*.json` pointing into the projects clone,
  and a CI workflow calling the reusable workflows at the pin.
  `templates/harness/`, `templates/notes/` and `templates/projects/` hold
  what new_app writes to the other repositories.
- `claude/`: the `fransushi` marketplace with the seven FranSushi plugins,
  copied from the private development repository by
  `harness/sync_fransushi.py --from DIR` (`claude/FRANSUSHI.lock` records
  the source commit, whether it was dirty, and each plugin's version), and
  `claude/rules/house.json`, the single house rule pack: each rule cites
  its HOUSE_STYLE section (current numbering) and has fail and pass
  fixtures. `.github/workflows/plugins.yml` validates it with the Claude
  Code CLI.
- `harness/lock.py bump` also moves the `ref` of every
  `extraKnownMarketplaces` entry in the product's `.claude/settings.json`
  (beside the lock) whose source is the lock's repository, so the plugins
  move with the tools. A product without the file is unaffected.
- `checkpoint/checkpoint.py regenerate <clone>:<branch>`: records one branch
  of regenerated files built on the folded head. The tree moves to it, the
  fold record's head and tree follow, and the fold log (the PR body) names
  it and its commits, so `verify` and `push` run on exactly fold plus
  regeneration. A second one replaces the first; `after-merge` reports it
  like a topic. Before, a regeneration commit on the fold made `verify`
  refuse the tree ("The tree moved since the fold").
- `harness/audit_macos_minimum.py --compiler-plugin NAME --compiler PATH`: a
  compiler plugin is audited as one. The compiler loads it into its own
  process, so its C++ runtime (libc++, libunwind) must be exactly the
  loading compiler's, never a bundled copy; programs and libraries keep the
  @rpath rule, and a plugin keeps the arm64 and macOS 14.0 checks. Found when
  GUI.Forms installed its localizable-literal Clang plugin, which links the
  system libc++ that Homebrew's clang uses, into its SDK.
- `docs/workflow.md`: the default workflow for every harness product (owner,
  2026-10-28). Workers commit locally and never push; the coordinator folds
  their branches with the checkpoint tool, runs a `verify` that covers
  everything CI would reject (static gates, the suite plain, the
  state-machine gate over the change, the suite sanitized), and pushes one
  checkpoint. It records the fold rules (a stack folds as its top branch;
  branches appending to one file are joined first), failed-checkpoint
  handling, the remote-build-host wrapper (content sync, one lock, idle wait
  for GUI tests, per-workspace harness variables, compiler launchers and a
  shared cache), the agent setup, and pitfalls met in practice.
  `docs/adopting.md` §6 now presents the checkpoint tool as the default.
- `harness/clang_ast.py`: the shared AST reader. One tree model (clang AST
  kinds, named roles, unit-local identities, semantic qualified names,
  written arguments) read through the pinned LLVM's libclang, with the
  `-ast-dump=json` reader as the fallback behind the same interface
  (`HARNESS_AST_READER`). On two GUI.Forms units libclang read in a quarter
  of the time (3.4 s against 14.6 s, 4.3 s against 16.9 s). The
  state-machine gate's job installs `python3-clang-22` from apt.llvm.org for
  it, and the toolkit's own run of that job tests both backends.
- `harness/check_loop_branches.py` (Phase E, E2): every conditional inside a
  loop body (`if`, `switch`, `?:`, a standalone `&&` or `||`), classed by
  what its condition reads against the innermost loop: invariant, edge,
  validation, control or data, each with the house style's repair. It reads
  the AST through `clang_ast.py` over a ninja tree's compile database, writes a
  JSON review queue (`--json`) and a short report (`--report`), and matches
  decisions recorded in `[loop_branches] decisions` (optional) by path,
  function and condition text. It never fails a run.
- `harness/check_const_restrict.py` (Phase E, E3): two review queues from the
  same AST. `const`: a pointer or lvalue reference to a non-const object (a
  parameter, local or range-for variable) through which the function only
  reads. `restrict`: a function with a loop that writes through a pointer
  parameter beside other pointer parameters it only reads, none of them
  escaping, ranked by whether the element types may alias; span kernels are
  listed apart (`restrict_span`). Virtual functions, overrides, functions
  whose address is taken and `main` are listed as `signature_bound`.
  Decisions are recorded in `[const_restrict] decisions` (optional) by path,
  function, variable and kind. It never fails a run. Its help gives the
  working form for span kernels (a checked wrapper over an internal helper
  with restricted pointer parameters) and bfft's spelling of the qualifier
  (`__restrict__` on GCC and Clang, which survives macOS's <sys/cdefs.h>;
  `__restrict` on MSVC proper).
- `harness/check_copies.py` (Phase E, E5, the static half): copies and
  allocations of owning types (standard strings and containers,
  std::function, and first-party records holding one, found from the
  records' fields) on repeating paths: `copy_in_loop`, `copy_then_read`,
  `by_value_read`, `allocation_in_loop`, `growth_without_reserve` and
  `returned_into_existing`. Decisions are recorded in `[copies] decisions`
  (optional) by path, function, kind and subject. It never fails a run.
- `clang_ast.Node.parameters`: per call argument, its parameter's type as
  written ("" where unknown), from both readers.
- `.github/workflows/bootstrap.yml`: the bootstrap proof. On Windows, macOS and
  Linux it bootstraps GUI.Forms from an empty directory through the entry a
  person uses, runs the administrator step the bootstrap prints, passes the
  smoke build, and checks that two more bootstraps clone and download nothing
  (`harness/bootstrap_proof.py`, the harness's own CI tool). The job summary
  times each step.
- The bootstrap proof covers every project whose file has a `[bootstrap]`
  table, not only GUI.Forms. `bootstrap_proof.py matrix` skips a project, with
  the reason in the summary, until its notes branch exists and its smoke
  script is on its default branch. A product without a `harness.lock`
  bootstraps with this harness. The downloaded Ubuntu packages are kept in an
  Actions cache, because the Ubuntu mirror once took 34 minutes. The plan
  skips one host, with the reason, when it cannot work there yet, for
  example Linux, when the bootstrap would install the wrong package profile.
- `[bootstrap] linux_packages` (optional): the `[linux_packages]` profile a
  workspace installs on Linux. Without it the bootstrap uses `toolkit`, else
  the project's only profile (`Project.workspace_linux_profile()`). A project
  with several profiles and none named `toolkit` (Pocket Library, Games) must
  name one.
- `harness/lockstep.py`: the local lockstep GUI.Forms. One clone under
  `D:/malkuth` (or `HARNESS_LOCKSTEP_ROOT`) is built once per (commit,
  target, toolchain, features) with `tools/build_sdk.py --features all` into
  `cache/lockstep/gui-forms-<commit>-<target>/`, with one shared ccache in
  CI's layout, and `current-<target>.json` records the active install for
  product builds. `example_app/ci_build.py --gui-forms-prefix DIR` builds
  against such an install. See "Local lockstep builds" in
  `docs/adopting.md`.
- `docs/adopting.md`: the adoption guide a product's own session follows to
  become a harness instance (project file, `harness.lock`, CI, migration off
  GUI.Forms' shims, local work, the gate, a checklist and the pitfalls).
- `harness/test_project_prefixes.py`: no two `projects/*.toml` files have
  overlapping names (project name, `env_prefix`, `build_name`, artifact and
  cache-asset prefixes); a Windows toolchain may be shared only exactly.
- `harness/lock.py` (owner decision 2): `show`, `checkout DIR` and `bump [--to REF]`
  for a product's `harness.lock`, which pins the exact harness commit.
- `.github/actions/harness-checkout`: a composite action that reads
  `harness.lock` and checks the pinned commit out beside the product.
- The bootstrap checks a locked product's harness out at
  `<workspace>/template_harness` and runs the restore and the smoke build
  from it, with its `projects/<name>.toml`.
- `bootstrap.sh` and `bootstrap.ps1` (provisional): set up a workspace for one
  product. They clone or update the product and the notes, with the project's
  notes branch as a worktree, and the private projects repository with
  `--in-house`. They then restore the toolchain and cache and run the
  project's smoke build. `--dry-run` prints every step.
- `harness/restore_local.py`: restores the published Windows toolchain and
  the newest usable compiler cache into a local workspace.
- `project.Project.checkpoint` and `project.Project.bootstrap`: the optional
  `[checkpoint]` and `[bootstrap]` tables, parsed and validated in
  `harness/project.py`.
- Contract rows: `ci_build_steps.SANITIZER_LINK_FLAGS`, the workspace layout
  under `CCACHE_BASEDIR`, the checkpoint tool and the bootstrap (both
  provisional). `docs/contract.md` notes that GUI.Forms keeps
  `tools/sanitizer/lsan.supp`.
- `example_app/`: a GUI.Forms window app built against the pinned GUI.Forms
  source SDK, which `example_app/fetch_sdk.py` fetches, verifies and builds
  for the host into a cache outside the source tree.
- Reusable workflows (`on: workflow_call`) in `.github/workflows/`:
  `harness-native.yml` (one host's toolchain, packages or macOS runtimes,
  compiler cache, cached source-built installs and the product's build
  command), `harness-house-style.yml` and `harness-state-machines.yml`;
  `example.yml` runs them over `example_app/`. A product pins the harness
  in its `harness.lock` (`[harness] repository, commit`).

### Changed
- `.github/workflows/bootstrap.yml` no longer repeats the proof (owner,
  2026-11-03: a cold toolkit build takes about 40 minutes a job). A pull
  request or push runs it only when a bootstrap input changed
  (`bootstrap_proof.py` BOOTSTRAP_INPUTS); the push to main leaves out each
  project and platform that already passed on the same tree, from the
  receipt artifact `bootstrap-receipt-<project>-<platform>-<tree>` a passing
  job uploads (checked as `ci_tree_receipt.lookup` checks GUI.Forms'); a
  project that publishes no compiler cache (file_manager) keeps a warm one
  in an Actions cache keyed by its submodule commits, the compiler and the
  OS, saved only after a passing job (dispatch `cold_build` skips it).
  `ci_tree_receipt` now reads its project only when used, and `lookup`
  takes the producer workflow and artifact name.
- `harness/check_state_machines.py`: a failed generated-header build prints
  the ninja command and ninja's stdout and stderr before it stops the gate;
  before, the output was captured and the reason hidden.
- `.github/workflows/harness-native.yml` saves the object cache only after
  the build and its tests passed (`success()`), no longer after any
  uncancelled run whose compiler step passed: a failed build's cache
  became the newest entry its restore-keys picked (owner, 2026-11-01).
- `projects/gui_forms.toml` names GUI.Forms' loop-branch decisions
  (`[loop_branches] decisions = "tools/loop_branch_decisions.json"`), so
  `check_loop_branches.py` reads them without `--decisions`.
- The bootstrap checks the product's submodules out at the commits it
  records (`git submodule update --init --recursive`), so File Manager's
  `gui_forms/` and `backend/` are there for its smoke build. It does this
  after a clone or a fast-forward only; a checkout left as it is keeps its
  submodules as they are.
- The bootstrap's warning for a root-layout product also checks that the
  checkout ignores `.toolchain/` and `.bootstrap/`. restore_local creates
  them for the Windows toolchain and its downloads
  (`restore_local.TOOLCHAIN_DIRECTORY`, `DOWNLOAD_DIRECTORY`).
- On Linux, `restore_local.py toolchain` (and so the bootstrap) prints the
  Ubuntu package command with `HARNESS_PROJECT=<project file>` in front,
  because `install_linux_ci_packages.sh` reads the package set from it.
  The printed line runs as it stands once the apt directory is filled in.
  It names the project's own package profile: the one `[bootstrap]
  linux_packages` names, else `toolkit` when the project has one, else its only profile (Plan Paint's `paint`). A project with
  several and no `toolkit` gets a placeholder listing them, and one with
  none gets a note.
- `harness/windows_toolchain.py restore` reads the project's `[toolchain]
  repository`, falling back to `GITHUB_REPOSITORY` when it is empty.
- A product may be the workspace root (`source_dir = "."`, File Manager's
  layout): `project.ROOT_SOURCE_DIR`, `Project.at_workspace_root()`, and
  `source_root()` is the workspace itself. The bootstrap clones such a
  product into `DIR` itself and warns about each of `template_harness/`,
  `notes/`, `notes-<branch>/`, `projects/`, `.build/`, `.ccache/` and `.ci/`
  the checkout does not ignore; `checkpoint init` with `tree = "."` clones
  into the workspace in place beside the harness (removing its `.git` again
  if an entry would be overwritten); `lock.py checkout` and the
  harness-checkout action (`product-path: .`) put the harness inside the
  checkout. Other `source_dir` values may no longer hold `.`, `..` or empty
  parts. Tests: `harness/test_root_layout.py`, `harness/test_bootstrap_root.py`,
  the root-layout checkpoint and lock tests.
- Optional project-file fields: `ci.cache_asset_prefix`,
  `ci.pinned_cache_revisions`, `tests.areas_file` and the `[state_machines]`
  table (`Project.has_state_machines`). A tool that needs a missing one
  raises `project.MissingField`, "project <name> has no <field>"; every tool
  still imports (`windows_toolchain.CACHE_NAME` is None without caches), and
  the bootstrap skips the cache restore. `test_project_prefixes` skips an
  absent prefix. GUI.Forms' names are unchanged (`test_project_names`).
- `ci.native_job` may be a template with `{platform}` that a job's whole name
  must equal (`"{platform}"` for a matrix job named by its platform);
  without `{platform}` it is the job-name prefix as before.
  `Project.native_job_matches(job_name, platform)` is what `ci_reuse.py`
  uses.
- `docs/adopting.md`: the root layout in sections 1, 3, 5 and 6; section 5's
  harness placement for a submodule consumer (always inside its checkout),
  `package_programs.py` needing no harness, `HARNESS_PROJECT` set per call;
  reusing GUI.Forms' Windows toolchain through `[toolchain] repository`
  (and, for a harness before PR #1, `GITHUB_REPOSITORY=malkuth-software/gui_forms`);
  the optional fields and
  both `native_job` forms. `docs/contract.md` rows follow.
- `checkpoint/checkpoint.py` reads its settings from `project.Project`
  instead of parsing `[checkpoint]` itself. The command line is unchanged.
- `projects/gui_forms.toml`: `harness.lock` and `tools/harness_link.py` join
  `[state_machines].full_tree_triggers`, so a harness bump checks the whole
  tree. The `[bootstrap]` smoke command is unchanged; GUI.Forms' `ci_build.py`
  now accepts `--tests` without `--sanitize` (a plain build of what the
  matching tests read, and those tests).
- `harness/lockstep.py` no longer clones with `core.autocrlf=true` on
  Windows. GUI.Forms' `.gitattributes` (`* text=auto eol=lf`) checks every
  text file out with LF on every host, so the clone has CI's bytes without it;
  an existing clone's setting is overridden by the attribute and is harmless.
  `docs/adopting.md` follows.
- The prebuilt Windows Skia archive is gone from GUI.Forms (Skia is built
  from source on every host): `docs/adopting.md` and `harness/ci_build_steps.py`
  stop citing it, and `projects/gui_forms.toml` drops its Windows `skia = false`
  cache-manifest override.

### Breaking changes
- None.

## 0.1.0 (2026-10-26, main at c5b8ff5)

The first version: GUI.Forms' generic build tools, moved and parameterised by
a project file.

### Added
- `harness/project.py` and `projects/gui_forms.toml`, which reproduces
  GUI.Forms' names byte for byte (`harness/test_project_names.py`).
- The toolchain tools:
  - `windows_toolchain.py` (and its two JSON files);
  - `compiler_identity.py`;
  - `cmake/llvm22.cmake`;
  - `install_linux_ci_packages.sh`;
  - `build_macos_runtimes.py`, `macos_runtime_manifest.py` and
    `audit_macos_minimum.py`.
- The compiler caches: `ci_cache.py`, `publish_cache.py`,
  `prune_cache_releases.py`, `cache_manifest.py` and `native_tests.py`.
- Exact-tree reuse and promotion: `ci_reuse.py`, `ci_promote.py`,
  `ci_tree_receipt.py` and `ci_sanitizer_seed.py`.
- `ci_build_steps.py`, the product-independent parts of GUI.Forms'
  `tools/ci_build.py`.
- Change selection and the checkers: `change_selection.py`,
  `check_house_style.py`, `check_lifetime_rules.py` and
  `check_state_machines.py`.
- `checkpoint/checkpoint.py`, the local checkpoint tool (provisional): `init`,
  `fold`, `verify`, `push` and `after-merge`.
- `docs/contract.md` and `harness/test_contract.py`, from GUI.Forms' parked
  consumer contract.

### Breaking changes
- None (the first release). For GUI.Forms consumers, the tools moved from
  `gui_forms/tools/` to `template_harness/harness/`, and `ci_build`'s
  imported helpers moved to `ci_build_steps`. GUI.Forms keeps its copies
  until it pins the harness.
