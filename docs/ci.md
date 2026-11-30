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

The host's LLVM 22.1.8 toolchain, the compiler cache, then the product's
build command. Call it once per host, usually from a matrix.

| Input | Default | Meaning |
|---|---|---|
| `runner` | required | The runner label |
| `platform` | required | `windows-x64`, `macos-arm64`, `linux-x64` or `linux-arm64` |
| `shell` | required | `'msys2 {0}'` on Windows, `bash` elsewhere |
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

Per host it restores the Windows CLANG64 toolchain, or installs Homebrew
`llvm@22` and `lld@22`, or the project's Ubuntu packages with
apt.llvm.org's `clang-22`; builds or restores the C++ runtime; checks the
compiler (`harness/compiler_identity.py`); restores the install caches and
the ccache directory; runs `build_command` with `HARNESS_CACHE` and
`HARNESS_TOOLCHAIN_IDENTITY` set; and saves the ccache directory on a push.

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
| `example.yml` | every pull request, push to main, dispatch | The harness's Python tests (`harness/`, `example_app/`), then house style, the state-machine gate and four native builds of `example_app/` through the reusable workflows: the harness as its own consumer |
| `bootstrap.yml` | every pull request and push to main (its plan job runs nothing unless a bootstrap input changed), dispatch | The bootstrap proof ([The harness](harness.md#the-bootstrap-proof)) |
| `plugins.yml` | changes under `claude/` | `claude plugin validate` on the marketplace and on each plugin |
| `docs.yml` | changes under `docs/`, to `mkdocs.yml` or `.readthedocs.yaml` | `mkdocs build --strict` of this site |

The FranSushi plugins' own tests run inside `example.yml`'s Python tests,
through `harness/test_fransushi.py`.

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

A job's `timeout_minutes` is a backstop against a hung job, not the budget.
The example and the app template give their native builds 90 minutes
because a cold cache builds GUI.Forms from source; a warm run must still
fit the 30 minutes.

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
