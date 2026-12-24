# CI templates and the CI budget

The harness ships reusable GitHub workflows that a product calls at its
pinned commit, and runs its own CI with them. This page lists them, shows
how a product calls them, and sets out the CI budget every harness product
works to.

## The reusable workflows

GitHub runs reusable workflows only from `.github/workflows/`, so they live
there as `harness-*.yml`. Call each one at the `harness.lock` commit:

```yaml
uses: malkuth-software/template_harness/.github/workflows/<file>@<commit>
```

Each one checks the harness out itself from the product's `harness.lock`,
so the `@<commit>` and the lock must be equal. Bump them together.

### `harness-native.yml`: one host's build

The host's LLVM 23.1.7 toolchain, the compiler cache, then the product's
build command. Call it once per host, usually from a matrix.

| Input | Default | Meaning |
|---|---|---|
| `runner` | required | The runner label; for `macos-arm64`, the Linux build host (`vars.LINUX_X64_RUNNER`, else `ubuntu-24.04`): a Mac is refused |
| `mac_runner` | `macos-15` | For `macos-arm64`, the Mac that runs what the build host built (the `macos-run` job) |
| `platform` | required | `windows-x64`, `macos-arm64`, `linux-x64` or `linux-arm64` |
| `shell` | required | `bash` (Git Bash on Windows) |
| `product_path` | required | The product's checkout under the workspace root |
| `project` | required | The project file, relative to the workspace root |
| `build_command` | required | Run from the workspace root once the toolchain and cache are in place |
| `harness_path` | `template_harness` | The harness checkout under the workspace root |
| `harness_lock` | `harness.lock` | The pin, relative to the product checkout |
| `linux_profile` | `toolkit` | The project file's `[linux_packages.<profile>]` |
| `linux_display` | `true` | Run the build command under Xvfb on Linux |
| `macos_runtimes` | `true` | Build or restore the macOS 14 minimum runtimes |
| `linux_runtimes` | `true` | Build or restore the static Linux runtimes |
| `timeout_minutes` | `40` | The job's timeout |
| `install_cache_paths` | empty | Installs under `HARNESS_CACHE` to cache, one path per line |
| `install_cache_key_files` | empty | One `hashFiles` pattern naming those installs' inputs |
| `hand_cache_to_main` | `false` | On a pull request or merge group that passes, upload the compiler cache and its keys as `harness-objects-<platform>` for the push to main that merges the same tree |
| `main_cache_run` | empty | On a push to main the caller found covered: the run whose `harness-objects-<platform>` to save into main's cache scope instead of building. The calling job must grant `actions: read` |
| `macos_unwind_paths` | the product's checkout | Where the macOS build's linked binaries are (workspace-relative, space-separated); `harness/check_unwind_unique.py` fails the job on a duplicate `__unwind_info` offset in any of them |

