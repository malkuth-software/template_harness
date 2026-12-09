# The harness

This page covers the parts a product relies on every day: the project file,
the pin, the toolchain, the caches and the bootstrap proof. The tools named
here are in `harness/`; [The harness contract](contract.md) lists which of
their names and options are stable.

## The project file

A product describes itself in `projects/<name>.toml` in this repository.
Every name the tools put on disk or on GitHub comes from it: the checkout
directory, the build tree, the environment-variable prefix, artifact and
cache-asset prefixes, the Windows toolchain's publisher, the Ubuntu package
profiles, the state-machine checker's scope, the checkpoint settings and
the bootstrap settings.

The tools load the file named by `HARNESS_PROJECT`, else `harness.toml` at
the workspace root. The workspace root is `HARNESS_WORKSPACE`, else the
current directory.

```sh
python3 template_harness/harness/project.py show                  # the loaded project
python3 template_harness/harness/project.py linux-packages consumer
python3 template_harness/harness/project.py variable LLVM_RUNTIME  # prints <env_prefix>_LLVM_RUNTIME
```

Choose the names once. Changing one later starts a new history of caches
and receipts. `harness/test_project_prefixes.py` refuses prefixes that
overlap another project's. [Adopting the harness](adopting.md), section 2,
lists every field.

## The pin: `harness.lock`

A product pins one harness commit in `harness.lock` at its root:

```toml
[harness]
repository = "malkuth-software/template_harness"
commit = "<40 lowercase hexadecimal characters>"
```

The file holds exactly these two lines under `[harness]`. Manage it with
`harness/lock.py` (`--lock` defaults to `./harness.lock`):

```sh
python3 template_harness/harness/lock.py show
python3 template_harness/harness/lock.py checkout template_harness   # that exact commit, detached
python3 template_harness/harness/lock.py bump --to main              # or a branch, tag or commit
```

- `checkout` clones when the directory is missing and refuses a directory
  with uncommitted changes.
- `bump` rewrites the commit line. It also moves the `ref` of any
  github-sourced `extraKnownMarketplaces` entry for the lock's repository
  in the `.claude/settings.json` beside the lock.

The product's CI uses the same commit. Every `uses: ...@<commit>` line
that calls a harness workflow or action must equal `harness.lock`, so a
bump changes the lock and those lines in one commit. The composite action
`.github/actions/harness-checkout` (inputs `product-path` and `path`)
checks the locked commit out beside the product in CI and verifies it.

## The toolchain

Every host builds with LLVM 23.1.7 and ccache:

| Host | Compiler | C++ runtime | Linker |
|---|---|---|---|
| Windows x64 and arm64 | LLVM's own `clang+llvm-23.1.7-<arch>-pc-windows-msvc` archive, with CMake's, Ninja's and ccache's own releases (`harness/windows_toolchain.json`, sha256-pinned), restored by `harness/windows_toolchain.py restore` | The product's (GUI.Forms: STXlib's own runtime and libc++) | `lld-link` from the same archive |
| macOS arm64 | Our `llvm-23.1.7-gf1-macos-arm64` package (below), installed by `harness/pinned_toolchain.py path` (Homebrew `llvm@23` on developer machines) | Static, hermetic libc++, libc++abi and libunwind for a macOS 14 minimum, built by `harness/build_macos_runtimes.py` | The patched `ld64.lld` `harness/toolchain.lock` pins (23.1.7 with LLVM PR #225055; [The patched macOS linker](patched-linker.md)) |
| Linux x64 and arm64 | LLVM's own release archive of the pinned release, sha256-pinned in `harness/toolchain.lock` and installed by `harness/linux_llvm.py` (only the bootstrap compiler) | Static, position-independent libc++, libc++abi and libunwind for the host's C library (glibc or musl), built by `harness/build_linux_runtimes.py` | `ld.lld` from the same archive (`lld23` on Alpine) |

Each host also has a `[toolchain."<host>"]` table in `harness/toolchain.lock`
(`macos-arm64`, `linux-{x64,arm64}-{gnu,musl}`, `windows-{x64,arm64}`): our own
LLVM package, `llvm-23.1.7-gf1-<host>.tar.zst` from
malkuth-software/toolchain-cache, at most 350 MB unpacked, pinned by SHA-256,
size and patch-set digest. `harness/pinned_toolchain.py` fetches, verifies,
unpacks and stamps it (`path`, `install`, `cache-key`, `published`). macOS
CI jobs put its `bin` first on `PATH` from an actions/cache keyed on its
SHA-256. While a table holds `PLACEHOLDER` the host uses the route in the
table above; on Linux
`linux_llvm.py` takes the package as soon as its table is filled, and its
actions/cache key becomes `toolchain-v1-<host>-<sha>`. The package has no
libclang, so CI's AST reader runs its JSON backend (`HARNESS_AST_READER=json`).

`harness/compiler_identity.py` checks the compiler and writes the identity
that cache keys use. On Linux it also looks for lld of the same release and
records it (`linker=23.1.7`, or `linker=none` when absent); on macOS it
records the pinned, patched ld64.lld (`linker=23.1.7-pinned`, with the pin's
tag and checksum).

### `cmake/llvm.cmake` and lld

Pass `-DCMAKE_TOOLCHAIN_FILE=template_harness/harness/cmake/llvm.cmake`
to every configure. On macOS and Linux the toolchain file:

- reads the runtime prefix from `<env_prefix>_LLVM_RUNTIME` (the
  environment's `HARNESS_ENV_PREFIX` names the prefix), else
  `HARNESS_LLVM_RUNTIME`. On Linux it refuses to configure without the
  static archives there;
- links with lld of clang's own release, found by path, never on `PATH`:
  beside clang or through clang's symbolic link. `HARNESS_LLD` names
  another lld, whose release must still equal clang's. On macOS the lld is
  the patched `ld64.lld` that `harness/toolchain.lock` pins, fetched, checked
  and cached by `harness/pinned_lld.py`, with no fallback
  (`HARNESS_LLD_OVERRIDE` names a local build; see
  [The patched macOS linker](patched-linker.md));
- on macOS, builds against the macOS 15 SDK (owner, 2026-12-04): the
  newest `MacOSX15.x.sdk` in the Command Line Tools' or the selected Xcode's
  SDKs folder (`llvm-macos-sdk.cmake`, and `macos_sdk.py` for the runtime
  build, the cache manifest and the compiler identity), never the newest SDK,
  which gives apps the macOS 26 window design. None found stops the
  configure. `HARNESS_MACOS_SDK` (cache or environment) names another SDK
  folder for a deliberate change. The minimum OS stays 14.0;
- names that lld by the target triple (`llvm-lld-name.cmake`): `ld64.lld`
  on macOS, `ld.lld` on Linux and for `*-windows-gnu` (MinGW-w64),
  `lld-link` for `*-windows-msvc`; a Windows `.exe` suffix is ignored;
- passes `-fuse-ld=lld --ld-path=<lld>` on every link (and
  `-adhoc_codesign` on macOS) and sets `CMAKE_LINKER`, and
  `CMAKE_LINKER_TYPE` on CMake 3.29 and later;
- installs `harness/cmake/llvm-check-linker.cmake` as
  `CMAKE_PROJECT_INCLUDE`. After `project()`, it stops the configure,
  naming the linker, if a link would run anything but that lld. It asks
  clang (`-###`, which runs nothing) to plan the link of a real source in
  the build tree, and compares paths as programs: backslashes unescaped,
  either slash, and on Windows `.exe` and case ignored.

So lld is required on every platform. A product whose CI installs the
toolchain itself installs lld beside clang on Linux: `lld-23` beside
`clang-23` on Ubuntu (the project file's package lists carry it). On macOS
it downloads the pinned linker from its public release (through `gh` or
plain HTTPS).

## Caches and reuse

The harness keeps three kinds of cache, so that CI and fresh machines
rarely compile from nothing.

**The compiler cache (ccache).** Builds run with `CCACHE_DIR=<workspace>/.ccache`,
`CCACHE_BASEDIR` at the workspace and `CCACHE_COMPILERCHECK=content`, so
the same tree hits from any machine laid out the same way. In CI:

- `harness-native.yml` restores the ccache directory and saves it on a
  push;
- `harness/ci_cache.py evict --since <job start>` drops every entry the job
  neither made nor hit before a save, so the saved cache is the current
  working set;
- `harness/ci_cache.py prune` deletes superseded cache generations (lists
  them without `--apply`);
- `harness/ci_sanitizer_seed.py` seeds a sanitizer job's cache from the
  newest run of the nearest branch.

**Published caches.** `harness/publish_cache.py --platform P` publishes one
tested platform's compiler cache into the `build-<sha>` pre-release, with
the Windows toolchain, the C++ runtime (`ci.runtime_asset_prefix`) and the
installed SDK (`ci.sdk_asset_prefix`) when the job made them.
`harness/cache_manifest.py` writes the `cache-manifest.json` beside each
cache. `harness/prune_cache_releases.py` lists, and only with `--apply`
deletes, cache releases no consumer pins. Locally, `restore_local.py cache`
restores the newest usable one (or `--revision SHA`).

**Exact-tree reuse.** A CI result is reused only for an identical tree and
environment:

- `harness/ci_reuse.py` (`identity`, `lookup`, `restore`, `record`) reuses a
  native validation;
- `harness/ci_promote.py` publishes a validated artifact without installing
  another compiler;
- `harness/ci_tree_receipt.py` (`write`, `lookup`) lets a job that only
  checks a tree skip work an older run passed on the same tree. A receipt
  is trusted only from an older successful run of the product's own
  workflow, never a fork's.
- `harness/ci_main_coverage.py` (`write`, `lookup`) lets a push to main skip
  what the merged pull request's run already did on the same tree
  ([Skipping the push to main](ci.md#skipping-the-push-to-main)).

**Install caches.** `harness-native.yml` can cache installs a build makes
under `HARNESS_CACHE` (`.harness-cache/` at the workspace root), such as a
dependency built from source, keyed by the compiler identity and
`install_cache_key_files`.

## The bootstrap proof

`.github/workflows/bootstrap.yml` proves the bootstrap end to end, from an
empty directory, for every product whose project file has a `[bootstrap]`
table, on each host. It runs the real entry (`bootstrap.sh`, or
`bootstrap.ps1` on Windows), runs any printed administrator step as a person
would, then runs the full bootstrap, whose smoke build must pass, and the
same again, which must change nothing. `harness/bootstrap_proof.py` plans
the matrix and checks each run's output.

No proof job builds what a cache brings: the macOS runtime is built by the
workflow's `runtime` job (one per platform and harness a product pins), as
is the static Linux runtime, and only
restored by the proof, and a product's toolkit objects come from its
published compiler cache, or, until its pinned project file names one, from
a warm Actions cache ([The CI budget](ci.md#the-ci-budget)).

It is not repeated needlessly. A pull request or push runs it only when a
bootstrap input changed (the entries, the bootstrap, pin and restore
scripts, the toolchain and runtime definitions, the project files, the
workflow). The push to main leaves out each job that already passed on the
same tree in an older run. A product is skipped, with the reason in the
summary, until its notes branch exists and the script its smoke command
runs is on its default branch.

## Local lockstep builds

On a development machine every product can build against one local
GUI.Forms install instead of compiling GUI.Forms per product.
`harness/lockstep.py` (`init`, `advance`, `build`, `prefix`, `status`)
keeps that clone and builds it once per commit; products read the install
from `lockstep.py prefix`. See "Local lockstep builds" in
[Adopting the harness](adopting.md#local-lockstep-builds).
