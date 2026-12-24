# Scripts and options

Every script below is in this repository; the options are taken from its
`argparse` definition. Most harness tools read the project through
`HARNESS_PROJECT` and the workspace through `HARNESS_WORKSPACE`
([The harness](harness.md#the-project-file)). Run `--help` on any of them
for the full text.

Scripts marked provisional in [The harness contract](contract.md) may
change without a breaking-change entry.

## Entry points

### `bootstrap.sh`, `bootstrap.ps1` → `harness/bootstrap.py`

Set up a workspace for one product. See [Getting started](getting-started.md#an-existing-product-the-bootstrap).

| Option | Meaning |
|---|---|
| `--workspace DIR` | The workspace root (required) |
| `--project NAME` | `projects/NAME.toml` in this repository |
| `--project-file PATH` | A project file elsewhere, instead of `--project` |
| `--in-house` | Also clone the private projects repository |
| `--dry-run` | Print every step; change nothing |
| `--platform P` | `windows-x64`, `linux-x64`, `linux-arm64` or `macos-arm64` |
| `--no-restore` | Skip the toolchain, cache and runtime restore |
| `--no-smoke` | Skip the smoke build |
| `--github-base URL` | The base URL of the repositories (tests) |

### `new_app.sh`, `new_app.ps1` → `harness/new_app.py`

One command to a harnessed GUI.Forms app. See [Getting started](getting-started.md#a-new-application-new_app).

| Option | Meaning |
|---|---|
| `--name APP` | The app name, snake case (required) |
| `--workspace DIR` | The sibling-layout workspace (required) |
| `--title T` | The window title and display name (default: from `--name`) |
| `--namespace N` | The C++ namespace (default: `--name`) |
| `--dry-run` | Print every step; change nothing |
| `--remote-base URL` | Repositories are `<base>/<name>.git` (default `https://github.com/malkuth-software`) |
| `--create-repo` | Create the app repository when missing |
| `--harness DIR` | The template_harness clone to commit the project file from (default: this one) |
| `--no-restore` | Skip the toolchain and cache restore |
| `--smoke` | Run the smoke build here (it compiles) |
| `--skip-workspace` | Skip step 6, the workspace |
| `--build-host H` | Run the bootstrap smoke there over ssh (step 7) |
| `--build-host-workspace DIR` | The workspace on the build host |
| `--claude PATH` | The Claude Code CLI for `plugin validate` |
| `--license L` | `proprietary` (default), `mit`, `polyform-noncommercial` or `none` |
| `--licensor NAME` | The copyright holder (default: your git `user.name`) |
| `--build-wrapper CMD` | The build-host wrapper agents build through (default `m4ws`) |
| `--workers-dir`, `--projects-dir`, `--notes-dir` | Where agent files say the worker clones, projects and notes live |

### `checkpoint/checkpoint.py`

The local checkpoint tool (provisional). See [Checkpoints and merging](checkpoints.md).

| Command | Options |
|---|---|
| `init` | `--from URL` (default: the project repository) |
| `fold <clone>:<branch> ...` | `--title [N=]TEXT` (repeatable) |
| `regenerate <clone>:<branch>` | |
| `verify` | |
| `push` | `--dry-run` |
| `after-merge` | |

## The pin and the project

### `harness/lock.py`

Global options `--lock PATH` (default `./harness.lock`) and
`--github-base URL`, before the command.

| Command | Options |
|---|---|
| `show` | |
| `checkout DIR` | |
| `bump` | `--to REF` (default `main`) |

### `harness/project.py`

| Command | Prints |
|---|---|
| `show` | The loaded project |
| `linux-packages PROFILE` | A package profile |
| `variable NAME` | `<env_prefix>_NAME` |

## Toolchain and local restore

### `harness/restore_local.py`

`restore_local.py {toolchain,cache,runtime,env} --platform P`

| Option | Meaning |
|---|---|
| `--platform P` | Required |
| `--dry-run` | Print instead of downloading or writing |
| `--set NAME=VALUE` | `env`: one more variable (repeatable) |
| `--revision SHA` | `cache`: that commit's cache instead of the newest |

### `harness/windows_toolchain.py`

`windows_toolchain.py {restore,pack,fetch-recorded} [--root DIR]`; `--root`
is the installed `msys64` directory to package.

### `harness/compiler_identity.py`

Run as a script; identifies and verifies the LLVM compiler and, on macOS
and Linux, lld of the same release. It writes `identity`, `version`,
`linker` and `environment`.

### `harness/build_macos_runtimes.py`

`--work DIR --prefix DIR` (required), `--jobs N` (default 4). On a Mac, for
the Mac-host proofs only (`runtime_recipe.MAC_HOST_RECIPE`); no sanitized
variant.

### `harness/build_declared_macos_runtimes.py`

`--stxlib DIR --prefix DIR --work DIR` (required), `--llvm-bin DIR` (default:
one made from clang on `PATH` and `pinned_lld.py path --host linux-x64`),
`--key TEXT` (recorded in the stamp), `--jobs N` (default 4). On Linux: STXlib's
`tools/macos_runtimes/build_runtimes.sh` against its generated declarations,
then the notices, `macos-cross-stamp.json` and `runtime-manifest.json`.
`--sanitizer thread --runtimes DIR`: the ThreadSanitizer variant instead, from
the plain declaration-built runtime at `DIR` (same STXlib commit): libc++,
libc++abi and libunwind built again through STXlib's
`cmake/macos-from-linux.cmake` with `runtime_recipe.DECLARED_VARIANT_OPTIONS`
and `LLVM_USE_SANITIZER=Thread`, beside `DIR`'s builtins and sanitizer dylibs;
the stamp records the sanitizer.

### `harness/macos_cross.py`

`stxlib --into DIR` (STXlib at `toolchain.lock`'s `[macos_declarations]`
commit), `prepare --runtime DIR [--github-env]` (STXlib, the programs with the
gf1 ld64.lld, the fixed root `/tmp/macos-nuc/src`, an empty job record in
`.ci/mac-job`; `DIR` must be a declaration-built runtime of the same commit),
`tsan --runtime DIR [--github-env] [--jobs N]` (after `prepare`: the
ThreadSanitizer variant at `.build/sanitizer-runtimes/<DIR's name>-tsan`, kept
while its stamp names its recipe digest, packed for the Mac, and
`GUI_FORMS_TSAN_LLVM_RUNTIME`; harness-native.yml's `macos_tsan_runtime`),
`job [--ctest TREE]... [--pack PATH]...` (appends to `HARNESS_MAC_JOB`),
`link`, `pack --out FILE [--list FILE] [PATH...]` (no `.o`, `.a`, `.obj` or
Ninja logs), `run --job FILE` (on the Mac; a step whose program compiles or
builds is refused). Exit 0 done, 1 a refusal or failed step.

### `harness/build_linux_runtimes.py`

`--work DIR --prefix DIR` (required), `--libc {glibc,musl}` (default: the
host's), `--jobs N` (default 4).

### `harness/macos_runtime_manifest.py`, `harness/linux_runtime_manifest.py`

Run with a runtime prefix to verify it; `linux_runtime_manifest.py
--directory-name` prints the host's runtime directory name.

### `harness/audit_macos_minimum.py`

`audit_macos_minimum.py ROOT... [--compiler-plugin NAME]... [--compiler PATH]`:
audits Mach-O images under the roots. `--compiler` is required with
`--compiler-plugin`.

### `harness/install_linux_ci_packages.sh`

`install_linux_ci_packages.sh <profile> <archive directory>`: installs one
of the project's Ubuntu package profiles.

### `harness/win_syntax_check.py`

`win_syntax_check.py {stxlib,ci-commands} [--source DIR] [--stxlib DIR]
[--gui-forms DIR] [--base REF] [--all] [--jobs N] [--timeout S] [--work DIR]
[--llvm DIR] [--lld DIR]`. With `stxlib`, `-D NAME=VALUE` is repeatable.
With `ci-commands`, give one of `--compile-commands FILE`,
`--fetch [--branch B]` or `--log FILE`, and optionally `--generated DIR`,
`--stx-include DIR` (repeatable), `--test-cache DIR` and `--map REGEX=LOCAL` (repeatable).
Compiles the Windows sources with `-fsyntax-only` on a Mac; exit 0 no findings,
1 a file on its own CI line failed (files on borrowed lines are advisory), 2 setup error ([The Windows syntax check](windows-syntax-check.md)).

### `harness/tapeout.py`

GUI.Forms, stx and STXlib built once for a target on the host that builds
every target, and inherited by every application built there ([One tapeout
for every application](adopting.md#one-tapeout-for-every-application)).
Commands: `ensure`, `status` and
`prune [--keep N] [--apply]`, with `--target`,
`--part sdk|tools|runtime` and `--app DIR`. It prints its answer on standard output and progress on
standard error, and exits with 1 on any error.

### `harness/macos_release.py`

`send` or `collect`, with `--dist DIR`, `--repository OWNER/NAME`, `--tag T`,
`--start-within MINUTES` and `--finish-within MINUTES` (30 each): hands the
macOS applications of an in-house build to the packaging runner through a
draft release and brings the packages back. Exit 1 on an error, 3 when the
runner has not come or not finished in time.

### `harness/macos_worker.py`

`assemble --archive FILE --sha256 DIGEST --output DIR [--no-install]`, on a
Mac: checks a hand-over, signs the application with Apple's `codesign`, makes
its zip and installer package, installs and starts it, and runs the
packager's `handover-check` checks on it. Installing refuses to
run outside GitHub Actions. `harness/macos_package.py` writes the hand-over;
`tapeout_app.py` runs it.

### `harness/lockstep.py`

Global option `--root DIR` (default: `HARNESS_LOCKSTEP_ROOT`, else
`D:/malkuth` on Windows and `~/malkuth` elsewhere), before the command.

| Command | Options |
|---|---|
| `init` | `--repository`, `--reference DIR`, `--seed DIR` (repeatable), `--github-base URL` |
| `advance` | `--to REF` (required), `--from REMOTE` (default `origin`), `--github-base URL` |
| `build` | `--target T`, `--jobs N` |
| `prefix` | `--target T`, `--json` |
| `status` | `--target T` |

## Caches and reuse (CI)

| Script | Usage |
|---|---|
| `harness/ci_cache.py` | `evict --since EPOCH_SECONDS`; `prune [--repo OWNER/NAME] [--ref REF] [--apply]` (`--ref` default `refs/heads/main`; lists only without `--apply`) |
| `harness/ci_reuse.py` | `{identity,lookup,restore,record} [--platform P] [--compiler ID] [--environment E] [--artifact-id N] [--wait-seconds S]` (`--wait-seconds` default 1800) |
| `harness/ci_promote.py` | `{lookup,archive,seed,restore-seed} [--platform P]` |
| `harness/ci_sanitizer_seed.py` | `{find,restore,pack} [--artifact-id N]` |
| `harness/ci_tree_receipt.py` | `write --kind K --out DIR [--build-record FILE] [--carried-from RUN] [--coverage {nothing,selected,everything}]`; `lookup --kind K --job NAME [--repo OWNER/NAME]` |
| `harness/ci_main_coverage.py` | `write --kind K --out DIR [--source DIR]`; `lookup --kind K --workflow .github/workflows/NAME.yml [--job NAME]... [--needs-artifact NAME]... [--source DIR] [--repo OWNER/NAME]` (outputs `covered`, `producer-run`; see [Skipping the push to main](ci.md#skipping-the-push-to-main)) |
| `harness/publish_cache.py` | `--platform P` (required) `[--tag TAG] [--inputs FILE] [--asset FILE ...]`; TAG is `build-<sha>` or the project's declared `ci.release_tag_prefix` + the commit recorded in `ci.release_tag_record`, any other is refused |
| `harness/prune_cache_releases.py` | `[--repo OWNER/NAME] [--keep N] [--pinned FILE] [--apply]` (deletes only with `--apply`) |
| `harness/native_tests.py` | `select --manifest FILE --build-dir DIR` |
| `harness/change_selection.py` | `--base REF [--tree DIR] [--format {regex,areas}]` (`--tree` is needed for `regex`, the default) |
| `harness/bootstrap_proof.py` | The harness's own CI tool: `matrix`, `receipt`, `snapshot`, `first`, `again`; products do not run it |

## Checkers

| Script | Usage |
|---|---|
| `harness/check_house_style.py` | `PATH...`: the house-style spelling check; fails on any finding |
| `harness/check_lifetime_rules.py` | `PATH...`: the lifetime-rule check; fails on any finding |
| `harness/check_state_machines.py` | `[--root DIR] [--build-dir DIR] [--jobs N] [--json FILE] [--changed-from REV] [--list-changed] [--gate] [--cache FILE] [--cache-salt S]`. Without `--build-dir` only checks C1 to C3 run; `--gate` exits 1 on any F1 or F2 in scope, a unit whose front end fails, or a unit meant not to compile that compiles. Needs the project's `[state_machines]` table |
| `harness/check_loop_branches.py` | `--build-dir DIR [--root DIR] [--jobs N] [--paths P...] [--decisions FILE] [--json FILE] [--report FILE]` |
| `harness/check_copies.py` | Same options as `check_loop_branches.py` |
| `harness/check_const_restrict.py` | Same options as `check_loop_branches.py` |
| `harness/codemod_records.py` | `--spec FILE --root DIR --compile-database FILE [--jobs N] [--report FILE] [--json FILE] [--apply]` (writes edits only with `--apply`) |
| `harness/pinned_lld.py` | `{path [--override FILE],ci-outputs} [--lock FILE] [--cache DIR] [--gh PROGRAM] [--url TEMPLATE]`; exit 0 done, 1 failure, 2 usage ([The patched macOS linker](patched-linker.md)) |
| `harness/runtime_recipe.py` | `{digest,directory} [--directory NAME]` ([The published LLVM runtimes](runtime-release.md)) |
| `harness/pinned_runtime.py` | `{status,install,ci,pack} [--prefix DIR] [--output DIR] [--tag TAG] [--repository R] [--workspace-prefix P] [--directory NAME] [--lock FILE] [--cache DIR] [--gh PROGRAM] [--url TEMPLATE]`; exit 0 done, 1 failure, 2 usage, 3 not pinned ([The published LLVM runtimes](runtime-release.md)) |
| `harness/check_unwind_unique.py` | `[--objdump PROGRAM] PATH...`; exit 0 no duplicate `__unwind_info` offset, 1 one, 2 error ([The patched macOS linker](patched-linker.md)) |
| `harness/ic_declarations.py` | `{generate,check,list} --config FILE [--root DIR]`; exit 0 current, 1 findings, 2 error ([Constraint declarations](ic_declarations.md)) |
| `harness/ic_record_run.py` | `{record [--spec FILE] [--only ID],show} --config FILE [--root DIR]`; exit 0 as expected, 1 not, 2 error ([Model-checker runs](ic_declarations.md#9-recorded-model-checker-runs)) |

The three reviews (`check_loop_branches.py`, `check_copies.py`,
`check_const_restrict.py`) need a configured Ninja tree's compile database,
and read recorded decisions from the project file when `--decisions` is
not given.

## The example app

| Script | Usage |
|---|---|
| `example_app/fetch_sdk.py` | `{fetch,prefix,pin} [TAG] [--target P] [--cache DIR] [--jobs N] [--allow-network-inputs]`: downloads, verifies and builds the pinned GUI.Forms source SDK; `pin TAG` pins a release |
| `example_app/ci_build.py` | `[--configure-only] [--jobs N] [--cache DIR] [--target P] [--allow-network-inputs] [--gui-forms-prefix DIR]`: builds and tests the example app |

A generated app has the same two scripts at its root.

## Tests

```sh
python3 -B -m unittest discover -s harness -p "test_*.py"
python3 -B -m unittest discover -s checkpoint -p "test_*.py"
python3 -B -m unittest discover -s example_app -p "test_*.py"
```

`harness/test_contract.py` checks that every script, command and
project-file field in [The harness contract](contract.md) still exists.
`harness/test_fransushi.py` runs each plugin's tests.

The tests use `projects/gui_forms.toml` as their reference project and a
temporary workspace whose `gui_forms/` checkout is a one-commit git
repository (`harness/harness_testing.py`).