Per host it restores the Windows tools `harness/windows_toolchain.json` pins
(an Actions cache named by the pins, then `harness/windows_toolchain.py restore`),
or the project's Ubuntu packages with
the pinned LLVM release archive (`harness/linux_llvm.py`); restores the C++ runtime (the `runtime` job
builds it, macOS or Linux, only when its cache misses, and passes `build`
the key, the path and its compiler identity, so `build` never builds it and
restores exactly what that job saved); checks the
compiler (`harness/compiler_identity.py`); restores the install caches and
the ccache directory; runs `build_command` with `HARNESS_CACHE` and
`HARNESS_TOOLCHAIN_IDENTITY` set; and saves the ccache directory on a push.
The last two inputs let a push to main skip the build its merged pull
request already made ([Skipping the push to main](#skipping-the-push-to-main)).

`macos-arm64` is built on the Linux build host and run on a Mac (owner
ruling, 2026-12-23: the NUC builds every macOS target, GitHub's hosted Macs
only run what it built). `build` takes the Linux steps, then
`harness/macos_cross.py prepare`: STXlib's generated declarations at
`harness/toolchain.lock`'s `[macos_declarations]` commit, the gf1 ld64.lld for
linux-x64 (`harness/pinned_lld.py --host linux-x64`; nothing links with a
stock ld64.lld), the declaration-built runtime the `runtime` job fetched or
built (`harness/build_declared_macos_runtimes.py`), the fixed root
`/tmp/macos-nuc/src` and `GUI_FORMS_MACOS_TARGET`. The build command builds
and records its tests (`harness/macos_cross.py job --ctest TREE`, or
`record_ctest`) instead of running them, configuring through the fixed root
(`HARNESS_MACOS_ROOT`); `build` packs the record and the paths it names,
without objects or archives, and `macos-run` runs it on `mac_runner` with
`CC`, `CXX` and `OBJCXX` set to `/usr/bin/false`.

### `harness-house-style.yml`

`harness/check_house_style.py` over `paths`, and
`harness/check_lifetime_rules.py` over `lifetime_paths` when given. Both
fail on any finding. Inputs: `product_path`, `paths` (required),
`lifetime_paths`, `harness_path`, `harness_lock`. Paths are relative to
the product checkout and separated by spaces.

### `harness-state-machines.yml`

The state-machine gate: `harness/check_state_machines.py --gate` over the
translation units a change can affect, and over the whole tree on a manual
run or when a full-tree trigger changes. It needs a configured Ninja tree's
compile commands. Inputs: `product_path`, `project`, `configure_command`,
`build_dir` (required), and `harness_path`, `harness_lock`,
`linux_profile`, `linux_runtimes`, `platform` (default `linux-x64`),
`timeout_minutes`, `install_cache_paths`, `install_cache_key_files`. It
shares the runtime and install caches with the native job of the same
platform.

### `harness-macos-package.yml`

The last step of a macOS release: Apple's tools sign an application that was
built elsewhere and wrap it (`harness/macos_worker.py`). It takes one archive
from a draft release, checks its SHA-256, and puts the zip, the installer
package, their SHA-256 files and a record of the run on the same draft. It
compiles nothing and never publishes. It needs `contents: write` and nothing
else. Inputs: `tag`, `archive`, `sha256` and `harness_commit`, the commit the
workflow is called at. An application calls it from
`.github/workflows/macos-package.yml` on its default branch; the head of the
workflow file shows that file whole.
[One tapeout for every application](adopting.md#one-tapeout-for-every-application)
describes the command that starts it.

### `.github/actions/harness-checkout`

A composite action for jobs that call harness tools directly: inputs
`product-path` (the directory holding `harness.lock`) and `path` (default
`template_harness`); outputs `repository` and `commit`. It does not set
`HARNESS_PROJECT` or `HARNESS_WORKSPACE`; set them in the job's `env`.

## A product's CI

`new_app` writes `.github/workflows/ci.yml` from
`templates/app/.github/workflows/ci.yml`: a Python test job, house style,
the state-machine gate and four native builds (Windows x64, macOS arm64,
Linux x64, Linux arm64), each calling the harness at the pin. A product
whose native job does more than one build command (exact-tree reuse,
sanitizers, packaging) writes its own workflows and calls the tools by
their harness path instead; [Adopting the harness](adopting.md), section 4,
shows both forms and the cache keys to use.

## The harness's own CI

| Workflow | Runs on | What it does |
|---|---|---|
| `example.yml` | every pull request, push to main (skipped when the merged pull request's run covered the tree: [Skipping the push to main](#skipping-the-push-to-main)), dispatch | The harness's Python tests (`harness/`, `example_app/`), then house style, the state-machine gate and four native builds of `example_app/` through the reusable workflows: the harness as its own consumer |
| `bootstrap.yml` | every pull request and push to main (its plan job runs nothing unless a bootstrap input changed), dispatch | The bootstrap proof ([The harness](harness.md#the-bootstrap-proof)) |
| `plugins.yml` | changes under `claude/` | `claude plugin validate` on the marketplace and on each plugin |
| `docs.yml` | changes under `docs/`, to `mkdocs.yml` or `.readthedocs.yaml` | `mkdocs build --strict` of this site |

The FranSushi plugins' own tests run inside `example.yml`'s Python tests,
through `harness/test_fransushi.py`.

## Skipping the push to main

A pull request merges only green, as a merge commit of a branch that is up
to date with main, so the push to main that follows builds a tree the pull
request's run (or a merge group's) already built and checked. Building it
again was the same work twice (owner, 2026-11-30: "it runs once on the
actual merge and once on the pr. so it is actually excess work").
[`harness/ci_main_coverage.py`](https://github.com/malkuth-software/template_harness/blob/main/harness/ci_main_coverage.py)
decides when the push may skip it. The same file is kept in stx and STXlib
(`tools/`); it needs only Python, git and `gh`, so no repository depends on
another for it.

### Receipts

A receipt is a small JSON file, `receipt.json`, that a pull request's or
merge group's run writes with `ci_main_coverage.py write --kind K --out DIR`
and uploads as the artifact `tree-<kind>-<tree>`. It names its kind, the
tree and the commit the run checked out, the run's id, and that the run
covered everything with work of its own (`coverage: everything`, no
`carried_from`). It has the shape of `harness/ci_tree_receipt.py`'s
receipts, so the bootstrap proof's receipts
(`bootstrap-receipt-<project>-<platform>-<tree>`) are read the same way.

### When a push to main skips

`ci_main_coverage.py lookup` runs only on a push to main. It finds the
receipt for main's tree and takes it only when all of these hold:

- the producer is an older run of the same workflow in this repository, of
  a pull request from a branch of it or of a merge group (never a fork's,
  a push's, a schedule's or a dispatch's);
- that **whole run completed with success**. A cancelled run (a pull
  request merged or closed while its run was going), a failed run or one
  still going never counts, whatever its jobs had finished;
- every job named by `--job` succeeded there (a skipped job does not);
- the artifact's digest matches and the receipt names this kind, this tree
  and that run, with full coverage of its own;
- the producer checked out this tree: its head, or a test merge commit of
  its head;
- every artifact named by `--needs-artifact` is still in that run and has
  not expired.

Then it writes the step outputs `covered=true` and `producer-run=<id>`.
Anything else, including any event other than a push to main and any
lookup that fails (`gh` errors, a missing artifact, a malformed receipt),
writes `covered=false`: the push builds in full. A lookup never fails a
job. The pull request's run stays the gate before a merge, and a scheduled
run, where a workflow has one, stays the full backstop.

### What runs on main

In `example.yml`, the `coverage` job runs first: it writes the receipt on a
pull request or merge group and looks it up on a push to main. On a covered
push:

- `python-tests`, `house-style` and `state-machines` are skipped (their
  condition is `!cancelled() && needs.coverage.outputs.covered != 'true'`);
- `native` still runs, but its `main-cache` job saves the pull request's
  compiler cache into main's cache scope and its `build` job is skipped
  (below). When main's scope lacks the installs that run used (a lock the
  pull request changed), the pull request handed those on too and
  `main-cache` saves them first, so a lock bump builds cold once, in the
  pull request, not again on main. It builds as before when anything is
  missing.

`bootstrap.yml`'s push to main leaves out each project and platform whose
job passed on the same tree in a pull request or merge group run that
completed with success (`bootstrap_proof.py matrix --skip-passed`, through
`ci_main_coverage.covering_receipt`); its main-only step, the Ubuntu
package cache save, runs whenever main builds. `plugins.yml` and `docs.yml`
are path-filtered and unchanged.

### `hand_cache_to_main` and `main_cache_run` for products

Main's cache scope is the one every pull request restores from, and only a
run on main can save into it, so a push that builds nothing would leave it
cold. A product that skips its push-to-main build keeps it warm with the
two `harness-native.yml` inputs:

- `hand_cache_to_main: true`, passed on every event. A pull request or
  merge group whose build passed evicts its compiler cache to the entries
  that job compiled or hit (`harness/ci_cache.py evict`, timed from before
  any restore) and uploads it with `.ci/handed.keys` (the objects key
  prefix and the installs key it used) as `harness-objects-<platform>`,
  kept 7 days. When `install_cache_paths` is set and main's cache scope
  has no entry under the installs key (the caches API, `actions: read`; a
  failed lookup counts as none), it adds the installs as
  `.ci/handed-installs.tar.gz` (tar keeps the symbolic links and modes an
  artifact would lose; the paths' lines are globs, `!` lines exclusions)
  and writes `installs_handed=true` into `.ci/handed.keys`. The hand-over
  is `continue-on-error`: it never fails a pull request.
- `main_cache_run: <run id>`, passed on a push to main the caller found
  covered (empty otherwise; `example.yml` passes
  `needs.coverage.outputs.producer-run`). The `main-cache` job downloads
  that artifact, checks the keys' shape and checks (lookup only) that
  main's scope holds the installs key. When it does not and the pull
  request handed the installs on, it unpacks them under `.harness-cache/`,
  saves them under the installs key `build` restores, and counts them only
  once a lookup finds them there. Then it saves `.ccache` under the key
  `build` would have saved (the prefix and this commit). `build` needs
  `main-cache` and runs unless it reports `handed=true`.

The calling job must grant `actions: read` to download from another run;
`main-cache` asks for no permissions itself, because a called job may not
ask for more than its caller grants. A caller's lookup should name the
native jobs (`--job "native (<runner>, <platform>, <shell>) / build"`) and
require each `harness-objects-<platform>` (`--needs-artifact`), so a push
is covered only when every platform's cache is there to save. Without the
two inputs nothing changes.

### Reading the decision in a run's log

On a push to main, open the `coverage` job and its step "Find the merged
pull request's run of this tree". The last line says what was decided:

- `Run <id> (pull_request) passed <kind> on tree <tree>; this push takes
  its work`: covered; the skipped jobs show as skipped in the run's graph;
- `No successful pull request run passed <kind> on tree <tree>; running
  it`: not covered. The lines before it name each candidate run and why it
  was refused, for example `Run <id> ended completed/cancelled; only a run
  that completed with success covers a tree`, `Job <name> did not succeed
  there`, `Run <id> did not check out this tree` or `Run <id> has no
  unexpired artifact <name>`;
- `Coverage lookup failed (<error>); running in full`: the lookup itself
  failed;
- `Not a push to main: <kind> runs in full` on any other event.

Then, in each native leg, `main-cache`'s step "Decide whether this push
takes the pull request's build" prints either that main's scope takes the
compiler cache (and `build` is skipped) or that it is building. On a pull
request, the receipt step prints `Receipt for <kind> on tree <tree>`.

## The CI budget

A remote CI run is the expensive step. These rules hold for every harness
product:

- **A run takes 30 minutes or less.** That is the budget for a whole run,
  start to last job. A run over 50 minutes is a problem to fix, not a slow
  day.
- **A test takes one minute or less.** Any single test over a minute is a
  problem.
- **Fix by splitting, clustering or caching, never by raising a limit.**
  Split a long job, cluster small tests into one process, cache what is
  rebuilt or refetched. Do not raise a timeout to make a slow run pass.
- **No reruns to green.** A failure is diagnosed before anything is run
  again. A manual rerun counts only as evidence for a failure already
  diagnosed as outside the change; it is never how a flake is accepted.
- **Count runs.** Every push, per-worker pull request, rerun and dispatch
  is a run. Work reaches GitHub as one verified checkpoint at a time
  ([Checkpoints and merging](checkpoints.md)), so a day needs only a
  handful.

No job's timeout is over 50 minutes, the line past which a run is a
problem; `harness/test_ci_budget.py` fails on any workflow or template that
sets more. A timeout only stops a hung job early; a job that no longer fits
is split or cached, never given a longer timeout. What makes each long job
fit:

| Job | Timeout | Warm | Cold | What makes it fit |
|---|---|---|---|---|
| `native` (example, app template) | 50 | 1 to 3 min | 17 to 35 min | The install cache (GUI.Forms built from source, keyed by the lock and the compiler identity) and the ccache directory, restored from main's newest entry; on a covered push, both handed on by the pull request, so main never builds cold |
| `runtime` (`harness-native.yml`, `harness-state-machines.yml`, `bootstrap.yml`) | 20 | 1 to 2 min (toolchain install and lookup) | about 3 to 5 min | Builds the macOS or Linux runtime only when its cache key has none (the builds themselves took 1 to 2 minutes on macOS, under one on Linux), so `build`, the gate and the proof job only restore it |
| `state-machines` (example, app template) | 40 | under 1 min | about 18 min | The same install cache; it configures but does not build |
| `bootstrap` (`bootstrap.yml`) | 50 | 14 to 44 min | see below | The product's published compiler cache (or, until its lock pins a project file that names one, the warm one), the runtime the `runtime` job built, the cached Ubuntu packages, and a plan that runs it only when a bootstrap input changed |

Warm and cold are the job times of this repository's runs from 2026-11-09
to 2026-11-30 (the bootstrap: its 40 most recent jobs). Cold is the first
run after the GUI.Forms lock or the compiler changes, when the install
cache misses and GUI.Forms builds from source; it fits the 50 minutes, but
not the 30, so a lock bump is one slow run and the next is warm again.

**Why the cold native build still compiles GUI.Forms.** The 17 to 35
minutes are `example_app/fetch_sdk.py` building GUI.Forms from the source
SDK release `example_app/gui_forms.lock` pins (v1.0.1649). Linking a
prebuilt SDK instead was weighed (2026-11-30) and left as a design decision,
not built:

- nothing prebuilt is published for that lock: GUI.Forms releases its SDK as
  source, and the `build-<sha>` pre-release of v1.0.1649's commit
  (8b920c0) carries compiler caches and the Windows toolchain but no
  `gui-forms-sdk-<platform>` archive (those began later, for main commits
  only, not release tags);
- a prebuilt SDK is tied to the producer's toolchain: the same clang build
  (Homebrew's `llvm@23` moves between rebuilds), the same C++ runtime (the macOS 14 runtime, the static Linux
  runtime, and on Windows the MSVC target on STXlib's own runtime with its
  toolchain files), so the consumer's compiler identity and runtime must be
  matched to the producer's, or the SDK refused, which `fetch_sdk.py`'s
  build record does not do today.

Either GUI.Forms publishes a binary SDK per release tag with its toolchain
identity, or the example pins a main commit whose `build-<sha>` carries one;
then a cold native job is a download and the example's own build, a few
minutes. Until then the lock bump's one cold build (in its pull request
only, since main takes its installs) is over 30 minutes on its slowest
platform.

**The cold case of the bootstrap proof.** Two pieces of cold work used to
sit inside a proof job, and both have moved out (owner, 2026-11-30: every
job, cold ones included, under the 30-minute budget):

- **The C++ runtime is built by its own job.** `bootstrap.yml`'s plan
  names, for each macOS and Linux job, the harness whose runtime scripts
  the bootstrap will run (the product's `harness.lock` commit, or this
  harness without a lock), and writes one `runtime` job per platform and
  distinct harness (`bootstrap_proof.py` `runtimes`). That job builds the
  runtime with those scripts only when the cache keyed by their content
  (`bootstrap-macos-runtime-v2-<digest>`, or
  `bootstrap-linux-runtime-v2-<arch>-<image>-<digest>`) has none, and
  saves it; the proof job restores it under the same key with
  `fail-on-cache-miss`, and never builds it. `build_macos_runtime` now
  rebuilds the macOS one in `runtime`, under a key of that run's own.
  `harness-native.yml` and `harness-state-machines.yml` do the same for a
  product's native build and gate: their `runtime` job builds and saves
  the runtime on a cache miss under the keys `build` used before, and
  passes the key and path (and, in `harness-native.yml`, its compiler
  identity, which `build` compares with its own and names when they
  differ) to the job that restores it. The builds took 1 to 2 minutes
  (macOS) and under one (Linux) in this repository's runs, so the job
  takes about 3 to 5 minutes cold and 1 to 2 warm (it installs the
  toolchain to compute the compiler identity in the key).
- **file_manager publishes its compiler cache.** Its `native-builds.yml`
  archives the build's working set, `file-manager-cache-<platform>.tar.gz`,
  into the `build-<sha>` pre-release on every passing push to main, as
  GUI.Forms does, and `projects/file_manager.toml` names
  `cache_asset_prefix = "file-manager-cache-"`. A bootstrap restores it
  (`restore_local.py cache`) once file_manager's lock pins a harness whose
  project file names it; until then the plan sees that the pinned project
  file names none (`warm_cache`) and the job keeps its warm Actions cache,
  as before. The 44-minute file_manager macOS job was a build that
  restored only GUI.Forms' published objects.

`cold_build` stays a dispatch option for a product whose pinned project file
names no published cache (SwiftEdit and PlaySuite, which restore
GUI.Forms' objects); for them it is still the unmeasured cold case, and a
dispatch with it that passes 50 minutes stops.

When a checkpoint fails CI, turn its auto-merge off and cancel its
remaining runs so they stop spending the budget, fix the cause locally,
and push a new checkpoint ([The checkpoint workflow](workflow.md),
section 3).

## The documentation check

`docs.yml` builds this site with the pinned MkDocs
(`pip install -r docs/requirements.txt && mkdocs build --strict`). It runs
only when `docs/**`, `mkdocs.yml` or `.readthedocs.yaml` changes, on one
Ubuntu runner with a 10-minute timeout; it takes well under the budget.
Read the Docs builds the published site from `.readthedocs.yaml`.
